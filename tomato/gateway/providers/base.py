from collections.abc import AsyncGenerator
from typing import Protocol

from tomato.contracts.chat import ChatRequest, Completion, CompletionChunk
from tomato.gateway.providers.config import ProviderName, RouteConfig
from tomato.runtime import ApiError


class ProviderError(ApiError):
    pass


class Provider(Protocol):
    name: ProviderName

    async def complete(self, request: ChatRequest, route: RouteConfig) -> Completion: ...

    def stream(
        self, request: ChatRequest, route: RouteConfig
    ) -> AsyncGenerator[CompletionChunk]: ...

    async def aclose(self) -> None: ...
