import asyncio
import json
import socket
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from uuid import UUID, uuid4

import httpx
import pytest
import uvicorn
from redis.asyncio import Redis
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy import func, select, update
from sqlalchemy.exc import SQLAlchemyError

from tests.conftest import (
    ROUTES,
    SERVICE_CONFIG,
    FakeHealth,
    FakeProvider,
    FakePublisher,
    app_client,
)
from tests.test_database import ADMIN, ADMIN_AUTH
from tests.test_gateway import PROMPT
from tests.test_provider_connection_reuse import USAGE as STREAM_USAGE
from tests.test_provider_connection_reuse import Tail
from tomato.accounting.pricing import cost_inr
from tomato.accounting.service import Accounting, AccountingUnavailable
from tomato.contracts.chat import ChatRequest, CompletionChunk, Usage
from tomato.control.app import ControlSettings
from tomato.control.app import create_app as create_control
from tomato.db.keys import Principal
from tomato.db.phase2 import TeamUsageWindow, Trace, UsageLedger, UsageReservation
from tomato.gateway.app import create_app as create_gateway
from tomato.gateway.providers.config import GatewaySettings
from tomato.gateway.providers.embedding import AzureEmbedding
from tomato.gateway.providers.transport import CompatibleProvider
from tomato.gateway.resilience.errors import ProviderError
from tomato.gateway.routing.candidates import Candidate
from tomato.observability import publisher, worker

pytestmark = pytest.mark.database
ACTUAL = Usage(prompt_tokens=11, completion_tokens=2, total_tokens=19)
CHAT = "/v1/chat/completions"


@pytest.fixture
def stack(settings, database):
    @asynccontextmanager
    async def run(
        *,
        provider_type=FakeProvider,
        health_factory=FakeHealth,
        trace_factory=FakePublisher,
        embedding_factory=AzureEmbedding,
        **settings_overrides,
    ):
        config = GatewaySettings(
            _env_file=None,
            **(
                settings.model_dump()
                | database
                | {
                    "api_key_pepper": uuid4().hex * 2,
                    "default_output_tokens": 24,
                    "max_provider_attempts": 1,
                }
                | settings_overrides
            ),
        )
        calls = []

        def factory(name, _settings):
            instance = provider_type(name)
            calls.append(instance)
            return instance

        one = create_gateway(
            config,
            provider_factory=factory,
            health_factory=health_factory,
            publisher_factory=trace_factory,
            embedding_factory=embedding_factory,
        )
        two = create_gateway(
            config,
            provider_factory=factory,
            health_factory=health_factory,
            publisher_factory=trace_factory,
            embedding_factory=embedding_factory,
        )
        ctl = create_control(
            ControlSettings(
                _env_file=None,
                **(
                    SERVICE_CONFIG
                    | database
                    | {
                        "api_key_pepper": config.api_key_pepper,
                    }
                ),
                admin_token=ADMIN,
            )
        )
        async with app_client(one) as client1, app_client(two) as client2, app_client(ctl) as admin:
            admin.headers.update(ADMIN_AUTH)
            yield one, client1, client2, admin, calls, config

    return run


async def issue(admin, team_id, rpm=60):
    response = await admin.post(
        f"/admin/teams/{team_id}/keys", json={"name": "test-key", "rpm": rpm}
    )
    assert response.status_code == 201
    key = response.json()
    return key["id"], {"Authorization": f"Bearer {key['api_key']}"}


async def provision(admin, *, rpm=60, **budgets):
    response = await admin.post("/admin/teams", json={"name": "test-team", **budgets})
    assert response.status_code == 201
    team_id = response.json()["id"]
    key_id, headers = await issue(admin, team_id, rpm)
    return team_id, key_id, headers


async def usage(admin, team_id, **filters):
    response = await admin.get(f"/admin/teams/{team_id}/usage", params=filters)
    assert response.status_code == 200
    return response.json()


async def chat(client, headers, **overrides):
    return await client.post(CHAT, headers=headers, json=PROMPT | {"model": "primary"} | overrides)


@asynccontextmanager
async def loopback_client(app):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        _, port = listener.getsockname()
        server = uvicorn.Server(
            uvicorn.Config(app, lifespan="off", log_level="warning", timeout_graceful_shutdown=3)
        )
        serving = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            async with asyncio.timeout(5):
                while not server.started:
                    if serving.done():
                        await serving
                        pytest.fail("Loopback gateway exited during startup.")
                    await asyncio.sleep(0.01)
            async with httpx.AsyncClient(
                base_url=f"http://127.0.0.1:{port}", trust_env=False
            ) as client:
                yield client
        finally:
            server.should_exit = True
            async with asyncio.timeout(6):
                await serving


async def test_loopback_completed_requests_have_zero_error_rate(stack):
    async with stack() as (app, _, _, admin, _, config):
        team, _, key = await provision(admin)
        finished = asyncio.Queue()

        async def allow_disconnect_during_terminal_send(scope, receive, send):
            response_ended = asyncio.Event()

            async def watch_receive():
                message = await receive()
                if message["type"] == "http.disconnect":
                    response_ended.set()
                return message

            async def watch_send(message):
                await send(message)
                if message.get("body") == b"data: [DONE]\n\n":
                    # Let Uvicorn's response-completion message reach the disconnect watcher.
                    async with asyncio.timeout(2):
                        await response_ended.wait()

            await app(scope, watch_receive, watch_send)
            finished.put_nowait(None)

        async with loopback_client(allow_disconnect_during_terminal_send) as client:
            replies = []
            for streaming in (True, False, True, False):
                response = await chat(client, key, stream=streaming)
                assert response.status_code == 200
                if streaming:
                    assert response.text.endswith("data: [DONE]\n\n")
                replies.append(response)
                async with asyncio.timeout(3):
                    await finished.get()

        events = app.state.trace_publisher.events
        assert [event.request_id for event in events] == [
            r.headers["x-request-id"] for r in replies
        ]
        assert [event.stream for event in events] == [True, False, True, False]
        assert [event.error_code for event in events] == [None] * 4
        for event in events:
            assert len(event.attempts) == 1
            assert event.attempts[0].outcome == "success"
            assert event.attempts[0].usage_state == "confirmed"
        resources = app.state.resources
        trace_worker = worker.TraceWorker(resources.redis, resources.sessions, config)
        for event in events:
            await trace_worker.persist(event)
        # Traces use the gateway clock, while reservations use the PostgreSQL clock.
        # Include both recorded times even when Docker and the host disagree briefly.
        async with resources.sessions() as session:
            last_reservation = await session.scalar(
                select(func.max(UsageReservation.created_at)).where(
                    UsageReservation.team_id == UUID(team)
                )
            )
        assert last_reservation is not None
        end = max(last_reservation, *(event.occurred_at for event in events))
        metric = (
            await admin.get(
                "/admin/metrics",
                params={"team_id": team, "end": end + timedelta(microseconds=1)},
            )
        ).json()
        assert metric["requests"] == metric["accounting_attempts"] == 4
        assert metric["errors"] == metric["error_rate"] == 0


