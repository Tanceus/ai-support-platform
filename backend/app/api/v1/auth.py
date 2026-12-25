from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Request, Response
from pydantic import AfterValidator, BaseModel, ConfigDict, EmailStr, Field

from app.api.deps import App, ClientIp, Ctx, require
from app.core.errors import AppError, not_found, unauthenticated
from app.core.permissions import Perm
from app.modules.audit import service as audit
from app.modules.identity.service import Tokens, check_password_strength
from app.modules.tenancy import service as tenancy

router = APIRouter()
COOKIE = "refresh_token"
COOKIE_PATH = "/api/v1/auth"

NewPassword = Annotated[str, Field(max_length=128), AfterValidator(check_password_strength)]
Name = Annotated[str, Field(min_length=1, max_length=100)]
Slug = Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9-]{1,48}[a-z0-9]$")]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class RegisterIn(Strict):
    organization_name: Name
    tenant_slug: Slug
    email: EmailStr
    display_name: Name
    password: NewPassword


class LoginIn(Strict):
    tenant_slug: str = Field(max_length=50)
    email: str = Field(max_length=254)
    password: str = Field(max_length=128)


class SignupIn(Strict):
    tenant_slug: Slug
    email: EmailStr
    display_name: Name
    password: NewPassword


class VerifyIn(Strict):
    token: str = Field(max_length=200)
    password: str = Field(max_length=128)


class AcceptIn(Strict):
    token: str = Field(max_length=200)
    display_name: Name
    password: NewPassword


class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"  # noqa: S105
    expires_in: int


def _respond(response: Response, app: App, tokens: Tokens) -> TokenOut:
    response.set_cookie(
        COOKIE,
        tokens.refresh,
        max_age=app.settings.refresh_token_days * 86_400,
        path=COOKIE_PATH,
        httponly=True,
        secure=app.settings.cookie_secure,
        samesite="strict",
    )
    response.headers["Cache-Control"] = "no-store"
    return TokenOut(access_token=tokens.access, expires_in=tokens.expires_in)


@router.post("/auth/register", status_code=201)
async def register(
    body: RegisterIn, request: Request, response: Response, app: App, ip: ClientIp
) -> TokenOut:
    await app.limiter.hit("register", ip, 5, 3600)
    tokens = await app.identity.register(
        body.tenant_slug,
        body.organization_name,
        body.email,
        body.display_name,
        body.password,
        request.headers.get("user-agent"),
    )
    return _respond(response, app, tokens)


@router.post("/auth/login")
async def login(
    body: LoginIn, request: Request, response: Response, app: App, ip: ClientIp
) -> TokenOut:
    await app.limiter.hit("login-ip", ip, 20, 60)
    await app.limiter.hit("login", f"{body.tenant_slug.lower()}:{body.email.lower()}", 5, 60)
    tokens = await app.identity.login(
        body.tenant_slug, body.email, body.password, request.headers.get("user-agent")
    )
    return _respond(response, app, tokens)


@router.post("/auth/refresh")
async def refresh(request: Request, response: Response, app: App) -> TokenOut:
    if request.headers.get("origin") not in app.settings.allowed_origins:
        raise AppError(403, "bad_origin", "This request came from an unexpected site")
    token = request.cookies.get(COOKIE)
    if not token:
        raise unauthenticated()
    tokens = await app.identity.refresh(token, request.headers.get("user-agent"))
    return _respond(response, app, tokens)


@router.post("/auth/logout", status_code=204)
async def logout(request: Request, response: Response, app: App) -> None:
    if token := request.cookies.get(COOKIE):
        await app.identity.logout(token)
    response.delete_cookie(COOKIE, path=COOKIE_PATH)


@router.post("/auth/customer-signup", status_code=202)
async def customer_signup(body: SignupIn, app: App, ip: ClientIp) -> dict[str, str]:
    await app.limiter.hit("signup", ip, 5, 3600)
    await app.identity.customer_signup(
        body.tenant_slug, body.email, body.display_name, body.password
    )
    return {"message": "If the address can be used, a verification email is on its way."}


@router.post("/auth/verify-email", status_code=204)
async def verify_email(body: VerifyIn, app: App, ip: ClientIp) -> None:
    await app.limiter.hit("verify", ip, 20, 3600)
    await app.identity.verify_email(body.token, body.password)


@router.post("/auth/accept-invite", status_code=204)
async def accept_invite(body: AcceptIn, app: App, ip: ClientIp) -> None:
    await app.limiter.hit("verify", ip, 20, 3600)
    await app.identity.accept_invite(body.token, body.display_name, body.password)


@router.get("/me")
async def me(ctx: Annotated[Ctx, require(Perm.ACCOUNT)]) -> dict[str, Any]:
    p = ctx.principal
    user = await ctx.db.one(
        """SELECT u.email, t.name AS organization, t.slug FROM users u
           JOIN tenants t ON t.id = u.tenant_id WHERE u.id = :u""",
        u=p.user_id,
    )
    assert user is not None  # noqa: S101
    return {
        "id": p.user_id,
        "email": user["email"],
        "display_name": p.display_name,
        "role": p.role,
        "permissions": sorted(p.permissions),
        "organization": {"name": user["organization"], "slug": user["slug"]},
        "workspaces": await tenancy.list_workspaces(ctx.db, p) if p.is_staff else [],
    }


@router.get("/me/sessions")
async def sessions(ctx: Annotated[Ctx, require(Perm.ACCOUNT)]) -> dict[str, Any]:
    rows = await ctx.db.all(
        """SELECT family_id AS id, min(created_at) AS started_at, max(created_at) AS last_used_at,
                  (array_agg(user_agent ORDER BY created_at DESC))[1] AS user_agent
           FROM sessions WHERE user_id = :u GROUP BY family_id
           HAVING bool_and(revoked_at IS NULL) AND max(expires_at) > now()
           ORDER BY max(created_at) DESC""",
        u=ctx.principal.user_id,
    )
    for row in rows:
        row["current"] = row["id"] == ctx.principal.session_family
    return {"items": rows}


@router.delete("/me/sessions/{session_id}", status_code=204)
async def revoke_session(session_id: UUID, ctx: Annotated[Ctx, require(Perm.ACCOUNT)]) -> None:
    owned = await ctx.db.one(
        "SELECT 1 FROM sessions WHERE family_id = :f AND user_id = :u",
        f=session_id,
        u=ctx.principal.user_id,
    )
    if not owned:
        raise not_found("Session")
    await ctx.app.identity.revoke_family(ctx.db, session_id)
    await audit.record(
        ctx.db, "auth.session_revoked", "session", session_id, actor_id=ctx.principal.user_id
    )
