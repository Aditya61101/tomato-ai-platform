import asyncio
import json
from collections.abc import AsyncGenerator, AsyncIterator

import httpx
from anyio import CancelScope
from pydantic import ValidationError

from tomato.contracts.chat import ChatRequest, Completion, CompletionChunk
from tomato.gateway.providers.base import ProviderError
from tomato.gateway.providers.config import GatewaySettings, ProviderName, RouteConfig


def protocol_error() -> ProviderError:
    return ProviderError(
        502, "provider_protocol_error", "Invalid upstream response.", "server_error"
    )


def timeout_error() -> ProviderError:
    return ProviderError(504, "provider_timeout", "The provider timed out.", "server_error")


def transport_error() -> ProviderError:
    return ProviderError(
        502, "provider_unreachable", "The provider connection failed.", "server_error"
    )


def check_status(response: httpx.Response) -> None:
    status = response.status_code
    if response.is_success:
        return
    if status == 429:
        raise ProviderError(
            429, "provider_rate_limit", "The provider is rate limited.", "rate_limit_error"
        )
    if status in (408, 504):
        raise timeout_error()
    if status in (400, 413, 422):
        raise ProviderError(400, "provider_rejected_request", "The provider rejected the request.")
    raise ProviderError(
        502, "provider_error", "The provider could not complete the request.", "server_error"
    )


async def sse_events(lines: AsyncIterator[str]) -> AsyncIterator[str]:
    data: list[str] = []
    async for line in lines:
        if not line:
            if data:
                yield "\n".join(data)
                data.clear()
            continue
        field, separator, value = line.partition(":")
        if field == "data":
            data.append(value.removeprefix(" ") if separator else "")


def azure_stream_chunk(event: str) -> CompletionChunk:
    frame = json.loads(event)
    if not isinstance(frame, dict) or "error" in frame:
        raise protocol_error()
    choices = frame.get("choices")
    annotation = choices == [] and any(
        isinstance(frame.get(field), list)
        for field in ("prompt_filter_results", "prompt_annotations")
    )
    if isinstance(choices, list):
        for choice in choices:
            if isinstance(choice, dict) and isinstance(choice.get("content_filter_results"), dict):
                annotation = True
                if choice.get("delta") is None:
                    choice["delta"] = {}
    # Azure filter annotations can have a blank object and no token delta.
    if annotation and frame.get("object") == "":
        frame["object"] = "chat.completion.chunk"
    return CompletionChunk.model_validate(frame)


class CompatibleProvider:
    """HTTPX transport for the three OpenAI-compatible upstream endpoints."""

    def __init__(
        self,
        name: ProviderName,
        settings: GatewaySettings,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self.name = name
        self.deadline = settings.provider_deadline_seconds
        credential = getattr(settings, f"{name}_chat_api_key").get_secret_value()
        endpoint = str(getattr(settings, f"{name}_chat_base_url"))
        headers = (
            {"api-key": credential}
            if name == "azure_openai"
            else {"Authorization": f"Bearer {credential}"}
        )
        self.client = httpx.AsyncClient(
            base_url=endpoint.rstrip("/") + "/",
            headers=headers,
            timeout=httpx.Timeout(
                settings.provider_read_timeout_seconds,
                connect=settings.provider_connect_timeout_seconds,
            ),
            trust_env=False,
            transport=transport,
        )

    def payload(self, request: ChatRequest, route: RouteConfig) -> dict:
        payload = request.model_dump(mode="json", by_alias=True, exclude_none=True)
        payload["model"] = route.upstream_model
        if self.name == "gemini":
            # The compatibility endpoint uses max_tokens and the system role.
            if "max_completion_tokens" in payload:
                raise ProviderError(400, "unsupported_parameter", "Use max_tokens for this model.")
            if any(message.role == "developer" for message in request.messages):
                raise ProviderError(
                    400, "unsupported_parameter", "This model requires system messages."
                )
        return payload

    async def complete(self, request: ChatRequest, route: RouteConfig) -> Completion:
        try:
            async with asyncio.timeout(self.deadline):
                response = await self.client.post(
                    "chat/completions", json=self.payload(request, route)
                )
            check_status(response)
            return Completion.model_validate_json(response.content)
        except (TimeoutError, httpx.TimeoutException):
            raise timeout_error() from None
        except httpx.HTTPError:
            raise transport_error() from None
        except ValidationError:
            raise protocol_error() from None

    async def stream(
        self, request: ChatRequest, route: RouteConfig
    ) -> AsyncGenerator[CompletionChunk]:
        deadline = asyncio.get_running_loop().time() + self.deadline
        response = None
        try:
            upstream_request = self.client.build_request(
                "POST",
                "chat/completions",
                json=self.payload(request, route),
                headers={"Accept": "text/event-stream"},
            )
            async with asyncio.timeout_at(deadline):
                response = await self.client.send(upstream_request, stream=True)
            check_status(response)
            if (
                response.headers.get("content-type", "").split(";")[0].strip()
                != "text/event-stream"
            ):
                raise protocol_error()

            finished = False
            events = sse_events(response.aiter_lines())
            while True:
                # Each timeout scope ends before yielding control to the HTTP response.
                async with asyncio.timeout_at(deadline):
                    event = await anext(events, None)
                if event == "[DONE]" and finished:
                    return
                if event is None or event == "[DONE]":
                    raise protocol_error()
                chunk = (
                    azure_stream_chunk(event)
                    if self.name == "azure_openai"
                    else CompletionChunk.model_validate_json(event)
                )
                finished |= any(
                    choice.index == 0 and choice.finish_reason for choice in chunk.choices
                )
                yield chunk
        except (TimeoutError, httpx.TimeoutException):
            raise timeout_error() from None
        except httpx.HTTPError:
            raise transport_error() from None
        except (ValidationError, json.JSONDecodeError):
            raise protocol_error() from None
        finally:
            if response is not None:
                with CancelScope(shield=True):
                    await response.aclose()

    async def aclose(self) -> None:
        await self.client.aclose()
