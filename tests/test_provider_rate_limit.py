import asyncio
import os
from types import SimpleNamespace
from uuid import uuid4

import pytest
from pydantic import ValidationError
from pydantic_settings import SettingsError
from redis.asyncio import Redis

from tests.conftest import SERVICE_CONFIG
from tomato.gateway.providers.config import GatewaySettings
from tomato.gateway.resilience import provider_rate_limit
from tomato.gateway.resilience.provider_rate_limit import ProviderQuotaError, ProviderQuotaLimiter

PROVIDERS = ("azure_openai", "gemini", "openai")


def config(**kwargs):
    return GatewaySettings(_env_file=None, **(SERVICE_CONFIG | kwargs))


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("{}", {}),
        ('{"openai":{"rpm":1}}', {"openai": (1, None, "input_and_max_output")}),
        (
            '{"azure_openai":{"rpm":10000,"tpm":1000000000},'
            '"gemini":{"rpm":12,"tpm":200000,"token_mode":"input_only"}}',
            {
                "azure_openai": (10_000, 1_000_000_000, "input_and_max_output"),
                "gemini": (12, 200_000, "input_only"),
            },
        ),
    ],
)
def test_quota_config_from_environment(monkeypatch, value, expected):
    monkeypatch.setenv("PROVIDER_RATE_LIMITS", value)
    settings = config()
    assert {
        name: (limit.rpm, limit.tpm, limit.token_mode)
        for name, limit in settings.provider_rate_limits.items()
    } == expected
    assert config(**settings.model_dump()).provider_rate_limits == settings.provider_rate_limits
    assert settings.provider_quota_redis_timeout_seconds == 0.25


@pytest.mark.parametrize(
    "value",
    [
        "no-json",
        "[]",
        '{"other":{"rpm":1}}',
        '{"openai":{"tpm":1}}',
        '{"openai":{"rpm":0}}',
        '{"openai":{"rpm":-1}}',
        '{"openai":{"rpm":true}}',
        '{"openai":{"rpm":"1"}}',
        '{"openai":{"rpm":1.0}}',
        '{"openai":{"rpm":10001}}',
        '{"openai":{"rpm":1,"tpm":0}}',
        '{"openai":{"rpm":1,"tpm":-1}}',
        '{"openai":{"rpm":1,"tpm":false}}',
        '{"openai":{"rpm":1,"tpm":null}}',
        '{"openai":{"rpm":1,"tpm":1000000001}}',
        '{"openai":{"rpm":1,"tpm":"1"}}',
        '{"openai":{"rpm":1,"rpd":5}}',
        '{"openai":{"rpm":1,"token_mode":"auto"}}',
    ],
)
def test_invalid_quota_config(monkeypatch, value):
    monkeypatch.setenv("PROVIDER_RATE_LIMITS", value)
    with pytest.raises((ValidationError, SettingsError)):
        config()


@pytest.mark.parametrize("timeout", [0, -1, 2.001, float("nan"), float("inf")])
def test_invalid_quota_timeout(timeout):
    with pytest.raises(ValidationError):
        config(provider_quota_redis_timeout_seconds=timeout)


@pytest.fixture
async def quota_redis(monkeypatch):
    url = os.environ.get("TOMATO_TEST_REDIS_URL")
    if not url:
        pytest.skip("Set TOMATO_TEST_REDIS_URL to a dedicated test Redis.")
    namespace = uuid4().hex
    provider_keys = ProviderQuotaLimiter.keys

    def test_keys(provider):
        attempts, weights = provider_keys(provider)
        return f"{attempts}:test:{namespace}", f"{weights}:test:{namespace}"

    monkeypatch.setattr(ProviderQuotaLimiter, "keys", staticmethod(test_keys))
    keys = [key for provider in PROVIDERS for key in test_keys(provider)]
    async with Redis.from_url(url) as redis:
        try:
            yield redis
        finally:
            await redis.delete(*keys)


def deadline():
    return asyncio.get_running_loop().time() + 5