async def test_cleanup_cancellation_after_terminal_write_preserves_trace_success():
    sink = FakePublisher()
    principal = Principal(uuid4(), uuid4())
    scope = {
        "type": "http",
        "path": CHAT,
        "app": SimpleNamespace(state=SimpleNamespace(trace_publisher=sink)),
        "state": {"principal": principal, "streaming": True, "request_id": uuid4().hex},
    }

    async def app(_scope, _receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"data: [DONE]\n\n", "more_body": False})
        raise asyncio.CancelledError

    async def send(_message):
        pass

    async def receive():
        pytest.fail("The application does not read from receive in this test.")

    with pytest.raises(asyncio.CancelledError):
        await publisher.TraceMiddleware(app)(scope, receive, send)
    assert len(sink.events) == 1
    assert sink.events[0].http_status == 200 and sink.events[0].error_code is None


async def test_loopback_client_disconnect_after_commit_marks_trace_cancelled(stack):
    finish = asyncio.Event()

    class WaitingProvider(FakeProvider):
        async def stream(self, request, route, *, deadline=None):
            source = super().stream(request, route, deadline=deadline)
            try:
                yield await anext(source)
                await asyncio.Event().wait()
            finally:
                await source.aclose()

    async with stack(provider_type=WaitingProvider) as (app, _, _, admin, providers, _):
        team, _, key = await provision(admin)

        async def observe_completion(scope, receive, send):
            await app(scope, receive, send)
            finish.set()

        async with loopback_client(observe_completion) as client:
            async with client.stream(
                "POST", CHAT, headers=key, json=PROMPT | {"model": "primary", "stream": True}
            ) as response:
                assert response.status_code == 200
                lines = response.aiter_lines()
                assert '"content":"OK"' in await anext(lines)
                request_id = response.headers["x-request-id"]
            async with asyncio.timeout(5):
                await finish.wait()

        (event,) = app.state.trace_publisher.events
        assert event.request_id == request_id and event.http_status == 200
        assert event.error_code == "client_cancelled"
        (attempt,) = event.attempts
        assert attempt.outcome == "cancelled" and attempt.usage_state == "unconfirmed"
        (entry,) = (await usage(admin, team))["attempts"]
        assert entry["state"] == "unconfirmed" and entry["total_tokens"] is None
        assert called(providers) == 1


async def test_terminal_write_failure_counts_as_cancelled_after_provider_success(stack):
    async with stack() as (app, _, _, admin, _, _):
        team, _, key = await provision(admin)

        async def fail_terminal_write(scope, receive, send):
            async def reject_done(message):
                if message.get("body") == b"data: [DONE]\n\n":
                    raise BrokenPipeError("simulated disconnect")
                await send(message)

            await app(scope, receive, reject_done)

        async with loopback_client(fail_terminal_write) as client:
            with pytest.raises(httpx.RemoteProtocolError):
                await chat(client, key, stream=True)

        (event,) = app.state.trace_publisher.events
        assert event.http_status == 200 and event.error_code == "client_cancelled"
        (attempt,) = event.attempts
        assert attempt.outcome == "success" and attempt.usage_state == "confirmed"
        (entry,) = (await usage(admin, team))["attempts"]
        assert entry["state"] == "confirmed" and entry["total_tokens"] == 13


def called(providers):
    return sum(len(item.requests) for item in providers)


async def test_rate_limit_is_atomic_and_observes_key_updates(stack):
    async with stack() as (app, one, two, admin, providers, _):
        team, key, headers = await provision(admin, rpm=2)
        results = await asyncio.gather(*(chat(one if i % 2 else two, headers) for i in range(8)))
        assert sorted(result.status_code for result in results) == [200, 200] + [429] * 6, [
            (result.status_code, result.json().get("error", {}).get("code")) for result in results
        ]
        assert len({result.headers["x-request-id"] for result in results}) == len(results)
        assert all(
            result.json()["error"]["code"] == "rate_limit_exceeded"
            and 1 <= int(result.headers["retry-after"]) <= 60
            for result in results
            if result.status_code == 429
        )
        redis = app.state.resources.redis
        bucket = f"tomato:phase2:rpm:{UUID(key).hex}"
        admitted = await redis.zrange(bucket, 0, -1, withscores=True)
        assert len(admitted) == 2
        assert await redis.pexpiretime(bucket) in {int(score) + 60_000 for _, score in admitted}
        _, separate = await issue(admin, team, rpm=1)
        assert (await chat(two, separate)).status_code == 200
        await admin.patch(f"/admin/teams/{team}/keys/{key}", json={"rpm": 3})
        assert (await chat(one, headers)).status_code == 200
        sec, micro = await redis.time()
        now = sec * 1000 + micro // 1000
        ids = await redis.zrange(bucket, 0, -1)
        await redis.zadd(bucket, {member: now - 60_001 for member in ids})
        assert (await chat(two, headers)).status_code == 200
        assert await redis.zcard(bucket) == 1 and called(providers) == 5


