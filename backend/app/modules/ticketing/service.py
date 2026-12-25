from typing import Any
from uuid import UUID

import structlog

from app.adapters.enterprise import NotFound, TicketingAdapter
from app.core.db import Database, Db, Row
from app.core.errors import conflict, not_found
from app.core.redaction import redact_cards
from app.modules.audit import service as audit
from app.modules.identity.service import Principal
from app.modules.tenancy.service import IN_SCOPE, scope
from app.worker import queue
from app.worker.queue import Job

log = structlog.get_logger()

TRANSITIONS: dict[str, set[str]] = {
    "open": {"in_progress", "resolved"},
    "in_progress": {"pending_customer", "resolved"},
    "pending_customer": {"in_progress", "resolved"},
    "resolved": {"in_progress", "closed"},
    "closed": set(),
}

VISIBLE = f"""(CASE WHEN CAST(:customer AS uuid) IS NOT NULL THEN t.customer_id = :customer
               ELSE {IN_SCOPE.format(column="t.workspace_id")} END)"""

LIST_SQL = f"""
  SELECT t.*, cu.display_name AS customer_name, u.display_name AS assigned_to_name
  FROM tickets t JOIN customers cu ON cu.id = t.customer_id
  LEFT JOIN users u ON u.id = t.assigned_to
  WHERE {VISIBLE}
    AND (CAST(:status AS text) IS NULL OR t.status = :status)
    AND (CAST(:priority AS text) IS NULL OR t.priority = :priority)
    AND (CAST(:assigned AS uuid) IS NULL OR t.assigned_to = :assigned)
    AND (CAST(:of_customer AS uuid) IS NULL OR t.customer_id = :of_customer)
    AND (CAST(:conversation AS uuid) IS NULL OR t.conversation_id = :conversation)
    AND (CAST(:q AS text) IS NULL OR t.subject ILIKE '%' || :q || '%'
         OR CAST(t.number AS text) = :q)"""  # noqa: S608
NO_FILTERS = dict.fromkeys(("status", "priority", "assigned", "of_customer", "conversation", "q"))
PUBLIC = ("id", "number", "subject", "description", "category", "priority", "status", "created_at",
          "updated_at", "resolved_at", "conversation_id")  # fmt: skip


def visible(principal: Principal) -> dict[str, Any]:
    return {"customer": principal.customer_id, **scope(principal)}


def public_ticket(row: Row) -> Row:
    return {k: row[k] for k in PUBLIC}


async def _event(
    db: Db, ticket: UUID, kind: str, by: Principal | None, actor: str, **d: Any
) -> None:
    await db.insert(
        "ticket_events",
        ticket_id=ticket,
        actor_type="user" if by else actor,
        actor_user_id=by.user_id if by else None,
        kind=kind,
        data=d,
    )


async def request_sync(db: Db, ticket: Row) -> None:
    await queue.enqueue(
        db,
        "sync_ticket",
        {"ticket_id": str(ticket["id"])},
        dedupe_key=f"{ticket['id']}:{ticket['version']}",
        max_attempts=8,
    )


async def create(
    db: Db,
    *,
    workspace_id: UUID,
    customer_id: UUID,
    conversation_id: UUID | None,
    subject: str,
    description: str,
    category: str,
    priority: str,
    created_by: str,
    by: Principal | None = None,
) -> tuple[Row, bool]:
    """Returns the ticket and whether it is new. A conversation has at most one open ticket."""
    row = await db.one(
        """INSERT INTO tickets (tenant_id, workspace_id, customer_id, conversation_id, subject,
                                description, category, priority, created_by)
           VALUES (:t, :w, :cu, :co, :s, :d, :cat, :p, :by)
           ON CONFLICT (tenant_id, conversation_id) WHERE status NOT IN ('resolved', 'closed')
           DO NOTHING RETURNING *""",
        t=db.tenant_id,
        w=workspace_id,
        cu=customer_id,
        co=conversation_id,
        s=redact_cards(subject)[:200],
        d=redact_cards(description)[:4000],
        cat=category,
        p=priority,
        by=created_by,
    )
    if row is None:
        existing = await db.one(
            """SELECT * FROM tickets WHERE conversation_id = :c
               AND status NOT IN ('resolved', 'closed')""",
            c=conversation_id,
        )
        assert existing is not None  # noqa: S101
        return existing, False
    actor = "ai" if created_by == "ai" else "system"
    await _event(db, row["id"], "created", by, actor)
    await audit.record(
        db,
        "ticket.created",
        "ticket",
        row["id"],
        actor_type="user" if by else actor,  # type: ignore[arg-type]
        actor_id=by.user_id if by else None,
        priority=priority,
    )
    await request_sync(db, row)
    return row, True


