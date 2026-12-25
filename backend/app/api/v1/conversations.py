import asyncio
import json
import time
from collections.abc import AsyncIterator
from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks
from fastapi.responses import StreamingResponse
from pydantic import Field, model_validator
from redis.exceptions import RedisError
from sqlalchemy.exc import TimeoutError as PoolTimeout

from app.adapters.enterprise import AdapterError, NotFound
from app.api.deps import App, Container, Ctx, Page, require, require_detached
from app.api.idempotency import IdempotencyKey, once
from app.api.v1.auth import Strict
from app.core.db import Db, Row, paginate
from app.core.errors import not_found
from app.core.permissions import Perm
from app.modules.conversations import service
from app.modules.escalation import service as escalation
from app.modules.identity.service import Principal
from app.modules.tenancy.service import IN_SCOPE, scope

router = APIRouter()
Customer = Annotated[Ctx, require(Perm.CHAT)]
Viewer = Annotated[Ctx, require(Perm.CONVERSATIONS_VIEW)]
Staff = Annotated[Ctx, require(Perm.CONVERSATIONS_HANDLE)]
Lead = Annotated[Ctx, require(Perm.WORK_ASSIGN)]
Detached = Annotated[Principal, require_detached(Perm.CONVERSATIONS_VIEW)]
Status = Literal["ai_active", "waiting_for_human", "human_active", "resolved", "closed"]
STREAM_SECONDS = 240  # shorter than an access token, so a revoked user is cut off soon

LIST_SQL = f"""
  SELECT c.id, c.subject, c.status, c.workspace_id, c.customer_id, c.assigned_to, c.created_at,
         c.resolved_at, c.origin, cu.display_name AS customer_name, cu.tier AS customer_tier,
         u.display_name AS assigned_to_name, last.content AS last_message,
         last.author AS last_author, last.created_at AS last_message_at
  FROM conversations c JOIN customers cu ON cu.id = c.customer_id
  LEFT JOIN users u ON u.id = c.assigned_to
  JOIN LATERAL (SELECT left(m.content, 160) AS content, m.author, m.created_at FROM messages m
                WHERE m.conversation_id = c.id ORDER BY m.seq DESC LIMIT 1) last ON true
  WHERE {service.VISIBLE}
    AND (CAST(:status AS text) IS NULL OR c.status = :status)
    AND (CAST(:of_customer AS uuid) IS NULL OR c.customer_id = :of_customer)
    AND (CAST(:assigned AS uuid) IS NULL OR c.assigned_to = :assigned)
    AND (CAST(:since AS timestamptz) IS NULL OR c.created_at >= :since)
    AND (CAST(:until AS timestamptz) IS NULL OR c.created_at < :until)
    AND (CAST(:q AS text) IS NULL OR cu.display_name ILIKE '%' || :q || '%'
         OR EXISTS (SELECT 1 FROM messages m WHERE m.conversation_id = c.id
                    AND m.search @@ websearch_to_tsquery('english', :q)))"""  # noqa: S608


class StartIn(Strict):
    content: str = Field(min_length=1, max_length=4000)
    workspace_id: UUID | None = None


class MessageIn(Strict):
    content: str = Field(min_length=1, max_length=4000)
    client_key: UUID | None = None


class FeedbackIn(Strict):
    message_id: UUID | None = None
    rating: int | None = Field(None, ge=1, le=5)
    is_helpful: bool | None = None
    comment: str | None = Field(None, max_length=1000)

    @model_validator(mode="after")
    def has_value(self) -> "FeedbackIn":
        if self.rating is None and self.is_helpful is None:
            raise ValueError("Give a rating or say whether it helped")
        return self


class ResolveIn(Strict):
    note: str = Field(min_length=1, max_length=2000)
    resolve_ticket: bool = True


class AssignIn(Strict):
    user_id: UUID


class NoteIn(Strict):
    content: str = Field(min_length=1, max_length=4000)


def notify(tasks: BackgroundTasks, ctx: Ctx, conversation_id: UUID) -> None:
    """Runs after the response, and so after the transaction has been committed."""
    tasks.add_task(ctx.app.events.publish, ctx.db.tenant_id, conversation_id)


