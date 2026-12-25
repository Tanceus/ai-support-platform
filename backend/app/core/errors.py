from typing import Any

import structlog
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import TimeoutError as PoolTimeout
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.context import current_correlation_id

log = structlog.get_logger()


class AppError(Exception):
    def __init__(
        self,
        status: int,
        code: str,
        title: str,
        detail: str = "",
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(code)
        self.status, self.code, self.title, self.detail = status, code, title, detail
        self.headers = headers


def not_found(what: str = "Resource") -> AppError:
    return AppError(404, "not_found", f"{what} not found")


def conflict(code: str, title: str, detail: str = "") -> AppError:
    return AppError(409, code, title, detail)


def unauthenticated() -> AppError:
    return AppError(401, "unauthenticated", "Sign in to continue")


def forbidden() -> AppError:
    return AppError(403, "forbidden", "Your role does not allow this")


def invalid(code: str, title: str, detail: str = "") -> AppError:
    return AppError(422, code, title, detail)


def _body(
    status: int, code: str, title: str, detail: str = "", errors: list[dict[str, Any]] | None = None
) -> dict[str, Any]:
    return {
        "type": "about:blank",
        "title": title,
        "status": status,
        "code": code,
        "detail": detail,
        "request_id": str(current_correlation_id()),
        "errors": errors or [],
    }


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    async def app_error(_: Request, exc: AppError) -> JSONResponse:
        return JSONResponse(
            _body(exc.status, exc.code, exc.title, exc.detail), exc.status, headers=exc.headers
        )

    @app.exception_handler(RequestValidationError)
    async def validation(_: Request, exc: RequestValidationError) -> JSONResponse:
        # The rejected input is left out: it may be a password or personal data.
        errors = [
            {"field": ".".join(str(p) for p in e["loc"][1:]), "message": e["msg"]}
            for e in exc.errors()
        ]
        return JSONResponse(
            _body(422, "validation_error", "Some fields are invalid", errors=errors), 422
        )

    @app.exception_handler(StarletteHTTPException)
    async def http_error(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        return JSONResponse(
            _body(exc.status_code, "http_error", str(exc.detail)),
            exc.status_code,
            headers=exc.headers,
        )

    @app.exception_handler(PoolTimeout)
    async def busy(_: Request, exc: PoolTimeout) -> JSONResponse:
        """All database connections stayed in use. Nothing was done, so trying again is safe."""
        log.warning("database_pool_exhausted")
        return JSONResponse(
            _body(503, "busy", "The service is busy. Please try again in a moment"),
            503,
            headers={"Retry-After": "5"},
        )

    @app.exception_handler(Exception)
    async def unexpected(_: Request, exc: Exception) -> JSONResponse:
        log.error("unhandled_error", error_type=type(exc).__name__)
        return JSONResponse(_body(500, "internal_error", "Something went wrong"), 500)
