import asyncio
import hmac
import os
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
import pytest_asyncio
from alembic import command
from alembic.config import Config
from redis.asyncio import Redis
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from tests.conftest import SERVICE_CONFIG, app_client
from tests.test_gateway import PROMPT
from tomato.control.app import ControlSettings
from tomato.control.app import create_app as create_control
from tomato.db.keys import KEY_PATTERN
from tomato.db.models import ApiKey, Team
from tomato.gateway.app import create_app as create_gateway
from tomato.gateway.providers.config import GatewaySettings

pytestmark = pytest.mark.database
ADMIN = "a" * 48
ADMIN_AUTH = {"Authorization": f"Bearer {ADMIN}"}


@pytest_asyncio.fixture(scope="session", loop_scope="session")
async def database():
    url = os.environ.get("TOMATO_TEST_DATABASE_URL")
    redis = os.environ.get("TOMATO_TEST_REDIS_URL")
    if not url:
        pytest.skip("Set TOMATO_TEST_DATABASE_URL to run PostgreSQL integration tests.")
    if not redis:
        pytest.fail("Set TOMATO_TEST_REDIS_URL when running PostgreSQL integration tests.")
    if not (make_url(url).database or "").endswith("_test"):
        pytest.fail("Use a dedicated database with a name ending in _test.")
    engine = create_async_engine(url, hide_parameters=True)
    try:
        async with engine.connect() as connection:
            tables = await connection.scalars(
                text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
            )
            if set(tables) - {"alembic_version"}:
                pytest.fail("Use an empty dedicated test database.")
            if await connection.scalar(text("SELECT to_regclass('public.alembic_version')")):
                if await connection.scalar(text("SELECT count(*) FROM alembic_version")):
                    pytest.fail("Use a test database without an applied migration.")
    finally:
        await engine.dispose()

    config = Config("alembic.ini")
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("DATABASE_URL", url)
        await asyncio.to_thread(command.upgrade, config, "head")
        try:
            await asyncio.to_thread(command.downgrade, config, "base")
            await asyncio.to_thread(command.upgrade, config, "head")
            await asyncio.to_thread(command.check, config)
            yield {"database_url": url, "redis_url": redis}
        finally:
            await asyncio.to_thread(command.downgrade, config, "base")


@pytest.fixture
def services(settings, database, fake_providers):
    _, factory = fake_providers
    gateway = create_gateway(
        GatewaySettings(_env_file=None, **(settings.model_dump() | database)),
        provider_factory=factory,
    )
    control = create_control(
        ControlSettings(_env_file=None, **(SERVICE_CONFIG | database), admin_token=ADMIN)
    )
    return gateway, control


async def test_migrations(database):
    engine = create_async_engine(database["database_url"], hide_parameters=True)
    try:
        async with engine.connect() as connection:
            assert (
                await connection.scalar(text("SELECT version_num FROM alembic_version"))
                == "0001_foundation"
            )
            assert await connection.scalar(
                text("SELECT extversion FROM pg_extension WHERE extname = 'vector'")
            )
            names = await connection.scalars(
                text(
                    "SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY tablename"
                )
            )
            assert list(names) == ["alembic_version", "api_keys", "teams"]
    finally:
        await engine.dispose()


async def test_evaluator_concurrent_provisioning_and_key_auth(services, caplog):
    gateway, _ = services
    async with app_client(gateway) as client:
        assert (await client.get("/healthz")).json() == {"status": "ok"}
        assert (await client.get("/readyz")).json() == {"status": "ready"}

        responses = await asyncio.gather(
            client.post("/api/eval/team"),
            client.post("/api/eval/team", json={}),
            client.post(
                "/api/eval/team",
                json={"rpm": 12, "budget_inr": "21.000001", "blocked_topics": ["fraud"]},
            ),
        )
        keys = []
        for response in responses:
            assert response.status_code == 200
            assert response.headers["cache-control"] == "no-store"
            assert set(response.json()) == {"api_key"}
            keys.append(response.json()["api_key"])
        assert len(set(keys)) == 3
        assert all(KEY_PATTERN.fullmatch(key) and key not in caplog.text for key in keys)

        sessions = gateway.state.resources.sessions
        team_ids = set()
        for plaintext in keys:
            digest = hmac.digest(
                SERVICE_CONFIG["api_key_pepper"].encode(), plaintext.encode(), "sha256"
            ).hex()
            async with sessions() as session:
                key = await session.scalar(select(ApiKey).where(ApiKey.digest == digest))
                assert key is not None
                assert key.prefix == plaintext.split(".")[0]
                assert key.digest != plaintext
                assert key.team_id not in team_ids
                team_ids.add(key.team_id)
                team_keys = list(
                    await session.scalars(select(ApiKey).where(ApiKey.team_id == key.team_id))
                )
                assert len(team_keys) == 1
                team = await session.get(Team, key.team_id)
                if plaintext == keys[-1]:
                    assert str(team.budget_inr) == "21.000001"
                    assert key.rpm == 12
                    assert team.blocked_topics == ["fraud"]
                else:
                    assert team.budget_inr is None
                    assert key.rpm == 60
                    assert team.blocked_topics == []

        async def chat(token=None):
            return await client.post(
                "/v1/chat/completions",
                json=PROMPT | {"model": "auto"},
                headers={"Authorization": f"Bearer {token}"} if token else {},
            )

        success = await chat(keys[0])
        assert success.status_code == 200
        assert (await chat()).status_code == 401
        assert (await chat(keys[0][:-1] + ("a" if keys[0][-1] != "a" else "b"))).status_code == 401
        async with sessions.begin() as session:
            for plaintext, changes in [
                (keys[0], {"active": False}),
                (keys[1], {"expires_at": datetime.now(UTC) - timedelta(seconds=1)}),
                (keys[2], {}),
            ]:
                key = await session.scalar(
                    select(ApiKey).where(ApiKey.prefix == plaintext.split(".")[0])
                )
                for field, value in changes.items():
                    setattr(key, field, value)
                if not changes:
                    team = await session.get(Team, key.team_id)
                    team.active = False

        for key in keys:
            response = await chat(key)
            assert response.status_code == 401
            assert response.json()["error"]["code"] == "invalid_api_key"
            assert key not in response.text


