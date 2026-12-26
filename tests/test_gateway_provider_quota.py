import asyncio
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select, update

from tests.conftest import ROUTES, FakeProvider
from tests.test_evaluations import drain, post_run
from tests.test_evaluations import environment as environment
from tests.test_gateway import PROMPT
from tests.test_phase2 import chat, provision
from tests.test_phase2 import stack as stack
from tests.test_phase3 import (
    CACHE_CONFIG,
    DEFINITION,
    PARAPHRASE,
    SCHEMA,
    SCHEMA_ROUTES,
    MockEmbedding,
    persist_tests_traces,
    prompt,
)
from tests.test_provider_rate_limit import deadline
from tests.test_provider_rate_limit import quota_redis as quota_redis
from tomato.accounting.pricing import estimated_input_tokens
from tomato.accounting.service import AccountingUnavailable
from tomato.db.models import Team
from tomato.db.phase2 import UsageLedger, UsageReservation
from tomato.gateway.resilience.errors import ProviderError
from tomato.gateway.resilience.provider_rate_limit import ProviderQuotaError
from tomato.gateway.resilience.state import RedisHealth
from tomato.gateway.routing.candidates import attach_route

pytestmark = [pytest.mark.database, pytest.mark.usefixtures("quota_redis")]


def error(response, status, code):
    assert response.status_code == status, response.text
    assert response.json()["error"]["code"] == code


async def financial_records(app, request_id):
    async with app.state.resources.sessions() as session:
        return (
            (
                await session.scalars(
                    select(UsageReservation).where(UsageReservation.request_id == request_id)
                )
            ).all(),
            (
                await session.scalars(
                    select(UsageLedger)
                    .join(UsageReservation, UsageLedger.reservation_id == UsageReservation.id)
                    .where(UsageReservation.request_id == request_id)
                )
            ).all(),
        )


@pytest.mark.parametrize("stream", [False, True])
async def test_shared_quota_fallback_and_denial(stack, quota_redis, stream):
    routes = [*ROUTES, ROUTES[0] | {"alias": "also-openai", "upstream_model": "other-deployment"}]
    limits = {"openai": {"rpm": 1}, "gemini": {"rpm": 1}}
    async with stack(provider_routes=routes, provider_rate_limits=limits) as (
        app,
        first,
        second,
        admin,
        providers,
        config,
    ):
        _, _, key = await provision(admin)
        other_team, _, other_key = await provision(admin)
        primary = await chat(second, key)
        assert primary.status_code == 200 and primary.headers["X-Tomato-Provider"] == "openai"
        fallback = await chat(first, other_key, model="also-openai", stream=stream)
        assert fallback.status_code == 200 and fallback.headers["X-Tomato-Provider"] == "gemini"
        if stream:
            assert fallback.text.endswith("data: [DONE]\n\n")
        denied = await chat(first, other_key, stream=stream)
        error(denied, 429, "provider_quota_exceeded")
        assert 0 < int(denied.headers["Retry-After"]) <= 60
        assert denied.headers["content-type"] == "application/json"
        assert sum(len(item.requests) for item in providers) == 2

        admitted, rejected = app.state.trace_publisher.events
        assert [(item.attempt, item.provider, item.fallback) for item in admitted.attempts] == [
            (1, "gemini", True)
        ]
        assert admitted.details.provider_quota_rejections[0].route == "also-openai"
        assert (rejected.http_status, rejected.error_code) == (429, "provider_quota_exceeded")
        assert rejected.attempts == []
        assert {item.provider for item in rejected.details.provider_quota_rejections} == {
            "openai",
            "gemini",
        }
        assert await financial_records(app, rejected.request_id) == ([], [])
        reservations, ledger = await financial_records(app, admitted.request_id)
        assert len(reservations) == len(ledger) == 1
        assert reservations[0].state == "confirmed" and ledger[0].total_tokens == 13
        for provider in limits:
            attempts, _ = app.state.router.quota.keys(provider)
            assert await quota_redis.zcard(attempts) == 1
        await persist_tests_traces(app, config)
        trace = await admin.get(
            f"/admin/traces/{rejected.request_id}", params={"team_id": other_team}
        )
        assert trace.status_code == 200
        assert trace.json()["details"]["provider_quota_rejections"][0]["reason"] == "rpm"