async def _limit(ctx: Ctx) -> None:
    if not ctx.principal.is_staff:
        user = str(ctx.principal.user_id)
        await ctx.app.limiter.hit("chat", user, 10, 60)
        await ctx.app.limiter.hit("chat-day", user, 200, 86_400)


@router.post("/conversations", status_code=202)
async def start(body: StartIn, ctx: Customer, idempotency_key: IdempotencyKey = None) -> Any:
    await _limit(ctx)
    return await once(
        ctx,
        idempotency_key,
        body.model_dump_json().encode(),
        lambda: service.start(ctx.db, ctx.principal, body.content, body.workspace_id),
    )


@router.get("/conversations")
async def conversations(
    ctx: Viewer,
    page: Page,
    status: Status | None = None,
    customer_id: UUID | None = None,
    assigned_to: UUID | None = None,
    q: str | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
) -> dict[str, Any]:
    result = await paginate(
        ctx.db,
        LIST_SQL,
        page.limit,
        page.cursor,
        at="last_message_at",
        status=status,
        of_customer=customer_id,
        assigned=assigned_to,
        q=(q or "").strip()[:200] or None,
        since=since,
        until=until,
        **service.visible(ctx.principal),
    )
    if not ctx.principal.is_staff:
        for row in result["items"]:
            for private in ("customer_tier", "assigned_to", "origin", "customer_id"):
                row.pop(private)
    return result


async def _detail(db: Db, principal: Principal, conversation_id: UUID) -> Row:
    row = await service.get(db, principal, conversation_id)
    row["ai_working"] = await service.ai_working(db, conversation_id)
    row["rating"] = await db.val(
        "SELECT rating FROM feedback WHERE conversation_id = :c AND message_id IS NULL",
        c=conversation_id,
    )
    if not principal.is_staff:
        keep = ("id", "subject", "status", "assigned_to_name", "created_at", "ai_working", "rating")
        return {k: row[k] for k in keep}
    row["escalation"] = await db.one(
        """SELECT id, reason_code, priority, summary, status, created_at, claimed_by
           FROM escalations WHERE conversation_id = :c ORDER BY created_at DESC LIMIT 1""",
        c=conversation_id,
    )
    return row


@router.get("/conversations/{conversation_id}")
async def conversation(conversation_id: UUID, ctx: Viewer) -> Row:
    return await _detail(ctx.db, ctx.principal, conversation_id)


@router.get("/conversations/{conversation_id}/messages")
async def messages(conversation_id: UUID, ctx: Viewer, after_seq: int = 0) -> dict[str, Any]:
    await service.get(ctx.db, ctx.principal, conversation_id)
    return {
        "items": await service.messages(
            ctx.db, conversation_id, after_seq, staff=ctx.principal.is_staff
        )
    }


@router.post("/conversations/{conversation_id}/messages", status_code=202)
async def send(
    conversation_id: UUID, body: MessageIn, ctx: Viewer, tasks: BackgroundTasks
) -> dict[str, Any]:
    await _limit(ctx)
    result = await service.send(
        ctx.db, ctx.principal, conversation_id, body.content, body.client_key
    )
    notify(tasks, ctx, conversation_id)
    return result


def _sse(event: str, data: Any, event_id: int | None = None) -> str:
    head = f"id: {event_id}\n" if event_id is not None else ""
    return f"{head}event: {event}\ndata: {json.dumps(data, default=str)}\n\n"


