import asyncio
import re
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI
from fastapi.routing import iter_route_contexts
from sqlalchemy.exc import DBAPIError

from app.api.deps import Container
from app.core.config import Settings
from app.core.db import Database, app_database
from app.core.permissions import ROLE_PERMISSIONS
from tests.conftest import Org

PUBLIC = {
    "/health", "/ready", "/metrics",
    "/api/v1/auth/register", "/api/v1/auth/login", "/api/v1/auth/refresh", "/api/v1/auth/logout",
    "/api/v1/auth/customer-signup", "/api/v1/auth/verify-email", "/api/v1/auth/accept-invite",
    "/api/v1/platform/auth/login", "/api/v1/dev/outbox",
}  # fmt: skip


def all_routes(app: FastAPI) -> list[Any]:
    """Every API route with its full path, including those in nested routers."""
    return [
        r
        for r in iter_route_contexts(app.routes)
        if getattr(r, "dependant", None) is not None and getattr(r, "methods", None)
    ]


def permission_of(route: Any) -> Any:
    def walk(dep: Any) -> Any:
        value = getattr(dep.call, "permission", None)
        return value or next((v for d in dep.dependencies if (v := walk(d))), None)

    return walk(route.dependant)


def test_every_route_declares_a_permission(app: FastAPI) -> None:
    paths = app.openapi()["paths"]
    routes = all_routes(app)
    declared = {r.path: permission_of(r) for r in routes}
    assert len(routes) >= sum(len(v) for v in paths.values())
    undeclared = {r.path for r in routes if permission_of(r) is None and r.path not in PUBLIC}
    assert undeclared == set()
    assert declared


async def test_role_matrix(client: httpx.AsyncClient, app: FastAPI, org: Org) -> None:
    """T-16: call every route as every role. Forbidden exactly when the role lacks permission."""
    checked = 0
    for route in all_routes(app):
        perm = permission_of(route)
        if perm is None or perm == "platform":
            continue
        path = route.path.removeprefix("/api/v1")
        path = re.sub(r"\{\w+\}", lambda _: str(uuid4()), path)
        for role in ROLE_PERMISSIONS:
            if perm in ROLE_PERMISSIONS[role]:
                continue
            for method in route.methods:
                # A valid body is not needed: permission is checked with or before the body.
                r = await client.request(method, path, headers=org.user(role).headers, json={})
                assert r.status_code in (403, 422), (role, method, path, r.status_code)
                if method == "GET":
                    assert r.status_code == 403
                checked += 1
    assert checked > 20


async def test_rows_of_another_tenant_are_invisible(
    client: httpx.AsyncClient, org: Org, other: Org
) -> None:
    h = org.admin.headers
    users = (await client.get("/users?limit=100", headers=h)).json()["items"]
    assert {u["id"] for u in users} == {org.admin.id, org.manager.id, org.agent.id}
    calls = [
        client.patch(f"/users/{other.agent.id}", headers=h, json={"is_active": False}),
        client.patch(f"/workspaces/{other.workspace}", headers=h, json={"name": "mine"}),
        client.put(f"/workspaces/{other.workspace}/members/{org.agent.id}", headers=h),
        client.put(f"/workspaces/{org.workspace}/members/{other.agent.id}", headers=h),
        client.post(
            "/invitations",
            headers=h,
            json={"email": "z@example.com", "role": "agent", "workspace_id": other.workspace},
        ),
    ]
    assert [r.status_code for r in await asyncio.gather(*calls)] == [404] * 5
    audit = (await client.get("/audit?limit=100", headers=h)).json()["items"]
    assert other.id not in {a["resource_id"] for a in audit}


async def test_no_tenant_means_no_rows(container: Container) -> None:
    async with container.database.global_tx() as db:
        tables = await db.all(
            """SELECT table_name AS t FROM information_schema.columns
               WHERE table_schema = 'public' AND column_name = 'tenant_id'"""
        )
        assert len(tables) >= 27
        for row in tables:
            assert await db.val(f"SELECT count(*) FROM {row['t']}") == 0