async def test_redis_outage_prevents_paid_admission(stack, monkeypatch):
    async with stack() as (app, client, _, admin, providers, _):
        _, _, key = await provision(admin)

        async def failed(*_args, **_kwargs):
            raise RedisConnectionError("private diagnostic")

        monkeypatch.setattr(app.state.resources.redis, "eval", failed)
        result = await chat(client, key)
        assert result.status_code == 503
        assert result.json()["error"]["code"] == "rate_limit_unavailable"
        assert "private diagnostic" not in result.text and called(providers) == 0


async def test_evaluator_enforces_zero_inr_and_small_rpm(stack):
    async with stack() as (_, client, _, _, providers, _):
        response = await client.post("/api/eval/team", json={"rpm": 1, "budget_inr": 0})
        assert list(response.json()) == ["api_key"]
        headers = {"Authorization": f"Bearer {response.json()['api_key']}"}
        rejected = await chat(client, headers)
        assert (
            rejected.status_code == 429
            and rejected.json()["error"]["code"] == "inr_budget_exceeded"
        )
        assert (await chat(client, headers)).json()["error"]["code"] == "rate_limit_exceeded"
        assert called(providers) == 0


async def test_zero_token_budget_blocks_a_priced_request(stack):
    async with stack() as (_, client, _, admin, providers, _):
        team, _, key = await provision(admin, budget_tokens=0, budget_inr="10")
        rejected = await chat(client, key)
        assert rejected.status_code == 429
        assert rejected.json()["error"]["code"] == "token_budget_exceeded"
        assert not (await usage(admin, team))["attempts"] and called(providers) == 0


async def test_concurrent_keys_share_budget_and_teams_are_isolated(stack):
    started, release = asyncio.Event(), asyncio.Event()

    class Blocking(FakeProvider):
        async def complete(self, request, route):
            if not started.is_set():
                started.set()
                await release.wait()
            return await super().complete(request, route)

    async with stack(provider_type=Blocking) as (_, one, two, admin, providers, _):
        team, _, key1 = await provision(admin)
        _, key2 = await issue(admin, team)
        other, _, separate = await provision(admin, budget_tokens=1000)
        pending = asyncio.create_task(chat(one, key1))
        try:
            async with asyncio.timeout(2):
                await started.wait()
            balance = await usage(admin, team)
            assert balance["reserved_tokens"] > 0 and not balance["confirmed_tokens"]
            await admin.patch(
                f"/admin/teams/{team}", json={"budget_tokens": balance["reserved_tokens"]}
            )
            results = await asyncio.gather(*(chat(two, key2) for _ in range(5)))
            assert all(
                result.json()["error"]["code"] == "token_budget_exceeded" for result in results
            )
            assert (await chat(two, separate)).status_code == 200
            assert (await usage(admin, other))["confirmed_tokens"] == 13
        finally:
            release.set()
            assert (await pending).status_code == 200
        balance = await usage(admin, team)
        assert balance["confirmed_tokens"] == 13 and balance["reserved_tokens"] == 0
        assert called(providers) == 2


async def test_actual_usage_decimal_overrun_and_price_snapshot(stack):
    class Overrun(FakeProvider):
        async def complete(self, request, route):
            result = await super().complete(request, route)
            result.usage = Usage(prompt_tokens=900, completion_tokens=100, total_tokens=997)
            assert request.max_completion_tokens == 24
            return result

    async with stack(provider_type=Overrun, usd_to_inr=Decimal("83.123456")) as (
        _,
        client,
        _,
        admin,
        providers,
        _,
    ):
        team, _, key = await provision(admin, budget_tokens=600)
        result = await chat(client, key)
        assert result.json()["usage"]["total_tokens"] == 997
        balance = await usage(admin, team)
        entry = balance["attempts"][0]
        assert balance["confirmed_tokens"] == 997 and balance["remaining_tokens"] == 0
        assert entry["prompt_tokens"] == 900 and entry["completion_tokens"] == 100
        expected = Decimal("0.012302271488")
        assert (
            Decimal(entry["charge_inr"])
            == cost_inr(900, 100, Decimal("0.12"), Decimal("0.40"), Decimal("83.123456"))
            == expected
        )
        assert Decimal(entry["pricing"]["fx_to_inr"]) == Decimal("83.123456")
        assert len(balance["attempts"]) == 1
        assert (await chat(client, key)).json()["error"]["code"] == "token_budget_exceeded"
        assert called(providers) == 1


async def test_unpriced_and_expensive_candidates_do_not_bypass_inr(stack):
    expensive = ROUTES[0] | {"input_per_million": "150", "output_per_million": "120"}
    cheap = ROUTES[1] | {"input_per_million": "0.1", "output_per_million": "0.2"}
    async with stack(provider_routes=[expensive, cheap]) as (_, client, _, admin, providers, _):
        team, _, key = await provision(admin, budget_inr="0.01")
        result = await chat(client, key)
        assert result.status_code == 200 and result.headers["x-tomato-provider"] == "gemini"
        assert len((await usage(admin, team))["attempts"]) == 1 and called(providers) == 1
    async with stack(
        provider_routes=[ROUTES[0] | {"input_per_million": "0", "output_per_million": "0"}]
    ) as (
        _,
        client,
        _,
        admin,
        providers,
        _,
    ):
        team, _, key = await provision(admin, budget_inr="1")
        assert (await chat(client, key)).json()["error"]["code"] == "budget_pricing_unavailable"
        assert not (await usage(admin, team))["attempts"] and called(providers) == 0


