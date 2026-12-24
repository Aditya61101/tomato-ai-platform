import asyncio
from decimal import Decimal

import httpx
import pytest
from asgi_lifespan import LifespanManager
from sqlalchemy import func, select, text
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from tests.conftest import ROUTES, FakeProvider, FakePublisher, app_client
from tests.test_gateway import PROMPT
from tomato.accounting.service import EVALUATOR_SCOPE_LOCK_ID, Accounting, lock_evaluator_scope
from tomato.db.models import Team
from tomato.db.phase2 import TeamUsageWindow, UsageReservation
from tomato.gateway.app import create_app
from tomato.gateway.evaluator import MAX_TEAM_BODY_BYTES
from tomato.gateway.providers.config import GatewaySettings

TEAM_PATH = "/api/eval/team"


async def test_provisioning_kill_switch_and_chunked_body_limit(settings, fake_providers):
    async def oversized():
        yield b" " * MAX_TEAM_BODY_BYTES
        yield b"{}"

    app = create_app(
        settings.model_copy(update={"eval_provisioning_enabled": False}),
        provider_factory=fake_providers[1],
        publisher_factory=FakePublisher,
    )
    async with app_client(app) as client:
        assert (await client.post(TEAM_PATH, content=oversized())).status_code == 413
        paused = await client.post(TEAM_PATH)
        assert paused.status_code == 503
        assert paused.json()["error"]["code"] == "evaluator_provisioning_disabled"
        assert (await client.get("/api/eval/providers")).json() == {
            "providers": ["gemini", "openai"]
        }


@pytest.mark.database
@pytest.mark.redis
async def test_provisioning_rate_limit_uses_only_trusted_client_ips(
    settings, database, fake_providers
):
    config = GatewaySettings(
        _env_file=None,
        **(
            settings.model_dump()
            | database
            | {"eval_provisioning_ip_rpm": 1, "eval_provisioning_global_rpm": 3}
        ),
    )
    app = create_app(config, provider_factory=fake_providers[1], publisher_factory=FakePublisher)
    async with LifespanManager(app) as manager:
        proxied = ProxyHeadersMiddleware(manager.app, trusted_hosts="172.30.88.2")

        async def issue(source, supplied):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=proxied, client=(source, 1234)),
                base_url="http://gateway.test",
            ) as client:
                return await client.post(TEAM_PATH, headers={"X-Forwarded-For": supplied})

        assert (await issue("198.51.100.1", "203.0.113.1")).status_code == 200
        spoof = await issue("198.51.100.1", "203.0.113.2")
        assert spoof.status_code == 429
        assert spoof.json()["error"]["code"] == "evaluator_provisioning_rate_exceeded"
        assert int(spoof.headers["Retry-After"]) in range(1, 61)
        assert (await issue("172.30.88.2", "198.51.100.2")).status_code == 200
        assert (await issue("172.30.88.2", "::ffff:198.51.100.2")).status_code == 429
        responses = await asyncio.gather(
            issue("172.30.88.2", "198.51.100.3"), issue("172.30.88.2", "198.51.100.4")
        )
        assert sorted(response.status_code for response in responses) == [200, 429]


@pytest.mark.database
async def test_provisioning_durable_capacity_is_atomic(settings, database, fake_providers):
    config = GatewaySettings(_env_file=None, **(settings.model_dump() | database))
    app = create_app(config, provider_factory=fake_providers[1], publisher_factory=FakePublisher)
    async with app_client(app) as client:
        async with app.state.resources.sessions() as session:
            count = await session.scalar(
                select(func.count()).select_from(Team).where(Team.is_evaluator)
            )
        config.eval_provisioning_max_teams = count + 1
        results = await asyncio.gather(*(client.post(TEAM_PATH) for _ in range(4)))
        assert sorted(result.status_code for result in results) == [200, 429, 429, 429]
        assert {r.json()["error"]["code"] for r in results if r.status_code == 429} == {
            "evaluator_provisioning_capacity_exceeded"
        }