async def test_every_tenant_table_forces_row_security(container: Container) -> None:
    async with container.database.global_tx() as db:
        missing = await db.all(
            """SELECT c.relname FROM pg_class c JOIN pg_attribute a ON a.attrelid = c.oid
               WHERE c.relkind = 'r' AND c.relnamespace = 'public'::regnamespace
                 AND a.attname = 'tenant_id' AND NOT (c.relrowsecurity AND c.relforcerowsecurity)"""
        )
        assert missing == []


async def test_context_does_not_survive_in_the_pool(
    settings: Settings, org: Org, other: Org
) -> None:
    """T-02: many interleaved transactions over a very small pool."""
    database: Database = app_database(settings.model_copy(update={"db_pool_size": 1}))

    async def visible(tenant: str) -> bool:
        async with database.tenant_tx(UUID(tenant)) as db:
            await asyncio.sleep(0)
            rows = await db.all("SELECT DISTINCT tenant_id FROM users")
            return [str(r["tenant_id"]) for r in rows] == [tenant]

    try:
        results = await asyncio.gather(*(visible((org, other)[i % 2].id) for i in range(40)))
        assert all(results)
        async with database.global_tx() as db:
            assert await db.val("SELECT count(*) FROM users") == 0
    finally:
        await database.close()


async def test_database_blocks_cross_tenant_writes(
    container: Container, org: Org, other: Org
) -> None:
    async with container.database.tenant_tx(UUID(org.id)) as db:
        changed = await db.run(
            "UPDATE users SET display_name = 'x' WHERE id = CAST(:i AS uuid)", i=other.admin.id
        )
        assert changed == 0
    with pytest.raises(DBAPIError, match="row-level security"):
        async with container.database.tenant_tx(UUID(org.id)) as db:
            await db.insert("workspaces", tenant_id=UUID(other.id), name="x")
    with pytest.raises(DBAPIError, match="foreign key"):
        async with container.database.tenant_tx(UUID(org.id)) as db:
            await db.insert(
                "workspace_members", workspace_id=UUID(org.workspace), user_id=UUID(other.agent.id)
            )


async def test_audit_is_append_only(container: Container, org: Org) -> None:
    for sql in ("UPDATE audit_log SET action = 'x'", "DELETE FROM audit_log"):
        with pytest.raises(DBAPIError, match="permission denied"):
            async with container.database.tenant_tx(UUID(org.id)) as db:
                await db.run(sql)


async def test_platform_role_cannot_read_content(container: Container) -> None:
    for table in ("users", "messages", "conversations", "audit_log", "documents"):
        with pytest.raises(DBAPIError, match="permission denied"):
            async with container.platform_database.global_tx() as db:
                await db.all(f"SELECT * FROM {table}")


async def test_pagination_covers_everything_once(client: httpx.AsyncClient, org: Org) -> None:
    seen: list[int] = []
    cursor = ""
    while True:
        r = (await client.get(f"/audit?limit=3{cursor}", headers=org.admin.headers)).json()
        seen += [a["id"] for a in r["items"]]
        if not r["next_cursor"]:
            break
        cursor = f"&cursor={r['next_cursor']}"
    assert len(seen) == len(set(seen)) > 3
    assert (await client.get("/audit?cursor=junk", headers=org.admin.headers)).status_code == 400


async def test_correlation_id_links_request_and_audit(client: httpx.AsyncClient, org: Org) -> None:
    cid = str(uuid4())
    r = await client.post(
        "/workspaces",
        headers={**org.admin.headers, "X-Request-ID": cid},
        json={"name": f"ws-{cid[:8]}"},
    )
    assert r.headers["x-request-id"] == cid
    found = (await client.get(f"/audit?correlation_id={cid}", headers=org.admin.headers)).json()
    assert [a["action"] for a in found["items"]] == ["workspace.created"]
