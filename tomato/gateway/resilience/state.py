from dataclasses import dataclass
from typing import Literal
from uuid import uuid4

from redis.asyncio import Redis
from redis.exceptions import RedisError

from tomato.gateway.providers.config import GatewaySettings
from tomato.gateway.resilience.errors import ProviderError

Outcome = Literal["success", "failure", "neutral"]

# Epochs fence completions from earlier CLOSED generations and expired probes.
BREAKER = """
local key, action, epoch = KEYS[1], ARGV[1], ARGV[2]
local threshold, cooldown, lease, ttl = tonumber(ARGV[3]), tonumber(ARGV[4]),
                                        tonumber(ARGV[5]), tonumber(ARGV[6])
local clock = redis.call('TIME')
local now = tonumber(clock[1]) * 1000 + math.floor(tonumber(clock[2]) / 1000)
local state = redis.call('HGET', key, 'state')
local until_ms = tonumber(redis.call('HGET', key, 'until_ms') or '0')
local function transition(new_state, until_time)
    redis.call('HSET', key, 'state', new_state, 'epoch', epoch,
               'until_ms', until_time, 'failures', 0)
    redis.call('PEXPIRE', key, ttl)
end

if action == 'acquire' then
    if not state then
        transition('closed', 0)
        return {epoch, 0}
    end
    if state == 'closed' then
        redis.call('PEXPIRE', key, ttl)
        return {redis.call('HGET', key, 'epoch'), 0}
    end
    if now < until_ms then return false end
    transition('half_open', now + lease)
    return {epoch, 1}
end

if not state or redis.call('HGET', key, 'epoch') ~= ARGV[7] then return false end
if state == 'half_open' and now < until_ms then
    if action == 'success' then transition('closed', 0)
    elseif action == 'failure' then transition('open', now + cooldown)
    else transition('open', now) end
elseif state == 'closed' then
    if action == 'success' then
        redis.call('HSET', key, 'failures', 0)
    elseif action == 'failure' then
        if redis.call('HINCRBY', key, 'failures', 1) >= threshold then
            transition('open', now + cooldown)
        end
    end
    redis.call('PEXPIRE', key, ttl)
end
return true
"""

EWMA = """
local previous = redis.call('GET', KEYS[1])
local sample = tonumber(ARGV[1])
local mean = previous and (0.8 * tonumber(previous) + 0.2 * sample) or sample
redis.call('SET', KEYS[1], tostring(mean), 'EX', 86400)
"""


@dataclass(frozen=True, slots=True)
class Permit:
    epoch: str
    probe: bool


class RedisHealth:
    def __init__(self, redis: Redis, settings: GatewaySettings):
        self.redis = redis
        cooldown = max(1, int(settings.breaker_cooldown_seconds * 1000))
        lease = max(1, int(settings.breaker_probe_lease_seconds * 1000))
        ttl = 2 * max(cooldown, lease, int(settings.gateway_deadline_seconds * 1000), 60_000)
        self.breaker_args = (settings.breaker_failure_threshold, cooldown, lease, ttl)

    @staticmethod
    def breaker_key(scope: str) -> str:
        return f"tomato:phase1:breaker:{scope}"

    @staticmethod
    def latency_key(scope: str, metric: str) -> str:
        return f"tomato:phase1:latency:{metric}:{scope}"

    async def acquire(self, scope: str) -> Permit | None:
        try:
            result = await self.redis.eval(
                BREAKER, 1, self.breaker_key(scope), "acquire", uuid4().hex, *self.breaker_args
            )
        except (RedisError, OSError):
            raise ProviderError("health_store") from None
        if result is None:
            return None
        epoch, probe = result
        return Permit(epoch.decode() if isinstance(epoch, bytes) else epoch, bool(probe))

    async def finish(self, scope: str, permit: Permit, outcome: Outcome) -> None:
        try:
            await self.redis.eval(
                BREAKER,
                1,
                self.breaker_key(scope),
                outcome,
                uuid4().hex,
                *self.breaker_args,
                permit.epoch,
            )
        except (RedisError, OSError):
            raise ProviderError("health_store") from None

    async def latencies(self, scopes: list[str], metric: str) -> dict[str, float]:
        if not scopes:
            return {}
        try:
            values = await self.redis.mget([self.latency_key(scope, metric) for scope in scopes])
        except (RedisError, OSError):
            raise ProviderError("health_store") from None
        return {
            scope: float(value)
            for scope, value in zip(scopes, values, strict=True)
            if value is not None
        }

    async def observe(self, scope: str, metric: str, milliseconds: float) -> None:
        try:
            await self.redis.eval(EWMA, 1, self.latency_key(scope, metric), milliseconds)
        except (RedisError, OSError):
            raise ProviderError("health_store") from None
