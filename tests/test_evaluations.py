import asyncio
from contextlib import asynccontextmanager
from decimal import Decimal
from types import SimpleNamespace
from uuid import UUID, uuid4

import httpx
import pytest
from redis.asyncio import Redis
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy import func, update
from sqlalchemy.exc import SQLAlchemyError

from scripts.seed_refund_fixtures import seed
from scripts.verify_phase4_evals import verify
from tests.conftest import FakeHealth, FakeProvider, FakePublisher, app_client
from tests.test_database import ADMIN, ADMIN_AUTH
from tests.test_phase2 import provision
from tests.test_phase3 import CACHE_CONFIG, MockEmbedding, persist_tests_traces
from tomato.contracts.registry import EvaluationCase
from tomato.control.app import ControlSettings
from tomato.control.app import create_app as control_app
from tomato.db.evaluation import EvaluationCell, EvaluationRun
from tomato.evaluation_reports import comparison
from tomato.evaluation_scoring import score, score_reason
from tomato.evaluation_worker import GROUP, INSTANCE_HEARTBEAT, STREAM, EvaluationWorker
from tomato.evaluations import claim, complete_cell, recover
from tomato.gateway.app import create_app as gateway_app
from tomato.gateway.providers.config import GatewaySettings
from tomato.gateway.resilience.errors import ProviderError

TOKEN = "evaluation-test-credential-padding" * 2


class Answers(FakeProvider):
    async def complete(self, request, route):
        result = await super().complete(request, route)
        result.choices[0].message.content = "  APPROVE\n" if self.name == "openai" else "REJECT"
        return result


@pytest.fixture
def environment(settings, database):
    @asynccontextmanager
    async def start(provider_type=Answers, *, live_aliases=False, **settings_overrides):
        routes = {}
        if live_aliases:
            azure = settings.provider_routes[2].model_dump()
            gemini = settings.provider_routes[1].model_dump()
            routes["provider_routes"] = [
                azure | {"alias": "primary", "enabled": True},
                gemini | {"alias": "gemini"},
            ]
        cfg = GatewaySettings(
            _env_file=None,
            **(
                settings.model_dump()
                | database
                | CACHE_CONFIG
                | routes
                | {
                    "evaluation_token": TOKEN,
                    "evaluation_concurrency": 8,
                    "evaluation_recovery_seconds": 1,
                    "evaluation_poll_seconds": 0.1,
                    "evaluation_claim_idle_seconds": 1,
                    "max_provider_attempts": 1,
                }
                | settings_overrides
            ),
        )
        providers = {}

        def factory(name, _):
            providers[name] = provider_type(name)
            return providers[name]

        gateway = gateway_app(
            cfg,
            provider_factory=factory,
            health_factory=FakeHealth,
            publisher_factory=FakePublisher,
            embedding_factory=MockEmbedding,
        )
        control = control_app(
            ControlSettings(
                _env_file=None,
                admin_token=ADMIN,
                api_key_pepper=cfg.api_key_pepper,
                evaluation_token=TOKEN,
                **database,
            )
        )
        async with (
            app_client(gateway) as public,
            app_client(control) as admin,
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=gateway),
                base_url="http://tomato.test",
                headers={"Authorization": f"Bearer {TOKEN}"},
            ) as internal,
        ):
            admin.headers.update(ADMIN_AUTH)
            control.state.evaluation_http = internal
            worker = EvaluationWorker(gateway.state.resources, internal, cfg)
            stream = gateway.state.resources.redis
            # Isolated real Redis is explicitly required by the test fixture.
            await stream.delete(STREAM)
            await worker.initialize()
            team, key_id, public_key = await provision(admin, rpm=90)
            seeded = await seed(admin, UUID(team))
            payload = {
                "key_id": key_id,
                "prompt_id": seeded["prompt_id"],
                "versions": [1, 2],
                "snapshot_id": seeded["snapshot_id"],
                "models": ["primary", "secondary"],
                "max_output_tokens": 24,
            }
            yield gateway, public, admin, worker, providers, team, public_key, payload

    return start


