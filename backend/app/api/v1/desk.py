"""Escalation queue, approvals and tickets."""

from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks
from pydantic import Field

from app.adapters.enterprise import AdapterError, NotFound, Rejected
from app.api.deps import App, Ctx, Page, require
from app.api.idempotency import IdempotencyKey, once
from app.api.v1.auth import Strict
from app.api.v1.conversations import notify
from app.core.db import paginate
from app.core.errors import AppError, invalid, not_found
from app.core.permissions import Perm
from app.modules.conversations import service as conversations_service
from app.modules.escalation import approvals as approval_service
from app.modules.escalation import service as escalation_service
from app.modules.tenancy.service import scope
from app.modules.ticketing import service as tickets_service
from app.modules.tools.catalog import order_view

router = APIRouter()
Staff = Annotated[Ctx, require(Perm.CONVERSATIONS_HANDLE)]
Approver = Annotated[Ctx, require(Perm.APPROVALS_DECIDE)]
TicketViewer = Annotated[Ctx, require(Perm.TICKETS_VIEW)]
TicketManager = Annotated[Ctx, require(Perm.TICKETS_MANAGE)]
Priority = Literal["low", "normal", "high", "urgent"]
TicketStatus = Literal["open", "in_progress", "pending_customer", "resolved", "closed"]
Category = Literal["general", "shipping", "returns", "refunds", "subscription", "product"]


@router.get("/team")
async def team(ctx: Staff) -> dict[str, Any]:
    """Active colleagues, to assign work to."""
    return {
        "items": await ctx.db.all(
            """SELECT id, display_name, role FROM users
               WHERE is_active AND role <> 'customer' ORDER BY display_name LIMIT 500"""
        )
    }


# ---------------------------------------------------------------- escalations
@router.get("/escalations")
async def escalations(
    ctx: Staff,
    status: Literal["waiting", "claimed", "resolved"] | None = "waiting",
    priority: Literal["normal", "high", "urgent"] | None = None,
    reason_code: str | None = None,
    workspace_id: UUID | None = None,
) -> dict[str, Any]:
    """Most urgent first, then longest waiting. The first 100 are enough for a work queue."""
    return {
        "items": await ctx.db.all(
            f"""SELECT * FROM ({escalation_service.LIST_SQL}) q
                ORDER BY CASE WHEN status = 'resolved' THEN 1 ELSE 0 END, rank, created_at
                LIMIT 100""",  # noqa: S608
            status=status,
            priority=priority,
            reason=reason_code,
            workspace=workspace_id,
            **scope(ctx.principal),
        )
    }


@router.post("/escalations/{escalation_id}/claim")
async def claim(escalation_id: UUID, ctx: Staff, tasks: BackgroundTasks) -> dict[str, Any]:
    result = await escalation_service.claim(ctx.db, ctx.principal, escalation_id)
    notify(tasks, ctx, result["conversation_id"])
    return result


# ---------------------------------------------------------------- approvals
class RefundIn(Strict):
    conversation_id: UUID
    order_number: str = Field(pattern=r"^[A-Za-z]{1,5}-?\d{1,10}$")
    item_ids: list[str] = Field(min_length=1, max_length=50)
    reason: Literal["changed_mind", "faulty", "wrong_item", "lost", "late", "other"]
    note: str = Field("", max_length=500)


class RejectIn(Strict):
    reason: str = Field(min_length=3, max_length=1000)


class ApproveIn(Strict):
    reason: str | None = Field(None, max_length=1000)


@router.get("/approvals")
async def approvals(
    ctx: Approver,
    page: Page,
    status: Literal["pending", "approved", "rejected", "expired", "executing", "executed", "failed"]
    | None = None,
) -> dict[str, Any]:
    result = await paginate(
        ctx.db,
        approval_service.LIST_SQL,
        page.limit,
        page.cursor,
        status=status,
        **scope(ctx.principal),
    )
    result["agent_limit_minor"] = await ctx.db.val(
        "SELECT agent_refund_limit_minor FROM tenant_settings"
    )
    return result


@router.get("/approvals/{approval_id}")
async def approval(approval_id: UUID, ctx: Approver, app: App) -> dict[str, Any]:
    row = await approval_service.get(ctx.db, ctx.principal, approval_id)
    slug = await ctx.db.val("SELECT slug FROM tenants WHERE id = :t", t=ctx.db.tenant_id)
    today = await ctx.db.val("SELECT current_date")
    try:
        order = await app.enterprise.orders.get_order(slug, row["order_number"])
        row["order"] = {"available": True, "data": order_view(order, today)}
    except NotFound:
        row["order"] = {"available": True, "data": None}
    except AdapterError:
        row["order"] = {"available": False, "data": None}
    return row


@router.post("/approvals", status_code=201)
async def request_refund(
    body: RefundIn, ctx: Approver, idempotency_key: IdempotencyKey = None
) -> Any:
    conv = await conversations_service.get(ctx.db, ctx.principal, body.conversation_id)
    slug = await ctx.db.val("SELECT slug FROM tenants WHERE id = :t", t=ctx.db.tenant_id)
    customer = await ctx.db.one("SELECT * FROM customers WHERE id = :c", c=conv["customer_id"])
    assert customer is not None  # noqa: S101
    enterprise = ctx.app.enterprise
    try:
        ref = (
            customer["external_ref"]
            or (await enterprise.crm.find_customer(slug, customer["email"])).ref
        )
        order = await enterprise.orders.get_order(slug, body.order_number.upper())
        if order.customer_ref != ref:
            raise NotFound("order")
        approval_service.refund_amount(order, body.item_ids, body.reason)
    except NotFound:
        raise not_found("Order of this customer") from None
    except Rejected as exc:
        raise invalid(exc.code, exc.message) from exc
    except AdapterError:
        raise AppError(503, "orders_unavailable", "The order system is not responding") from None

    async def action() -> Any:
        row, new = await approval_service.request(
            ctx.db,
            conversation_id=body.conversation_id,
            order=order,
            item_ids=body.item_ids,
            reason=body.reason,
            note=body.note,
            requested_by=ctx.principal.user_id,
        )
        return {**row, "already_requested": not new}

    return await once(ctx, idempotency_key, body.model_dump_json().encode(), action)


