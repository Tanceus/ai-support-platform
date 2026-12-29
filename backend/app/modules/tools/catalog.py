"""The ten tools the AI may request."""

from datetime import date, timedelta
from typing import Any, Literal
from uuid import UUID

from pydantic import Field

from app.adapters.enterprise import Enterprise, NotFound, Order, Unavailable
from app.core.db import Database
from app.core.redaction import mask_email
from app.modules.escalation import approvals
from app.modules.identity.outbox import Outbox
from app.modules.retrieval.service import RetrievalService
from app.modules.ticketing import service as ticketing
from app.modules.tools.executor import Denied, Tool, ToolArgs, ToolContext

Category = Literal["general", "shipping", "returns", "refunds", "subscription", "product"]
MAX_NOTIFICATIONS = 3


class NoArgs(ToolArgs):
    pass


class SearchArgs(ToolArgs):
    query: str = Field(
        min_length=2,
        max_length=300,
        description="A complete question that makes sense without the conversation",
    )
    category: Category | None = Field(None, description="Only if you are sure of the category")


class PolicyArgs(ToolArgs):
    query: str | None = Field(None, max_length=300)


class OrderArgs(ToolArgs):
    order_number: str | None = Field(
        None,
        pattern=r"^[A-Za-z]{1,5}-?\d{1,10}$",
        description="Leave out to get this customer's latest orders",
    )


class TicketArgs(ToolArgs):
    subject: str = Field(min_length=3, max_length=120)
    description: str = Field(min_length=3, max_length=2000)
    category: Category
    priority: Literal["low", "normal", "high"]


class CommentArgs(ToolArgs):
    comment: str = Field(min_length=3, max_length=2000)


class RefundArgs(ToolArgs):
    order_number: str = Field(pattern=r"^[A-Za-z]{1,5}-?\d{1,10}$")
    item_ids: list[str] = Field(
        min_length=1, max_length=50, description="Item IDs from get_order_status"
    )
    reason: Literal["changed_mind", "faulty", "wrong_item", "lost", "late", "other"]


class NotifyArgs(ToolArgs):
    template: Literal["order_update", "ticket_created", "refund_requested"]
    reference: str = Field(pattern=r"^[A-Z0-9-]{1,20}$", description="An order or ticket number")


class EscalateArgs(ToolArgs):
    reason: Literal[
        "customer_requested",
        "insufficient_evidence",
        "safety_or_legal",
        "high_priority_complaint",
    ]
    summary: str = Field(min_length=3, max_length=500)


def money(minor: int, currency: str) -> str:
    return f"{minor / 100:.2f} {currency}"


def day(value: date | None) -> str | None:
    return f"{value:%B} {value.day}, {value.year}" if value else None


def business_days_late(due: date | None, today: date) -> int:
    if due is None or today <= due:
        return 0
    return sum(
        1 for n in range(1, (today - due).days + 1) if (due + timedelta(days=n)).weekday() < 5
    )


def order_view(order: Order, today: date) -> dict[str, Any]:
    open_order = order.status in ("processing", "in_transit")
    return {
        "order_number": order.number,
        "status": order.status.replace("_", " "),
        "placed_on": day(order.placed_on),
        "estimated_delivery": day(order.estimated_delivery),
        "delivered_on": day(order.delivered_on),
        "business_days_late": business_days_late(order.estimated_delivery, today)
        if open_order
        else 0,
        "carrier": order.carrier,
        "tracking_number": order.tracking_number,
        "items": [
            {
                "id": i.id,
                "name": i.name,
                "quantity": i.quantity,
                "price": money(i.unit_price_minor, order.currency),
                "final_sale": i.final_sale,
                "refunded": i.refunded,
            }
            for i in order.items
        ],
        "shipping": money(order.shipping_minor, order.currency),
        "total": money(order.total_minor, order.currency),
        "refunded": money(order.refunded_minor, order.currency),
    }


