from typing import Any
from uuid import UUID

from app.core.db import Db, Row
from app.core.errors import conflict, forbidden, not_found
from app.core.permissions import Perm
from app.core.redaction import redact_cards
from app.modules.audit import service as audit
from app.modules.conversations import service as conversations
from app.modules.escalation.rules import CUSTOMER_TEXT, DEFAULT_TEXT, PRIORITY
from app.modules.identity.service import Principal
from app.modules.tenancy.service import IN_SCOPE
from app.modules.ticketing import service as ticketing

LIST_SQL = f"""
  SELECT e.id, e.conversation_id, e.reason_code, e.priority, e.summary, e.status, e.created_at,
         e.claimed_at, e.resolved_at, e.claimed_by, u.display_name AS claimed_by_name,
         c.subject, c.workspace_id, cu.display_name AS customer_name, cu.tier AS customer_tier,
         CASE e.priority WHEN 'urgent' THEN 0 WHEN 'high' THEN 1 ELSE 2 END AS rank
  FROM escalations e JOIN conversations c ON c.id = e.conversation_id
  JOIN customers cu ON cu.id = c.customer_id LEFT JOIN users u ON u.id = e.claimed_by
  WHERE {IN_SCOPE.format(column="c.workspace_id")}
    AND (CAST(:status AS text) IS NULL OR e.status = :status)
    AND (CAST(:priority AS text) IS NULL OR e.priority = :priority)
    AND (CAST(:reason AS text) IS NULL OR e.reason_code = :reason)
    AND (CAST(:workspace AS uuid) IS NULL OR c.workspace_id = :workspace)"""  # noqa: S608


async def describe(db: Db, conversation_id: UUID, turn_id: UUID | None) -> str:
    """A short factual handoff note built from records, not from model output."""
    said = await db.all(
        """SELECT content FROM messages WHERE conversation_id = :c AND author = 'customer'
           ORDER BY seq DESC LIMIT 2""",
        c=conversation_id,
    )
    tools = await db.all(
        """SELECT DISTINCT t.tool_name, t.status FROM tool_calls t
           JOIN agent_turns a ON a.id = t.turn_id WHERE a.conversation_id = :c
           ORDER BY t.tool_name LIMIT 8""",
        c=conversation_id,
    )
    parts = [f"Customer: “{' / '.join(r['content'][:200] for r in reversed(said))}”"]
    if tools:
        parts.append(
            "The AI used: "
            + ", ".join(f"{t['tool_name'].replace('_', ' ')} ({t['status']})" for t in tools)
        )
    return ". ".join(parts)


async def escalate(
    db: Db,
    conversation_id: UUID,
    reason: str,
    *,
    turn_id: UUID | None = None,
    summary: str | None = None,
    text: str | None = None,
    author: str = "ai",
) -> Row | None:
    """Hand the conversation to people. Does nothing if they already have it. Returns the message
    to the customer."""
    conv = await db.one("SELECT * FROM conversations WHERE id = :c FOR UPDATE", c=conversation_id)
    if conv is None or conv["status"] != "ai_active":
        return None
    facts = await describe(db, conversation_id, turn_id)
    await db.run(
        """UPDATE conversations SET status = 'waiting_for_human', assigned_to = NULL
           WHERE id = :c""",
        c=conversation_id,
    )
    row = await db.insert(
        "escalations",
        conversation_id=conversation_id,
        turn_id=turn_id,
        reason_code=reason,
        priority=PRIORITY[reason],
        summary=redact_cards(f"{summary}. {facts}" if summary else facts)[:2000],
    )
    if reason == "repeated_failure":
        # A system is down, so make sure that the problem is on record even if chat is abandoned.
        await ticketing.create(
            db,
            workspace_id=conv["workspace_id"],
            customer_id=conv["customer_id"],
            conversation_id=conversation_id,
            subject=conv["subject"] or "Support request",
            description=row["summary"],
            category="general",
            priority="normal",
            created_by="system",
        )
    message = await conversations.append(
        db, conversation_id, author, text or CUSTOMER_TEXT.get(reason, DEFAULT_TEXT)
    )
    await audit.record(
        db,
        "conversation.escalated",
        "conversation",
        conversation_id,
        actor_type="ai" if author == "ai" else "system",
        reason=reason,
        priority=PRIORITY[reason],
    )
    return message


async def claim(db: Db, principal: Principal, escalation_id: UUID) -> Row:
    row = await db.one(
        f"""SELECT e.*, u.display_name AS claimed_by_name FROM escalations e
            JOIN conversations c ON c.id = e.conversation_id
            LEFT JOIN users u ON u.id = e.claimed_by
            WHERE e.id = :e AND {IN_SCOPE.format(column="c.workspace_id")}
            FOR UPDATE OF e""",  # noqa: S608
        e=escalation_id,
        scope_all=principal.role == "admin",
        scope_user=principal.user_id,
    )
    if row is None:
        raise not_found("Escalation")
    if row["status"] != "waiting":
        name = row["claimed_by_name"] or "someone else"
        raise conflict("already_claimed", f"This conversation was already taken by {name}")
    await _take(db, row["conversation_id"], principal.user_id)
    await audit.record(
        db,
        "conversation.claimed",
        "conversation",
        row["conversation_id"],
        actor_id=principal.user_id,
    )
    return {"conversation_id": row["conversation_id"]}


