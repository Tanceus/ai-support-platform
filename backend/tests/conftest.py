"""Tests run on real PostgreSQL and Redis from compose.yaml, in throwaway databases."""

import asyncio
import json
import os
import subprocess
import sys
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

import asyncpg
import httpx
import pytest
from argon2 import PasswordHasher
from fastapi import FastAPI

from app.adapters.enterprise import Enterprise, build_enterprise
from app.api.deps import Container
from app.cli import provision
from app.container import build_container
from app.core import security
from app.core.config import Settings
from app.core.db import worker_database
from app.main import create_app
from app.modules.knowledge import parsing
from app.worker.main import build_runner
from app.worker.runner import Runner
from simulator.main import create_simulator

TEMPLATE = "support_test_template"
PASSWORD = "correct-horse-battery"
ORIGIN = "http://localhost:8088"
WORKER = os.environ.get("PYTEST_XDIST_WORKER", "gw0")


# Production-strength hashing would dominate the run time. The parameters are not under test.
security._hasher = PasswordHasher(time_cost=1, memory_cost=1024, parallelism=1)
security._dummy_hash = security._hasher.hash("unused")


def make_settings(db: str) -> Settings:
    index = int(WORKER.removeprefix("gw")) + 1
    base = os.environ.get("APP_REDIS_URL", "redis://127.0.0.1:56379/0").rsplit("/", 1)[0]
    return Settings(
        environment="test", db_name=db, redis_url=f"{base}/{index}", db_pool_size=5,
        retrieval_models="fake", s3_bucket="test",
    )  # fmt: skip


async def _admin(statement: str) -> None:
    s = make_settings("postgres")
    conn = await asyncpg.connect(
        host=s.db_host, port=s.db_port, user=s.db_owner, password=s.db_owner_password,
        database="postgres",
    )  # fmt: skip
    try:
        await conn.execute(statement)
    finally:
        await conn.close()


def pytest_configure(config: pytest.Config) -> None:
    """Migrate one template database; each worker then copies it."""
    if hasattr(config, "workerinput") or config.option.collectonly:
        return
    asyncio.run(_admin(f"DROP DATABASE IF EXISTS {TEMPLATE} WITH (FORCE)"))
    asyncio.run(_admin(f"CREATE DATABASE {TEMPLATE}"))
    subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        check=True,
        env={**os.environ, "APP_DB_NAME": TEMPLATE},
    )
    asyncio.run(provision(make_settings(TEMPLATE)))