async def test_confirmed_unpriced_usage_reconciliation_reopens_inr_admission(stack):
    class ReportedUsage(FakeProvider):
        async def complete(self, request, route):
            result = await super().complete(request, route)
            if route.alias == "primary":
                result.usage = ACTUAL
            return result

    unpriced = ROUTES[0] | {"input_per_million": None}
    async with stack(provider_type=ReportedUsage, provider_routes=[unpriced, ROUTES[1]]) as (
        _,
        client,
        _,
        admin,
        providers,
        _,
    ):
        team, _, key = await provision(admin)
        other, _, _ = await provision(admin)
        response = await chat(client, key)
        assert response.status_code == 200 and response.json()["usage"] == ACTUAL.model_dump()
        initial = await usage(admin, team)
        (entry,) = initial["attempts"]
        assert initial["budget_inr"] is None and initial["unpriced_attempts"] == 1
        assert initial["confirmed_tokens"] == 19 and initial["confirmed_inr"] == "0"
        assert entry["state"] == "confirmed" and entry["charge_inr"] is None

        assert (
            await admin.patch(f"/admin/teams/{team}", json={"budget_inr": "1"})
        ).status_code == 200
        blocked = await chat(client, key, model="secondary")
        assert (
            blocked.status_code == 429
            and blocked.json()["error"]["code"] == "budget_pricing_unavailable"
        )
        assert called(providers) == 1 and (await usage(admin, team))["remaining_inr"] == "0"

        reservation_id = entry["reservation_id"]
        path = f"/admin/teams/{team}/usage/{reservation_id}/reconcile"
        charge = "0.12500000000000000001"
        payload = {
            "outcome": "confirmed",
            "evidence_ref": "invoice:openai-42",
            "charge_inr": charge,
        }
        assert (await admin.post(path, json=payload, headers=key)).status_code == 401
        other_path = f"/admin/teams/{other}/usage/{reservation_id}/reconcile"
        assert (await admin.post(other_path, json=payload)).status_code == 404
        mismatched_usage = ACTUAL.model_dump() | {"prompt_tokens": ACTUAL.prompt_tokens + 1}
        assert (
            await admin.post(path, json=payload | {"usage": mismatched_usage})
        ).status_code == 409
        assert await usage(admin, team) == initial | {"budget_inr": "1", "remaining_inr": "0"}

        resolutions = await asyncio.gather(*(admin.post(path, json=payload) for _ in range(4)))
        assert all(item.status_code == 200 for item in resolutions)
        assert all(item.json() == resolutions[0].json() for item in resolutions)
        assert resolutions[0].json()["charge_inr"] == charge

        confirmed = await usage(admin, team)
        assert confirmed["unpriced_attempts"] == 0 and confirmed["confirmed_tokens"] == 19
        assert confirmed["confirmed_inr"] == charge
        assert confirmed["remaining_inr"] == "0.87499999999999999999"
        (settled,) = confirmed["attempts"]
        assert {field: settled[field] for field in ACTUAL.model_dump()} == ACTUAL.model_dump()
        assert settled["outcome"] == entry["outcome"] == "success"
        assert settled["settled_at"] == entry["settled_at"] and settled["reconciled_at"] is not None
        assert (
            settled["evidence_ref"] == payload["evidence_ref"] and settled["charge_inr"] == charge
        )
        for conflict in (
            payload | {"charge_inr": "0.126"},
            payload | {"evidence_ref": "different-invoice"},
            {"outcome": "nonbillable", "evidence_ref": payload["evidence_ref"]},
        ):
            rejected = await admin.post(path, json=conflict)
            assert rejected.status_code == 409
            assert rejected.json()["error"]["code"] == "reconciliation_conflict"
        assert (await admin.post(path, json=payload)).json() == resolutions[0].json()
        assert await usage(admin, team) == confirmed

        resumed = await chat(client, key, model="secondary")
        assert resumed.status_code == 200 and resumed.headers["x-tomato-provider"] == "gemini"
        final = await usage(admin, team)
        assert final["confirmed_tokens"] == 32 and final["unpriced_attempts"] == 0
        assert Decimal(final["confirmed_inr"]) > Decimal(charge) and called(providers) == 2


async def test_unpriced_hold_requires_actual_usage_and_charge_to_confirm(stack):
    class MissingUsage(FakeProvider):
        async def complete(self, request, route):
            result = await super().complete(request, route)
            result.usage = None
            return result

    unpriced = ROUTES[0] | {"input_per_million": None}
    async with stack(provider_type=MissingUsage, provider_routes=[unpriced]) as (
        _,
        client,
        _,
        admin,
        _,
        _,
    ):
        team, _, key = await provision(admin)
        assert (await chat(client, key)).status_code == 200
        initial = await usage(admin, team)
        (entry,) = initial["attempts"]
        assert entry["state"] == "unconfirmed" and initial["unpriced_attempts"] == 1
        path = f"/admin/teams/{team}/usage/{entry['reservation_id']}/reconcile"
        payload = {"outcome": "confirmed", "evidence_ref": "invoice:zero"}
        actual = {"usage": ACTUAL.model_dump()}

        for unresolved in (payload | actual, payload | {"charge_inr": "0"}):
            response = await admin.post(path, json=unresolved)
            assert response.status_code == 400
            assert response.json()["error"]["code"] == "invalid_reconciliation_charge"
            assert await usage(admin, team) == initial

        resolved = await admin.post(path, json=payload | actual | {"charge_inr": "0"})
        assert resolved.status_code == 200 and resolved.json()["charge_inr"] == "0"
        final = await usage(admin, team)
        assert final["confirmed_tokens"] == 19 and final["unconfirmed_tokens"] == 0
        assert final["unpriced_attempts"] == 0 and final["confirmed_inr"] == "0"


