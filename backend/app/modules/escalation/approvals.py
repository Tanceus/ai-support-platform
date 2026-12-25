"""Refund requests. Nothing here moves money until a person has approved it."""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from app.adapters.enterprise import (
    AdapterError,
    NotFound,
    Order,
    OrderAdapter,
    OutcomeUnknown,
    Rejected,
    Unavailable,
)
from app.core.db import Database, Db, Row
from app.core.errors import AppError, conflict, forbidden, not_found
from app.core.permissions import Perm
from app.core.redaction import redact_cards
from app.modules.audit import service as audit
from app.modules.conversations import service as conversations
from app.modules.conversations.events import Events
from app.modules.identity.service import Principal
from app.modules.tenancy.service import IN_SCOPE, scope
from app.worker import queue
from app.worker.queue import Job

EXPIRES = timedelta(hours=72)
FULL_REFUND_REASONS = {"faulty", "wrong_item", "lost"}  # shipping is refunded as well
REASONS = ("changed_mind", "faulty", "wrong_item", "lost", "late", "other")

LIST_SQL = f"""
  SELECT a.*, r.display_name AS requested_by_name, d.display_name AS decided_by_name,
         cu.display_name AS customer_name, c.workspace_id
  FROM approvals a JOIN conversations c ON c.id = a.conversation_id
  JOIN customers cu ON cu.id = c.customer_id
  LEFT JOIN users r ON r.id = a.requested_by LEFT JOIN users d ON d.id = a.decided_by
  WHERE {IN_SCOPE.format(column="c.workspace_id")}
    AND (CAST(:status AS text) IS NULL OR a.status = :status)"""  # noqa: S608


def refund_amount(order: Order, item_ids: list[str], reason: str) -> int:
    """Calculated from the order. Neither the model nor the customer can set it."""
    items = {i.id: i for i in order.items}
    if not item_ids or len(set(item_ids)) != len(item_ids) or any(i not in items for i in item_ids):
        raise Rejected("unknown_item", "An item is not part of this order")
    chosen = [items[i] for i in item_ids]
    if any(i.refunded for i in chosen):
        raise Rejected("already_refunded", "An item in this request was already refunded")
    if order.status == "cancelled" and order.refunded_minor >= order.total_minor:
        raise Rejected("already_refunded", "This order was already refunded")
    if reason in ("changed_mind", "other") and any(i.final_sale for i in chosen):
        raise Rejected("final_sale", "Final sale items cannot be returned")
    amount = sum(i.unit_price_minor * i.quantity for i in chosen)
    if len(chosen) == len(order.items) and reason in FULL_REFUND_REASONS:
        amount += order.shipping_minor
    amount = min(amount, order.total_minor - order.refunded_minor)
    if amount <= 0:
        raise Rejected("nothing_to_refund", "Nothing is left to refund on this order")
    return amount


async def request(
    db: Db,
    *,
    conversation_id: UUID,
    order: Order,
    item_ids: list[str],
    reason: str,
    note: str = "",
    evidence: list[dict[str, Any]] | None = None,
    tool_call_id: UUID | None = None,
    requested_by: UUID | None = None,
) -> tuple[Row, bool]:
    amount = refund_amount(order, item_ids, reason)
    names = {i.id: i.name for i in order.items}
    row = await db.one(
        """INSERT INTO approvals (tenant_id, conversation_id, tool_call_id, requested_by, action,
                                  order_number, payload, amount_minor, currency, expires_at)
           VALUES (:t, :c, :tc, :by, 'refund', :n, CAST(:p AS jsonb), :a, :cur, :exp)
           ON CONFLICT (tenant_id, order_number)
             WHERE status IN ('pending', 'approved', 'executing') DO NOTHING RETURNING *""",
        t=db.tenant_id,
        c=conversation_id,
        tc=tool_call_id,
        by=requested_by,
        n=order.number,
        p={
            "item_ids": item_ids,
            "items": [names[i] for i in item_ids],
            "reason": reason,
            "note": redact_cards(note)[:500],
            "evidence": evidence or [],
        },
        a=amount,
        cur=order.currency,
        exp=datetime.now(UTC) + EXPIRES,
    )
    if row is None:
        existing = await db.one(
            """SELECT * FROM approvals WHERE order_number = :n
               AND status IN ('pending', 'approved', 'executing')""",
            n=order.number,
        )
        assert existing is not None  # noqa: S101
        return existing, False
    await audit.record(
        db,
        "refund.requested",
        "approval",
        row["id"],
        actor_type="user" if requested_by else "ai",
        actor_id=requested_by,
        order_number=order.number,
        amount_minor=amount,
        currency=order.currency,
    )
    return row, True


async def get(db: Db, principal: Principal, approval_id: UUID, *, lock: bool = False) -> Row:
    row = await db.one(
        f"SELECT * FROM ({LIST_SQL}) x WHERE id = :i",  # noqa: S608
        i=approval_id,
        status=None,
        **scope(principal),
    )
    if row is None:
        raise not_found("Approval")
    if lock:
        fresh = await db.one("SELECT * FROM approvals WHERE id = :i FOR UPDATE", i=approval_id)
        row.update(fresh or {})
    return row


