from collections.abc import AsyncGenerator
from typing import Protocol

from tomato.contracts.chat import ChatRequest, Completion, CompletionChunk
from tomato.gateway.providers.config import ProviderName, RouteConfig
from tomato.gateway.resilience.errors import ProviderError as ProviderError


class Provider(Protocol):
    name: ProviderName

    async def complete(self, request: ChatRequest, route: RouteConfig) -> Completion: ...

    def stream(
        self, request: ChatRequest, route: RouteConfig, *, deadline: float | None = None
    ) -> AsyncGenerator[CompletionChunk]: ...

    async def aclose(self) -> None: ...
