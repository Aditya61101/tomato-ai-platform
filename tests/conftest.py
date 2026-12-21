from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import asynccontextmanager

import httpx
import pytest
from asgi_lifespan import LifespanManager
from fastapi import FastAPI

from tomato.contracts.chat import ChatRequest, Completion, CompletionChunk
from tomato.gateway.providers.config import GatewaySettings, ProviderName, RouteConfig
from tomato.gateway.resilience.state import Permit, RedisHealth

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
        self, request: ChatRequest, route: RouteConfig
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
