"""Demo organizations with documents, people and sample conversations: python -m app.seed

Everything goes through the same services as real use, with the simulated model. The sample
conversations are marked `origin = 'seed'`, so that the analytics never mix them with real ones.
"""

import asyncio
import json
import os
import random
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from app.adapters.storage import S3Storage
from app.api.deps import Container
from app.container import build_container
from app.core.config import Settings, get_settings
from app.core.db import worker_database
from app.core.security import hash_password
from app.modules.conversations import service as conversations
from app.modules.escalation import approvals
from app.modules.escalation import service as escalate_service
from app.modules.identity.service import Principal, tenant_by_slug
from app.worker.main import build_runner

ROOT = Path(__file__).parents[2]
# For local demos only. The command refuses to run in production.
PASSWORD = os.environ.get("SEED_PASSWORD", "demo-password-2026")

STAFF = {
    "northwind": [
        ("admin@northwind.example", "Ana Whitfield", "admin"),
        ("manager@northwind.example", "Marcus Bell", "manager"),
        ("agent@northwind.example", "Priya Shah", "agent"),
        ("agent2@northwind.example", "Tom Okafor", "agent"),
    ],
    "contoso": [
        ("admin@contoso.example", "Dana Frost", "admin"),
        ("agent@contoso.example", "Eli Marsh", "agent"),
    ],
}


@dataclass(frozen=True)
class Sample:
    customer: str
    says: tuple[str, ...]
    end: str = ""  # finish | human | queue
    rating: int | None = None


SAMPLES = [
    Sample("jordan", ("How many days do I have to return an item?", "Thanks"), "finish", 5),
    Sample("jane", ("What does express shipping cost?",), "finish", 4),
    Sample("sam", ("How do I wash a waterproof jacket?",), "finish", 5),
    Sample("mina", ("Do you ship to Canada?", "Thank you"), "finish", 4),
    Sample("jordan", ("Where is my order NW-1040?",), "finish", 4),
    Sample("jane", ("Is my tent covered by the warranty?",), "finish"),
    Sample("sam", ("Is my membership active?",), "finish", 5),
    Sample("mina", ("I want a refund for order NW-1070",), "human", 2),
    Sample("jordan", ("Where is my order NW-1041?", "Let me talk to a person"), "human", 4),
    Sample(
        "jane", ("Do you price-match competitors?", "Can I pay with cryptocurrency?"), "human", 3
    ),
    Sample("sam", ("This is unacceptable", "My order never arrived and nobody helps"), "human", 3),
    Sample("mina", ("How long is standard shipping?",), "finish"),
    Sample("jane", ("Can I exchange boots for another size?",), "finish", 5),
    Sample("jordan", ("What does Summit Club cost?",), "finish", 4),
    Sample("sam", ("Who pays for return shipping?",), "", None),
    Sample("mina", ("What damage does the warranty not cover?",), "finish", 4),
    # The last ones stay open, so that the queues are not empty.
    Sample("jordan", ("I want a refund for order NW-1042, the shoes are faulty",), ""),
    Sample("jane", ("I would like to speak to a human about my tent",), "queue"),
    Sample("sam", ("Where is my order NW-1060?", "I need a manager, this is terrible"), "queue"),
]