async def test_charge_reconciliation_preserves_legacy_evidence_and_original_window(stack):
    unpriced = ROUTES[0] | {"input_per_million": None}
    async with stack(provider_routes=[unpriced]) as (app, client, _, admin, _, _):
        team, _, key = await provision(admin)
        response = await chat(client, key)
        assert response.status_code == 200
        (entry,) = (await usage(admin, team))["attempts"]
        identifier = UUID(entry["reservation_id"])
        legacy_evidence = "usage-export:42"
        async with app.state.resources.sessions.begin() as session:
            row = await session.get(UsageReservation, identifier)
            ledger = await session.get(UsageLedger, identifier)
            current = await session.get(TeamUsageWindow, (row.team_id, row.window_start))
            previous = (row.window_start - timedelta(days=1)).replace(day=1)
            session.add(
                TeamUsageWindow(
                    team_id=row.team_id,
                    window_start=previous,
                    confirmed_tokens=current.confirmed_tokens,
                    unpriced_attempts=1,
                )
            )
            await session.flush()
            row.window_start = previous
            current.confirmed_tokens = current.unpriced_attempts = 0
            # Phase 2 previously allowed reconciliation with token evidence alone.
            ledger.outcome = "reconciled"
            ledger.evidence_ref = legacy_evidence
            ledger.reconciled_at = ledger.settled_at

        (legacy,) = (await usage(admin, team, window_start=previous.isoformat()))["attempts"]
        path = f"/admin/teams/{team}/usage/{identifier}/reconcile"
        payload = {"outcome": "confirmed", "charge_inr": "0.125", "evidence_ref": "invoice:42"}
        first = await admin.post(path, json=payload)
        assert first.status_code == 200 and first.json()["charge_inr"] == "0.125"
        assert (await admin.post(path, json=payload)).json() == first.json()

        legacy_replay = await admin.post(
            path,
            json={
                "outcome": "confirmed",
                "evidence_ref": legacy_evidence,
                "usage": response.json()["usage"],
            },
        )
        assert legacy_replay.status_code == 200 and legacy_replay.json()["charge_inr"] is None
        original = await usage(admin, team, window_start=previous.isoformat())
        assert original["confirmed_tokens"] == 13 and original["confirmed_inr"] == "0.125"
        assert original["unpriced_attempts"] == 0
        (settled,) = original["attempts"]
        assert settled["settled_at"] == legacy["settled_at"]
        assert settled["reconciled_at"] == legacy["reconciled_at"]
        assert settled["evidence_ref"] == legacy_evidence
        assert settled["charge_evidence_ref"] == payload["evidence_ref"]
        assert settled["charge_reconciled_at"] is not None
        current = await usage(admin, team)
        assert current["confirmed_tokens"] == 0 and current["confirmed_inr"] == "0"
        assert current["unpriced_attempts"] == 0 and not current["attempts"]


async def test_usage_captured_after_retry_without_second_rpm_admission(stack):
    class FailedWithUsage(FakeProvider):
        async def complete(self, request, route):
            if self.name == "openai":
                self.requests.append((request, route))
                raise ProviderError("protocol", usage=ACTUAL)
            return await super().complete(request, route)

    async with stack(provider_type=FailedWithUsage) as (app, client, _, admin, providers, _):
        team, key, headers = await provision(admin, rpm=1)
        result = await chat(client, headers)
        assert result.status_code == 200 and result.headers["x-tomato-provider"] == "gemini"
        ledger = (await usage(admin, team))["attempts"]
        assert sorted(entry["total_tokens"] for entry in ledger) == [13, 19]
        assert {entry["outcome"] for entry in ledger} == {"protocol", "success"}
        assert await app.state.resources.redis.zcard(f"tomato:phase2:rpm:{UUID(key).hex}") == 1
        assert called(providers) == 2


async def test_stream_settles_actual_and_truncation_holds_uncertain_usage(stack):
    class Partial(FakeProvider):
        async def stream(self, request, route, *, deadline=None):
            if self.name != "openai":
                async for frame in super().stream(request, route, deadline=deadline):
                    yield frame
                return
            self.requests.append((request, route))
            yield CompletionChunk.model_validate(
                {
                    "object": "chat.completion.chunk",
                    "id": "partial",
                    "created": 1,
                    "model": "mock",
                    "choices": [{"index": 0, "delta": {"content": "partial"}}],
                    "usage": ACTUAL.model_dump(),
                }
            )
            raise ProviderError("transport")

    async with stack(provider_type=Partial) as (app, client, _, admin, providers, _):
        team, _, key = await provision(admin)
        broken = await chat(client, key, stream=True)
        assert (
            broken.status_code == 200
            and "provider_unreachable" in broken.text
            and "[DONE]" not in broken.text
        )
        (event,) = app.state.trace_publisher.events
        assert event.request_id == broken.headers["x-request-id"]
        assert event.http_status == 200 and event.error_code == "provider_unreachable"
        ledger = (await usage(admin, team))["attempts"][0]
        assert (
            ledger["state"] == "unconfirmed"
            and ledger["total_tokens"] is None
            and ledger["charge_inr"] is None
        )
        assert called(providers) == 1
        success = await chat(client, key, stream=True, model="secondary")
        assert "[DONE]" in success.text and '"total_tokens"' not in success.text
        balance = await usage(admin, team)
        assert balance["confirmed_tokens"] == 13 and balance["unconfirmed_tokens"] > 0


async def test_committed_stream_ends_on_accounting_failure(stack, monkeypatch):
    async with stack() as (app, client, _, admin, providers, _):
        team, _, key = await provision(admin)

        async def down(*_args, **_kwargs):
            raise AccountingUnavailable()

        monkeypatch.setattr(app.state.router.accounting, "settle", down)
        result = await chat(client, key, stream=True)
        assert result.status_code == 200 and "text/event-stream" in result.headers["content-type"]
        assert "accounting_unavailable" in result.text and "[DONE]" not in result.text
        assert called(providers) == 1
        assert (await usage(admin, team))["attempts"][0]["state"] == "dispatched"


async def test_cancelled_attempt_holds_and_settlement_failure_stops_retries(stack, monkeypatch):
    started = asyncio.Event()

    class Waiting(FakeProvider):
        async def complete(self, request, route):
            self.requests.append((request, route))
            started.set()
            await asyncio.Future()

    async with stack(provider_type=Waiting) as (_, client, _, admin, providers, _):
        team, _, key = await provision(admin)
        pending = asyncio.create_task(chat(client, key))
        try:
            async with asyncio.timeout(8):
                await started.wait()
        finally:
            pending.cancel()
            with pytest.raises(asyncio.CancelledError):
                await pending
        assert (await usage(admin, team))["attempts"][0]["state"] == "unconfirmed"
        assert called(providers) == 1

    class Transient(FakeProvider):
        async def complete(self, request, route):
            self.requests.append((request, route))
            raise ProviderError("upstream_server")

    async with stack(provider_type=Transient) as (app, client, _, admin, providers, _):
        team, _, key = await provision(admin)

        async def down(*_args, **_kwargs):
            raise AccountingUnavailable()

        monkeypatch.setattr(app.state.router.accounting, "settle", down)
        result = await chat(client, key)
        assert (
            result.status_code == 503 and result.json()["error"]["code"] == "accounting_unavailable"
        )
        assert called(providers) == 1
        assert (await usage(admin, team))["attempts"][0]["state"] == "dispatched"


