"""Live updates. Redis carries only hints. PostgreSQL holds the messages, so none can be lost."""

import json
from collections.abc import AsyncIterator
from contextlib import suppress
from typing import Any
from uuid import UUID

import structlog
from redis.asyncio import Redis
from redis.exceptions import RedisError

log = structlog.get_logger()


class Events:
    def __init__(self, redis: Redis) -> None:
        self.redis = redis

    @staticmethod
    def _channel(tenant: UUID, conversation: UUID) -> str:
        return f"conv:{tenant}:{conversation}"

    async def publish(
        self, tenant: UUID, conversation: UUID, kind: str = "changed", **data: Any
    ) -> None:
        with suppress(RedisError, OSError):
            await self.redis.publish(
                self._channel(tenant, conversation),
                json.dumps({"kind": kind, **data}, default=str),
            )

    async def listen(
        self, tenant: UUID, conversation: UUID, idle_s: float
    ) -> AsyncIterator[dict[str, Any]]:
        """Yield hints, and `{"kind": "idle"}` whenever nothing arrived for a while."""
        pubsub = self.redis.pubsub()
        try:
            await pubsub.subscribe(self._channel(tenant, conversation))
            while True:
                found = await pubsub.get_message(ignore_subscribe_messages=True, timeout=idle_s)
                yield json.loads(found["data"]) if found else {"kind": "idle"}
        finally:
            with suppress(RedisError, OSError):
                await pubsub.aclose()
