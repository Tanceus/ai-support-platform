from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter

from app.api.deps import Ctx, Page, require
from app.core.db import paginate
from app.core.permissions import Perm

router = APIRouter()


@router.get("/audit")
async def audit_log(
    ctx: Annotated[Ctx, require(Perm.AUDIT_VIEW)],
    page: Page,
    actor_id: UUID | None = None,
    actor_type: Literal["user", "ai", "system", "platform_admin"] | None = None,
    action: str | None = None,
    resource_type: str | None = None,
    resource_id: str | None = None,
    outcome: Literal["success", "denied", "failure"] | None = None,
    correlation_id: UUID | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
) -> dict[str, Any]:
    return await paginate(
        ctx.db,
        """SELECT a.id, a.occurred_at, a.correlation_id, a.actor_type, a.actor_id,
                  u.display_name AS actor_name, a.action, a.resource_type, a.resource_id,
                  a.outcome, a.detail
           FROM audit_log a LEFT JOIN users u ON u.id = a.actor_id
           WHERE (CAST(:actor_id AS uuid) IS NULL OR a.actor_id = :actor_id)
             AND (CAST(:actor_type AS text) IS NULL OR a.actor_type = :actor_type)
             AND (CAST(:action AS text) IS NULL OR starts_with(a.action, :action))
             AND (CAST(:resource_type AS text) IS NULL OR a.resource_type = :resource_type)
             AND (CAST(:resource_id AS text) IS NULL OR a.resource_id = :resource_id)
             AND (CAST(:outcome AS text) IS NULL OR a.outcome = :outcome)
             AND (CAST(:cid AS uuid) IS NULL OR a.correlation_id = :cid)
             AND (CAST(:since AS timestamptz) IS NULL OR a.occurred_at >= :since)
             AND (CAST(:until AS timestamptz) IS NULL OR a.occurred_at < :until)""",
        page.limit,
        page.cursor,
        at="occurred_at",
        id_type="bigint",
        actor_id=actor_id,
        actor_type=actor_type,
        action=action,
        resource_type=resource_type,
        resource_id=resource_id,
        outcome=outcome,
        cid=correlation_id,
        since=since,
        until=until,
    )
