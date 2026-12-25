import time
from collections import defaultdict

import structlog
from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.core.errors import AppError

log = structlog.get_logger()


class RateLimiter:
    """Fixed-window limits in Redis. Without Redis, each process enforces half the limit itself."""

    def __init__(self, redis: Redis, enabled: bool = True) -> None:
        self.redis = redis
        self.enabled = enabled
        self._local: dict[str, int] = defaultdict(int)

    async def hit(self, scope: str, subject: str, limit: int, window_s: int) -> None:
        if not self.enabled:
            return
        window = int(time.time() // window_s)
        key = f"rl:{scope}:{subject}:{window}"
        try:
            async with self.redis.pipeline(transaction=True) as pipe:
                pipe.incr(key)
                pipe.expire(key, window_s)
                count = int((await pipe.execute())[0])
        except (RedisError, OSError):
            log.warning("rate_limit_fallback", reason="redis unavailable")
            if len(self._local) > 10_000:
                self._local.clear()
            self._local[key] += 1
            count, limit = self._local[key], max(1, limit // 2)
        if count > limit:
            retry = window_s - int(time.time()) % window_s
            raise AppError(
                429,
                "rate_limited",
                "Too many requests",
                "Wait a moment and try again.",
                {"Retry-After": str(retry)},
            )
