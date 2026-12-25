from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from app.core.context import current_correlation_id
from app.core.db import Db, Row
from app.core.errors import conflict, invalid, not_found
from app.core.redaction import redact_cards
from app.modules.audit import service as audit
from app.modules.identity.service import Principal
from app.modules.tenancy.service import IN_SCOPE, scope
from app.worker import queue

REOPEN_WINDOW = timedelta(hours=72)
TURN_ATTEMPTS = 3

VISIBLE = f"""(CASE WHEN CAST(:customer AS uuid) IS NOT NULL THEN c.customer_id = :customer
               ELSE {IN_SCOPE.format(column="c.workspace_id")} END)"""


def visible(principal: Principal) -> dict[str, Any]:
    """Customers see their own conversations; staff see those of their workspaces."""
    if not principal.is_staff and principal.customer_id is None:
        raise not_found()
    return {"customer": principal.customer_id, **scope(principal)}


async def get(db: Db, principal: Principal, conversation_id: UUID, *, lock: bool = False) -> Row:
    row = await db.one(
        f"""SELECT c.*, u.display_name AS assigned_to_name, cu.display_name AS customer_name,
                   cu.tier AS customer_tier
            FROM conversations c JOIN customers cu ON cu.id = c.customer_id
            LEFT JOIN users u ON u.id = c.assigned_to
            WHERE c.id = :id AND {VISIBLE} {"FOR UPDATE OF c" if lock else ""}""",  # noqa: S608
        id=conversation_id,
        **visible(principal),
    )
    if row is None:
        raise not_found("Conversation")
    return row


async def append(
    db: Db,
    conversation_id: UUID,
    author: str,
    content: str,
    *,
    user_id: UUID | None = None,
    client_key: UUID | None = None,
) -> Row:
    """Add a message. The counter update also locks the conversation, so order has no gaps."""
    seq = await db.val(
        "UPDATE conversations SET last_seq = last_seq + 1 WHERE id = :c RETURNING last_seq",
        c=conversation_id,
    )
    return await db.insert(
        "messages",
        conversation_id=conversation_id,
        seq=seq,
        author=author,
        author_user_id=user_id,
        content=content[:8000],
        client_key=client_key,
    )


async def start(
    db: Db, principal: Principal, content: str, workspace_id: UUID | None, origin: str = "live"
) -> Row:
    if principal.customer_id is None:
        raise not_found()
    workspace = await db.val(
        """SELECT id FROM workspaces WHERE CAST(:w AS uuid) IS NULL OR id = :w
           ORDER BY created_at LIMIT 1""",
        w=workspace_id,
    )
    if workspace is None:
        raise not_found("Workspace")
    row = await db.insert(
        "conversations",
        workspace_id=workspace,
        customer_id=principal.customer_id,
        subject=" ".join(redact_cards(content).split())[:80],
        origin=origin,
    )
    sent = await send(db, principal, row["id"], content, None)
    return {"id": row["id"], **sent}


