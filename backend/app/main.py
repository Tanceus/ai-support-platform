from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import APIRouter, FastAPI, Response
from fastapi.responses import JSONResponse
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from app.adapters.enterprise import Enterprise
from app.api.deps import App
from app.api.v1 import (
    analytics,
    audit,
    auth,
    conversations,
    desk,
    knowledge,
    organization,
    platform,
)
from app.container import build_container
from app.core.config import Settings, get_settings
from app.core.errors import install_error_handlers
from app.core.logging import configure_logging
from app.core.middleware import RequestContextMiddleware

ops = APIRouter()
dev = APIRouter(prefix="/dev")


@ops.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@ops.get("/ready")
async def ready(app: App) -> JSONResponse:
    checks: dict[str, bool] = {}
    try:
        async with app.database.global_tx() as db:
            checks["database"] = await db.val("SELECT 1") == 1
    except Exception:
        checks["database"] = False
    try:
        checks["redis"] = bool(await app.redis.ping())
    except Exception:
        checks["redis"] = False
    # Redis holds only disposable data, so losing it degrades the service but does not stop it.
    ok = checks["database"]
    return JSONResponse({"ready": ok, "checks": checks}, 200 if ok else 503)


@ops.get("/metrics")
async def metrics() -> Response:
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


@dev.get("/outbox")
async def outbox(app: App) -> dict[str, Any]:
    return {"simulated": True, "items": await app.identity.outbox.recent()}


def create_app(settings: Settings | None = None, enterprise: Enterprise | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app.state.container = c = build_container(settings, enterprise=enterprise)
        yield
        await c.database.close()
        await c.platform_database.close()
        await c.redis.aclose()

    app = FastAPI(
        title="Enterprise AI Customer Support Agent",
        version="1.0.0",
        lifespan=lifespan,
        docs_url="/api/docs" if settings.environment != "production" else None,
        redoc_url=None,
        openapi_url="/api/openapi.json" if settings.environment != "production" else None,
    )
    app.add_middleware(RequestContextMiddleware)
    install_error_handlers(app)
    app.include_router(ops)
    routers = [
        auth.router,
        organization.router,
        knowledge.router,
        conversations.router,
        desk.router,
        analytics.router,
        audit.router,
        platform.router,
    ]
    if settings.environment != "production":
        routers.append(dev)
    for router in routers:
        app.include_router(router, prefix="/api/v1")
    return app