async def get(db: Db, principal: Principal, ticket_id: UUID, *, lock: bool = False) -> Row:
    row = await db.one(
        f"""SELECT t.*, cu.display_name AS customer_name, u.display_name AS assigned_to_name
            FROM tickets t JOIN customers cu ON cu.id = t.customer_id
            LEFT JOIN users u ON u.id = t.assigned_to
            WHERE t.id = :id AND {VISIBLE} {"FOR UPDATE OF t" if lock else ""}""",  # noqa: S608
        id=ticket_id,
        **visible(principal),
    )
    if row is None:
        raise not_found("Ticket")
    return row


async def update(
    db: Db, principal: Principal, ticket_id: UUID, version: int, changes: dict[str, Any]
) -> Row:
    before = await get(db, principal, ticket_id, lock=True)
    if before["version"] != version:
        raise conflict(
            "stale_ticket", "Someone else changed this ticket", "Reload it and try again."
        )
    status = changes.get("status", before["status"])
    if status != before["status"] and status not in TRANSITIONS[before["status"]]:
        raise conflict(
            "invalid_transition",
            f"A ticket cannot go from {before['status']} to {status}".replace("_", " "),
        )
    if "assigned_to" in changes and changes["assigned_to"] is not None:
        await require_assignee(db, before["workspace_id"], changes["assigned_to"])
    merged = {k: changes.get(k, before[k]) for k in ("status", "priority", "assigned_to")}
    row = await db.one(
        """UPDATE tickets SET status = :status, priority = :priority, assigned_to = :assigned_to,
                  version = version + 1, updated_at = now(),
                  resolved_at = CASE WHEN :status NOT IN ('resolved', 'closed') THEN NULL
                                     ELSE coalesce(resolved_at, now()) END,
                  sync_status = 'pending'
           WHERE id = :id RETURNING *""",
        id=ticket_id,
        **merged,
    )
    assert row is not None  # noqa: S101
    kinds = {"status": "status", "priority": "priority", "assigned_to": "assignment"}
    changed = {k: {"from": before[k], "to": v} for k, v in merged.items() if before[k] != v}
    for name, change in changed.items():
        await _event(db, ticket_id, kinds[name], principal, "user", **change)
    if changed:
        await audit.record(
            db, "ticket.updated", "ticket", ticket_id, actor_id=principal.user_id, changes=changed
        )
    await request_sync(db, row)
    return await get(db, principal, ticket_id)


async def require_assignee(db: Db, workspace_id: UUID, user_id: UUID) -> None:
    if not await db.one(
        """SELECT 1 FROM users u WHERE u.id = :u AND u.is_active AND u.role <> 'customer'
           AND (u.role = 'admin' OR EXISTS (SELECT 1 FROM workspace_members m
                WHERE m.user_id = u.id AND m.workspace_id = :w))""",
        u=user_id,
        w=workspace_id,
    ):
        raise not_found("Team member in this workspace")


async def comment(
    db: Db, ticket_id: UUID, text: str, *, by: Principal | None = None, actor: str = "ai"
) -> None:
    await _event(db, ticket_id, "comment", by, actor, text=redact_cards(text)[:2000])
    row = await db.one(
        """UPDATE tickets SET updated_at = now(), version = version + 1, sync_status = 'pending'
           WHERE id = :i RETURNING *""",
        i=ticket_id,
    )
    if row:
        await request_sync(db, row)


class TicketSync:
    """Copies tickets outward. The customer never waits for it."""

    def __init__(self, database: Database, adapter: TicketingAdapter) -> None:
        self.database, self.adapter = database, adapter

    async def run(self, job: Job) -> None:
        ticket_id = UUID(job.payload["ticket_id"])
        async with self.database.tenant_tx(job.tenant_id) as db:
            row = await db.one(
                """SELECT t.*, n.slug FROM tickets t JOIN tenants n ON n.id = t.tenant_id
                   WHERE t.id = :i""",
                i=ticket_id,
            )
        if row is None:
            return
        fields = {k: str(row[k]) for k in ("number", "subject", "category", "priority", "status")}
        ref = row["external_ref"]
        if ref:
            try:
                await self.adapter.update(row["slug"], ref, fields)
            except NotFound:
                ref = None  # the other system lost it, so create it again
        if not ref:
            ref = await self.adapter.create(row["slug"], str(ticket_id), fields)
        async with self.database.tenant_tx(job.tenant_id) as db:
            await db.run(
                """UPDATE tickets SET external_ref = :r,
                          sync_status = CASE WHEN version = :v THEN 'synced' ELSE sync_status END
                   WHERE id = :i""",
                r=ref,
                v=row["version"],
                i=ticket_id,
            )

    async def dead(self, job: Job) -> None:
        async with self.database.tenant_tx(job.tenant_id) as db:
            ticket_id = UUID(job.payload["ticket_id"])
            await db.run(
                "UPDATE tickets SET sync_status = 'failed' WHERE id = :i AND sync_status <> 'synced'",
                i=ticket_id,
            )
            await _event(db, ticket_id, "sync", None, "system", result="failed")