@pytest.mark.parametrize("mode", ["input_only", "input_and_max_output"])
async def test_prepared_weight_and_candidate_specific_oversize(stack, quota_redis, mode):
    routes = [ROUTES[0], ROUTES[0] | {"alias": "small", "max_output_tokens": 4}, *ROUTES[1:]]
    tpm = 650
    async with stack(
        provider_routes=routes,
        default_output_tokens=800,
        provider_rate_limits={"openai": {"rpm": 4, "tpm": tpm, "token_mode": mode}},
    ) as (app, client, _, admin, providers, _):
        _, _, key = await provision(admin)
        response = await chat(client, key)
        assert response.status_code == 200
        attempts, weights = app.state.router.quota.keys("openai")
        event = app.state.trace_publisher.events[-1]
        alias = "small" if mode == "input_and_max_output" else "primary"
        assert event.route == alias and event.fallback == (alias == "small")
        assert await quota_redis.zcard(attempts) == 1
        sent, _ = next(item for item in providers if item.name == "openai").requests[0]
        assert sent.max_completion_tokens == (4 if alias == "small" else 800)
        expected = estimated_input_tokens(sent) + (4 if alias == "small" else 0)
        assert await quota_redis.hget(weights, "total") == str(expected).encode()


async def test_tpm_fallback_and_incompatible_alternatives(stack):
    routes = [ROUTES[0], ROUTES[1] | {"supports_streaming": False}, ROUTES[2]]
    limits = {"openai": {"rpm": 5, "tpm": 500}}
    async with stack(provider_routes=routes, provider_rate_limits=limits) as (
        app,
        client,
        _,
        admin,
        providers,
        _,
    ):
        _, _, key = await provision(admin)
        limiter = app.state.router.quota
        await limiter.admit("openai", uuid4(), 400, deadline())
        error(await chat(client, key, stream=True), 429, "provider_quota_exceeded")
        assert (
            app.state.trace_publisher.events[-1].details.provider_quota_rejections[0].reason
            == "tpm"
        )
        assert all(not item.requests for item in providers)
        fallback = await chat(client, key)
        assert (fallback.status_code, fallback.headers["X-Tomato-Provider"]) == (200, "gemini")


@pytest.mark.parametrize(
    ("budgets", "code"),
    [
        ({"budget_tokens": 0}, "token_budget_exceeded"),
        ({"budget_inr": "0"}, "inr_budget_exceeded"),
        ({}, "evaluator_budget_exceeded"),
    ],
)
async def test_financial_denial_releases_quota_and_team_rpm_is_independent(
    stack, quota_redis, budgets, code
):
    async with stack(
        provider_routes=ROUTES[:1],
        provider_rate_limits={"openai": {"rpm": 1}},
        eval_aggregate_budget_inr=0,
        eval_provisioning_enabled=False,
    ) as (app, client, _, admin, _, _):
        team, _, blocked = await provision(admin, rpm=1, **budgets)
        if code == "evaluator_budget_exceeded":
            async with app.state.resources.sessions.begin() as session:
                await session.execute(
                    update(Team).where(Team.id == UUID(team)).values(is_evaluator=True)
                )
        rejected = await chat(client, blocked)
        error(rejected, 429, code)
        error(await chat(client, blocked), 429, "rate_limit_exceeded")
        assert await financial_records(app, rejected.headers["X-Request-ID"]) == ([], [])
        assert await quota_redis.exists(*app.state.router.quota.keys("openai")) == 0
        _, _, other = await provision(admin)
        assert (await chat(client, other)).status_code == 200