async def test_late_settlement_uses_original_budget_window(stack):
    async with stack() as (app, _, _, admin, _, config):
        team, key, _ = await provision(admin)
        accounting = Accounting(app.state.resources.sessions, 3)
        body = ChatRequest.model_validate(PROMPT | {"model": "primary", "max_tokens": 8})
        candidate = Candidate(config.provider_routes[0], "test", body)
        reservation_id = uuid4()
        await accounting.reserve(
            reservation_id,
            Principal(UUID(team), UUID(key)),
            uuid4().hex,
            1,
            candidate,
            config.usd_to_inr,
            60,
        )
        await accounting.dispatch(reservation_id)
        async with accounting.transaction() as session:
            row = await session.get(UsageReservation, reservation_id)
            current = await session.get(TeamUsageWindow, (row.team_id, row.window_start))
            prior_month = (row.window_start - timedelta(days=1)).replace(day=1)
            session.add(
                TeamUsageWindow(
                    team_id=row.team_id,
                    window_start=prior_month,
                    reserved_tokens=current.reserved_tokens,
                    reserved_inr=current.reserved_inr,
                )
            )
            await session.flush()
            row.window_start = prior_month
            current.reserved_tokens = current.reserved_inr = 0

        await accounting.settle(reservation_id, ACTUAL, "success")
        previous = await usage(admin, team, window_start=prior_month.isoformat())
        assert previous["confirmed_tokens"] == ACTUAL.total_tokens
        assert previous["reserved_tokens"] == 0
        current = await usage(admin, team)
        assert current["confirmed_tokens"] == 0 and not current["attempts"]


async def test_concurrent_dispatch_and_settlement_have_one_effect(stack):
    async with stack() as (app, _, _, admin, _, config):
        team, key, _ = await provision(admin)
        accounting = Accounting(app.state.resources.sessions, 3)
        body = ChatRequest.model_validate(PROMPT | {"model": "primary", "max_tokens": 8})
        candidate = Candidate(config.provider_routes[0], "test", body)
        reservation_id = uuid4()
        args = (reservation_id, Principal(UUID(team), UUID(key)), uuid4().hex, 1, candidate)
        await asyncio.gather(*(accounting.reserve(*args, config.usd_to_inr, 60) for _ in range(2)))

        results = await asyncio.gather(
            accounting.dispatch(reservation_id),
            accounting.dispatch(reservation_id),
            return_exceptions=True,
        )
        assert sum(result is None for result in results) == 1
        assert sum(isinstance(result, AccountingUnavailable) for result in results) == 1

        first, second = await asyncio.gather(
            accounting.settle(reservation_id, ACTUAL, "success"),
            accounting.settle(reservation_id, ACTUAL, "success"),
        )
        assert first == second and first.actual_tokens == ACTUAL.total_tokens
        balance = await usage(admin, team)
        assert balance["reserved_tokens"] == balance["unconfirmed_tokens"] == 0
        assert balance["confirmed_tokens"] == ACTUAL.total_tokens
        assert len(balance["attempts"]) == 1


@pytest.mark.parametrize("committed", [False, True])
async def test_dispatch_failure_preserves_recovery_boundary(stack, monkeypatch, committed):
    async with stack() as (app, _, _, admin, _, config):
        team, key, _ = await provision(admin)
        sessions = app.state.resources.sessions
        accounting = Accounting(sessions, 3)
        body = ChatRequest.model_validate(PROMPT | {"model": "primary", "max_tokens": 8})
        candidate = Candidate(config.provider_routes[0], "test", body)
        reservation_id = uuid4()
        await accounting.reserve(
            reservation_id,
            Principal(UUID(team), UUID(key)),
            uuid4().hex,
            1,
            candidate,
            config.usd_to_inr,
            60,
        )
        transaction = accounting.transaction

        @asynccontextmanager
        async def interrupted():
            async with transaction() as session:
                yield session
                if not committed:
                    raise SQLAlchemyError("injected before commit")
            raise AccountingUnavailable()

        monkeypatch.setattr(accounting, "transaction", interrupted)
        with pytest.raises(AccountingUnavailable):
            await accounting.dispatch(reservation_id)

        restarted = Accounting(sessions, 3)
        async with restarted.transaction() as session:
            row = await session.get(UsageReservation, reservation_id)
            assert row.state == ("dispatched" if committed else "reserved")
            row.expires_at = await session.scalar(select(func.clock_timestamp()))

        with pytest.raises(AccountingUnavailable):
            await restarted.dispatch(reservation_id)
        assert await restarted.recover_expired() == 1
        assert await restarted.recover_expired() == 0
        balance = await usage(admin, team)
        assert balance["reserved_tokens"] == balance["confirmed_tokens"] == 0
        assert (balance["unconfirmed_tokens"] > 0) == committed
        assert balance["attempts"][0]["state"] == ("unconfirmed" if committed else "released")


@pytest.mark.parametrize("tail_mode", [None, "slow", "error", "oversize"])
async def test_stream_done_follows_settlement_visible_to_another_session(
    stack, settings, tail_mode
):
    tail = Tail(tail_mode) if tail_mode is not None else None
    outbound = []

    async def handle(request):
        outbound.append(request)
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=tail)

    def factory(name):
        if tail is None:
            return FakeProvider(name)
        return CompatibleProvider(name, settings, httpx.MockTransport(handle))

    async with stack(provider_type=factory) as (app, _, _, admin, _, _):
        team, _, headers = await provision(admin)
        terminal_writes = 0

        async def observe(scope, receive, send):
            async def checked_send(message):
                nonlocal terminal_writes
                if message.get("body") == b"data: [DONE]\n\n":
                    balance = await usage(admin, team)
                    assert balance["confirmed_tokens"] > 0 and balance["reserved_tokens"] == 0
                    assert len(balance["attempts"]) == 1
                    assert balance["attempts"][0]["state"] == "confirmed"
                    if tail is not None:
                        assert balance["confirmed_tokens"] == STREAM_USAGE["total_tokens"]
                        assert balance["unconfirmed_tokens"] == 0
                        assert tail.closed
                    terminal_writes += 1
                await send(message)

            await app(scope, receive, checked_send)

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=observe), base_url="http://tomato.test"
        ) as client:
            response = await chat(client, headers, stream=True)
        assert response.status_code == 200 and terminal_writes == 1
        if tail is not None:
            assert len(outbound) == 1
            assert tail.entered.is_set()
            assert not tail.read_past_cap


