from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter
from pydantic import EmailStr, Field

from app.api.deps import Ctx, Page, require
from app.api.v1.auth import Name, Strict
from app.core.db import paginate
from app.core.errors import invalid, not_found
from app.core.permissions import Perm
from app.modules.audit import service as audit
from app.modules.tenancy import service as tenancy

router = APIRouter()
Admin = Annotated[Ctx, require(Perm.ORG_MANAGE)]
Staff = Annotated[Ctx, require(Perm.WORKSPACES_VIEW)]


class SettingsIn(Strict):
    agent_refund_limit_minor: int | None = Field(None, ge=0, le=10_000_000)
    daily_token_budget: int | None = Field(None, ge=0, le=10_000_000_000)
    retention_days: int | None = Field(None, ge=30, le=3650)


class WorkspaceIn(Strict):
    name: Name


class InviteIn(Strict):
    email: EmailStr
    role: Literal["agent", "manager", "admin"]
    workspace_id: UUID


class UserPatch(Strict):
    role: Literal["agent", "manager", "admin"] | None = None
    is_active: bool | None = None


@router.get("/organization")
async def get_organization(ctx: Admin) -> dict[str, Any]:
    return await tenancy.get_settings(ctx.db)


@router.patch("/organization")
async def patch_organization(body: SettingsIn, ctx: Admin) -> dict[str, Any]:
    changes = body.model_dump(exclude_none=True)
    return await tenancy.update_settings(ctx.db, ctx.principal, changes)


class ToolPatch(Strict):
    enabled: bool


def _tools(ctx: Ctx, disabled: list[str]) -> list[dict[str, Any]]:
    return [
        {
            "name": t.name,
            "description": t.description,
            "risk": t.risk,
            "enabled": t.always_on or t.name not in disabled,
            "always_on": t.always_on,
        }
        for t in ctx.app.turns.executor.tools.values()
    ]


@router.get("/organization/tools")
async def tools(ctx: Admin) -> dict[str, Any]:
    """What the AI may do in this organization."""
    disabled = await ctx.db.val("SELECT disabled_tools FROM tenant_settings")
    return {"items": _tools(ctx, disabled)}


@router.patch("/organization/tools/{name}")
async def patch_tool(name: str, body: ToolPatch, ctx: Admin) -> dict[str, Any]:
    tool = ctx.app.turns.executor.tools.get(name)
    if tool is None:
        raise not_found("Tool")
    if tool.always_on and not body.enabled:
        raise invalid("always_on", "Customers must always be able to reach a person")
    disabled = await tenancy.set_tool(ctx.db, ctx.principal, name, body.enabled)
    return next(t for t in _tools(ctx, disabled) if t["name"] == name)


@router.get("/workspaces")
async def workspaces(ctx: Staff) -> dict[str, Any]:
    return {"items": await tenancy.list_workspaces(ctx.db, ctx.principal)}


@router.post("/workspaces", status_code=201)
async def create_workspace(body: WorkspaceIn, ctx: Admin) -> dict[str, Any]:
    row = await tenancy.create_workspace(ctx.db, ctx.principal, body.name)
    return {"id": row["id"], "name": row["name"]}


@router.patch("/workspaces/{workspace_id}")
async def rename_workspace(workspace_id: UUID, body: WorkspaceIn, ctx: Admin) -> dict[str, Any]:
    row = await tenancy.rename_workspace(ctx.db, ctx.principal, workspace_id, body.name)
    return {"id": row["id"], "name": row["name"]}


@router.put("/workspaces/{workspace_id}/members/{user_id}", status_code=204)
async def add_member(workspace_id: UUID, user_id: UUID, ctx: Admin) -> None:
    await tenancy.set_member(ctx.db, ctx.principal, workspace_id, user_id, True)


@router.delete("/workspaces/{workspace_id}/members/{user_id}", status_code=204)
async def remove_member(workspace_id: UUID, user_id: UUID, ctx: Admin) -> None:
    await tenancy.set_member(ctx.db, ctx.principal, workspace_id, user_id, False)


@router.get("/users")
async def users(
    ctx: Admin, page: Page, kind: Literal["staff", "customer"] = "staff"
) -> dict[str, Any]:
    return await paginate(
        ctx.db,
        """SELECT u.id, u.email, u.display_name, u.role, u.is_active, u.last_login_at, u.created_at,
                  ARRAY(SELECT m.workspace_id FROM workspace_members m
                        WHERE m.user_id = u.id) AS workspace_ids
           FROM users u WHERE (u.role = 'customer') = (:kind = 'customer')""",
        page.limit,
        page.cursor,
        kind=kind,
    )


@router.patch("/users/{user_id}")
async def patch_user(user_id: UUID, body: UserPatch, ctx: Admin) -> dict[str, Any]:
    row = await ctx.app.identity.update_user(
        ctx.db, ctx.principal, user_id, body.role, body.is_active
    )
    return {k: row[k] for k in ("id", "email", "display_name", "role", "is_active")}


@router.get("/invitations")
async def invitations(ctx: Admin) -> dict[str, Any]:
    rows = await ctx.db.all(
        """SELECT id, email, role, workspace_id, expires_at, created_at FROM invitations
           WHERE accepted_at IS NULL ORDER BY created_at DESC LIMIT 100"""
    )
    return {"items": rows}


@router.post("/invitations", status_code=201)
async def invite(body: InviteIn, ctx: Admin) -> dict[str, Any]:
    row = await ctx.app.identity.invite(
        ctx.db, ctx.principal, body.email, body.role, body.workspace_id
    )
    return {k: row[k] for k in ("id", "email", "role", "workspace_id", "expires_at")}


@router.delete("/invitations/{invitation_id}", status_code=204)
async def withdraw(invitation_id: UUID, ctx: Admin) -> None:
    done = await ctx.db.run(
        "DELETE FROM invitations WHERE id = :i AND accepted_at IS NULL", i=invitation_id
    )
    if not done:
        raise not_found("Invitation")
    await audit.record(
        ctx.db,
        "user.invite_withdrawn",
        "invitation",
        invitation_id,
        actor_id=ctx.principal.user_id,
    )