@pytest.mark.parametrize("outcome", ["accounting_error", "before_provider", "after_provider"])
async def test_quota_cleanup_and_financial_recovery(stack, quota_redis, monkeypatch, outcome):
    entered = asyncio.Event()

    async def wait_forever(*_):
        entered.set()
        await asyncio.Event().wait()

    async with stack(
        provider_routes=ROUTES[:1],
        provider_rate_limits={"openai": {"rpm": 1}},
    ) as (app, client, _, admin, _, _):
        _, _, key = await provision(admin)
        router = app.state.router
        provider_called = False

        async def provider(*_):
            nonlocal provider_called
            provider_called = True
            await wait_forever()

        monkeypatch.setattr(router.providers["openai"], "complete", provider)
        if outcome == "accounting_error":

            async def unavailable(*_):
                raise AccountingUnavailable()

            monkeypatch.setattr(router.accounting, "dispatch", unavailable)
        elif outcome == "before_provider":
            original = router.accounting.dispatch

            async def pause_after_dispatch(reservation):
                await original(reservation)
                await wait_forever()

            monkeypatch.setattr(router.accounting, "dispatch", pause_after_dispatch)

        if outcome == "accounting_error":
            error(await chat(client, key), 503, "accounting_unavailable")
        else:
            async with asyncio.timeout(3):
                task = asyncio.create_task(chat(client, key))
                await entered.wait()
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
        attempts, _ = router.quota.keys("openai")
        assert await quota_redis.zcard(attempts) == int(outcome == "after_provider")
        assert provider_called == (outcome == "after_provider")
        event = app.state.trace_publisher.events[-1]
        reservations, ledger = await financial_records(app, event.request_id)
        assert len(reservations) == len(ledger) == 1
        state = "unconfirmed" if outcome == "after_provider" else "released"
        assert reservations[0].state == ledger[0].state == state
        assert ledger[0].total_tokens is None
        assert len(event.attempts) == int(outcome == "after_provider")


async def test_upstream_retry_acquires_new_quota_and_upstream_429_wins(stack, quota_redis):
    class Throttled(FakeProvider):
        async def complete(self, request, route):
            await super().complete(request, route)
            raise ProviderError("rate_limit", upstream_status=429, nonbillable=True)

    async with stack(
        provider_type=Throttled,
        provider_routes=ROUTES[:1],
        provider_rate_limits={"openai": {"rpm": 2}},
        max_provider_attempts=3,
    ) as (app, client, _, admin, _, _):
        _, _, key = await provision(admin)
        response = await chat(client, key)
        error(response, 429, "provider_rate_limit")
        event = app.state.trace_publisher.events[-1]
        assert [attempt.attempt for attempt in event.attempts] == [1, 2]
        assert all(attempt.failure == "rate_limit" for attempt in event.attempts)
        assert event.details.provider_quota_rejections[0].reason == "rpm"
        attempts, _ = app.state.router.quota.keys("openai")
        assert set(await quota_redis.zrange(attempts, 0, -1)) == {
            attempt.reservation_id.hex.encode() for attempt in event.attempts
        }
        _, ledger = await financial_records(app, event.request_id)
        assert len(ledger) == 2 and all(row.state == "released" for row in ledger)