async def admit(limiter, weight, *, attempt=None, provider="gemini"):
    await limiter.admit(provider, attempt or uuid4(), weight, deadline())


async def test_no_quota_calls_for_unconfigured_provider():
    limiter = ProviderQuotaLimiter(None, config(provider_rate_limits={}))
    await admit(limiter, 100)
    limiter = ProviderQuotaLimiter(None, config(provider_rate_limits={"openai": {"rpm": 1}}))
    await admit(limiter, 100)


@pytest.mark.redis
@pytest.mark.parametrize(
    ("rpm", "tpm", "count", "reason"), [(7, 100, 7, "rpm"), (14, 21, 5, "tpm")]
)
async def test_concurrent_instances_share_atomic_capacity(quota_redis, rpm, tpm, count, reason):
    url = os.environ["TOMATO_TEST_REDIS_URL"]
    settings = config(provider_rate_limits={"gemini": {"rpm": rpm, "tpm": tpm}})
    async with Redis.from_url(url) as peer:
        limiters = [ProviderQuotaLimiter(client, settings) for client in (quota_redis, peer)]
        requests = [admit(limiters[index % 2], 4) for index in range(40)]
        results = await asyncio.gather(*requests, return_exceptions=True)
    assert results.count(None) == count
    assert all(
        isinstance(result, ProviderQuotaError) and result.reason == reason
        for result in results
        if result is not None
    )
    attempts, weights = ProviderQuotaLimiter.keys("gemini")
    assert await quota_redis.zcard(attempts) == count
    assert await quota_redis.hget(weights, "total") == str(count * 4).encode()
    assert await quota_redis.pexpiretime(attempts) == await quota_redis.pexpiretime(weights)
    assert 0 < await quota_redis.pttl(attempts) <= 60_000


@pytest.mark.redis
async def test_rejections_idempotency_and_independent_providers(quota_redis):
    limiter = ProviderQuotaLimiter(
        quota_redis,
        config(provider_rate_limits={"gemini": {"rpm": 2, "tpm": 10}, "openai": {"rpm": 1}}),
    )
    first = uuid4()
    await asyncio.gather(*(admit(limiter, 6, attempt=first) for _ in range(16)))
    with pytest.raises(ProviderQuotaError, match="temporarily") as weighted:
        await admit(limiter, 5)
    assert weighted.value.reason == "tpm" and weighted.value.headers["Retry-After"] in {"59", "60"}
    await admit(limiter, 2)
    with pytest.raises(ProviderQuotaError) as rpm:
        await admit(limiter, 1)
    assert rpm.value.reason == "rpm"
    with pytest.raises(ProviderQuotaError) as both:
        await admit(limiter, 3)
    assert both.value.reason == "rpm_and_tpm"
    with pytest.raises(ProviderQuotaError) as oversized:
        await admit(limiter, 11)
    assert oversized.value.status == 400 and not oversized.value.headers
    await admit(limiter, 999, provider="openai")
    attempts, weights = limiter.keys("gemini")
    assert await quota_redis.zcard(attempts) == 2
    assert await quota_redis.hget(weights, "total") == b"8"

    await asyncio.gather(*(limiter.release("gemini", first, deadline()) for _ in range(15)))
    assert await quota_redis.hget(weights, "total") == b"2"
    await admit(limiter, 8)
    assert await quota_redis.hget(weights, "total") == b"10"


