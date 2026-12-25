from typing import Any
from uuid import UUID

from app.core.db import Db, Row
from app.core.errors import conflict, not_found
from app.modules.audit import service as audit
from app.modules.identity.service import Principal

# Shared condition: administrators see all workspaces, other staff only their own.
# Use with the parameters from `scope`.
IN_SCOPE = """(CAST(:scope_all AS boolean) OR {column} IN
  (SELECT m.workspace_id FROM workspace_members m WHERE m.user_id = :scope_user))"""


def scope(principal: Principal) -> dict[str, Any]:
    return {"scope_all": principal.role == "admin", "scope_user": principal.user_id}


async def set_tool(db: Db, by: Principal, name: str, enabled: bool) -> list[str]:
    disabled: list[str] = await db.val(
        """UPDATE tenant_settings SET disabled_tools = CASE WHEN CAST(:on AS boolean)
             THEN array_remove(disabled_tools, :n)
             ELSE array_append(array_remove(disabled_tools, :n), :n) END
           RETURNING disabled_tools""",
        on=enabled,
        n=name,
    )
    await audit.record(
        db, "organization.tool_changed", "tool", name, actor_id=by.user_id,
        tool=name, enabled=enabled,
    )  # fmt: skip
    return disabled


async def require_workspace(db: Db, principal: Principal, workspace_id: UUID) -> Row:
    row = await db.one(
        f"SELECT * FROM workspaces WHERE id = :w AND {IN_SCOPE.format(column='id')}",  # noqa: S608
        w=workspace_id,
        **scope(principal),
    )
    if row is None:
        raise not_found("Workspace")
    return row


async def list_workspaces(db: Db, principal: Principal) -> list[Row]:
    return await db.all(
        f"""SELECT id, name, created_at FROM workspaces
            WHERE {IN_SCOPE.format(column="id")} ORDER BY created_at""",  # noqa: S608
        **scope(principal),
    )


async def create_workspace(db: Db, by: Principal, name: str) -> Row:
    if await db.one("SELECT 1 FROM workspaces WHERE name = :n", n=name):
        raise conflict("workspace_exists", "A workspace with this name already exists")
    row = await db.insert("workspaces", name=name)
    await audit.record(db, "workspace.created", "workspace", row["id"], actor_id=by.user_id)
    return row


async def rename_workspace(db: Db, by: Principal, workspace_id: UUID, name: str) -> Row:
    if await db.one(
        "SELECT 1 FROM workspaces WHERE name = :n AND id <> :w", n=name, w=workspace_id
    ):
        raise conflict("workspace_exists", "A workspace with this name already exists")
    row = await db.one(
        "UPDATE workspaces SET name = :n WHERE id = :w RETURNING *", n=name, w=workspace_id
    )
    if row is None:
        raise not_found("Workspace")
    await audit.record(db, "workspace.renamed", "workspace", workspace_id, actor_id=by.user_id)
    return row


async def set_member(
    db: Db, by: Principal, workspace_id: UUID, user_id: UUID, member: bool
) -> None:
    exists = await db.one(
        """SELECT 1 FROM workspaces w, users u
           WHERE w.id = :w AND u.id = :u AND u.role <> 'customer'""",
        w=workspace_id,
        u=user_id,
    )
    if not exists:
        raise not_found("Workspace or user")
    if member:
        await db.run(
            """INSERT INTO workspace_members (tenant_id, workspace_id, user_id)
               VALUES (:t, :w, :u) ON CONFLICT DO NOTHING""",
            t=db.tenant_id,
            w=workspace_id,
            u=user_id,
        )
    else:
        await db.run(
            "DELETE FROM workspace_members WHERE workspace_id = :w AND user_id = :u",
            w=workspace_id,
            u=user_id,
        )
    await audit.record(
        db,
        "workspace.member_added" if member else "workspace.member_removed",
        "workspace",
        workspace_id,
        actor_id=by.user_id,
        user_id=user_id,
    )


async def get_settings(db: Db) -> Row:
    row = await db.one(
        """SELECT t.id, t.slug, t.name, s.disabled_tools, s.agent_refund_limit_minor,
                  s.daily_token_budget, s.retention_days
           FROM tenants t JOIN tenant_settings s ON s.tenant_id = t.id WHERE t.id = :t""",
        t=db.tenant_id,
    )
    assert row is not None  # noqa: S101
    return row


async def update_settings(db: Db, by: Principal, changes: dict[str, Any]) -> Row:
    before = await get_settings(db)
    merged = {
        k: changes.get(k, before[k])
        for k in ("agent_refund_limit_minor", "daily_token_budget", "retention_days")
    }
    await db.run(
        """UPDATE tenant_settings SET agent_refund_limit_minor = :agent_refund_limit_minor,
             daily_token_budget = :daily_token_budget, retention_days = :retention_days,
             updated_at = now()""",
        **merged,
    )
    changed = {k: {"from": before[k], "to": v} for k, v in merged.items() if before[k] != v}
    await audit.record(
        db, "organization.updated", "tenant", db.tenant_id, actor_id=by.user_id, changes=changed
    )
    return await get_settings(db)