async def _stream(
    app: Container, principal: Principal, conversation_id: UUID, after_seq: int
) -> AsyncIterator[str]:
    """Hints from Redis only say when to look. Every message is read from the database."""
    seq, state = after_seq, None
    ends = time.monotonic() + STREAM_SECONDS

    async def changes() -> list[str]:
        nonlocal seq, state
        out = []
        try:
            async with app.database.tenant_tx(principal.tenant_id) as db:
                detail = await _detail(db, principal, conversation_id)
                new = await service.messages(db, conversation_id, seq, staff=principal.is_staff)
        except PoolTimeout:
            return []  # The database is busy. The next look, seconds later, finds everything.
        for m in new:
            seq = m["seq"]
            out.append(_sse("message.created", m, seq))
        now = {k: detail[k] for k in ("status", "assigned_to_name", "ai_working")}
        if now != state:
            state = now
            out.append(_sse("conversation.updated", now))
        return out

    while time.monotonic() < ends:
        try:
            hints = app.events.listen(principal.tenant_id, conversation_id, 5)
            async for hint in hints:
                if hint["kind"] == "turn":
                    yield _sse("turn.status", {k: hint[k] for k in ("turn_id", "stage")})
                    continue
                lines = await changes()
                for line in lines:
                    yield line
                if not lines and hint["kind"] == "idle":
                    yield ": keep-alive\n\n"
                if time.monotonic() > ends:
                    return
        except (RedisError, OSError):
            # Without Redis the stream still works, only slower.
            for line in await changes():
                yield line
            yield ": keep-alive\n\n"
            await asyncio.sleep(2)