async def test_expiry_reconciliation_idempotency_and_tenant_scope(stack):
    async with stack() as (app, _, _, admin, _, config):
        team, key, _ = await provision(admin)
        other, _, _ = await provision(admin)
        accounting = Accounting(app.state.resources.sessions, 3)
        request = ChatRequest.model_validate(PROMPT | {"model": "primary", "max_tokens": 8})
        candidate = Candidate(config.provider_routes[0], "test", request)
        principal = Principal(UUID(team), UUID(key))
        before_send, dispatched = uuid4(), uuid4()
        request_id = uuid4().hex
        for i, identifier in enumerate((before_send, dispatched), 1):
            await accounting.reserve(
                identifier, principal, request_id, i, candidate, config.usd_to_inr, 60
            )
        await accounting.dispatch(dispatched)
        async with accounting.transaction() as session:
            await session.execute(
                update(UsageReservation)
                .where(UsageReservation.id.in_([before_send, dispatched]))
                .values(expires_at=func.clock_timestamp())
            )
        assert await accounting.recover_expired() == 2
        assert await accounting.recover_expired() == 0
        initial = await usage(admin, team)
        assert initial["reserved_tokens"] == 0 and initial["unconfirmed_tokens"] > 0
        assert {entry["state"] for entry in initial["attempts"]} == {"released", "unconfirmed"}
        payload = {
            "outcome": "confirmed",
            "usage": ACTUAL.model_dump(),
            "evidence_ref": "invoice-1",
        }
        assert (
            await admin.post(f"/admin/teams/{other}/usage/{dispatched}/reconcile", json=payload)
        ).status_code == 404
        path = f"/admin/teams/{team}/usage/{dispatched}/reconcile"
        one = await admin.post(path, json=payload)
        two = await admin.post(path, json=payload)
        assert one.status_code == two.status_code == 200 and one.json() == two.json()
        assert (
            await admin.post(path, json=payload | {"evidence_ref": "different"})
        ).status_code == 409
        final = await usage(admin, team)
        assert final["confirmed_tokens"] == 19 and final["unconfirmed_tokens"] == 0
        again = await accounting.settle(dispatched, ACTUAL, "duplicate")
        assert again.actual_tokens == 19 and (await usage(admin, team))["confirmed_tokens"] == 19


async def test_chaos_and_open_breaker_have_no_reservations(stack):
    async with stack() as (app, client, _, admin, providers, _):
        team, _, key = await provision(admin)
        response = await chat(client, key | {"X-Tomato-Chaos": "fail-provider=openai"})
        assert response.status_code == 200
        app.state.router.health.open_scopes.add(app.state.router.scopes["primary"])
        assert (await chat(client, key)).status_code == 200
        balance = await usage(admin, team)
        assert [row["provider"] for row in balance["attempts"]] == ["gemini", "gemini"]
        assert called(providers) == 2


