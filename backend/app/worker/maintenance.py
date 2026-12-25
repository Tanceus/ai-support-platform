"""Work that happens because time passes."""

from datetime import UTC, datetime
from uuid import UUID

from app.core.db import Database
from app.modules.audit import service as audit
from app.modules.conversations import service as conversations
from app.worker import queue
from app.worker.queue import Job

REMOVED = "[removed after the retention period]"


class Maintenance:
    def __init__(self, database: Database) -> None:
        self.database = database

    async def schedule(self) -> None:
        """Runs every minute in every worker. The dedupe key makes each job run once."""
        now = datetime.now(UTC)
        hour, tenth = now.strftime("%Y-%m-%dT%H"), now.strftime("%Y-%m-%dT%H:%M")[:-1]
        async with self.database.global_tx() as db:
            tenants = await db.all("SELECT id FROM tenants WHERE status = 'active'")
        for t in tenants:
            async with self.database.tenant_tx(t["id"]) as db:
                for kind, key in (
                    ("close_conversations", hour),
                    ("expire_approvals", tenth),
                    ("apply_retention", hour[:10]),
                ):
                    await queue.enqueue(
                        db, kind, {}, dedupe_key=key, priority=queue.BACKGROUND, max_attempts=3
                    )

    async def close_conversations(self, job: Job) -> None:
        async with self.database.tenant_tx(job.tenant_id) as db:
            await db.run(
                """UPDATE conversations SET status = 'closed'
                   WHERE status = 'resolved' AND resolved_at < now() - interval '72 hours'"""
            )
            # The customer left without saying whether it helped. This ends the conversation, but
            # resolved_at stays empty, so it never counts as resolved.
            await db.run(
                """UPDATE conversations c SET status = 'closed'
                   WHERE status = 'ai_active' AND NOT EXISTS (
                     SELECT 1 FROM messages m WHERE m.conversation_id = c.id
                     AND m.created_at > now() - interval '72 hours')"""
            )

    async def expire_approvals(self, job: Job) -> None:
        async with self.database.tenant_tx(job.tenant_id) as db:
            rows = await db.all(
                """UPDATE approvals SET status = 'expired'
                   WHERE status = 'pending' AND expires_at < now()
                   RETURNING id, conversation_id, order_number"""
            )
            for r in rows:
                await audit.record(db, "refund.expired", "approval", r["id"], actor_type="system")
                await conversations.append(
                    db,
                    r["conversation_id"],
                    "system",
                    f"Your refund request for order {r['order_number']} was not reviewed in time "
                    "and has expired. Please ask again and we will look at it.",
                )

    async def apply_retention(self, job: Job) -> None:
        async with self.database.tenant_tx(job.tenant_id) as db:
            days = await db.val("SELECT retention_days FROM tenant_settings")
            ids: list[UUID] = [
                r["id"]
                for r in await db.all(
                    """SELECT id FROM conversations c WHERE status = 'closed'
                       AND subject IS DISTINCT FROM :removed
                       AND (SELECT max(created_at) FROM messages m WHERE m.conversation_id = c.id)
                           < now() - make_interval(days => :d) LIMIT 500""",
                    removed=REMOVED,
                    d=days,
                )
            ]
            if ids:
                ids_ = [str(i) for i in ids]
                await db.run(
                    """UPDATE tickets SET conversation_id = NULL
                       WHERE conversation_id = ANY (CAST(:i AS uuid[]))""",
                    i=ids_,
                )
                deleted = await db.run(
                    """DELETE FROM conversations c WHERE id = ANY (CAST(:i AS uuid[]))
                       AND NOT EXISTS (SELECT 1 FROM approvals a WHERE a.conversation_id = c.id)""",
                    i=ids_,
                )
                # Refund records must survive, so those conversations only lose their content.
                for statement in (
                    """DELETE FROM internal_notes WHERE conversation_id = ANY (CAST(:i AS uuid[]))""",
                    """DELETE FROM feedback WHERE conversation_id = ANY (CAST(:i AS uuid[]))""",
                    """DELETE FROM message_sources WHERE message_id IN (SELECT id FROM messages
                       WHERE conversation_id = ANY (CAST(:i AS uuid[])))""",
                    """UPDATE tool_calls SET arguments = '{}', result = NULL
                       WHERE turn_id IN (SELECT id FROM agent_turns
                       WHERE conversation_id = ANY (CAST(:i AS uuid[])))""",
                    """UPDATE agent_turns SET verification = '{}'
                       WHERE conversation_id = ANY (CAST(:i AS uuid[]))""",
                ):
                    await db.run(statement, i=ids_)
                await db.run(
                    """UPDATE messages SET content = :r
                       WHERE conversation_id = ANY (CAST(:i AS uuid[]))""",
                    r=REMOVED,
                    i=ids_,
                )
                await db.run(
                    """UPDATE escalations SET summary = :r
                       WHERE conversation_id = ANY (CAST(:i AS uuid[]))""",
                    r=REMOVED,
                    i=ids_,
                )
                await db.run(
                    """UPDATE conversations SET subject = :r, summary = NULL
                       WHERE id = ANY (CAST(:i AS uuid[]))""",
                    r=REMOVED,
                    i=ids_,
                )
                await audit.record(
                    db, "retention.applied", "tenant", job.tenant_id, actor_type="system",
                    deleted=deleted, emptied=len(ids) - deleted,
                )  # fmt: skip
            await db.run(
                "DELETE FROM idempotency_keys WHERE created_at < now() - interval '7 days'"
            )
            await db.run("DELETE FROM sessions WHERE expires_at < now() - interval '30 days'")
            await db.run(
                """DELETE FROM jobs WHERE status = 'done' AND created_at < now() - interval '7 days'
                   AND id <> :me""",
                me=job.id,
            )
