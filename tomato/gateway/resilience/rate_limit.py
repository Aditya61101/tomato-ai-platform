import asyncio
from uuid import UUID

from redis.asyncio import Redis
from redis.exceptions import RedisError

from tomato.runtime import ApiError

ROLLING_WINDOW = """
local time = redis.call('TIME')
local now = tonumber(time[1]) * 1000 + math.floor(tonumber(time[2]) / 1000)
local key, limit, member = KEYS[1], tonumber(ARGV[1]), ARGV[2]
local window = 60000
redis.call('ZREMRANGEBYSCORE', key, '-inf', now - window)
if redis.call('ZSCORE', key, member) then return 0 end
local used = redis.call('ZCARD', key)
if used >= limit then
    -- RPM may have been lowered. Wait for enough admissions to age out.
    local victim = redis.call('ZRANGE', key, used - limit, used - limit, 'WITHSCORES')
    return math.max(1, math.ceil((tonumber(victim[2]) + window - now) / 1000))
end
redis.call('ZADD', key, now, member)
redis.call('PEXPIRE', key, 60000)
return 0
"""


class RateLimiter:
    def __init__(self, redis: Redis):
        self.redis = redis

    async def admit(self, key_id: UUID, rpm: int, request_id: str) -> None:
        try:
            async with asyncio.timeout(2):
                retry = await self.redis.eval(
                    ROLLING_WINDOW, 1, f"tomato:phase2:rpm:{key_id.hex}", rpm, request_id
                )
        except (RedisError, OSError, TimeoutError):
            raise ApiError(
                503, "rate_limit_unavailable", "Rate admission is unavailable.", "server_error"
            ) from None
        if retry:
            raise ApiError(
                429,
                "rate_limit_exceeded",
                "The API key's request limit was exceeded.",
                "rate_limit_error",
                headers={"Retry-After": str(retry)},
            )
