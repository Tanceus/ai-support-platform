"""Database access. All tenant data goes through `tenant_tx`, which activates row-level security."""

import base64
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine

from app.core.config import Settings
from app.core.errors import AppError

Row = dict[str, Any]


class Db:
    """One open transaction with small helpers for parameterized SQL."""

    def __init__(self, conn: AsyncConnection, tenant_id: UUID | None) -> None:
        self.conn = conn
        self._tenant_id = tenant_id

    @property
    def tenant_id(self) -> UUID:
        if self._tenant_id is None:
            raise RuntimeError("No tenant is set for this transaction")
        return self._tenant_id

    async def set_tenant(self, tenant_id: UUID) -> None:
        # Third argument true means transaction-local, so a pooled connection never keeps it.
        await self.conn.execute(
            text("SELECT set_config('app.tenant_id', :t, true)"), {"t": str(tenant_id)}
        )
        self._tenant_id = tenant_id

    async def all(self, sql: str, **params: Any) -> list[Row]:
        result = await self.conn.execute(text(sql), params)
        return [dict(r) for r in result.mappings()]

    async def one(self, sql: str, **params: Any) -> Row | None:
        row = (await self.conn.execute(text(sql), params)).mappings().first()
        return dict(row) if row else None

    async def val(self, sql: str, **params: Any) -> Any:
        return (await self.conn.execute(text(sql), params)).scalar()

    async def run(self, sql: str, **params: Any) -> int:
        return (await self.conn.execute(text(sql), params)).rowcount

    async def insert(self, table: str, **values: Any) -> Row:
        """Insert into the current tenant and return the row. Names come from code, never input."""
        values = {"tenant_id": self.tenant_id, **values}
        columns = ", ".join(values)
        params = ", ".join(
            f"CAST(:{k} AS jsonb)" if isinstance(v, dict) else f":{k}" for k, v in values.items()
        )
        row = await self.one(
            f"INSERT INTO {table} ({columns}) VALUES ({params}) RETURNING *",  # noqa: S608
            **values,
        )
        assert row is not None  # noqa: S101
        return row


class Database:
    def __init__(self, url: str, pool_size: int = 20, ssl: bool = False) -> None:
        self.engine: AsyncEngine = create_async_engine(
            url,
            pool_size=pool_size,
            # Extra connections would be closed after each use, and opening one is slow.
            max_overflow=0,
            pool_pre_ping=True,
            pool_timeout=10,
            connect_args={"ssl": "require"} if ssl else {},
        )

        @event.listens_for(self.engine.sync_engine, "connect")
        def _codecs(dbapi_conn: Any, _: Any) -> None:
            async def setup(conn: Any) -> None:
                for kind in ("json", "jsonb"):
                    await conn.set_type_codec(
                        kind,
                        encoder=lambda v: json.dumps(v, default=str),
                        decoder=json.loads,
                        schema="pg_catalog",
                    )

            dbapi_conn.run_async(setup)

    @asynccontextmanager
    async def tenant_tx(self, tenant_id: UUID) -> AsyncIterator[Db]:
        async with self.engine.begin() as conn:
            db = Db(conn, None)
            await db.set_tenant(tenant_id)
            yield db

    @asynccontextmanager
    async def global_tx(self) -> AsyncIterator[Db]:
        """No tenant: tenant-owned tables appear empty."""
        async with self.engine.begin() as conn:
            yield Db(conn, None)

    async def close(self) -> None:
        await self.engine.dispose()


def app_database(settings: Settings) -> Database:
    return Database(
        settings.dsn("app_user", settings.db_app_password), settings.db_pool_size, settings.db_ssl
    )


def platform_database(settings: Settings) -> Database:
    return Database(
        settings.dsn("platform_user", settings.db_platform_password), 2, settings.db_ssl
    )


def worker_database(settings: Settings) -> Database:
    return Database(
        settings.dsn("worker_user", settings.db_worker_password),
        settings.db_pool_size,
        settings.db_ssl,
    )


def encode_cursor(at: datetime, row_id: Any) -> str:
    return base64.urlsafe_b64encode(json.dumps([at.isoformat(), str(row_id)]).encode()).decode()


def decode_cursor(cursor: str) -> tuple[datetime, str]:
    try:
        at, row_id = json.loads(base64.urlsafe_b64decode(cursor))
        return datetime.fromisoformat(at), str(row_id)
    except (ValueError, TypeError) as exc:
        raise AppError(400, "bad_cursor", "The page cursor is invalid") from exc


async def paginate(
    db: Db,
    sql: str,
    limit: int,
    cursor: str | None,
    *,
    at: str = "created_at",
    row_id: str = "id",
    id_type: str = "uuid",
    **params: Any,
) -> dict[str, Any]:
    """Newest first. `sql` is a constant SELECT exposing the `at` and `row_id` columns."""
    where = ""
    if cursor:
        params["c_at"], params["c_id"] = decode_cursor(cursor)
        where = (
            f"WHERE (page.{at}, page.{row_id}) < (:c_at, CAST(CAST(:c_id AS text) AS {id_type}))"
        )
    rows = await db.all(
        f"SELECT * FROM ({sql}) page {where} "  # noqa: S608
        f"ORDER BY page.{at} DESC, page.{row_id} DESC LIMIT :c_limit",
        c_limit=limit + 1,
        **params,
    )
    more = len(rows) > limit
    rows = rows[:limit]
    return {
        "items": rows,
        "next_cursor": encode_cursor(rows[-1][at], rows[-1][row_id]) if more else None,
    }