async def send(
    db: Db, principal: Principal, conversation_id: UUID, content: str, client_key: UUID | None
) -> Row:
    content = redact_cards(content.strip())
    if not content:
        raise invalid("empty_message", "Write a message first")
    conv = await get(db, principal, conversation_id, lock=True)
    if client_key:
        existing = await db.one(
            "SELECT * FROM messages WHERE conversation_id = :c AND client_key = :k",
            c=conversation_id,
            k=client_key,
        )
        if existing:
            turn = await db.one(
                "SELECT id, status FROM agent_turns WHERE trigger_message_id = :m", m=existing["id"]
            )
            return {"message": public_message(existing), "turn": turn}
    if principal.is_staff:
        if conv["status"] != "human_active" or conv["assigned_to"] != principal.user_id:
            raise conflict("not_assigned", "Take over this conversation before you reply")
        message = await append(
            db, conversation_id, "agent", content, user_id=principal.user_id, client_key=client_key
        )
        return {"message": public_message(message), "turn": None}

    status = conv["status"]
    if status == "closed" or (
        status == "resolved" and conv["resolved_at"] < datetime.now(UTC) - REOPEN_WINDOW
    ):
        raise conflict("conversation_closed", "This conversation is closed", "Start a new one.")
    if status == "resolved":
        await db.run(
            """UPDATE conversations SET status = 'ai_active', resolved_at = NULL,
                      assigned_to = NULL, reopened_count = reopened_count + 1 WHERE id = :c""",
            c=conversation_id,
        )
        await audit.record(
            db, "conversation.reopened", "conversation", conversation_id, actor_id=principal.user_id
        )
        status = "ai_active"
    message = await append(
        db, conversation_id, "customer", content, user_id=principal.user_id, client_key=client_key
    )
    turn = None
    if status == "ai_active":
        turn = await db.insert(
            "agent_turns",
            conversation_id=conversation_id,
            trigger_message_id=message["id"],
            correlation_id=current_correlation_id(),
        )
        # Same transaction as the message: either both exist or neither does.
        await queue.enqueue(
            db,
            "agent_turn",
            {"turn_id": str(turn["id"])},
            dedupe_key=str(turn["id"]),
            priority=queue.CHAT,
            max_attempts=TURN_ATTEMPTS,
        )
        turn = {"id": turn["id"], "status": turn["status"]}
    return {"message": public_message(message), "turn": turn}


def public_message(row: Row) -> Row:
    return {k: row.get(k) for k in ("id", "seq", "author", "content", "created_at")} | {
        "author_name": row.get("author_name"),
        "sources": row.get("sources") or [],
    }


async def messages(
    db: Db, conversation_id: UUID, after_seq: int = 0, *, staff: bool, limit: int = 200
) -> list[Row]:
    extra = (
        ", 'document_id', v.document_id, 'version_no', s.version_no, 'rerank_score', s.rerank_score"
        if staff
        else ""
    )
    rows = await db.all(
        f"""SELECT m.id, m.seq, m.author, m.content, m.created_at, u.display_name AS author_name,
              (SELECT json_agg(json_build_object('label', s.label, 'document_title',
                        s.document_title, 'excerpt', s.excerpt {extra}) ORDER BY s.label)
               FROM message_sources s LEFT JOIN chunks k ON k.id = s.chunk_id
               LEFT JOIN document_versions v ON v.id = k.version_id
               WHERE s.message_id = m.id) AS sources,
              (SELECT f.is_helpful FROM feedback f WHERE f.message_id = m.id) AS is_helpful
            FROM messages m LEFT JOIN users u ON u.id = m.author_user_id AND m.author = 'agent'
            WHERE m.conversation_id = :c AND m.seq > :after ORDER BY m.seq LIMIT :n""",  # noqa: S608
        c=conversation_id,
        after=after_seq,
        n=limit,
    )
    return [{**public_message(r), "is_helpful": r["is_helpful"]} for r in rows]


async def ai_working(db: Db, conversation_id: UUID) -> bool:
    return bool(
        await db.val(
            """SELECT EXISTS (SELECT 1 FROM agent_turns WHERE conversation_id = :c
                              AND status IN ('queued', 'running'))""",
            c=conversation_id,
        )
    )


async def rate(
    db: Db,
    principal: Principal,
    conversation_id: UUID,
    message_id: UUID | None,
    rating: int | None,
    is_helpful: bool | None,
    comment: str | None,
) -> None:
    await get(db, principal, conversation_id)
    if message_id and not await db.one(
        "SELECT 1 FROM messages WHERE id = :m AND conversation_id = :c AND author IN ('ai','agent')",
        m=message_id,
        c=conversation_id,
    ):
        raise not_found("Message")
    await db.run(
        """INSERT INTO feedback (tenant_id, conversation_id, message_id, rating, is_helpful, comment)
           VALUES (:t, :c, :m, :r, :h, :x)
           ON CONFLICT (tenant_id, conversation_id, message_id)
           DO UPDATE SET rating = EXCLUDED.rating, is_helpful = EXCLUDED.is_helpful,
                         comment = EXCLUDED.comment, created_at = now()""",
        t=db.tenant_id,
        c=conversation_id,
        m=message_id,
        r=rating,
        h=is_helpful,
        x=redact_cards(comment) if comment else None,
    )