async def post_run(admin, path, payload, key="test-run"):
    return await admin.post(path, json=payload, headers={"Idempotency-Key": key})


async def drain(worker, admin, path):
    async with asyncio.timeout(45):
        while True:
            view = (await admin.get(path)).json()
            if view["status"] in {"completed", "cancelled"}:
                return view
            await worker.once()


@pytest.mark.database
async def test_pacing_coordinates_replicas_and_leaves_other_work_runnable(environment, monkeypatch):
    prefix = f"tomato:test:eval:pace:{uuid4()}"
    monkeypatch.setattr("tomato.evaluation_worker.PACING_KEY", prefix)
    async with environment(live_aliases=True) as (_, _, admin, first, providers, team, _, data):
        path = f"/admin/teams/{team}/evaluations"
        small = data | {"models": ["primary", "gemini"], "case_ids": ["missing-item"]}
        runs = [
            UUID((await post_run(admin, path, small, key)).json()["id"]) for key in ("one", "two")
        ]
        first.settings = first.settings.model_copy(
            update={"evaluation_provider_rpm": {"gemini": 1}}
        )
        redis = first.resources.redis
        async with Redis.from_url(first.settings.redis_url.get_secret_value()) as peer:
            second = EvaluationWorker(
                SimpleNamespace(redis=peer, sessions=first.resources.sessions),
                first.client,
                first.settings,
            )
            entries = [await redis.xadd(STREAM, {"run_id": str(run)}) for run in runs]
            await asyncio.gather(
                first.process(entries[0], {"run_id": str(runs[0])}),
                second.process(entries[1], {"run_id": str(runs[1])}),
            )
            assert len(providers["azure_openai"].requests) == 4
            assert len(providers["gemini"].requests) == 1
            lock = f"{prefix}:gemini"
            original_expiry = await redis.pexpiretime(lock)
            assert 0 < await redis.pttl(lock) <= 60_000
            other = await redis.xadd(STREAM, {"run_id": str(runs[1])})
            await second.process(other, {"run_id": str(runs[1])})
            assert len(providers["gemini"].requests) == 1
            assert await redis.pexpiretime(lock) == original_expiry
            # Advance the test key to its expiry without shortening the configured cooldown.
            assert await redis.pexpire(lock, 20)
            await asyncio.sleep(0.05)
            entry = await redis.xadd(STREAM, {"run_id": str(runs[1])})
            await second.process(entry, {"run_id": str(runs[1])})
            assert len(providers["gemini"].requests) == 2
            assert await redis.pexpiretime(lock) > original_expiry
            for run in runs:
                rows = (await admin.get(f"{path}/{run}/results")).json()["items"]
                assert sum(row["accounting"]["confirmed_attempts"] for row in rows) == sum(
                    row["status"] == "scored" for row in rows
                )
                assert (await admin.post(f"{path}/{run}/cancel")).status_code == 200
                rows = (await admin.get(f"{path}/{run}/results")).json()["items"]
                assert all(row["status"] not in {"queued", "claimed", "dispatched"} for row in rows)
            await redis.delete(lock)


async def test_pacing_dependency_failure_and_cancellation(settings, monkeypatch):
    candidates = [
        (uuid4(), "gemini"),
        (uuid4(), "gemini"),
        (uuid4(), "openai"),
        (uuid4(), "azure_openai"),
    ]
    entered = asyncio.Event()

    async def queued(*_):
        return candidates

    calls = []

    async def admit(key, *_args, **options):
        calls.append((key, options))
        if key.endswith("gemini"):
            raise RedisConnectionError("test failure")
        return True

    @asynccontextmanager
    async def session():
        yield object()

    monkeypatch.setattr("tomato.evaluation_worker.pacing_candidates", queued)
    redis = SimpleNamespace(set=admit)
    configuration = settings.model_copy(
        update={"evaluation_provider_rpm": {"gemini": 10, "openai": 20}}
    )
    worker = EvaluationWorker(SimpleNamespace(redis=redis, sessions=session), None, configuration)
    assert await worker.admit_cells(uuid4()) == [candidates[2][0], candidates[3][0]]
    assert calls == [
        ("tomato:eval:pace:v1:gemini", {"nx": True, "px": 6000}),
        ("tomato:eval:pace:v1:openai", {"nx": True, "px": 3000}),
    ]

    async def wait(*_args, **_options):
        entered.set()
        await asyncio.Future()

    redis.set = wait
    async with asyncio.timeout(3):
        task = asyncio.create_task(worker.admit_cells(uuid4()))
        await entered.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task