@pytest.mark.database
async def test_aggregate_cap_serializes_reservations_and_counts_hold_and_actual(settings, database):
    entered = asyncio.Event()
    finish = asyncio.Event()

    class HeldProvider(FakeProvider):
        async def complete(self, request, route):
            result = await super().complete(request, route)
            if len(self.requests) == 1:
                entered.set()
                async with asyncio.timeout(10):
                    await finish.wait()
                return result.model_copy(update={"usage": None})
            return result

    provider = HeldProvider("openai")
    route = ROUTES[0] | {
        "price_currency": "INR",
        "input_per_million": "0",
        "output_per_million": "1000000",
    }
    config = GatewaySettings(
        _env_file=None, **(settings.model_dump() | database | {"provider_routes": [route]})
    )
    app = create_app(config, provider_factory=lambda *_: provider, publisher_factory=FakePublisher)
    async with app_client(app) as client:
        async with app.state.resources.sessions() as session:
            baseline = await session.scalar(
                select(
                    func.coalesce(
                        func.sum(
                            TeamUsageWindow.confirmed_inr
                            + TeamUsageWindow.reserved_inr
                            + TeamUsageWindow.unconfirmed_inr
                        ),
                        0,
                    )
                )
                .join(Team)
                .where(Team.is_evaluator)
            )
        app.state.router.accounting.evaluator_budget_inr = baseline + Decimal(110)
        first = (await client.post(TEAM_PATH)).json()["api_key"]
        second = (await client.post(TEAM_PATH)).json()["api_key"]

        async def chat(key: str, tokens: int):
            return await client.post(
                "/v1/chat/completions",
                headers={"Authorization": f"Bearer {key}"},
                json=PROMPT | {"model": "unknown-routes-by-policy", "max_tokens": tokens},
            )

        async def rejected(key, tokens):
            result = await chat(key, tokens)
            assert result.status_code == 429
            assert result.json()["error"]["code"] == "evaluator_budget_exceeded"

        tasks = {}
        try:
            async with app.state.resources.sessions.begin() as session:
                await lock_evaluator_scope(session)
                tasks = {asyncio.create_task(chat(key, 100)): key for key in (first, second)}
                # Ensure both teams reach the same financial lock before either can reserve.
                async with asyncio.timeout(2):
                    while (  # noqa: ASYNC110 - PostgreSQL lock state has no notification.
                        await session.scalar(
                            text(
                                "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' "
                                "AND classid = 0 AND objid = :lock_id AND NOT granted"
                            ),
                            {"lock_id": EVALUATOR_SCOPE_LOCK_ID},
                        )
                        < 2
                    ):
                        await asyncio.sleep(0.01)
            await asyncio.wait_for(entered.wait(), timeout=5)
            done, pending = await asyncio.wait(
                tasks, timeout=2, return_when=asyncio.FIRST_COMPLETED
            )
            assert len(done) == len(pending) == 1
            denied = next(iter(done))
            loser = tasks[denied]
            assert denied.result().status_code == 429
            assert denied.result().json()["error"]["code"] == "evaluator_budget_exceeded"
        finally:
            finish.set()
            outcomes = await asyncio.gather(*tasks, return_exceptions=True)
        result = next(response for response in outcomes if response.status_code == 200)
        assert result.status_code == 200 and result.json()["usage"] is None
        await rejected(loser, 100)
        result = await chat(loser, 10)
        assert result.status_code == 200 and result.json()["usage"]["total_tokens"] == 13
        await rejected(loser, 9)

        async with app.state.resources.sessions() as session:
            hold = await session.scalar(
                select(UsageReservation).where(
                    UsageReservation.route == "primary",
                    UsageReservation.output_limit == 100,
                    UsageReservation.state == "unconfirmed",
                    UsageReservation.input_price == 0,
                )
            )
            assert hold is not None
        accounting = Accounting(app.state.resources.sessions, 3)
        await accounting.reconcile(hold.team_id, hold.id, None, "phase6b-test-release")
        assert (await chat(loser, 100)).status_code == 200
