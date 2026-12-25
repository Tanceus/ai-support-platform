import asyncio

import httpx
import pytest

from app.api.deps import Container
from app.cli import create_platform_admin
from app.core.config import DEV_SECRET, Settings
from tests.conftest import ORIGIN, PASSWORD, Org, login, make_customer, make_org, outbox_token


async def test_login_failures_look_identical(client: httpx.AsyncClient, org: Org) -> None:
    attempts = [
        (org.slug, org.admin.email, "wrong-password-1"),
        (org.slug, "nobody@example.com", PASSWORD),
        ("no-such-org", org.admin.email, PASSWORD),
    ]
    bodies = []
    for slug, email, password in attempts:
        r = await client.post(
            "/auth/login", json={"tenant_slug": slug, "email": email, "password": password}
        )
        assert r.status_code == 401
        bodies.append({k: v for k, v in r.json().items() if k != "request_id"})
    assert bodies[0] == bodies[1] == bodies[2]


async def test_refresh_rotates_and_reuse_revokes_family(
    client: httpx.AsyncClient, org: Org
) -> None:
    user = await login(client, org.slug, org.agent.email)
    first = client.cookies["refresh_token"]
    r = await client.post("/auth/refresh")
    assert r.status_code == 200
    second = client.cookies["refresh_token"]
    assert second != first
    client.cookies.clear()
    stolen = await client.post("/auth/refresh", headers={"Cookie": f"refresh_token={first}"})
    assert stolen.status_code == 401
    legit = await client.post("/auth/refresh", headers={"Cookie": f"refresh_token={second}"})
    assert legit.status_code == 401
    # The access token stops working at once, not after it expires.
    assert (await client.get("/me", headers=user.headers)).status_code == 401


async def test_concurrent_refresh_has_one_winner(client: httpx.AsyncClient, org: Org) -> None:
    await login(client, org.slug, org.agent.email)
    cookie = {"Cookie": f"refresh_token={client.cookies['refresh_token']}"}
    client.cookies.clear()
    results = await asyncio.gather(
        *(client.post("/auth/refresh", headers=cookie) for _ in range(4))
    )
    assert sorted(r.status_code for r in results) == [200, 401, 401, 401]


async def test_refresh_requires_known_origin(client: httpx.AsyncClient, org: Org) -> None:
    await login(client, org.slug, org.agent.email)
    r = await client.post("/auth/refresh", headers={"Origin": "https://evil.example"})
    assert r.status_code == 403


async def test_refresh_cookie_flags(client: httpx.AsyncClient, org: Org) -> None:
    r = await client.post(
        "/auth/login",
        json={"tenant_slug": org.slug, "email": org.agent.email, "password": PASSWORD},
    )
    cookie = r.headers["set-cookie"].lower()
    for flag in ("httponly", "secure", "samesite=strict", "path=/api/v1/auth"):
        assert flag in cookie


async def test_logout_and_session_revocation(client: httpx.AsyncClient, org: Org) -> None:
    user = await login(client, org.slug, org.manager.email)
    sessions = (await client.get("/me/sessions", headers=user.headers)).json()["items"]
    current = next(s for s in sessions if s["current"])
    r = await client.delete(f"/me/sessions/{current['id']}", headers=user.headers)
    assert r.status_code == 204
    assert (await client.get("/me", headers=user.headers)).status_code == 401
    user = await login(client, org.slug, org.manager.email)
    assert (await client.post("/auth/logout")).status_code == 204
    assert (await client.get("/me", headers=user.headers)).status_code == 401


async def test_deactivation_takes_effect_immediately(client: httpx.AsyncClient) -> None:
    org = await make_org(client)
    r = await client.patch(
        f"/users/{org.agent.id}", headers=org.admin.headers, json={"is_active": False}
    )
    assert r.status_code == 200
    assert (await client.get("/me", headers=org.agent.headers)).status_code == 401


async def test_last_admin_is_protected(client: httpx.AsyncClient) -> None:
    org = await make_org(client)
    for change in ({"is_active": False}, {"role": "agent"}):
        r = await client.patch(f"/users/{org.admin.id}", headers=org.admin.headers, json=change)
        assert (r.status_code, r.json()["code"]) == (409, "last_admin")


async def test_two_admins_cannot_demote_each_other(client: httpx.AsyncClient) -> None:
    org = await make_org(client)
    r = await client.patch(
        f"/users/{org.manager.id}", headers=org.admin.headers, json={"role": "admin"}
    )
    assert r.status_code == 200
    a, b = await asyncio.gather(
        client.patch(f"/users/{org.manager.id}", headers=org.admin.headers, json={"role": "agent"}),
        client.patch(f"/users/{org.admin.id}", headers=org.manager.headers, json={"role": "agent"}),
    )
    assert 200 in (a.status_code, b.status_code)
    assert a.status_code != b.status_code


