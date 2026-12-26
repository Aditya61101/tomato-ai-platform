import asyncio
import os
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import asynccontextmanager

import httpx
import pytest
import pytest_asyncio
from alembic import command
from alembic.config import Config
from asgi_lifespan import LifespanManager
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from tomato.accounting.service import Settlement
from tomato.contracts.chat import ChatRequest, Completion, CompletionChunk
from tomato.gateway.providers.config import GatewaySettings, ProviderName, RouteConfig
from tomato.gateway.resilience.state import Permit, RedisHealth
from tomato.observability.publisher import TracePublisher

SERVICE_CONFIG = {
    "database_url": "postgresql+asyncpg://tomato:test@127.0.0.1:55432/tomato_test",
    "redis_url": "redis://127.0.0.1:56379/0",
    "api_key_pepper": "p" * 48,
}
ROUTES = [
    {
        "provider": "openai",
        "alias": "primary",
        "upstream_model": "test-openai-model",
        "priority": 10,
        "quality_score": 20,
        "price_currency": "USD",
        "input_per_million": "0.12",
        "output_per_million": "0.40",
    },
    {
        "provider": "gemini",
        "alias": "secondary",
        "upstream_model": "test-gemini-model",
        "priority": 20,
        "quality_score": 80,
        "price_currency": "INR",
        "input_per_million": "20.00",
        "output_per_million": "35.00",
    },
    {
        "provider": "azure_openai",
        "alias": "disabled",
        "upstream_model": "test-azure-deployment",
        "enabled": False,
        "priority": 1,
        "price_currency": "USD",
        "input_per_million": "0.15",
        "output_per_million": "0.80",
    },
]
PROVIDER_CONFIG = {
    "provider_routes": ROUTES,
    "enable_eval_hooks": True,
    "openai_chat_api_key": "test-openai-provider-credential",
    "gemini_chat_api_key": "test-gemini-provider-credential",
}


@pytest.fixture
def settings() -> GatewaySettings:
    return GatewaySettings(
        _env_file=None,
        retry_initial_seconds=0,
        retry_max_seconds=0,
        **SERVICE_CONFIG,
        **PROVIDER_CONFIG,
    )


class FakeHealth(RedisHealth):
    def __init__(self, *_args):
        self.open_scopes = set()
        self.observations = {}
        self.outcomes = []

    async def acquire(self, scope):
        return None if scope in self.open_scopes else Permit("test", False)

    async def finish(self, scope, permit, outcome):
        self.outcomes.append((scope, outcome))

    async def latencies(self, scopes, metric):
        return {
            scope: self.observations[scope, metric]
            for scope in scopes
            if (scope, metric) in self.observations
        }

    async def observe(self, scope, metric, milliseconds):
        self.observations[scope, metric] = milliseconds


class FakeProvider:
    def __init__(self, name: ProviderName):
        self.name = name
        self.requests: list[tuple[ChatRequest, RouteConfig]] = []
        self.closed = False

    async def complete(self, request: ChatRequest, route: RouteConfig) -> Completion:
        self.requests.append((request, route))
        return Completion.model_validate(
            {
                "id": "chatcmpl-test",
                "object": "chat.completion",
                "model": route.upstream_model,
                "created": 1,
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": "OK"},
                    },
                ],
                "usage": {"prompt_tokens": 11, "completion_tokens": 2, "total_tokens": 13},
            }
        )

    async def stream(
        self, request: ChatRequest, route: RouteConfig, *, deadline: float | None = None
    ) -> AsyncGenerator[CompletionChunk]:
        self.requests.append((request, route))
        for choices, usage in [
            (
                [
                    {
                        "index": 0,
                        "delta": {"role": "assistant", "content": "OK"},
                        "finish_reason": None,
                    }
                ],
                None,
            ),
            ([{"index": 0, "delta": {}, "finish_reason": "stop"}], None),
            ([], {"prompt_tokens": 11, "completion_tokens": 2, "total_tokens": 13}),
        ]:
            yield CompletionChunk.model_validate(
                {
                    "id": "chatcmpl-test",
                    "object": "chat.completion.chunk",
                    "model": route.upstream_model,
                    "created": 1,
                    "choices": choices,
                    "usage": usage,
                }
            )

    async def aclose(self) -> None:
        self.closed = True


class FakeAdmission:
    async def admit(self, *_args):
        pass

    async def reserve(self, *_args):
        pass

    async def dispatch(self, *_args):
        pass

    async def settle(self, _id, usage, _outcome, *, nonbillable=False):
        if usage is not None:
            return Settlement("confirmed", actual_tokens=usage.total_tokens)
        return Settlement("released" if nonbillable else "unconfirmed")


def fake_admission(*_args):
    fake = FakeAdmission()
    return fake, fake


class FakePublisher(TracePublisher):
    def __init__(self, *_args):
        self.events = []
        self.dropped = 0

    def start(self):
        pass

    async def close(self):
        pass

    def enqueue(self, event):
        self.events.append(event)


@pytest.fixture
def fake_providers():
    providers: dict[ProviderName, FakeProvider] = {}

    def factory(name: ProviderName, _settings: GatewaySettings) -> FakeProvider:
        providers[name] = FakeProvider(name)
        return providers[name]

    return providers, factory


@asynccontextmanager
async def app_client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    async with LifespanManager(app) as manager:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=manager.app), base_url="http://tomato.test"
        ) as client:
            yield client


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
            # This fixture validated an empty dedicated database before creating any test records.
            cleanup = create_async_engine(url, hide_parameters=True)
            try:
                async with cleanup.begin() as connection:
                    await connection.execute(
                        text(
                            "DELETE FROM usage_ledger WHERE reservation_id IN "
                            "(SELECT id FROM usage_reservations WHERE operation_kind = 'embedding')"
                        )
                    )
                    await connection.execute(
                        text("DELETE FROM usage_reservations WHERE operation_kind = 'embedding'")
                    )
            finally:
                await cleanup.dispose()
            await asyncio.to_thread(command.downgrade, config, "base")
