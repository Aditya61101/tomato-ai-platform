import asyncio
from math import ceil
from typing import Literal
from uuid import UUID

from anyio import CancelScope
from redis.asyncio import Redis
from redis.exceptions import RedisError

from tomato.gateway.providers.config import GatewaySettings, ProviderName
from tomato.runtime import ApiError

WINDOW_MS = 60_000
QuotaReason = Literal["rpm", "tpm", "rpm_and_tpm", "too_large", "unavailable"]

# Both keys share a Redis Cluster hash tag. The hash has one fixed field for the running total.
# Each admission is removed once. Only a rejected TPM check walks the live window.
QUOTA_WINDOW = """
local attempts, weights = KEYS[1], KEYS[2]
local action, id, window = ARGV[1], ARGV[2], tonumber(ARGV[3])
local time = redis.call('TIME')
local now = tonumber(time[1]) * 1000 + math.floor(tonumber(time[2]) / 1000)
local cutoff = now - window
local count = redis.call('ZCARD', attempts)
local size = redis.call('HLEN', weights)
local total = tonumber(redis.call('HGET', weights, 'total') or '0')
if not total or total < 0 or (count == 0 and size ~= 0)
   or (count > 0 and size ~= count + 1) then
    return redis.error_reply('provider quota state is inconsistent')
end

local function remove(ids)
    if #ids == 0 then return true end
    local removed = 0
    for _, member in ipairs(ids) do
        local weight = tonumber(redis.call('HGET', weights, member))
        if not weight or weight < 0 then return false end
        removed = removed + weight
    end
    if removed > total or (#ids == count and removed ~= total) then return false end
    for _, member in ipairs(ids) do
        redis.call('HDEL', weights, member)
    end
    total = total - removed
    count = count - #ids
    if count == 0 then
        redis.call('DEL', attempts, weights)
    else
        redis.call('HSET', weights, 'total', total)
    end
    return true
end

if action == 'release' then
    if redis.call('ZSCORE', attempts, id) then
        if not remove({id}) then return redis.error_reply('invalid provider quota weight') end
        redis.call('ZREM', attempts, id)
    end
    return 0
end

local expired = redis.call('ZRANGEBYSCORE', attempts, '-inf', cutoff)
if #expired > 0 then
    if not remove(expired) then return redis.error_reply('invalid provider quota weight') end
    redis.call('ZREMRANGEBYSCORE', attempts, '-inf', cutoff)
end
local rpm, tpm, weight = tonumber(ARGV[4]), tonumber(ARGV[5]), tonumber(ARGV[6])
local previous = redis.call('HGET', weights, id)
if previous then
    if tonumber(previous) ~= weight then return redis.error_reply('provider quota ID reused') end
    return {0, 0}
end

local reason, retry = 0, 0
if count >= rpm then
    local first = redis.call('ZRANGE', attempts, count - rpm, count - rpm, 'WITHSCORES')
    reason, retry = 1, tonumber(first[2]) + window - now
end
if tpm > 0 and total + weight > tpm then
    reason = reason + 2
    local live = redis.call('ZRANGE', attempts, 0, -1, 'WITHSCORES')
    local usage = total
    for i = 1, #live, 2 do
        usage = usage - tonumber(redis.call('HGET', weights, live[i]))
        if usage + weight <= tpm then
            retry = math.max(retry, tonumber(live[i + 1]) + window - now)
            break
        end
    end
end
if reason ~= 0 then return {reason, retry} end

redis.call('ZADD', attempts, now, id)
redis.call('HSET', weights, id, weight, 'total', total + weight)
redis.call('PEXPIREAT', attempts, now + window)
redis.call('PEXPIREAT', weights, now + window)
return {0, 0}
"""

REASONS: tuple[QuotaReason, ...] = ("unavailable", "rpm", "tpm", "rpm_and_tpm")


class ProviderQuotaError(ApiError):
    def __init__(self, reason: QuotaReason, retry_ms: int = 0):
        self.reason = reason
        self.retry_ms = retry_ms
        self.retry_after = ceil(retry_ms / 1000) if retry_ms else None
        if reason == "unavailable":
            super().__init__(
                503, "provider_quota_unavailable", "Provider quota is unavailable.", "server_error"
            )
        elif reason == "too_large":
            super().__init__(
                400,
                "provider_quota_request_too_large",
                "The request exceeds provider token capacity.",
            )
        else:
            super().__init__(
                429,
                "provider_quota_exceeded",
                "Provider capacity is temporarily exhausted.",
                "rate_limit_error",
                headers={"Retry-After": str(self.retry_after)},
            )


class ProviderQuotaLimiter:
    def __init__(self, redis: Redis, settings: GatewaySettings):
        self.redis = redis
        self.limits = settings.provider_rate_limits
        self.timeout = settings.provider_quota_redis_timeout_seconds

    @staticmethod
    def keys(provider: ProviderName) -> tuple[str, str]:
        prefix = f"tomato:provider:quota:v1:{{{provider}}}"
        return f"{prefix}:attempts", f"{prefix}:weights"

    async def admit(
        self, provider: ProviderName, attempt_id: UUID, tokens: int, deadline: float
    ) -> None:
        limit = self.limits.get(provider)
        if limit is None:
            return
        if limit.tpm is not None and tokens > limit.tpm:
            raise ProviderQuotaError("too_large")
        result = await self._execute(
            provider,
            deadline,
            "admit",
            attempt_id.hex,
            WINDOW_MS,
            limit.rpm,
            limit.tpm or 0,
            tokens if limit.tpm is not None else 0,
        )
        if (
            not isinstance(result, list)
            or len(result) != 2
            or any(type(value) is not int for value in result)
        ):
            raise ProviderQuotaError("unavailable")
        reason, retry = result
        if reason == retry == 0:
            return
        if 0 < reason < len(REASONS) and 0 < retry <= WINDOW_MS:
            raise ProviderQuotaError(REASONS[reason], retry)
        raise ProviderQuotaError("unavailable")

    async def release(self, provider: ProviderName, attempt_id: UUID, deadline: float) -> None:
        with CancelScope(shield=True):
            try:
                await self._execute(provider, deadline, "release", attempt_id.hex, WINDOW_MS)
            except ProviderQuotaError:
                # An unused permit can safely expire in Redis.
                pass

    async def _execute(self, provider: ProviderName, deadline: float, *args: str | int) -> object:
        now = asyncio.get_running_loop().time()
        if now >= deadline:
            raise ProviderQuotaError("unavailable")
        try:
            async with asyncio.timeout_at(min(deadline, now + self.timeout)):
                # Use the shared pool without redis-py's command retry on an ambiguous write.
                pool = self.redis.connection_pool
                connection = await pool.get_connection()
                try:
                    await connection.send_command(
                        "EVAL", QUOTA_WINDOW, 2, *self.keys(provider), *args, check_health=False
                    )
                    return await connection.read_response()
                finally:
                    with CancelScope(shield=True):
                        await pool.release(connection)
        except (RedisError, OSError, TimeoutError):
            raise ProviderQuotaError("unavailable") from None