@pytest.mark.database
async def test_full_comparison_and_isolation(environment):
    async with environment() as (app, public, admin, worker, providers, team, key, data):
        base = f"/admin/teams/{team}/evaluations"
        other, other_key_id, _ = await provision(admin)
        other_seed = await seed(admin, UUID(other))
        assert (
            await post_run(admin, base, data | {"models": ["auto", "primary"]})
        ).status_code == 400
        for foreign in (
            {"prompt_id": other_seed["prompt_id"]},
            {"snapshot_id": other_seed["snapshot_id"]},
            {"key_id": other_key_id},
        ):
            assert (await post_run(admin, base, data | foreign)).status_code == 404
        create = await post_run(admin, base, data)
        assert create.status_code == 202, create.text
        run = create.json()
        path = f"{base}/{run['id']}"
        assert run["progress"] == {"queued": 64}
        repeated = await post_run(admin, base, data | {"models": list(reversed(data["models"]))})
        assert repeated.json()["id"] == run["id"]
        assert (await post_run(admin, base, data | {"max_output_tokens": 23})).status_code == 409
        assert (await admin.get(path.replace(team, other))).status_code == 404
        assert (await public.get("/internal/evaluations/models", headers=key)).status_code == 401
        assert (await admin.get(path + "/results?limit=5")).json()["next_offset"] == 5

        worker.settings = worker.settings.model_copy(update={"evaluation_recovery_seconds": 60})
        await worker.once()
        assert await worker.resources.redis.exists(INSTANCE_HEARTBEAT)
        await worker.once()
        assert (await admin.get(path)).json()["progress"]["queued"] == 48
        prompt = f"/admin/teams/{team}/prompts/{data['prompt_id']}"
        assert (await admin.post(prompt + "/promote", json={"version": 2})).status_code == 200
        datasets = (await admin.get(f"/admin/teams/{team}/datasets")).json()["items"]
        dataset = datasets[0]["id"]
        snapshots = f"/admin/teams/{team}/datasets/{dataset}/snapshots"
        old_case = (await admin.get(f"{snapshots}/1/cases/missing-item")).json()
        assert (
            await admin.post(snapshots, json={"cases": [old_case | {"expected": "REJECT"}]})
        ).status_code == 201
        assert (await drain(worker, admin, path))["progress"] == {"scored": 64}
        assert (await admin.get("/admin/evaluations/ready")).status_code == 200
        rows = (await admin.get(path + "/results?limit=100")).json()["items"]
        assert (
            len(rows)
            == len({(row["prompt_version"], row["model"], row["case_identifier"]) for row in rows})
            == 64
        )
        assert all(
            row["execution"]["provider"] == ("openai" if row["model"] == "primary" else "gemini")
            for row in rows
        )
        assert all(row["accounting"]["confirmed_attempts"] == 1 for row in rows)
        assert all((row["score_reason"] == "matched") == row["correct"] for row in rows)
        assert all(
            row["correct"]
            for row in rows
            if (row["model"] == "primary" and row["case_identifier"] == "missing-item")
        )
        assert len(providers["openai"].requests) == len(providers["gemini"].requests) == 32
        assert not app.state.embedding.calls
        events = app.state.trace_publisher.events
        assert len(events) == len({event.request_id for event in events}) == 64
        assert all(event.details.cache_status == "bypass" for event in events)
        assert all(event.details.evaluation.run_id == UUID(run["id"]) for event in events)
        await persist_tests_traces(app, app.state.router.settings)
        first = rows[0]
        trace = (await admin.get(f"/admin/traces/{first['request_id']}?team_id={team}")).json()
        assert trace["details"]["evaluation"]["cell_id"] == first["id"]
        assert "APPROVE" not in str(trace) and TOKEN not in str(trace)
        comparison = (await admin.get(path + "/comparison")).json()
        assert len(comparison) == 4
        assert all(row["expected"] == row["completed"] == 16 for row in comparison)
        assert all(
            0 < row["correct"] < 16 and row["confirmed_attempts"] == 16 for row in comparison
        )
        assert sum(Decimal(group["confirmed_inr"]) for group in comparison) == sum(
            Decimal(row["accounting"]["confirmed_inr"]) for row in rows
        )