@pytest.fixture(scope="session")
async def settings() -> AsyncIterator[Settings]:
    name = f"support_test_{WORKER}"
    await _admin(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")
    await _admin(f"CREATE DATABASE {name} TEMPLATE {TEMPLATE}")
    yield make_settings(name)
    await _admin(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")


class SimulatorTransport(httpx.ASGITransport):
    """Calls the simulator without a network, and turns its timeout fault into a real one."""

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        response = await super().handle_async_request(request)
        if "x-simulated-timeout" in response.headers:
            raise httpx.ReadTimeout("simulated", request=request)
        return response


@pytest.fixture(scope="session")
def simulator() -> FastAPI:
    os.environ["SIM_TIMEOUT_S"] = "0"
    return create_simulator("dev-simulator-key")


@pytest.fixture(scope="session")
def enterprise(simulator: FastAPI, settings: Settings) -> Enterprise:
    return build_enterprise(settings, SimulatorTransport(app=simulator))


@pytest.fixture(scope="session")
async def app(settings: Settings, enterprise: Enterprise) -> AsyncIterator[FastAPI]:
    application = create_app(settings, enterprise)
    async with application.router.lifespan_context(application):
        await application.state.container.redis.flushdb()
        application.state.container.limiter.enabled = False
        yield application


@pytest.fixture
def container(app: FastAPI) -> Container:
    c: Container = app.state.container
    return c


@pytest.fixture(scope="session")
async def worker_container(
    app: FastAPI, settings: Settings, enterprise: Enterprise
) -> AsyncIterator[Container]:
    database = worker_database(settings)
    container = build_container(settings, database, enterprise)
    await container.storage.ensure_bucket()  # type: ignore[attr-defined]
    yield container
    await database.close()
    await container.platform_database.close()
    await container.redis.aclose()


@pytest.fixture(scope="session")
def worker(worker_container: Container) -> Runner:
    return build_runner(worker_container)


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(
        transport=transport, base_url="https://test/api/v1", headers={"Origin": ORIGIN}
    ) as c:
        yield c


@dataclass
class User:
    id: str
    email: str
    role: str
    headers: dict[str, str]


@dataclass
class Org:
    slug: str
    id: str
    workspace: str
    admin: User
    manager: User
    agent: User
    customer: User

    def user(self, role: str) -> User:
        user: User = getattr(self, role)
        return user


async def login(client: httpx.AsyncClient, slug: str, email: str, password: str = PASSWORD) -> User:
    r = await client.post(
        "/auth/login", json={"tenant_slug": slug, "email": email, "password": password}
    )
    assert r.status_code == 200, r.text
    headers = {"Authorization": f"Bearer {r.json()['access_token']}"}
    me = (await client.get("/me", headers=headers)).json()
    return User(me["id"], me["email"], me["role"], headers)


async def outbox_token(client: httpx.AsyncClient, email: str) -> str:
    items: list[dict[str, Any]] = (await client.get("/dev/outbox")).json()["items"]
    return next(i["token"] for i in items if i["to"] == email)


async def make_org(client: httpx.AsyncClient) -> Org:
    slug = f"org-{uuid4().hex[:10]}"
    r = await client.post(
        "/auth/register",
        json={
            "organization_name": slug,
            "tenant_slug": slug,
            "email": f"admin@{slug}.example.com",
            "display_name": "Admin",
            "password": PASSWORD,
        },
    )
    assert r.status_code == 201, r.text
    admin = await login(client, slug, f"admin@{slug}.example.com")
    org = (await client.get("/organization", headers=admin.headers)).json()
    workspace = (await client.get("/workspaces", headers=admin.headers)).json()["items"][0]["id"]
    staff = {}
    for role in ("manager", "agent"):
        email = f"{role}@{slug}.example.com"
        r = await client.post(
            "/invitations",
            headers=admin.headers,
            json={"email": email, "role": role, "workspace_id": workspace},
        )
        assert r.status_code == 201, r.text
        r = await client.post(
            "/auth/accept-invite",
            json={
                "token": await outbox_token(client, email),
                "display_name": role.title(),
                "password": PASSWORD,
            },
        )
        assert r.status_code == 204, r.text
        staff[role] = await login(client, slug, email)
    customer = await make_customer(client, slug, f"customer@{slug}.example.com")
    client.cookies.clear()
    return Org(slug, org["id"], workspace, admin, staff["manager"], staff["agent"], customer)


async def make_customer(client: httpx.AsyncClient, slug: str, email: str) -> User:
    r = await client.post(
        "/auth/customer-signup",
        json={
            "tenant_slug": slug,
            "email": email,
            "display_name": "Casey Customer",
            "password": PASSWORD,
        },
    )
    assert r.status_code == 202, r.text
    r = await client.post(
        "/auth/verify-email",
        json={"token": await outbox_token(client, email), "password": PASSWORD},
    )
    assert r.status_code == 204, r.text
    return await login(client, slug, email)


@pytest.fixture(scope="session")
async def orgs(app: FastAPI) -> tuple[Org, Org]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="https://test/api/v1", headers={"Origin": ORIGIN}
    ) as c:
        return await make_org(c), await make_org(c)


@pytest.fixture
def org(orgs: tuple[Org, Org]) -> Org:
    return orgs[0]


@pytest.fixture
def other(orgs: tuple[Org, Org]) -> Org:
    return orgs[1]


@dataclass
class Shop:
    """An organization with the Northwind documents, and customers known to the simulator."""

    org: Org
    jordan: User  # late, on-time, delivered and processing orders
    jane: User
    sam: User  # priority tier

    @property
    def slug(self) -> str:
        return self.org.slug


ROOT = Path(__file__).parents[2]


async def make_shop(
    client: httpx.AsyncClient, simulator: FastAPI, worker: Runner, files: list[str] | None = None
) -> Shop:
    org = await make_org(client)
    data = json.loads((ROOT / "backend/simulator/data/northwind.json").read_text("utf8"))
    for customer in data["customers"]:
        customer["email"] = customer["email"].replace("@", f"@{org.slug}.")
    simulator.state.store.load(org.slug, data)
    people = [
        await make_customer(client, org.slug, f"{n}@{org.slug}.example.com")
        for n in ("jordan", "jane", "sam")
    ]
    for doc in json.loads((ROOT / "demo/documents.json").read_text("utf8"))["northwind"]:
        if files is not None and doc["file"] not in files:
            continue
        r = await client.post(
            "/documents",
            headers=org.manager.headers,
            files={"file": (doc["file"], (ROOT / "demo/northwind" / doc["file"]).read_bytes())},
            data={"workspace_id": org.workspace, "title": doc["title"],
                  "category": doc["category"], "visibility": doc["visibility"]},
        )  # fmt: skip
        assert r.status_code == 202, r.text

    async def in_process(kind: str, data: bytes) -> list[parsing.Block]:
        return parsing.parse(kind, data)

    # One process per file is slow, and test_parsing and test_knowledge already cover it.
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("app.modules.knowledge.service.parse_isolated", in_process)
        await worker.drain()
    client.cookies.clear()
    return Shop(org, *people)


@pytest.fixture(scope="session")
async def shop(app: FastAPI, simulator: FastAPI, worker: Runner) -> Shop:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="https://test/api/v1", headers={"Origin": ORIGIN}
    ) as c:
        return await make_shop(c, simulator, worker)