@router.post("/approvals/{approval_id}/approve")
async def approve(approval_id: UUID, body: ApproveIn, ctx: Approver) -> dict[str, Any]:
    return await approval_service.decide(ctx.db, ctx.principal, approval_id, True, body.reason)


@router.post("/approvals/{approval_id}/reject")
async def reject(
    approval_id: UUID, body: RejectIn, ctx: Approver, tasks: BackgroundTasks
) -> dict[str, Any]:
    row = await approval_service.decide(ctx.db, ctx.principal, approval_id, False, body.reason)
    notify(tasks, ctx, row["conversation_id"])
    return row


@router.post("/approvals/{approval_id}/retry")
async def retry(approval_id: UUID, ctx: Approver) -> dict[str, Any]:
    return await approval_service.retry(ctx.db, ctx.principal, approval_id)


# ---------------------------------------------------------------- tickets
class TicketIn(Strict):
    conversation_id: UUID
    subject: str = Field(min_length=3, max_length=200)
    description: str = Field(min_length=1, max_length=4000)
    category: Category = "general"
    priority: Priority = "normal"


class TicketPatch(Strict):
    version: int
    status: TicketStatus | None = None
    priority: Priority | None = None
    assigned_to: UUID | None = None


class CommentIn(Strict):
    text: str = Field(min_length=1, max_length=2000)


@router.get("/tickets")
async def tickets(
    ctx: TicketViewer,
    page: Page,
    status: TicketStatus | None = None,
    priority: Priority | None = None,
    assigned_to: UUID | None = None,
    customer_id: UUID | None = None,
    conversation_id: UUID | None = None,
    q: str | None = None,
) -> dict[str, Any]:
    filters: dict[str, Any] = {
        **tickets_service.NO_FILTERS,
        "status": status,
        "priority": priority,
        "assigned": assigned_to,
        "of_customer": customer_id,
        "conversation": conversation_id,
        "q": (q or "").strip()[:100] or None,
    }
    result = await paginate(
        ctx.db, tickets_service.LIST_SQL, page.limit, page.cursor,
        **filters,
        **tickets_service.visible(ctx.principal),
    )  # fmt: skip
    if not ctx.principal.is_staff:
        result["items"] = [tickets_service.public_ticket(t) for t in result["items"]]
    return result


@router.post("/tickets", status_code=201)
async def create_ticket(
    body: TicketIn, ctx: TicketManager, idempotency_key: IdempotencyKey = None
) -> Any:
    conv = await conversations_service.get(ctx.db, ctx.principal, body.conversation_id)

    async def action() -> Any:
        row, new = await tickets_service.create(
            ctx.db,
            workspace_id=conv["workspace_id"],
            customer_id=conv["customer_id"],
            conversation_id=conv["id"],
            subject=body.subject,
            description=body.description,
            category=body.category,
            priority=body.priority,
            created_by="agent",
            by=ctx.principal,
        )
        return {**row, "already_existed": not new}

    return await once(ctx, idempotency_key, body.model_dump_json().encode(), action)


@router.get("/tickets/{ticket_id}")
async def ticket(ticket_id: UUID, ctx: TicketViewer) -> dict[str, Any]:
    row = await tickets_service.get(ctx.db, ctx.principal, ticket_id)
    staff = ctx.principal.is_staff
    events = await ctx.db.all(
        """SELECT e.id, e.kind, e.data, e.actor_type, u.display_name AS actor_name, e.created_at
           FROM ticket_events e LEFT JOIN users u ON u.id = e.actor_user_id
           WHERE e.ticket_id = :t AND (CAST(:staff AS boolean) OR e.kind IN ('created', 'status'))
           ORDER BY e.created_at""",
        t=ticket_id,
        staff=staff,
    )
    if not staff:
        for e in events:
            e["actor_name"] = None
        return {**tickets_service.public_ticket(row), "events": events}
    return {
        **row,
        "events": events,
        "next_statuses": sorted(tickets_service.TRANSITIONS[row["status"]]),
    }


@router.patch("/tickets/{ticket_id}")
async def patch_ticket(ticket_id: UUID, body: TicketPatch, ctx: TicketManager) -> dict[str, Any]:
    changes = body.model_dump(exclude_unset=True, exclude={"version"})
    return await tickets_service.update(ctx.db, ctx.principal, ticket_id, body.version, changes)


@router.post("/tickets/{ticket_id}/comments", status_code=204)
async def comment(ticket_id: UUID, body: CommentIn, ctx: TicketManager) -> None:
    await tickets_service.get(ctx.db, ctx.principal, ticket_id, lock=True)
    await tickets_service.comment(ctx.db, ticket_id, body.text, by=ctx.principal)


@router.post("/tickets/{ticket_id}/sync", status_code=202)
async def sync(ticket_id: UUID, ctx: TicketManager) -> dict[str, str]:
    row = await tickets_service.get(ctx.db, ctx.principal, ticket_id, lock=True)
    await ctx.db.run(
        "UPDATE tickets SET sync_status = 'pending', version = version + 1 WHERE id = :t",
        t=ticket_id,
    )
    await tickets_service.request_sync(ctx.db, {**row, "version": row["version"] + 1})
    return {"sync_status": "pending"}