@pytest.mark.database
async def test_crash_fencing_redis_recovery_and_cancellation(environment, monkeypatch):
    async with environment() as (_, _, admin, worker, providers, team, _, payload):
        base = f"/admin/teams/{team}/evaluations"
        run = (
            await post_run(admin, base, payload | {"case_ids": ["missing-item", "delayed-order"]})
        ).json()
        run_id = UUID(run["id"])
        path = f"{base}/{run_id}"
        redis = worker.resources.redis
        original = redis.xadd

        async def unavailable(*_args, **_kwargs):
            raise RedisConnectionError("offline")

        monkeypatch.setattr(redis, "xadd", unavailable)
        with pytest.raises(RedisConnectionError):
            await worker.once()
        monkeypatch.setattr(redis, "xadd", original)
        assert (await admin.get(path)).json()["progress"] == {"queued": 8}

        async def take_one():
            async with worker.resources.sessions.begin() as session:
                (job,) = await claim(session, run_id, 1, 20)
                return job

        lost_before, lost_after = await asyncio.gather(take_one(), take_one())
        assert lost_before[0] != lost_after[0]
        assert (
            await worker.client.post(
                f"/internal/evaluations/cells/{lost_after[0]}",
                json={"lease_id": str(lost_after[1])},
            )
        ).status_code == 200
        async with worker.resources.sessions.begin() as session:
            await session.execute(
                update(EvaluationCell)
                .where(EvaluationCell.id.in_([lost_before[0], lost_after[0]]))
                .values(lease_until=func.now())
            )
            await recover(session)
            await session.execute(
                update(EvaluationRun)
                .where(EvaluationRun.id == run_id)
                .values(next_dispatch_at=func.now())
            )
        for cell, lease, _ in (lost_before, lost_after):
            assert (
                await worker.client.post(
                    f"/internal/evaluations/cells/{cell}", json={"lease_id": str(lease)}
                )
            ).status_code == 409
            async with worker.resources.sessions.begin() as session:
                assert not await complete_cell(
                    session, cell, lease, correct=True, failure=None, uncertain=False, latency=1
                )
        # Reclaim a real PEL entry left by a dead Redis consumer.
        await original(STREAM, {"run_id": str(run_id)})
        await redis.xreadgroup(GROUP, "dead-worker", {STREAM: ">"}, count=1)
        worker.settings.evaluation_claim_idle_seconds = (
            0  # Explicit immediate reclaim in this test.
        )
        await worker.once()
        assert not (await redis.xpending(STREAM, GROUP))["pending"]
        result = await drain(worker, admin, path)
        assert result["progress"] == {"scored": 7, "indeterminate": 1}
        uncertain = (await admin.get(f"{path}/results/{lost_after[0]}")).json()
        assert uncertain["accounting"]["confirmed_attempts"] == 1
        duplicate = await original(STREAM, {"run_id": str(run_id)})
        await worker.process(duplicate, {b"run_id": str(run_id).encode()})
        assert sum(len(p.requests) for p in providers.values()) == 8

        cancelled = (
            await post_run(admin, base, payload | {"case_ids": ["missing-item"]}, "cancel")
        ).json()
        cancel_id = UUID(cancelled["id"])
        async with worker.resources.sessions.begin() as session:
            dispatched, work = await claim(session, cancel_id, 2, 20)
        assert (
            await worker.client.post(
                f"/internal/evaluations/cells/{dispatched[0]}",
                json={"lease_id": str(dispatched[1])},
            )
        ).status_code == 200
        assert (await admin.post(f"{base}/{cancel_id}/cancel")).json()["progress"] == {
            "cancelled": 3,
            "dispatched": 1,
        }
        assert (
            await worker.client.post(
                f"/internal/evaluations/cells/{work[0]}", json={"lease_id": str(work[1])}
            )
        ).status_code == 409
        async with worker.resources.sessions.begin() as session:
            assert await complete_cell(
                session,
                dispatched[0],
                dispatched[1],
                correct=True,
                failure=None,
                uncertain=False,
                latency=25,
            )
        stopped = (await admin.get(f"{base}/{cancel_id}")).json()
        assert stopped["status"] == "cancelled" and stopped["progress"] == {
            "cancelled": 3,
            "scored": 1,
        }