@pytest.fixture(autouse=True)
def no_leftover_faults(request: pytest.FixtureRequest) -> Iterator[None]:
    yield
    if "worker_container" in request.fixturenames:
        container = request.getfixturevalue("worker_container")
        request.getfixturevalue("simulator").state.store.faults.clear()
        for system in (container.enterprise.crm, container.enterprise.orders,
                       container.enterprise.ticketing):  # fmt: skip
            system.breaker.failures = 0


@dataclass
class Chat:
    """A customer's conversation, with the worker run after every message."""

    client: httpx.AsyncClient
    worker: Runner
    user: User
    id: str = ""

    async def say(self, text: str, run: bool = True) -> dict[str, Any]:
        """Send a message and return the last message in the conversation."""
        path = f"/conversations/{self.id}/messages" if self.id else "/conversations"
        r = await self.client.post(path, headers=self.user.headers, json={"content": text})
        assert r.status_code == 202, r.text
        self.id = self.id or r.json()["id"]
        if run:
            await self.worker.drain()
        return (await self.messages())[-1]

    async def messages(self, headers: dict[str, str] | None = None) -> list[dict[str, Any]]:
        r = await self.client.get(
            f"/conversations/{self.id}/messages", headers=headers or self.user.headers
        )
        assert r.status_code == 200, r.text
        items: list[dict[str, Any]] = r.json()["items"]
        return items

    async def detail(self, staff: User) -> dict[str, Any]:
        r = await self.client.get(f"/conversations/{self.id}", headers=staff.headers)
        body: dict[str, Any] = r.json()
        return body

    async def trace(self, staff: User) -> list[dict[str, Any]]:
        r = await self.client.get(f"/conversations/{self.id}/trace", headers=staff.headers)
        turns: list[dict[str, Any]] = r.json()["turns"]
        return turns

    async def tools(self, staff: User) -> list[dict[str, Any]]:
        return [t for turn in await self.trace(staff) for t in turn["tool_calls"]]