async def test_control_plane_scope_and_one_time_keys(services):
    gateway, control = services
    async with app_client(control) as admin, app_client(gateway) as chat:
        assert (await admin.get("/readyz")).status_code == 200
        assert (await admin.get("/admin/teams")).status_code == 401
        admin.headers.update(ADMIN_AUTH)
        first = await admin.post("/admin/teams", json={"name": "First"})
        second = await admin.post("/admin/teams", json={"name": "Second"})
        assert first.status_code == second.status_code == 201
        team_id = first.json()["id"]
        team_keys = f"/admin/teams/{team_id}/keys"
        second_keys = f"/admin/teams/{second.json()['id']}/keys"
        provision = await admin.post(team_keys, json={"name": "gateway access", "rpm": 59})
        assert provision.status_code == 201
        assert provision.headers["cache-control"] == "no-store"
        key = provision.json()
        assert UUID(key["team_id"]) == UUID(team_id)
        assert "digest" not in key
        assert (await admin.get(team_keys)).json() == [
            {name: value for name, value in key.items() if name != "api_key"}
        ]
        assert (await admin.get(second_keys)).json() == []
        assert (
            await admin.patch(f"{second_keys}/{key['id']}", json={"active": False})
        ).status_code == 404
        update = await admin.patch(
            f"/admin/teams/{team_id}",
            json={"default_routing_policy": "fastest", "budget_tokens": 300},
        )
        assert update.json()["default_routing_policy"] == "fastest"
        assert update.json()["budget_tokens"] == 300

        chat.headers["Authorization"] = f"Bearer {key['api_key']}"
        request = PROMPT | {"model": "primary"}
        assert (await chat.post("/v1/chat/completions", json=request)).status_code == 200
        revoked = await admin.patch(f"{team_keys}/{key['id']}", json={"active": False, "rpm": 80})
        assert revoked.json()["active"] is False
        assert revoked.json()["rpm"] == 80
        assert (await chat.post("/v1/chat/completions", json=request)).status_code == 401


async def test_team_policy_update_routes_next_request(services):
    gateway, control = services
    async with app_client(control) as admin, app_client(gateway) as client:
        team = await admin.post("/admin/teams", headers=ADMIN_AUTH, json={"name": "routing-policy"})
        assert team.status_code == 201
        team_url = f"/admin/teams/{team.json()['id']}"
        issued = await admin.post(
            f"{team_url}/keys", headers=ADMIN_AUTH, json={"name": "routing-key"}
        )
        assert issued.status_code == 201
        headers = {"Authorization": f"Bearer {issued.json()['api_key']}"}
        body = PROMPT | {"model": "auto"}
        before = await client.post("/v1/chat/completions", headers=headers, json=body)
        assert before.json()["model"] == "test-openai-model"
        updated = await admin.patch(
            team_url, headers=ADMIN_AUTH, json={"default_routing_policy": "best_quality"}
        )
        assert updated.status_code == 200
        after = await client.post("/v1/chat/completions", headers=headers, json=body)
        assert after.json()["model"] == "test-gemini-model"


async def test_gateway_lifespan_closes_resources(services, monkeypatch):
    gateway, _ = services
    closed = []
    original_close = Redis.aclose

    async def close(client):
        await original_close(client)
        closed.append(client)

    monkeypatch.setattr(Redis, "aclose", close)
    async with app_client(gateway):
        resources = gateway.state.resources
        engine = resources.sessions.kw["bind"]
        original_pool = engine.sync_engine.pool
    assert closed == [resources.redis]
    assert engine.sync_engine.pool is not original_pool