async def test_trace_pending_retry_redelivery_and_summary_metrics(stack, monkeypatch, caplog):
    stream, dead = f"test:trace:{uuid4().hex}", f"test:dead:{uuid4().hex}"
    monkeypatch.setattr(publisher, "STREAM", stream)
    monkeypatch.setattr(worker, "STREAM", stream)
    monkeypatch.setattr(worker, "DEAD_LETTER", dead)
    async with stack(trace_factory=publisher.TracePublisher, trace_claim_idle_seconds=1) as (
        app,
        client,
        _,
        admin,
        _,
        config,
    ):
        team, _, key = await provision(admin, rpm=1)
        other, _, _ = await provision(admin)
        response = await chat(
            client,
            key,
            model="unknown-sensitive-alias",
            messages=[{"role": "user", "content": "raw-secret@example.test"}],
        )
        assert response.status_code == 200
        rejected = await chat(client, key)
        assert rejected.status_code == 429
        async with asyncio.timeout(3):
            await app.state.trace_publisher.queue.join()
        async with Redis.from_url(config.redis_url.get_secret_value()) as redis:
            try:
                trace_worker = worker.TraceWorker(redis, app.state.resources.sessions, config)
                await trace_worker.group()
                pending = await redis.xreadgroup(worker.GROUP, "crashed", {stream: ">"})
                entries = pending[0][1]
                assert len(entries) == 2
                raw = entries[0][1][b"event"]
                for secret in (
                    key["Authorization"].split()[1].encode(),
                    b"raw-secret@example.test",
                    b"unknown-sensitive-alias",
                ):
                    assert secret not in raw
                persist = trace_worker.persist

                async def failed(_event):
                    raise SQLAlchemyError("write failure")

                monkeypatch.setattr(trace_worker, "persist", failed)
                await trace_worker.handle(*entries[0])
                assert (await redis.xpending(stream, worker.GROUP))["pending"] == 2
                monkeypatch.setattr(trace_worker, "persist", persist)
                await redis.xadd(stream, {"event": raw})
                incompatible = json.loads(raw)
                incompatible["details"]["private-field@example.test"] = "private event value"
                await redis.xadd(stream, {"event": json.dumps(incompatible)})
                await redis.xadd(stream, {"event": "{private event value"})
                # Check the server's idle clock before attempting recovery exactly once.
                pending_ids = {stream_id for stream_id, _ in entries}
                claim_idle_ms = int(config.trace_claim_idle_seconds * 1000)
                try:
                    async with asyncio.timeout(5):
                        while True:
                            eligible = await redis.xpending_range(
                                stream,
                                worker.GROUP,
                                "-",
                                "+",
                                len(pending_ids),
                                consumername="crashed",
                                idle=claim_idle_ms + 1,
                            )
                            if {entry["message_id"] for entry in eligible} == pending_ids:
                                break
                            await asyncio.sleep(0.05)
                except TimeoutError:
                    pytest.fail(
                        "Redis did not report both abandoned entries past the claim threshold."
                    )
                await trace_worker.once()
                assert await redis.xpending_range(stream, worker.GROUP, "-", "+", 4) == []
                dead_entries = await redis.xrange(dead)
                assert (await redis.xinfo_stream(dead))["entries-added"] == 2
                assert [item[b"diagnostic"] for _, item in dead_entries] == [
                    b"unexpected_field",
                    b"invalid_json",
                ]
                for _, item in dead_entries:
                    assert set(item) == {b"source_id", b"reason", b"diagnostic"}
                    assert item[b"reason"] == b"invalid_event"
                assert "diagnostic=unexpected_field" in caplog.text
                assert "diagnostic=invalid_json" in caplog.text
                assert "private-field@example.test" not in caplog.text
                assert "private event value" not in caplog.text
                request_id = response.headers["x-request-id"]
                detail = (
                    await admin.get(f"/admin/traces/{request_id}", params={"team_id": team})
                ).json()
                assert len(detail["attempts"]) == 1 and detail["attempts"][0]["actual_tokens"] == 13
                assert (
                    await admin.get(f"/admin/traces/{request_id}", params={"team_id": other})
                ).status_code == 404
                async with app.state.resources.sessions.begin() as session:
                    await session.execute(
                        update(Trace).where(Trace.request_id == request_id).values(latency_ms=10)
                    )
                    await session.execute(
                        update(Trace)
                        .where(Trace.request_id == rejected.headers["x-request-id"])
                        .values(latency_ms=30, fallback=True)
                    )
                metric = (await admin.get("/admin/metrics", params={"team_id": team})).json()
                assert metric["requests"] == 2 and metric["accounting_attempts"] == 1
                assert metric["p50_ms"] == pytest.approx(20) and metric["p95_ms"] == pytest.approx(
                    29
                )
                assert (
                    metric["error_rate"] == metric["fallback_rate"] == 0.5
                    and metric["cache_hit_rate"] == 0
                )
                assert Decimal(metric["confirmed_inr"]) == Decimal(
                    (await usage(admin, team))["confirmed_inr"]
                )
                assert metric["teams"][0]["requests"] == 2
                empty = (await admin.get("/admin/metrics", params={"team_id": other})).json()
                assert (
                    empty["error_rate"] is None
                    and empty["confirmed_inr"] is None
                    and not empty["teams"]
                )
                page = (
                    await admin.get("/admin/traces", params={"team_id": team, "limit": 1})
                ).json()
                assert len(page["items"]) == 1 and page["next_offset"] == 1
                denied = await admin.get("/admin/traces", headers={"Authorization": "Bearer nope"})
                assert denied.status_code == 401
            finally:
                await redis.delete(stream, dead)


async def test_publisher_backpressure_preserves_accounting(stack):
    class StuckPublisher(publisher.TracePublisher):
        def start(self):
            # Hold the queue full without making any Redis calls.
            pass

    async with stack(trace_factory=StuckPublisher, trace_queue_capacity=1) as (
        app,
        client,
        _,
        admin,
        _,
        _,
    ):
        team, _, key = await provision(admin)
        async with asyncio.timeout(2):
            assert (await chat(client, key)).status_code == 200
            assert (await chat(client, key)).status_code == 200
        assert app.state.trace_publisher.queue.qsize() == app.state.trace_publisher.dropped == 1
        assert (await usage(admin, team))["confirmed_tokens"] == 26
        async with app.state.resources.sessions() as session:
            count = await session.scalar(
                select(func.count(UsageLedger.reservation_id))
                .join(UsageReservation)
                .where(UsageReservation.team_id == UUID(team))
            )
        assert count == 2


async def test_multi_team_scope_filters_ledger_and_traces_before_aggregation(stack):
    async with stack() as (app, client, _, admin, _, _):
        # The session-scoped database retains accounting rows from earlier tests.
        now = datetime.now(UTC)
        window = {"start": now - timedelta(days=1), "end": now + timedelta(minutes=5)}
        baseline = (await admin.get("/admin/metrics", params=window)).json()
        visible = []
        private_request = None
        for latency in (10, 30, 9000):
            team, key_id, headers = await provision(admin)
            private = latency == 9000
            if not private:
                visible.append(team)
            for _ in range(3 if private else 1):
                assert (await chat(client, headers)).status_code == 200
            rid = uuid4().hex
            if private:
                private_request = rid
            async with app.state.resources.sessions.begin() as session:
                session.add(
                    Trace(
                        request_id=rid,
                        occurred_at=func.now(),
                        team_id=UUID(team),
                        key_id=UUID(key_id),
                        policy="cheapest",
                        stream=False,
                        http_status=500 if private else 200,
                        latency_ms=latency,
                        attempt_count=1,
                        fallback=private,
                        cache_hit=private,
                        usage={},
                    )
                )
        params = {"team_ids": visible}
        metrics = (await admin.get("/admin/metrics", params=params)).json()
        assert metrics["applied_team_ids"] == visible
        assert metrics["requests"] == metrics["accounting_attempts"] == 2
        assert metrics["errors"] == metrics["hits"] == metrics["fallbacks"] == 0
        assert metrics["p50_ms"] == 20 and metrics["p95_ms"] == pytest.approx(29)
        assert {row["team_id"] for row in metrics["teams"]} == set(visible)
        assert sum(row["accounting_attempts"] for row in metrics["providers"]) == 2
        expected = sum([Decimal((await usage(admin, t))["confirmed_inr"]) for t in visible])
        assert Decimal(metrics["confirmed_inr"]) == expected
        page = (await admin.get("/admin/traces", params=params)).json()
        assert {row["team_id"] for row in page["items"]} == set(visible)
        assert (
            await admin.get(f"/admin/traces/{private_request}", params=params)
        ).status_code == 404
        unfiltered = (await admin.get("/admin/metrics", params=window)).json()
        assert unfiltered["accounting_attempts"] == baseline["accounting_attempts"] + 5
