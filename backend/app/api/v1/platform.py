"""Platform administration: separate accounts, token audience and database role."""

from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Request

from app.api.deps import App, ClientIp, bearer_claims
from app.api.v1.auth import LoginIn, Strict, TokenOut
from app.core.errors import AppError, not_found, unauthenticated
from app.core.security import create_access_token, verify_password
from app.modules.audit import service as audit

router = APIRouter(prefix="/platform")
AUDIENCE = "platform"


class PlatformLogin(Strict):
    email: str = LoginIn.model_fields["email"]  # type: ignore[assignment]
    password: str = LoginIn.model_fields["password"]  # type: ignore[assignment]


class TenantPatch(Strict):
    status: Literal["active", "suspended"]


async def platform_admin(request: Request, app: App) -> UUID:
    claims = bearer_claims(request, app.settings, AUDIENCE)
    async with app.platform_database.global_tx() as db:
        found = await db.val(
            "SELECT id FROM platform_admins WHERE id = CAST(:i AS uuid) AND is_active",
            i=claims["sub"],
        )
    if found is None:
        raise unauthenticated()
    return UUID(str(found))


platform_admin.permission = "platform"  # type: ignore[attr-defined]
PlatformAdmin = Annotated[UUID, Depends(platform_admin)]


@router.post("/auth/login")
async def login(body: PlatformLogin, app: App, ip: ClientIp) -> TokenOut:
    await app.limiter.hit("platform-login", ip, 5, 60)
    async with app.platform_database.global_tx() as db:
        admin = await db.one(
            "SELECT * FROM platform_admins WHERE email = CAST(:e AS citext) AND is_active",
            e=body.email.lower(),
        )
    if not await verify_password(admin["password_hash"] if admin else None, body.password):
        raise AppError(401, "invalid_credentials", "Email or password is incorrect")
    assert admin is not None  # noqa: S101
    token, ttl = create_access_token(app.settings, admin["id"], AUDIENCE)
    return TokenOut(access_token=token, expires_in=ttl)


@router.get("/tenants")
async def tenants(_: PlatformAdmin, app: App) -> dict[str, Any]:
    async with app.platform_database.global_tx() as db:
        rows = await db.all(
            "SELECT id, slug, name, status, created_at FROM tenants ORDER BY created_at DESC"
        )
    return {"items": rows}


@router.patch("/tenants/{tenant_id}")
async def patch_tenant(
    tenant_id: UUID, body: TenantPatch, admin: PlatformAdmin, app: App
) -> dict[str, Any]:
    async with app.platform_database.global_tx() as db:
        row = await db.one(
            "UPDATE tenants SET status = :s WHERE id = :t RETURNING id, slug, name, status",
            s=body.status,
            t=tenant_id,
        )
        if row is None:
            raise not_found("Tenant")
        await audit.record(
            db,
            "tenant.status_changed",
            "tenant",
            tenant_id,
            actor_type="platform_admin",
            actor_id=admin,
            tenant_id=tenant_id,
            status=body.status,
        )
    return row


@router.get("/jobs")
async def jobs(_: PlatformAdmin, app: App) -> dict[str, Any]:
    async with app.platform_database.global_tx() as db:
        depth = await db.all(
            """SELECT kind, status, count(*) AS count, min(created_at) AS oldest
               FROM jobs WHERE status <> 'done' GROUP BY kind, status ORDER BY kind, status"""
        )
        dead = await db.all(
            """SELECT id, tenant_id, kind, attempts, created_at FROM jobs
               WHERE status = 'dead' ORDER BY created_at DESC LIMIT 100"""
        )
    return {"depth": depth, "dead": dead}