@router.get("/conversations/{conversation_id}/events")
async def events(
    conversation_id: UUID, principal: Detached, app: App, after_seq: int = 0
) -> StreamingResponse:
    async with app.database.tenant_tx(principal.tenant_id) as db:
        await service.get(db, principal, conversation_id)
    return StreamingResponse(
        _stream(app, principal, conversation_id, after_seq),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


@router.post("/conversations/{conversation_id}/request-human", status_code=204)
async def request_human(conversation_id: UUID, ctx: Customer, tasks: BackgroundTasks) -> None:
    await service.get(ctx.db, ctx.principal, conversation_id)
    await escalation.escalate(ctx.db, conversation_id, "customer_requested")
    notify(tasks, ctx, conversation_id)


@router.post("/conversations/{conversation_id}/feedback", status_code=204)
async def feedback(conversation_id: UUID, body: FeedbackIn, ctx: Customer) -> None:
    await service.rate(
        ctx.db, ctx.principal, conversation_id, body.message_id, body.rating, body.is_helpful,
        body.comment,
    )  # fmt: skip


@router.post("/conversations/{conversation_id}/finish", status_code=204)
async def finish(conversation_id: UUID, ctx: Customer, tasks: BackgroundTasks) -> None:
    """The customer says that their question is answered."""
    await escalation.resolve_by_customer(ctx.db, ctx.principal, conversation_id)
    notify(tasks, ctx, conversation_id)


# ---------------------------------------------------------------- staff
@router.post("/conversations/{conversation_id}/assign", status_code=204)
async def assign(conversation_id: UUID, body: AssignIn, ctx: Lead, tasks: BackgroundTasks) -> None:
    await escalation.assign(ctx.db, ctx.principal, conversation_id, body.user_id)
    notify(tasks, ctx, conversation_id)


@router.post("/conversations/{conversation_id}/release", status_code=204)
async def release(conversation_id: UUID, ctx: Staff, tasks: BackgroundTasks) -> None:
    await escalation.release(ctx.db, ctx.principal, conversation_id)
    notify(tasks, ctx, conversation_id)


@router.post("/conversations/{conversation_id}/return-to-ai", status_code=204)
async def return_to_ai(conversation_id: UUID, ctx: Staff, tasks: BackgroundTasks) -> None:
    await escalation.return_to_ai(ctx.db, ctx.principal, conversation_id)
    notify(tasks, ctx, conversation_id)


@router.post("/conversations/{conversation_id}/resolve", status_code=204)
async def resolve(
    conversation_id: UUID, body: ResolveIn, ctx: Staff, tasks: BackgroundTasks
) -> None:
    await escalation.resolve(ctx.db, ctx.principal, conversation_id, body.note, body.resolve_ticket)
    notify(tasks, ctx, conversation_id)


@router.get("/conversations/{conversation_id}/notes")
async def notes(conversation_id: UUID, ctx: Staff) -> dict[str, Any]:
    await service.get(ctx.db, ctx.principal, conversation_id)
    return {"items": await escalation.notes(ctx.db, conversation_id)}


@router.post("/conversations/{conversation_id}/notes", status_code=201)
async def add_note(conversation_id: UUID, body: NoteIn, ctx: Staff) -> Row:
    await service.get(ctx.db, ctx.principal, conversation_id)
    return await escalation.add_note(ctx.db, ctx.principal, conversation_id, body.content)


@router.get("/conversations/{conversation_id}/trace")
async def trace(conversation_id: UUID, ctx: Staff) -> dict[str, Any]:
    """Everything the AI did in this conversation, and why."""
    await service.get(ctx.db, ctx.principal, conversation_id)
    turns = await ctx.db.all(
        """SELECT a.id, a.status, a.confidence, a.confidence_signals, a.verification,
                  a.prompt_version, a.correlation_id, a.started_at, a.finished_at, a.created_at,
                  left(m.content, 200) AS question, r.seq AS reply_seq,
                  (SELECT coalesce(json_agg(json_build_object(
                     'purpose', l.purpose, 'provider', l.provider, 'model', l.model,
                     'input_tokens', l.input_tokens, 'cached_input_tokens', l.cached_input_tokens,
                     'output_tokens', l.output_tokens, 'latency_ms', l.latency_ms,
                     'estimated_cost_usd', l.estimated_cost_usd, 'error_code', l.error_code)
                     ORDER BY l.created_at), '[]') FROM llm_calls l WHERE l.turn_id = a.id)
                   AS model_calls,
                  (SELECT coalesce(json_agg(json_build_object(
                     'tool_name', t.tool_name, 'risk', t.risk, 'arguments', t.arguments,
                     'permission_result', t.permission_result, 'denial_reason', t.denial_reason,
                     'status', t.status, 'result', t.result, 'error_code', t.error_code,
                     'attempts', t.attempts, 'duration_ms', t.duration_ms)
                     ORDER BY t.created_at), '[]') FROM tool_calls t WHERE t.turn_id = a.id)
                   AS tool_calls
           FROM agent_turns a JOIN messages m ON m.id = a.trigger_message_id
           LEFT JOIN messages r ON r.id = a.reply_message_id
           WHERE a.conversation_id = :c ORDER BY a.created_at""",
        c=conversation_id,
    )
    return {"turns": turns}


@router.get("/customers/{customer_id}/context")
async def customer_context(customer_id: UUID, app: App, principal: Annotated[
    Principal, require_detached(Perm.CONVERSATIONS_HANDLE)
]) -> dict[str, Any]:  # fmt: skip
    """Data from other systems. Each part says whether it could be read."""
    async with app.database.tenant_tx(principal.tenant_id) as db:
        customer = await db.one(
            f"""SELECT cu.id, cu.display_name, cu.email, cu.tier, cu.external_ref, cu.created_at,
                       t.slug FROM customers cu JOIN tenants t ON t.id = cu.tenant_id
                WHERE cu.id = :c AND EXISTS (SELECT 1 FROM conversations c
                  WHERE c.customer_id = cu.id
                  AND {IN_SCOPE.format(column="c.workspace_id")})""",  # noqa: S608
            c=customer_id,
            **scope(principal),
        )
        if customer is None:
            raise not_found("Customer")
        tickets = await db.all(
            """SELECT id, number, subject, status, priority, created_at FROM tickets
               WHERE customer_id = :c ORDER BY created_at DESC LIMIT 10""",
            c=customer_id,
        )
    slug, ref = customer.pop("slug"), customer["external_ref"]
    out: dict[str, Any] = {"customer": customer, "tickets": tickets}

    async def part(name: str, call: Any) -> Any:
        try:
            value = await call()
            data = (
                [v.model_dump() for v in value] if isinstance(value, list) else value.model_dump()
            )
            out[name] = {"available": True, "data": data}
            return value
        except NotFound:
            out[name] = {"available": True, "data": None}
        except AdapterError:
            out[name] = {"available": False, "data": None}
        return None

    crm, orders = app.enterprise.crm, app.enterprise.orders
    if ref is None:
        profile = await part("profile", lambda: crm.find_customer(slug, customer["email"]))
        ref = profile.ref if profile else None
    else:
        await part("profile", lambda: crm.get_profile(slug, ref))
    if ref is None:
        out["orders"] = out["subscription"] = out["profile"]
    else:
        await part("orders", lambda: orders.list_orders(slug, ref))
        await part("subscription", lambda: crm.get_subscription(slug, ref))
    return out