class Catalog:
    def __init__(
        self,
        database: Database,
        retrieval: RetrievalService,
        enterprise: Enterprise,
        outbox: Outbox,
    ) -> None:
        self.database, self.retrieval = database, retrieval
        self.enterprise, self.outbox = enterprise, outbox

    def tools(self) -> list[Tool]:
        once_per_turn = lambda ctx, _: str(ctx.turn_id)  # noqa: E731
        return [
            Tool(
                "search_knowledge_base",
                "Search the company's approved policies and product information. Use it before "
                "you state any policy, price, time limit or rule.",
                SearchArgs, "read", self.search, 5, "searching", retries=1,
            ),
            Tool(
                "retrieve_refund_policy",
                "Get the company's refund policy. Use it for questions about refunds.",
                PolicyArgs, "read", self.refund_policy, 5, "searching", retries=1,
            ),
            Tool(
                "get_customer_profile",
                "Get the signed-in customer's own profile.",
                NoArgs, "read", self.profile, 3, "checking_account", retries=2,
            ),
            Tool(
                "get_order_status",
                "Get one order of the signed-in customer, or their latest orders. It cannot read "
                "orders of other people.",
                OrderArgs, "read", self.order_status, 3, "checking_order", retries=2,
            ),
            Tool(
                "check_subscription",
                "Get the signed-in customer's own membership or subscription.",
                NoArgs, "read", self.subscription, 3, "checking_account", retries=2,
            ),
            Tool(
                "create_support_ticket",
                "Create a ticket so that the team follows up. Use it when an order is later than "
                "the policy allows, or when a problem needs work after this chat.",
                TicketArgs, "write", self.create_ticket, 3, "creating_ticket",
                same_action=once_per_turn,
            ),
            Tool(
                "update_support_ticket",
                "Add a comment to the open ticket of this conversation.",
                CommentArgs, "write", self.update_ticket, 3, "creating_ticket",
            ),
            Tool(
                "initiate_refund_request",
                "Send a refund request to a person for review. It does not refund anything. The "
                "amount is calculated by the system. Get the order first.",
                RefundArgs, "sensitive", self.refund, 5, "requesting_review",
                same_action=lambda ctx, a: f"{ctx.conversation_id}:{a.model_dump_json()}",
            ),
            Tool(
                "send_customer_notification",
                "Email a fixed template to the customer's own address. Only when they ask for it.",
                NotifyArgs, "write", self.notify, 5, "sending",
                same_action=lambda ctx, a: f"{ctx.conversation_id}:{a.model_dump_json()}",
            ),
            Tool(
                "escalate_to_human",
                "Hand the conversation to a person. Use it when the customer asks for one, "
                "reports a dangerous product or makes a serious complaint, or when you cannot help.",
                EscalateArgs, "write", self.escalate, 3, "handing_over", always_on=True,
                same_action=once_per_turn,
            ),
        ]  # fmt: skip

    async def _ref(self, ctx: ToolContext) -> str:
        """The customer's ID in the CRM, found once by their verified email address."""
        if ctx.customer_ref is None:
            found = await self.enterprise.crm.find_customer(ctx.tenant_slug, ctx.customer_email)
            async with self.database.tenant_tx(ctx.tenant_id) as db:
                await db.run(
                    "UPDATE customers SET external_ref = :r, tier = :tier WHERE id = :c",
                    r=found.ref,
                    tier=found.tier,
                    c=ctx.customer_id,
                )
            ctx.customer_ref = found.ref
        return ctx.customer_ref

    async def own_order(self, ctx: ToolContext, number: str) -> Order:
        ref = await self._ref(ctx)
        order = await self.enterprise.orders.get_order(ctx.tenant_slug, number.upper())
        if order.customer_ref != ref:
            raise Denied("not_owner")  # looks the same to the model as an unknown order
        return order

    async def search(self, ctx: ToolContext, args: SearchArgs, _: str) -> dict[str, Any]:
        async with self.database.tenant_tx(ctx.tenant_id) as db:
            hits = await self.retrieval.search(
                db, args.query, ctx.workspace_id, internal=False, category=args.category
            )
        return {
            "query": args.query,
            "sources": [
                {
                    "id": ctx.label(h),
                    "title": h.document_title,
                    "section": h.heading,
                    "text": h.content,
                }
                for h in hits
                if h.selected
            ],
        }

    async def refund_policy(self, ctx: ToolContext, args: PolicyArgs, key: str) -> dict[str, Any]:
        query = args.query or "refund policy: when and how much is refunded"
        return await self.search(ctx, SearchArgs(query=query, category="refunds"), key)

    async def profile(self, ctx: ToolContext, _: NoArgs, __: str) -> dict[str, Any]:
        p = await self.enterprise.crm.get_profile(ctx.tenant_slug, await self._ref(ctx))
        return {
            "first_name": p.name.split()[0],
            "email": mask_email(p.email),
            "phone_ends_with": p.phone[-2:] if p.phone else None,
            "tier": p.tier,
            "customer_since": day(p.customer_since),
        }

    async def order_status(self, ctx: ToolContext, args: OrderArgs, _: str) -> dict[str, Any]:
        if args.order_number:
            return order_view(await self.own_order(ctx, args.order_number), ctx.today)
        orders = await self.enterprise.orders.list_orders(ctx.tenant_slug, await self._ref(ctx))
        return {"orders": [order_view(o, ctx.today) for o in orders[:5]]}

    async def subscription(self, ctx: ToolContext, _: NoArgs, __: str) -> dict[str, Any]:
        ref = await self._ref(ctx)
        try:
            s = await self.enterprise.crm.get_subscription(ctx.tenant_slug, ref)
        except NotFound:
            return {"status": "none", "message": "This customer has no subscription"}
        return {
            "plan": s.plan,
            "status": s.status,
            "started_on": day(s.started_on),
            "renews_on": day(s.renews_on),
            "ends_on": day(s.ends_on),
            "price": money(s.price_minor, s.currency),
        }

    async def create_ticket(self, ctx: ToolContext, args: TicketArgs, _: str) -> dict[str, Any]:
        async with self.database.tenant_tx(ctx.tenant_id) as db:
            row, new = await ticketing.create(
                db,
                workspace_id=ctx.workspace_id,
                customer_id=ctx.customer_id,
                conversation_id=ctx.conversation_id,
                subject=args.subject,
                description=args.description,
                category=args.category,
                priority=args.priority,
                created_by="ai",
            )
        return {"ticket_number": row["number"], "status": row["status"], "already_existed": not new}

    async def update_ticket(self, ctx: ToolContext, args: CommentArgs, _: str) -> dict[str, Any]:
        async with self.database.tenant_tx(ctx.tenant_id) as db:
            row = await db.one(
                """SELECT id, number FROM tickets WHERE conversation_id = :c
                   AND status NOT IN ('resolved', 'closed')""",
                c=ctx.conversation_id,
            )
            if row is None:
                raise NotFound("ticket")
            await ticketing.comment(db, row["id"], args.comment)
        return {"ticket_number": row["number"], "comment_added": True}

    async def refund(self, ctx: ToolContext, args: RefundArgs, key: str) -> dict[str, Any]:
        order = await self.own_order(ctx, args.order_number)
        async with self.database.tenant_tx(ctx.tenant_id) as db:
            call = await db.val("SELECT id FROM tool_calls WHERE idempotency_key = :k", k=key)
            row, new = await approvals.request(
                db,
                conversation_id=ctx.conversation_id,
                order=order,
                item_ids=args.item_ids,
                reason=args.reason,
                tool_call_id=UUID(str(call)),
                evidence=[
                    {"title": h.document_title, "excerpt": h.content[:400]}
                    for h in list(ctx.sources.values())[:3]
                ],
            )
        return {
            "state": "waiting for review by a person",
            "order_number": order.number,
            "requested_amount": money(row["amount_minor"], row["currency"]),
            "already_requested": not new,
            "refund_issued": False,
        }

    async def notify(self, ctx: ToolContext, args: NotifyArgs, _: str) -> dict[str, Any]:
        async with self.database.tenant_tx(ctx.tenant_id) as db:
            sent = await db.val(
                """SELECT count(*) FROM tool_calls t JOIN agent_turns a ON a.id = t.turn_id
                   WHERE a.conversation_id = :c AND t.tool_name = 'send_customer_notification'
                     AND t.status = 'succeeded'""",
                c=ctx.conversation_id,
            )
        if sent >= MAX_NOTIFICATIONS:
            raise Denied("notification_limit", "No more emails can be sent in this conversation")
        await self.outbox.send(ctx.tenant_slug, ctx.customer_email, args.template, args.reference)
        return {"sent_to": mask_email(ctx.customer_email), "simulated": True}

    async def escalate(self, ctx: ToolContext, args: EscalateArgs, _: str) -> dict[str, Any]:
        # The turn performs the handoff when it ends, together with its reply.
        ctx.escalate = {"reason": args.reason, "summary": args.summary}
        return {"handing_over": True}


__all__ = ["Catalog", "Unavailable"]
