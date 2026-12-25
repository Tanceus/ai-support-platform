from typing import Any, Literal
from uuid import UUID

from app.core.context import current_correlation_id
from app.core.db import Db

Actor = Literal["user", "ai", "system", "platform_admin"]


async def record(
    db: Db,
    action: str,
    resource_type: str,
    resource_id: object = None,
    *,
    actor_type: Actor = "user",
    actor_id: UUID | None = None,
    outcome: Literal["success", "denied", "failure"] = "success",
    tenant_id: UUID | None = None,
    **detail: Any,
) -> None:
    """Write in the caller's transaction, so an action and its record succeed or fail together."""
    # No RETURNING: the platform role may write audit records but not read them.
    await db.run(
        """INSERT INTO audit_log (tenant_id, correlation_id, actor_type, actor_id, action,
                                  resource_type, resource_id, outcome, detail)
           VALUES (:tenant, :cid, :actor_type, :actor_id, :action, :rtype, :rid, :outcome,
                   CAST(:detail AS jsonb))""",
        tenant=tenant_id or db.tenant_id,
        cid=current_correlation_id(),
        actor_type=actor_type,
        actor_id=actor_id,
        action=action,
        rtype=resource_type,
        rid=str(resource_id) if resource_id is not None else None,
        outcome=outcome,
        detail=detail,
    )
