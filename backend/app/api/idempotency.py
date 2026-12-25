import hashlib
from collections.abc import Awaitable, Callable
from typing import Annotated, Any

from fastapi import Header
from fastapi.encoders import jsonable_encoder

from app.api.deps import Ctx
from app.core.errors import conflict

IdempotencyKey = Annotated[str | None, Header(min_length=8, max_length=128)]


async def once(
    ctx: Ctx, key: str | None, request: bytes, action: Callable[[], Awaitable[Any]]
) -> Any:
    """Run `action` once per key. A repeat gets the first response, even if sent in parallel."""
    if key is None:
        return await action()
    digest = hashlib.sha256(request).digest()
    params = {"u": ctx.principal.user_id, "k": key}
    # The insert waits for a parallel request holding the same key to commit or roll back.
    created = await ctx.db.run(
        """INSERT INTO idempotency_keys (tenant_id, user_id, key, request_hash)
           VALUES (:t, :u, :k, :h) ON CONFLICT DO NOTHING""",
        t=ctx.db.tenant_id,
        h=digest,
        **params,
    )
    if not created:
        row = await ctx.db.one(
            "SELECT * FROM idempotency_keys WHERE user_id = :u AND key = :k", **params
        )
        if row is None or bytes(row["request_hash"]) != digest:
            raise conflict("idempotency_mismatch", "This key was used for a different request")
        return row["response_body"]
    result = jsonable_encoder(await action())
    await ctx.db.run(
        """UPDATE idempotency_keys SET response_status = 200,
                  response_body = CAST(:body AS jsonb) WHERE user_id = :u AND key = :k""",
        body=result,
        **params,
    )
    return result
