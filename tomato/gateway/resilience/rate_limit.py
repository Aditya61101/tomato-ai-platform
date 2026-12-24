import asyncio
from ipaddress import IPv6Address, ip_address
from uuid import UUID

from pydantic import SecretStr
from redis.asyncio import Redis
from redis.exceptions import RedisError

from tomato.db.keys import key_digest
from tomato.runtime import ApiError

ROLLING_WINDOW = """
local time = redis.call('TIME')
local now = tonumber(time[1]) * 1000 + math.floor(tonumber(time[2]) / 1000)
local member = ARGV[1]
local window = 60000
local retry = 0
local add = {}
for i, key in ipairs(KEYS) do
    local limit = tonumber(ARGV[i + 1])
    redis.call('ZREMRANGEBYSCORE', key, '-inf', now - window)
    if not redis.call('ZSCORE', key, member) then
        local used = redis.call('ZCARD', key)
        if used >= limit then
            -- RPM may have been lowered. Wait for enough admissions to age out.
            local victim = redis.call('ZRANGE', key, used - limit, used - limit, 'WITHSCORES')
            retry = math.max(retry, 1, math.ceil((tonumber(victim[2]) + window - now) / 1000))
        end
        add[#add + 1] = key
    end
end
if retry ~= 0 then return retry end
for _, key in ipairs(add) do
    redis.call('ZADD', key, now, member)
    redis.call('PEXPIRE', key, window)
end
return 0
"""


class RateLimiter:
    def __init__(self, redis: Redis):
        self.redis = redis

    async def admit(self, key_id: UUID, rpm: int, request_id: str) -> None:
        await self.check(
            ((f"tomato:phase2:rpm:{key_id.hex}", rpm),),
            request_id,
            "rate_limit_exceeded",
            "The API key's request limit was exceeded.",
        )

    async def admit_provisioning(
        self,
        client_host: str,
        pepper: SecretStr,
        ip_rpm: int,
        global_rpm: int,
        request_id: str,
    ) -> None:
        scopes = []
        if ip_rpm:
            try:
                address = ip_address(client_host)
            except ValueError:
                raise ApiError(
                    503, "client_ip_unavailable", "Client identity is unavailable.", "server_error"
                ) from None
            if isinstance(address, IPv6Address) and address.ipv4_mapped is not None:
                address = address.ipv4_mapped
            digest = key_digest("eval-ip:" + str(address), pepper)
            scopes.append((f"tomato:eval:provision:ip:{digest}", ip_rpm))
        if global_rpm:
            scopes.append(("tomato:eval:provision:global", global_rpm))
        if scopes:
            await self.check(
                tuple(scopes),
                request_id,
                "evaluator_provisioning_rate_exceeded",
                "Evaluator provisioning is temporarily throttled.",
            )

    async def check(
        self, scopes: tuple[tuple[str, int], ...], request_id: str, code: str, message: str
    ) -> None:
        keys, limits = zip(*scopes, strict=True)
        try:
            async with asyncio.timeout(2):
                retry = await self.redis.eval(ROLLING_WINDOW, len(keys), *keys, request_id, *limits)
        except (RedisError, OSError, TimeoutError):
            raise ApiError(
                503, "rate_limit_unavailable", "Rate admission is unavailable.", "server_error"
            ) from None
        if retry:
            raise ApiError(
                429,
                code,
                message,
                "rate_limit_error",
                headers={"Retry-After": str(retry)},
            )