@pytest.mark.database
async def test_failed_result_write_preserves_sibling_results(environment, monkeypatch):
    async with environment() as (_, _, admin, worker, providers, team, _, payload):
        base = f"/admin/teams/{team}/evaluations"
        run = (await post_run(admin, base, payload | {"case_ids": ["missing-item"]})).json()
        path = f"{base}/{run['id']}"
        failed_cells = []

        async def fail_one_write(session, cell_id, *args, **kwargs):
            if not failed_cells:
                failed_cells.append(cell_id)
                raise SQLAlchemyError("simulated persistence failure")
            return await complete_cell(session, cell_id, *args, **kwargs)

        monkeypatch.setattr("tomato.evaluation_worker.complete_cell", fail_one_write)
        await worker.once()
        assert (await admin.get(path)).json()["progress"] == {"scored": 3, "dispatched": 1}
        async with worker.resources.sessions.begin() as session:
            await session.execute(
                update(EvaluationCell)
                .where(EvaluationCell.id == failed_cells[0])
                .values(lease_until=func.now())
            )
            await recover(session)
        assert (await admin.get(path)).json()["progress"] == {"scored": 3, "indeterminate": 1}
        cell = (await admin.get(f"{path}/results/{failed_cells[0]}")).json()
        assert cell["accounting"]["confirmed_attempts"] == 1
        assert sum(len(provider.requests) for provider in providers.values()) == 4


@pytest.mark.database
async def test_verification_smoke_with_mocked_azure_and_gemini(environment):
    async with environment(live_aliases=True) as (app, _, admin, worker, providers, _, _, _):
        await worker.once()
        stop = asyncio.Event()

        async def process():
            while not stop.is_set():
                await worker.once()
                await persist_tests_traces(app, worker.settings)

        async with asyncio.TaskGroup() as tasks:
            tasks.create_task(process())
            try:
                report = await verify(
                    admin,
                    SimpleNamespace(
                        mode="smoke",
                        budget_tokens=80_000,
                        budget_inr=Decimal("25"),
                        wait_seconds=10,
                    ),
                )
            finally:
                stop.set()
        assert report["findings"] == []
        assert report["run"]["progress"] == {"scored": 8}
        assert len(providers["azure_openai"].requests) == len(providers["gemini"].requests) == 4


@pytest.mark.database
async def test_strict_failure_config_drift_and_budget(environment):
    class Failure(Answers):
        async def complete(self, request, route):
            if self.name == "openai":
                raise ProviderError("upstream_server", upstream_status=503)
            return await super().complete(request, route)

    async with environment(Failure) as (app, _, admin, worker, providers, team, _, data):
        base = f"/admin/teams/{team}/evaluations"
        small = data | {"case_ids": ["missing-item"]}
        run = (await post_run(admin, base, small)).json()
        path = f"{base}/{run['id']}"
        assert (await drain(worker, admin, path))["progress"] == {"failed": 2, "scored": 2}
        rows = (await admin.get(path + "/results")).json()["items"]
        assert all(
            row["accounting"]["unconfirmed_attempts"] == 1
            for row in rows
            if row["model"] == "primary"
        )
        assert len(providers["gemini"].requests) == 2
        metric = (await admin.get(path + "/comparison")).json()[0]
        assert metric["end_to_end_accuracy"] == 0 and metric["successful_response_accuracy"] is None
        assert metric["confirmed_inr"] is None

        changed = (await post_run(admin, base, small, "drift")).json()
        app.state.router.scopes["primary"] = "changed-after-submit"
        assert (
            await admin.patch(f"/admin/teams/{team}", json={"budget_tokens": 0})
        ).status_code == 200
        path = f"{base}/{changed['id']}"
        await drain(worker, admin, path)
        failures = {row["failure"] for row in (await admin.get(path + "/results")).json()["items"]}
        assert failures == {"evaluation_deployment_changed", "token_budget_exceeded"}
        assert len(providers["gemini"].requests) == 2

        # Reuse the team's existing admission key across evaluation and ordinary calls.
        assert (
            await admin.patch(f"/admin/teams/{team}/keys/{data['key_id']}", json={"rpm": 1})
        ).status_code == 200
        limited = (await post_run(admin, base, small, "rpm")).json()
        path = f"{base}/{limited['id']}"
        await drain(worker, admin, path)
        assert {row["failure"] for row in (await admin.get(path + "/results")).json()["items"]} == {
            "rate_limit_exceeded"
        }