async def _take(db: Db, conversation_id: UUID, user_id: UUID) -> None:
    await db.run(
        """UPDATE conversations SET status = 'human_active', assigned_to = :u, resolved_at = NULL
           WHERE id = :c""",
        u=user_id,
        c=conversation_id,
    )
    await db.run(
        """UPDATE escalations SET status = 'claimed', claimed_by = :u,
                  claimed_at = coalesce(claimed_at, now())
           WHERE conversation_id = :c AND status IN ('waiting', 'claimed')""",
        u=user_id,
        c=conversation_id,
    )


async def _mine(db: Db, principal: Principal, conversation_id: UUID) -> Row:
    conv = await conversations.get(db, principal, conversation_id, lock=True)
    if conv["status"] != "human_active":
        raise conflict("not_with_human", "No team member is handling this conversation")
    if conv["assigned_to"] != principal.user_id and Perm.WORK_ASSIGN not in principal.permissions:
        raise forbidden()
    return conv


async def assign(db: Db, principal: Principal, conversation_id: UUID, user_id: UUID) -> None:
    """Managers can give any open conversation to any team member, also one the AI is handling."""
    conv = await conversations.get(db, principal, conversation_id, lock=True)
    if conv["status"] in ("resolved", "closed"):
        raise conflict("conversation_ended", "This conversation has ended")
    await ticketing.require_assignee(db, conv["workspace_id"], user_id)
    await _take(db, conversation_id, user_id)
    await audit.record(
        db, "conversation.assigned", "conversation", conversation_id,
        actor_id=principal.user_id, user_id=user_id,
    )  # fmt: skip


async def release(db: Db, principal: Principal, conversation_id: UUID) -> None:
    await _mine(db, principal, conversation_id)
    await db.run(
        """UPDATE conversations SET status = 'waiting_for_human', assigned_to = NULL
           WHERE id = :c""",
        c=conversation_id,
    )
    changed = await db.run(
        """UPDATE escalations SET status = 'waiting', claimed_by = NULL, claimed_at = NULL
           WHERE conversation_id = :c AND status = 'claimed'""",
        c=conversation_id,
    )
    if not changed:  # it was assigned directly, without an escalation
        await db.insert(
            "escalations",
            conversation_id=conversation_id,
            reason_code="customer_requested",
            priority="normal",
            summary=await describe(db, conversation_id, None),
        )
    await audit.record(
        db, "conversation.released", "conversation", conversation_id, actor_id=principal.user_id
    )


async def return_to_ai(db: Db, principal: Principal, conversation_id: UUID) -> None:
    await _mine(db, principal, conversation_id)
    await db.run(
        "UPDATE conversations SET status = 'ai_active', assigned_to = NULL WHERE id = :c",
        c=conversation_id,
    )
    await _close_escalation(db, conversation_id)
    await conversations.append(
        db, conversation_id, "system", "Our AI assistant is helping you again."
    )
    await audit.record(
        db, "conversation.returned_to_ai", "conversation", conversation_id,
        actor_id=principal.user_id,
    )  # fmt: skip


async def _close_escalation(db: Db, conversation_id: UUID) -> None:
    await db.run(
        """UPDATE escalations SET status = 'resolved', resolved_at = now()
           WHERE conversation_id = :c AND status <> 'resolved'""",
        c=conversation_id,
    )


async def resolve(
    db: Db, principal: Principal, conversation_id: UUID, note: str, resolve_ticket: bool
) -> None:
    await _mine(db, principal, conversation_id)
    await db.run(
        "UPDATE conversations SET status = 'resolved', resolved_at = now() WHERE id = :c",
        c=conversation_id,
    )
    await _close_escalation(db, conversation_id)
    await add_note(db, principal, conversation_id, f"Resolution: {note}")
    if resolve_ticket and (
        ticket := await db.one(
            """SELECT id, version FROM tickets WHERE conversation_id = :c
               AND status NOT IN ('resolved', 'closed')""",
            c=conversation_id,
        )
    ):
        await ticketing.update(
            db, principal, ticket["id"], ticket["version"], {"status": "resolved"}
        )
    await conversations.append(
        db,
        conversation_id,
        "system",
        "This conversation was marked as resolved. Reply within 72 hours to reopen it.",
    )
    await audit.record(
        db, "conversation.resolved", "conversation", conversation_id, actor_id=principal.user_id
    )


async def resolve_by_customer(db: Db, principal: Principal, conversation_id: UUID) -> None:
    conv = await conversations.get(db, principal, conversation_id, lock=True)
    if conv["status"] != "ai_active":
        raise conflict("not_with_ai", "Our team will close this conversation")
    await db.run(
        "UPDATE conversations SET status = 'resolved', resolved_at = now() WHERE id = :c",
        c=conversation_id,
    )
    await audit.record(
        db, "conversation.resolved", "conversation", conversation_id, actor_id=principal.user_id
    )


async def add_note(db: Db, principal: Principal, conversation_id: UUID, content: str) -> Row:
    return await db.insert(
        "internal_notes",
        conversation_id=conversation_id,
        author_user_id=principal.user_id,
        content=redact_cards(content)[:4000],
    )


async def notes(db: Db, conversation_id: UUID) -> list[dict[str, Any]]:
    return await db.all(
        """SELECT n.id, n.content, n.created_at, u.display_name AS author_name
           FROM internal_notes n JOIN users u ON u.id = n.author_user_id
           WHERE n.conversation_id = :c ORDER BY n.created_at""",
        c=conversation_id,
    )