async def decide(
    db: Db, principal: Principal, approval_id: UUID, approve: bool, reason: str | None
) -> Row:
    row = await get(db, principal, approval_id, lock=True)
    if row["status"] != "pending":
        raise conflict(
            "approval_already_decided", f"This request is already {row['status']}".replace("_", " ")
        )
    if row["expires_at"] < datetime.now(UTC):
        raise conflict("approval_expired", "This request has expired")
    if row["requested_by"] == principal.user_id:
        raise AppError(403, "own_request", "You cannot decide on your own request")
    if approve and Perm.APPROVALS_DECIDE_ANY not in principal.permissions:
        limit = await db.val("SELECT agent_refund_limit_minor FROM tenant_settings")
        if row["amount_minor"] > limit:
            raise AppError(
                403, "above_limit", "This amount is above your limit", "Ask a manager to decide."
            )
    await db.run(
        """UPDATE approvals SET status = :s, decided_by = :u, decided_at = now(),
                  decision_reason = :r WHERE id = :i""",
        s="approved" if approve else "rejected",
        u=principal.user_id,
        r=reason,
        i=approval_id,
    )
    await audit.record(
        db,
        "refund.approved" if approve else "refund.rejected",
        "approval",
        approval_id,
        actor_id=principal.user_id,
        amount_minor=row["amount_minor"],
        order_number=row["order_number"],
    )
    if approve:
        await _enqueue(db, approval_id, "first")
    else:
        await conversations.append(
            db,
            row["conversation_id"],
            "system",
            f"Our team reviewed your refund request for order {row['order_number']} and could not "
            "approve it. Ask for a person here if you want to discuss it.",
        )
    return await get(db, principal, approval_id)


async def _enqueue(db: Db, approval_id: UUID, attempt: str) -> None:
    await queue.enqueue(
        db,
        "execute_refund",
        {"approval_id": str(approval_id)},
        dedupe_key=f"{approval_id}:{attempt}",
        max_attempts=6,
    )


async def retry(db: Db, principal: Principal, approval_id: UUID) -> Row:
    if Perm.APPROVALS_DECIDE_ANY not in principal.permissions:
        raise forbidden()
    row = await get(db, principal, approval_id, lock=True)
    if row["status"] != "failed":
        raise conflict("not_failed", "Only a failed refund can be retried")
    if await db.one(
        """SELECT 1 FROM approvals WHERE order_number = :n
           AND status IN ('pending', 'approved', 'executing')""",
        n=row["order_number"],
    ):
        raise conflict("refund_in_progress", "Another refund for this order is in progress")
    await db.run(
        "UPDATE approvals SET status = 'approved', failure_code = NULL WHERE id = :i", i=approval_id
    )
    await audit.record(db, "refund.retried", "approval", approval_id, actor_id=principal.user_id)
    await _enqueue(db, approval_id, datetime.now(UTC).isoformat())
    return await get(db, principal, approval_id)


class RefundRunner:
    def __init__(self, database: Database, orders: OrderAdapter, events: Events) -> None:
        self.database, self.orders, self.events = database, orders, events

    async def run(self, job: Job) -> None:
        approval_id = UUID(job.payload["approval_id"])
        async with self.database.tenant_tx(job.tenant_id) as db:
            row = await db.one(
                """UPDATE approvals SET status = 'executing' WHERE id = :i
                   AND status IN ('approved', 'executing') RETURNING *""",
                i=approval_id,
            )
            slug = await db.val("SELECT slug FROM tenants WHERE id = :t", t=job.tenant_id)
        if row is None:
            return
        key, payload = str(approval_id), row["payload"]
        try:
            try:
                # An earlier attempt may have succeeded without telling us. Always look first.
                refund = await self.orders.get_refund(slug, key)
            except NotFound:
                order = await self.orders.get_order(slug, row["order_number"])
                amount = refund_amount(order, payload["item_ids"], payload["reason"])
                if amount != row["amount_minor"]:
                    raise Rejected("order_changed") from None
                refund = await self.orders.create_refund(
                    slug, row["order_number"], key, amount, payload["item_ids"]
                )
        except (Unavailable, OutcomeUnknown):
            raise  # the job runs again and starts by looking the refund up
        except AdapterError as exc:
            code = exc.code if isinstance(exc, Rejected) else "order_not_found"
            await self._failed(job, approval_id, code)
            return
        async with self.database.tenant_tx(job.tenant_id) as db:
            changed = await db.run(
                """UPDATE approvals SET status = 'executed', external_ref = :r
                   WHERE id = :i AND status = 'executing'""",
                r=refund.reference,
                i=approval_id,
            )
            if not changed:
                return
            await audit.record(
                db,
                "refund.executed",
                "approval",
                approval_id,
                actor_type="system",
                amount_minor=refund.amount_minor,
                reference=refund.reference,
            )
            await conversations.append(
                db,
                row["conversation_id"],
                "system",
                f"Your refund of {refund.amount_minor / 100:.2f} {refund.currency} for order "
                f"{refund.order_number} was issued. Reference: {refund.reference}.",
            )
        await self.events.publish(job.tenant_id, row["conversation_id"])

    async def _failed(self, job: Job, approval_id: UUID, code: str) -> None:
        async with self.database.tenant_tx(job.tenant_id) as db:
            if await db.run(
                """UPDATE approvals SET status = 'failed', failure_code = :c
                   WHERE id = :i AND status = 'executing'""",
                c=code,
                i=approval_id,
            ):
                await audit.record(
                    db,
                    "refund.failed",
                    "approval",
                    approval_id,
                    actor_type="system",
                    outcome="failure",
                    reason=code,
                )

    async def dead(self, job: Job) -> None:
        await self._failed(job, UUID(job.payload["approval_id"]), "order_system_unavailable")