@pytest.mark.parametrize(
    ("kind", "expected", "path", "output", "correct"),
    [
        ("exact_match", "APPROVE", None, "approve", False),
        ("normalized_exact_match", "eligible", None, " not eligible ", False),
        ("normalized_exact_match", "APPROVE", None, "  Approve \n", True),
        ("json_field_equals", True, ["results", 0], "{" + '"results":[1]}', False),
        ("json_field_equals", True, ["results", 0], "{" + '"results":[true]}', True),
        ("json_field_equals", True, ["results"], "{", False),
        ("json_field_equals", True, ["results"], '{"results":false,"results":true}', False),
        ("json_field_equals", None, ["results"], "{}", False),
        ("normalized_exact_match", "APPROVE", None, "", False),
    ],
)
def test_scoring(kind, expected, path, output, correct):
    case = EvaluationCase.model_validate(
        {
            "identifier": "case",
            "variables": {},
            "expected": expected,
            "evaluator_type": kind,
            "evaluator_config": {"path": path} if path is not None else None,
        }
    )
    assert score(case, output) is correct


def test_comparison_counts_failed_cost_and_all_expected_cases():
    cells = [
        SimpleNamespace(
            prompt_version=1,
            model="primary",
            request_id=str(index),
            status=status,
            correct=status == "scored",
            latency_ms=latency,
        )
        for index, (status, latency) in enumerate(
            (("scored", 10), ("failed", 30), ("queued", None))
        )
    ]
    entry = dict(prompt_tokens=5, completion_tokens=1, total_tokens=6)
    ledger = {
        "0": [("confirmed", SimpleNamespace(charge_inr=Decimal("0.00001"), **entry))],
        "1": [
            ("confirmed", SimpleNamespace(charge_inr=Decimal("0.00002"), **entry)),
            ("unconfirmed", None),
            ("dispatched", None),
        ],
        "2": [],
    }
    (summary,) = comparison(cells, ledger)
    assert summary.end_to_end_accuracy == summary.execution_success_rate == 1 / 3
    assert summary.successful_response_accuracy == 1
    assert summary.confirmed_inr == Decimal("0.00003")
    assert summary.average_confirmed_inr == Decimal("0.000015")
    assert summary.unconfirmed_attempts == summary.outstanding_attempts == 1
    assert summary.p50_latency_ms == 20 and summary.p95_latency_ms == 29


def test_sanitized_score_reasons():
    case = SimpleNamespace(
        evaluator_type="json_field_equals",
        expected=True,
        evaluator_config=SimpleNamespace(path=["x"]),
    )
    assert score_reason(case, None, refusal="private") == "provider_refusal"
    assert score_reason(case, "", "length") == "output_truncated"
    assert score_reason(case, "", "content_filter") == "incomplete_output"
    assert score_reason(case, "") == "empty_output"
    assert score_reason(case, "x" * 32769) == "output_too_large"
    assert score_reason(case, "{") == "invalid_json"
    assert score_reason(case, "{}") == "missing_field"
    assert score_reason(case, '{"x":1}') == "type_mismatch"
    assert score_reason(case, '{"x":false}') == "value_mismatch"
    assert score_reason(case, '{"x":true}') == "matched"