class Seeder:
    def __init__(self, settings: Settings, api: Container, worker: Container) -> None:
        self.settings, self.api, self.worker = settings, api, worker
        self.runner = build_runner(worker)

    async def organization(self, slug: str, name: str) -> tuple[UUID, dict[str, Principal]] | None:
        async with self.api.database.global_tx() as db:
            if await tenant_by_slug(db, slug):
                return None
        admin, *others = STAFF[slug]
        await self.api.identity.register(slug, name, admin[0], admin[1], PASSWORD, "seed")
        customers = json.loads(
            (Path(__file__).parents[1] / f"simulator/data/{slug}.json").read_text("utf-8")
        )["customers"]
        secret = await hash_password(PASSWORD)
        async with self.api.database.global_tx() as db:
            tenant = await tenant_by_slug(db, slug)
        assert tenant is not None  # noqa: S101
        people: dict[str, Principal] = {}
        async with self.api.database.tenant_tx(tenant["id"]) as db:
            workspace = await db.val("SELECT id FROM workspaces")
            row = await db.one("SELECT * FROM users WHERE email = :e", e=admin[0])
            assert row is not None  # noqa: S101
            people["admin"] = Principal(row["id"], tenant["id"], "admin", None, uuid4(), admin[1])
            for email, display, role in others:
                user = await db.insert(
                    "users", email=email, display_name=display, role=role, password_hash=secret
                )
                await db.insert("workspace_members", workspace_id=workspace, user_id=user["id"])
                people[email.split("@")[0]] = Principal(
                    user["id"], tenant["id"], role, None, uuid4(), display
                )
            for c in customers:
                customer = await db.insert("customers", email=c["email"], display_name=c["name"])
                user = await db.insert(
                    "users", email=c["email"], display_name=c["name"], role="customer",
                    password_hash=secret, customer_id=customer["id"],
                )  # fmt: skip
                people[c["email"].split("@")[0]] = Principal(
                    user["id"], tenant["id"], "customer", customer["id"], uuid4(), c["name"]
                )
        return workspace, people

    async def documents(self, slug: str, workspace: UUID, by: Principal) -> int:
        listed = json.loads((ROOT / "demo/documents.json").read_text("utf-8"))[slug]
        for d in listed:
            data = (ROOT / "demo" / slug / d["file"]).read_bytes()
            async with self.api.database.tenant_tx(by.tenant_id) as db:
                await self.api.knowledge.upload(
                    db, by, workspace, d["title"], d["category"], d["visibility"], d["file"], data
                )
        await self._settle(by.tenant_id)
        return len(listed)

    async def conversation(self, s: Sample, people: dict[str, Principal], hours_ago: float) -> None:
        customer, agent = people[s.customer], people["agent"]
        tenant = customer.tenant_id
        cid: UUID | None = None
        for text in s.says:
            async with self.api.database.tenant_tx(tenant) as db:
                if cid is None:
                    cid = (await conversations.start(db, customer, text, None, "seed"))["id"]
                else:
                    await conversations.send(db, customer, cid, text, None)
            await self._settle(tenant)
        assert cid is not None  # noqa: S101
        async with self.api.database.tenant_tx(tenant) as db:
            status = await db.val("SELECT status FROM conversations WHERE id = :c", c=cid)
            if s.end == "finish" and status == "ai_active":
                await escalate_service.resolve_by_customer(db, customer, cid)
            if s.end == "human":
                await escalate_service.escalate(db, cid, "customer_requested")
                open_id = await db.val(
                    "SELECT id FROM escalations WHERE conversation_id = :c AND status = 'waiting'",
                    c=cid,
                )
                await escalate_service.claim(db, agent, open_id)
                await conversations.send(
                    db, agent, cid,
                    "Thanks for waiting. I've looked at your conversation and will sort this out.",
                    None,
                )  # fmt: skip
                await escalate_service.resolve(db, agent, cid, "Explained the options", True)
            if s.rating and s.end:
                await conversations.rate(db, customer, cid, None, s.rating, None, None)
            refund = await db.val(
                "SELECT id FROM approvals WHERE conversation_id = :c AND status = 'pending'", c=cid
            )
            if refund and s.end == "human":
                await approvals.decide(
                    db, people["manager"], refund, False, "Final sale items can't be refunded"
                )
        await self._settle(tenant)
        await self._move_back(tenant, cid, hours_ago)

    async def _settle(self, tenant: UUID) -> None:
        """Run the jobs here, and wait for any that a running worker has taken."""
        while True:
            await self.runner.drain()
            async with self.api.database.tenant_tx(tenant) as db:
                busy = await db.val(
                    """SELECT count(*) FROM jobs WHERE status = 'running'
                       OR (status = 'queued' AND run_after <= now())"""
                )
            if not busy:
                return
            await asyncio.sleep(0.2)

    async def _move_back(self, tenant: UUID, cid: UUID, hours: float) -> None:
        """Spread the samples over two weeks. The time between messages stays as it was."""
        by_conversation: dict[str, tuple[str, ...]] = {
            "conversations": ("created_at", "resolved_at"),
            "messages": ("created_at",),
            "agent_turns": ("created_at", "started_at", "finished_at"),
            "escalations": ("created_at", "claimed_at", "resolved_at"),
            "tickets": ("created_at", "updated_at", "resolved_at"),
            "feedback": ("created_at",),
        }
        async with self.worker.database.tenant_tx(tenant) as db:
            for table, columns in by_conversation.items():
                change = ", ".join(f"{c} = {c} - make_interval(secs => :s)" for c in columns)
                key = "id" if table == "conversations" else "conversation_id"
                await db.run(
                    f"UPDATE {table} SET {change} WHERE {key} = :c",  # noqa: S608
                    s=hours * 3600,
                    c=cid,
                )


async def run(settings: Settings) -> list[str]:
    if settings.environment == "production":
        raise SystemExit("Demo data is not for production.")
    if settings.llm_provider != "mock":
        raise SystemExit("Sample conversations use the simulated model. Set APP_LLM_PROVIDER=mock.")
    worker = build_container(settings, worker_database(settings))
    seeder = Seeder(settings, build_container(settings), worker)
    if isinstance(worker.storage, S3Storage):
        await worker.storage.ensure_bucket()
    log = []
    for slug, name in (("northwind", "Northwind Outfitters"), ("contoso", "Contoso Home")):
        created = await seeder.organization(slug, name)
        if created is None:
            log.append(f"{slug}: exists already, nothing changed")
            continue
        workspace, people = created
        count = await seeder.documents(slug, workspace, people["admin"])
        if slug == "northwind":
            chance = random.Random(7)  # noqa: S311 - the same data every time
            closed = [s for s in SAMPLES if s.end in ("finish", "human")]
            for n, sample in enumerate(SAMPLES):
                recent = sample not in closed
                hours = 0.2 + 0.1 * n if recent else 24 * 13 * (1 - n / 20) + chance.random() * 9
                await seeder.conversation(sample, people, hours)
        log.append(f"{slug}: {len(people)} people, {count} documents")
    return log


def main() -> None:
    settings = get_settings()
    result: Any = asyncio.run(run(settings))
    print("\n".join(result))


if __name__ == "__main__":
    main()
