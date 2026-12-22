import asyncio
import os
from uuid import uuid4

import httpx
import pytest
from redis.asyncio import Redis

from tests.conftest import ROUTES, FakePublisher, app_client, fake_admission
from tests.test_gateway import PROMPT
from tomato.db.keys import Principal
from tomato.gateway import app as gateway_app
from tomato.gateway.providers.config import GatewaySettings
from tomato.gateway.providers.transport import CompatibleProvider
from tomato.gateway.resilience.state import RedisHealth
from tomato.gateway.routing.candidates import route_scope

pytestmark = pytest.mark.redis


@pytest.fixture
async def replicas(settings):
    url = os.environ.get("TOMATO_TEST_REDIS_URL")
    if not url:
        pytest.skip("Set TOMATO_TEST_REDIS_URL to a real test Redis.")
    config = GatewaySettings(
        _env_file=None,
        **(
            settings.model_dump()
            | {
                "redis_url": url,
                "api_key_pepper": uuid4().hex * 2,
                "provider_routes": [ROUTES[0]],
                "breaker_failure_threshold": 2,
            }
        ),
    )
    scope = route_scope(config, config.provider_routes[0])
    async with Redis.from_url(url) as first, Redis.from_url(url) as second:
        try:
            await first.ping()
            yield config, scope, RedisHealth(first, config), RedisHealth(second, config), first
        finally:
            await first.delete(
                RedisHealth.breaker_key(scope), RedisHealth.latency_key(scope, "complete")
            )


async def test_distributed_state_and_fenced_late_completions(replicas):
    _, scope, first, second, redis = replicas
    stale = await first.acquire(scope)
    failure = await second.acquire(scope)
    assert stale.epoch == failure.epoch and not stale.probe
    await second.finish(scope, failure, "failure")
    second_failure = await first.acquire(scope)
    await first.finish(scope, second_failure, "failure")
    assert await second.acquire(scope) is None
    await first.finish(scope, stale, "success")
    assert await redis.hget(first.breaker_key(scope), "state") == b"open"

    # Advance the isolated state to its deadline instead of racing a short wall-clock lease.
    await redis.hset(first.breaker_key(scope), "until_ms", 0)
    results = await asyncio.gather(
        *((first if index % 2 else second).acquire(scope) for index in range(25))
    )
    probes = [result for result in results if result is not None]
    assert len(probes) == 1 and probes[0].probe
    assert await redis.hget(first.breaker_key(scope), "state") == b"half_open"
    await first.finish(scope, probes[0], "failure")
    assert await second.acquire(scope) is None
    await redis.hset(first.breaker_key(scope), "until_ms", 0)
    probe = await second.acquire(scope)
    assert probe.probe and probe.epoch != probes[0].epoch
    await redis.hset(first.breaker_key(scope), "until_ms", 0)
    replacement = await first.acquire(scope)
    assert replacement.probe and replacement.epoch != probe.epoch
    await second.finish(scope, probe, "success")
    assert await second.acquire(scope) is None
    await first.finish(scope, replacement, "neutral")
    new_probe = await second.acquire(scope)
    assert new_probe.probe
    await second.finish(scope, new_probe, "success")
    assert not (await first.acquire(scope)).probe
    assert await redis.hget(first.breaker_key(scope), "state") == b"closed"


async def test_real_redis_ewma_and_shared_gateway_breaker(replicas, monkeypatch):
    config, scope, first, second, _ = replicas
    await first.observe(scope, "complete", 100)
    await second.observe(scope, "complete", 200)
    assert await second.latencies([scope], "complete") == {scope: pytest.approx(120)}
    calls = []

    async def authenticate(*_args):
        return Principal(uuid4(), uuid4())

    def factory(name, settings):
        async def handle(request):
            calls.append(request.url.path)
            return httpx.Response(503)

        return CompatibleProvider(name, settings, httpx.MockTransport(handle))

    monkeypatch.setattr(gateway_app, "authenticate", authenticate)
    config = config.model_copy(
        update={
            "max_provider_attempts": 1,
            "breaker_failure_threshold": 1,
            "breaker_cooldown_seconds": 2,
        }
    )
    one = gateway_app.create_app(
        config,
        provider_factory=factory,
        admission_factory=fake_admission,
        publisher_factory=FakePublisher,
    )
    two = gateway_app.create_app(
        config,
        provider_factory=factory,
        admission_factory=fake_admission,
        publisher_factory=FakePublisher,
    )
    async with app_client(one) as client1, app_client(two) as client2:
        assert (
            await client1.post("/v1/chat/completions", json=PROMPT | {"model": "auto"})
        ).status_code == 502
        assert (
            await client2.post("/v1/chat/completions", json=PROMPT | {"model": "auto"})
        ).status_code == 503
    assert calls == ["/v1/chat/completions"]
