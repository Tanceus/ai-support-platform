"""Request dependencies: who is calling, what they may do, and their transaction."""

from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from typing import Annotated, Any
from uuid import UUID

from fastapi import Depends, Query, Request
from redis.asyncio import Redis

from app.adapters.enterprise import Enterprise
from app.adapters.llm.base import LLMProvider
from app.adapters.storage import ObjectStorage
from app.core.config import Settings
from app.core.db import Database, Db
from app.core.errors import forbidden, unauthenticated
from app.core.permissions import Perm
from app.core.ratelimit import RateLimiter
from app.core.security import decode_access_token
from app.modules.agent.pipeline import TurnRunner
from app.modules.conversations.events import Events
from app.modules.escalation.approvals import RefundRunner
from app.modules.identity.service import AUDIENCE, IdentityService, Principal
from app.modules.knowledge.service import KnowledgeService
from app.modules.retrieval.service import RetrievalService
from app.modules.ticketing.service import TicketSync


@dataclass
class Container:
    """Everything built once at start-up. Concrete adapters are chosen in `main.py`."""

    settings: Settings
    database: Database
    platform_database: Database
    redis: Redis
    limiter: RateLimiter
    identity: IdentityService
    storage: ObjectStorage
    knowledge: KnowledgeService
    retrieval: RetrievalService
    enterprise: Enterprise
    events: Events
    llm: LLMProvider
    turns: TurnRunner
    refunds: RefundRunner
    ticket_sync: TicketSync


@dataclass
class Ctx:
    principal: Principal
    db: Db
    app: Container


def container(request: Request) -> Container:
    value: Container = request.app.state.container
    return value


App = Annotated[Container, Depends(container)]


def client_ip(request: Request, app: App) -> str:
    """The address our own proxy saw. Earlier X-Forwarded-For entries are client-controlled."""
    hops = app.settings.trusted_proxy_hops
    chain = [p.strip() for p in request.headers.get("x-forwarded-for", "").split(",") if p.strip()]
    if hops and len(chain) >= hops:
        return chain[-hops]
    return request.client.host if request.client else "unknown"


ClientIp = Annotated[str, Depends(client_ip)]


def bearer_claims(request: Request, settings: Settings, audience: str) -> dict[str, Any]:
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    claims = decode_access_token(settings, token, audience) if scheme.lower() == "bearer" else None
    if claims is None:
        raise unauthenticated()
    return claims


async def _authorize(app: Container, db: Db, claims: dict[str, Any], perm: Perm) -> Principal:
    principal = await app.identity.principal(db, claims)
    if perm not in principal.permissions:
        raise forbidden()
    return principal


def require(perm: Perm) -> Any:
    """Declare a route's permission and give it a transaction limited to the caller's tenant."""

    async def dependency(request: Request, app: App) -> AsyncIterator[Ctx]:
        claims = bearer_claims(request, app.settings, AUDIENCE)
        # Before the transaction, so that no database connection waits for Redis.
        await app.limiter.hit("user", claims["sub"], 300, 60)
        async with app.database.tenant_tx(UUID(claims["tid"])) as db:
            yield Ctx(await _authorize(app, db, claims, perm), db, app)

    dependency.permission = perm  # type: ignore[attr-defined]
    # Function scope commits before the response is sent, so clients can read their own writes.
    return Depends(dependency, scope="function")


def require_detached(perm: Perm) -> Any:
    """Like `require`, but holds no transaction. For streams and slow external calls."""

    async def dependency(request: Request, app: App) -> Principal:
        claims = bearer_claims(request, app.settings, AUDIENCE)
        # Before the transaction, so that no database connection waits for Redis.
        await app.limiter.hit("user", claims["sub"], 300, 60)
        async with app.database.tenant_tx(UUID(claims["tid"])) as db:
            return await _authorize(app, db, claims, perm)

    dependency.permission = perm  # type: ignore[attr-defined]
    return Depends(dependency)


@dataclass
class PageParams:
    limit: int
    cursor: str | None


def page_params(
    limit: Annotated[int, Query(ge=1, le=100)] = 25, cursor: str | None = None
) -> PageParams:
    return PageParams(limit, cursor)


Page = Annotated[PageParams, Depends(page_params)]
AnyCallable = Callable[..., Any]