@pytest.mark.redis
async def test_rolling_cleanup_and_retry_after_across_minute_boundary(quota_redis):
    limiter = ProviderQuotaLimiter(
        quota_redis, config(provider_rate_limits={"gemini": {"rpm": 3, "tpm": 12}})
    )
    expired, oldest, newest = uuid4(), uuid4(), uuid4()
    for attempt in (expired, oldest, newest):
        await admit(limiter, 4, attempt=attempt)
    attempts, weights = limiter.keys("gemini")
    seconds, micros = await quota_redis.time()
    now = seconds * 1000 + micros // 1000
    previous_minute = now - now % 60_000 - 1
    # Two live admissions are on opposite sides of the minute boundary when possible.
    # Set scores relative to server TIME so the rolling decision is deterministic.
    await quota_redis.zadd(
        attempts,
        {
            expired.hex: now - 60_000,
            oldest.hex: max(previous_minute, now - 52_000),
            newest.hex: now - 30_000,
        },
    )
    with pytest.raises(ProviderQuotaError) as blocked:
        await admit(limiter, 11)
    assert blocked.value.reason == "tpm"
    assert blocked.value.retry_ms == pytest.approx(
        max(max(previous_minute, now - 52_000), now - 30_000) + 60_000 - now, abs=800
    )
    assert await quota_redis.zcard(attempts) == 2
    assert await quota_redis.hget(weights, "total") == b"8"
    await limiter.release("gemini", expired, deadline())
    assert await quota_redis.hget(weights, "total") == b"8"
    await admit(limiter, 4)
    with pytest.raises(ProviderQuotaError) as rpm:
        await admit(limiter, 1)
    assert rpm.value.reason == "rpm_and_tpm"
    assert rpm.value.retry_ms == pytest.approx(
        min(max(previous_minute, now - 52_000), now - 30_000) + 60_000 - now, abs=800
    )


@pytest.mark.redis
async def test_released_and_expired_keys_restore_capacity(quota_redis, monkeypatch):
    monkeypatch.setattr(provider_rate_limit, "WINDOW_MS", 180)
    limiter = ProviderQuotaLimiter(
        quota_redis, config(provider_rate_limits={"gemini": {"rpm": 1, "tpm": 10}})
    )
    first, second = uuid4(), uuid4()
    await admit(limiter, 10, attempt=first)
    outcomes = await asyncio.gather(
        limiter.release("gemini", first, deadline()),
        admit(limiter, 10, attempt=second),
        return_exceptions=True,
    )
    if isinstance(outcomes[1], ProviderQuotaError):
        await admit(limiter, 10, attempt=second)
    attempts, weights = limiter.keys("gemini")
    assert await quota_redis.hget(weights, "total") == b"10"
    await asyncio.sleep(0.22)
    assert await quota_redis.exists(attempts, weights) == 0
    await admit(limiter, 8)
    await limiter.release("gemini", second, deadline())
    assert await quota_redis.hget(weights, "total") == b"8"


@pytest.mark.redis
async def test_lua_error_partial_state_and_ambiguous_admission(quota_redis, monkeypatch):
    limiter = ProviderQuotaLimiter(
        quota_redis,
        config(
            provider_rate_limits={"gemini": {"rpm": 2}}, provider_quota_redis_timeout_seconds=0.1
        ),
    )
    attempts, weights = limiter.keys("gemini")
    await quota_redis.set(attempts, "wrong type")
    with pytest.raises(ProviderQuotaError) as corrupt:
        await admit(limiter, 0)
    assert corrupt.value.code == "provider_quota_unavailable"
    await quota_redis.delete(attempts)

    pool = quota_redis.connection_pool
    sends = []
    returned = []

    async def get_connection():
        conn = await pool.get_connection()
        returned.append(conn)

        async def send(*args, **kwargs):
            sends.append(args[0])
            await conn.send_command(*args, **kwargs)

        async def read():
            await conn.read_response()
            await asyncio.sleep(10)

        return SimpleNamespace(send_command=send, read_response=read)

    async def release(_):
        await pool.release(returned.pop())

    limiter.redis = SimpleNamespace(
        connection_pool=SimpleNamespace(get_connection=get_connection, release=release)
    )
    with pytest.raises(ProviderQuotaError) as ambiguous:
        async with asyncio.timeout(1):
            await admit(limiter, 0)
    assert ambiguous.value.code == "provider_quota_unavailable"
    assert sends == ["EVAL"] and not returned
    assert await quota_redis.zcard(attempts) == 1
    limiter.redis = quota_redis
    await quota_redis.delete(weights)
    with pytest.raises(ProviderQuotaError) as partial:
        await admit(limiter, 0)
    assert partial.value.code == "provider_quota_unavailable"