async def test_ambiguous_admission_and_half_open_probe_are_neutral(stack, quota_redis, monkeypatch):
    async with stack(
        health_factory=RedisHealth,
        breaker_failure_threshold=1,
        provider_routes=ROUTES[:1],
        provider_rate_limits={"openai": {"rpm": 1}},
    ) as (app, client, _, admin, providers, _):
        _, _, key = await provision(admin)
        router = app.state.router
        scope = router.scopes["primary"]
        breaker = router.health.breaker_key(scope)
        original = router.quota.admit

        async def ambiguous(*args):
            await original(*args)
            raise ProviderQuotaError("unavailable")

        monkeypatch.setattr(router.quota, "admit", ambiguous)
        unavailable = await chat(client, key)
        error(unavailable, 503, "provider_quota_unavailable")
        assert await quota_redis.hget(breaker, "state") == b"closed"
        assert await quota_redis.hget(breaker, "failures") == b"0"
        permit = await router.health.acquire(scope)
        await router.health.finish(scope, permit, "failure")
        await quota_redis.hset(breaker, "until_ms", 0)
        error(await chat(client, key), 429, "provider_quota_exceeded")
        assert await quota_redis.hget(breaker, "state") == b"open"
        assert (await router.health.acquire(scope)).probe
        assert await quota_redis.get(router.health.latency_key(scope, "complete")) is None
        assert all(not item.requests for item in providers)
        assert await financial_records(app, unavailable.headers["X-Request-ID"]) == ([], [])


@pytest.mark.parametrize("rpm", [1, 2])
async def test_repair_uses_separate_admission_without_publishing_invalid_json(stack, rpm):
    class Repair(FakeProvider):
        async def complete(self, request, route):
            result = await super().complete(request, route)
            if len(self.requests) == 2:
                result.choices[0].message.content = '{"answer":"valid"}'
            return result

    async with stack(
        provider_type=Repair,
        provider_routes=SCHEMA_ROUTES,
        provider_rate_limits={"openai": {"rpm": rpm}},
        max_provider_attempts=2,
    ) as (app, client, _, admin, _, _):
        _, _, key = await provision(admin)
        response = await chat(client, key, stream=True, response_format=SCHEMA)
        event = app.state.trace_publisher.events[-1]
        if rpm == 1:
            error(response, 429, "provider_quota_exceeded")
            assert event.details.repair == "unavailable"
            assert event.details.provider_quota_rejections[0].operation == "repair"
        else:
            assert response.status_code == 200 and response.text.endswith("data: [DONE]\n\n")
            assert event.details.repair == "success"
        assert len(event.attempts) == rpm
        _, ledger = await financial_records(app, event.request_id)
        assert len(ledger) == rpm and all(item.state == "confirmed" for item in ledger)


async def test_embedding_and_generation_share_azure_quota(stack, quota_redis):
    azure = ROUTES[2] | {"alias": "azure", "enabled": True}
    async with stack(
        **CACHE_CONFIG,
        provider_routes=[azure, ROUTES[0]],
        embedding_factory=MockEmbedding,
        provider_rate_limits={"azure_openai": {"rpm": 3, "tpm": 10_000}},
    ) as (app, client, _, admin, _, _):
        _, _, key = await provision(admin)
        first = await chat(client, key, model="azure", messages=prompt(DEFINITION))
        assert first.status_code == 200 and first.headers["X-Tomato-Provider"] == "azure_openai"
        attempts, _ = app.state.router.quota.keys("azure_openai")
        assert await quota_redis.zcard(attempts) == 2
        exact = await chat(client, key, model="azure", messages=prompt(DEFINITION))
        assert exact.json()["usage"]["total_tokens"] == 0
        assert await quota_redis.zcard(attempts) == 2
        semantic = await chat(client, key, model="azure", messages=prompt(PARAPHRASE))
        assert semantic.json()["usage"]["total_tokens"] == 0
        assert await quota_redis.zcard(attempts) == 3
        miss = await chat(client, key, model="azure", messages=prompt("What is osmosis?"))
        assert miss.status_code == 200 and miss.headers["X-Tomato-Provider"] == "openai"
        assert app.state.embedding.calls == [DEFINITION, PARAPHRASE]
        trace = app.state.trace_publisher.events[-1]
        assert trace.details.cache_reason == "embedding_quota_exceeded"
        assert [entry.operation for entry in trace.details.provider_quota_rejections] == [
            "embedding",
            "generation",
        ]
        assert [entry.operation_kind for entry in trace.attempts] == ["generation"]
        reservations, ledger = await financial_records(app, trace.request_id)
        assert len(ledger) == len(reservations) == 1
        assert reservations[0].operation_kind == "generation"