async def test_customer_and_staff_roles_do_not_convert(client: httpx.AsyncClient, org: Org) -> None:
    r = await client.patch(
        f"/users/{org.customer.id}", headers=org.admin.headers, json={"role": "admin"}
    )
    assert r.status_code == 422


async def test_signup_gives_no_hint_and_needs_verification(
    client: httpx.AsyncClient, org: Org
) -> None:
    body = {"tenant_slug": org.slug, "display_name": "X", "password": PASSWORD}
    known = await client.post("/auth/customer-signup", json={**body, "email": org.customer.email})
    fresh = await client.post("/auth/customer-signup", json={**body, "email": "new1@example.com"})
    assert (known.status_code, known.json()) == (fresh.status_code, fresh.json())
    r = await client.post(
        "/auth/login",
        json={"tenant_slug": org.slug, "email": "new1@example.com", "password": PASSWORD},
    )
    assert r.status_code == 401


async def test_attacker_cannot_preregister_a_victims_address(
    client: httpx.AsyncClient, org: Org
) -> None:
    """T-27: the victim clicks the link, but does not know the attacker's password."""
    email = "victim@example.com"
    await client.post(
        "/auth/customer-signup",
        json={
            "tenant_slug": org.slug, "email": email, "display_name": "A",
            "password": "attacker-password-1",
        },
    )  # fmt: skip
    token = await outbox_token(client, email)
    r = await client.post("/auth/verify-email", json={"token": token, "password": PASSWORD})
    assert r.status_code == 422
    # The victim's own signup replaces the attacker's password and link.
    await make_customer(client, org.slug, email)
    r = await client.post(
        "/auth/verify-email", json={"token": token, "password": "attacker-password-1"}
    )
    assert r.status_code == 422


async def test_login_is_rate_limited(client: httpx.AsyncClient, container: Container) -> None:
    container.limiter.enabled = True
    try:
        body = {"tenant_slug": "limited", "email": "a@example.com", "password": "x"}
        codes = [(await client.post("/auth/login", json=body)).status_code for _ in range(7)]
    finally:
        container.limiter.enabled = False
    assert codes[0] == 401
    assert codes[-1] == 429


async def test_validation_errors_never_echo_input(client: httpx.AsyncClient) -> None:
    r = await client.post("/auth/login", json={"tenant_slug": "x", "password": "my-secret-value"})
    assert r.status_code == 422
    assert "my-secret-value" not in r.text


async def test_platform_admin_is_separate(
    client: httpx.AsyncClient, settings: Settings, org: Org
) -> None:
    await create_platform_admin(settings, "root@example.com", PASSWORD)
    r = await client.post(
        "/platform/auth/login", json={"email": "root@example.com", "password": PASSWORD}
    )
    platform = {"Authorization": f"Bearer {r.json()['access_token']}"}
    assert (await client.get("/platform/tenants", headers=platform)).status_code == 200
    # Neither token works on the other side.
    for path in ("/me", "/users", "/audit", "/organization"):
        assert (await client.get(path, headers=platform)).status_code == 401
    assert (await client.get("/platform/tenants", headers=org.admin.headers)).status_code == 401


async def test_suspension_locks_out_the_tenant(
    client: httpx.AsyncClient, settings: Settings
) -> None:
    org = await make_org(client)
    await create_platform_admin(settings, "root2@example.com", PASSWORD)
    r = await client.post(
        "/platform/auth/login", json={"email": "root2@example.com", "password": PASSWORD}
    )
    platform = {"Authorization": f"Bearer {r.json()['access_token']}"}
    path = f"/platform/tenants/{org.id}"
    r = await client.patch(path, headers=platform, json={"status": "suspended"})
    assert r.status_code == 200, r.text
    assert (await client.get("/me", headers=org.admin.headers)).status_code == 401
    await client.patch(path, headers=platform, json={"status": "active"})
    audit = (await client.get("/audit", headers=org.admin.headers)).json()["items"]
    assert audit[0]["actor_type"] == "platform_admin"


def test_production_refuses_development_secrets() -> None:
    with pytest.raises(ValueError, match="strong database passwords"):
        Settings(environment="production")
    strong = {
        f"db_{r}_password": "a-long-random-value-123"
        for r in ("owner", "app", "worker", "platform")
    }
    with pytest.raises(ValueError, match="APP_JWT_KEYS"):
        Settings(environment="production", jwt_keys=f"k:{DEV_SECRET}", **strong)  # type: ignore[arg-type]


def test_origin_constant_is_allowed() -> None:
    assert ORIGIN in Settings().allowed_origins
