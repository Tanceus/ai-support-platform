import json
from datetime import UTC, datetime
from typing import Any

import structlog
from redis.asyncio import Redis
from redis.exceptions import RedisError

log = structlog.get_logger()


class Outbox:
    """Simulated email. Outside production, messages can be read at /api/v1/dev/outbox."""

    def __init__(self, redis: Redis, enabled: bool) -> None:
        self.redis, self.enabled = redis, enabled

    async def send(self, tenant: str, to: str, template: str, token: str) -> None:
        if not self.enabled:
            log.warning("email_not_sent", reason="no email provider is configured")
            return
        item = {
            "tenant": tenant,
            "to": to,
            "template": template,
            "token": token,
            "sent_at": datetime.now(UTC).isoformat(),
        }
        try:
            await self.redis.lpush("dev:outbox", json.dumps(item))
            await self.redis.ltrim("dev:outbox", 0, 199)
            await self.redis.expire("dev:outbox", 86_400)
        except (RedisError, OSError):
            log.warning("email_not_sent", reason="redis unavailable")

    async def recent(self) -> list[dict[str, Any]]:
        items = await self.redis.lrange("dev:outbox", 0, 49)
        return [json.loads(i) for i in items]