async def test_interactive_and_paced_pinned_evaluation_share_quota(
    environment, quota_redis, monkeypatch
):
    pacing = f"tomato:test:eval:pace:{uuid4()}"
    monkeypatch.setattr("tomato.evaluation_worker.PACING_KEY", pacing)
    async with environment(
        provider_rate_limits={"openai": {"rpm": 2}},
        evaluation_provider_rpm={"openai": 1},
    ) as (app, client, admin, worker, providers, team, key, data):
        base = f"/admin/teams/{team}/evaluations"
        small = data | {"case_ids": ["missing-item"]}
        assert (await chat(client, key)).status_code == 200
        first = await post_run(admin, base, small, "first")
        assert first.status_code == 202, first.text
        path = f"{base}/{first.json()['id']}"
        await worker.once()
        assert len(providers["openai"].requests) == 2
        # Advance the independent pacing gate to the next evaluation dispatch.
        lock = f"{pacing}:openai"
        assert 0 < await quota_redis.pttl(lock) <= 60_000
        await quota_redis.delete(lock)
        assert (await drain(worker, admin, path))["progress"] == {"failed": 1, "scored": 3}
        cells = (await admin.get(path + "/results")).json()["items"]
        cell = next(row for row in cells if row["status"] == "failed")
        assert cell["model"] == "primary"
        assert cell["failure"] == "provider_quota_exceeded"
        assert await financial_records(app, cell["request_id"]) == ([], [])
        await worker.once()
        assert len(providers["openai"].requests) == len(providers["gemini"].requests) == 2
        await quota_redis.delete(lock)


async def test_oversized_and_tool_affinity_never_dispatch_an_ineligible_route(stack):
    limits = {"openai": {"rpm": 2, "tpm": 10}}
    async with stack(provider_rate_limits=limits) as (app, client, _, admin, providers, config):
        team, _, key = await provision(admin)
        calls = [
            {
                "id": "call_1",
                "type": "function",
                "function": {"name": "lookup", "arguments": "{}"},
                "extra_content": {"opaque": "synthetic"},
            }
        ]
        attach_route(calls, UUID(team), app.state.router.scopes["primary"], config.api_key_pepper)
        response = await chat(
            client,
            key,
            model="auto",
            messages=[
                *PROMPT["messages"],
                {"role": "assistant", "tool_calls": calls},
                {"role": "tool", "tool_call_id": "call_1", "content": "OK"},
            ],
        )
        error(response, 400, "provider_quota_request_too_large")
        assert "Retry-After" not in response.headers
        assert all(not provider.requests for provider in providers)


@pytest.mark.parametrize(
    ("alternate", "status", "code"),
    [
        ("budget", 429, "token_budget_exceeded"),
        ("breaker", 503, "provider_unavailable"),
        ("fallback", 200, None),
    ],
)
async def test_mixed_quota_store_failure_keeps_alternate_outcome(
    stack, quota_redis, alternate, status, code
):
    async with stack(provider_rate_limits={"openai": {"rpm": 2}}) as (
        app,
        client,
        _,
        admin,
        providers,
        _,
    ):
        router = app.state.router
        attempts, _ = router.quota.keys("openai")
        await quota_redis.set(attempts, "invalid quota state")
        if alternate == "breaker":
            router.health.open_scopes.add(router.scopes["secondary"])
        _, _, key = await provision(
            admin, **({"budget_tokens": 0} if alternate == "budget" else {})
        )
        response = await chat(client, key)
        if code is not None:
            error(response, status, code)
        else:
            assert (
                response.status_code == status and response.headers["X-Tomato-Provider"] == "gemini"
            )
        denied = app.state.trace_publisher.events[-1].details.provider_quota_rejections
        assert [(item.provider, item.reason) for item in denied] == [("openai", "unavailable")]
        assert all(not provider.requests for provider in providers if provider.name == "openai")
