import asyncio
import json
from collections.abc import AsyncGenerator, AsyncIterator
from ssl import SSLContext

import httpx
from anyio import CancelScope

from tomato.contracts.chat import ChatRequest, Completion, CompletionChunk, Usage
from tomato.gateway.providers.config import GatewaySettings, ProviderName, RouteConfig
from tomato.gateway.resilience.errors import ProviderError, retry_after_seconds

# Limit optional work after a valid application terminal event. The final
# transport read can overshoot this byte cap by one received chunk.
MAX_STREAM_DRAIN_BYTES = 65_536
DRAIN_DEADLINE_MARGIN_SECONDS = 0.01

SAFETY_CODES = {
    "content_filter",
    "content_policy_violation",
    "responsibleaipolicyviolation",
    "prohibited_content",
    "safety",
}


def is_safety_error(frame: object) -> bool:
    error = frame.get("error") if isinstance(frame, dict) else None
    if not isinstance(error, dict):
        return False
    inner = error.get("innererror")
    codes = [error.get("code"), inner.get("code") if isinstance(inner, dict) else None]
    return any(isinstance(code, str) and code.casefold() in SAFETY_CODES for code in codes)


async def check_status(response: httpx.Response) -> None:
    status = response.status_code
    if response.is_success:
        return
    if status == 429:
        raise ProviderError(
            "rate_limit",
            upstream_status=status,
            retry_after=retry_after_seconds(response.headers.get("Retry-After")),
        )
    if status in (408, 504):
        raise ProviderError(
            "timeout",
            upstream_status=status,
            retry_after=retry_after_seconds(response.headers.get("Retry-After")),
        )
    if status in (400, 403, 422):
        try:
            async with asyncio.timeout(0.25):
                frame = json.loads(await read_limited(response, 65536))
        except (ValueError, RecursionError, ProviderError, TimeoutError, httpx.HTTPError):
            frame = None
        if is_safety_error(frame):
            raise ProviderError("safety", upstream_status=status)
    if status in (400, 413, 422):
        raise ProviderError("request_rejected", upstream_status=status)
    if status >= 500:
        raise ProviderError(
            "upstream_server",
            upstream_status=status,
            retry_after=retry_after_seconds(response.headers.get("Retry-After")),
        )
    raise ProviderError("upstream_auth", upstream_status=status)


async def read_limited(response: httpx.Response, limit: int) -> bytes:
    data = bytearray()
    async for piece in response.aiter_bytes(8192):
        if len(data) + len(piece) > limit:
            raise ProviderError("protocol")
        data.extend(piece)
    return bytes(data)


async def sse_events(pieces: AsyncIterator[bytes]) -> AsyncIterator[str]:
    line = bytearray()
    data = bytearray()
    async for piece in pieces:
        lines = piece.split(b"\n")
        for index, part in enumerate(lines):
            if len(data) + len(line) + len(part) > 1_048_576:
                raise ProviderError("protocol")
            line.extend(part)
            if index == len(lines) - 1:
                break
            field, _, value = line.rstrip(b"\r").partition(b":")
            if not line.rstrip(b"\r") and data:
                yield data[:-1].decode("utf-8")
                data.clear()
            elif field == b"data":
                data.extend(value.removeprefix(b" ") + b"\n")
            line.clear()


def azure_stream_chunk(frame: dict) -> CompletionChunk:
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


def index_gemini_tools(chunk: CompletionChunk, by_choice: dict[int, dict[str, int]]) -> None:
    """Number tool calls where Gemini emits IDs without OpenAI delta indices."""
    for choice in chunk.choices:
        if not choice.delta.tool_calls:
            if by_choice.get(choice.index) and choice.finish_reason == "stop":
                choice.model_extra["provider_finish_reason"] = "stop"
                choice.finish_reason = "tool_calls"
            continue
        indices = by_choice.setdefault(choice.index, {})
        for call in choice.delta.tool_calls:
            tool_id = call.get("id")
            index = call.get("index")
            if index is None:
                if isinstance(tool_id, str) and tool_id:
                    index = indices.get(tool_id, max(indices.values(), default=-1) + 1)
                elif len(indices) == 1:
                    index = next(iter(indices.values()))
                else:
                    raise ProviderError("protocol")
                call["index"] = index
            if type(index) is not int or index < 0:
                raise ProviderError("protocol")
            if isinstance(tool_id, str) and tool_id:
                if indices.get(tool_id, index) != index or (
                    tool_id not in indices and index in indices.values()
                ):
                    raise ProviderError("protocol")
                indices[tool_id] = index
        if indices and choice.finish_reason == "stop":
            choice.model_extra["provider_finish_reason"] = "stop"
            choice.finish_reason = "tool_calls"


class CompatibleProvider:
    """HTTPX transport for the three OpenAI-compatible upstream endpoints."""

    def __init__(
        self,
        name: ProviderName,
        settings: GatewaySettings,
        transport: httpx.AsyncBaseTransport | None = None,
        *,
        ssl_context: SSLContext | None = None,
    ):
        self.name = name
        self.deadline = settings.provider_deadline_seconds
        self.drain_seconds = settings.provider_stream_drain_seconds
        credential = getattr(settings, f"{name}_chat_api_key").get_secret_value()
        endpoint = str(getattr(settings, f"{name}_chat_base_url"))
        headers = (
            {"api-key": credential}
            if name == "azure_openai"
            else {"Authorization": f"Bearer {credential}"}
        )
        headers["Accept-Encoding"] = "identity"
        self.client = httpx.AsyncClient(
            base_url=endpoint.rstrip("/") + "/",
            headers=headers,
            timeout=httpx.Timeout(
                settings.provider_read_timeout_seconds,
                connect=settings.provider_connect_timeout_seconds,
            ),
            limits=httpx.Limits(
                max_connections=settings.provider_max_connections,
                max_keepalive_connections=settings.provider_max_keepalive_connections,
                keepalive_expiry=settings.provider_keepalive_expiry_seconds,
            ),
            verify=ssl_context if ssl_context is not None else True,
            trust_env=False,
            transport=transport,
        )

    def payload(self, request: ChatRequest, route: RouteConfig) -> dict:
        payload = request.model_dump(mode="json", by_alias=True, exclude_none=True)
        payload["model"] = route.upstream_model
        if self.name == "gemini":
            # The compatibility endpoint uses max_tokens and the system role.
            if "max_completion_tokens" in payload:
                raise ProviderError("request_rejected")
            if any(message.role == "developer" for message in request.messages):
                raise ProviderError("request_rejected")
        if request.stream and route.supports_stream_usage:
            payload["stream_options"] = {"include_usage": True}
        elif not route.supports_stream_usage:
            payload.pop("stream_options", None)
        return payload

    async def complete(self, request: ChatRequest, route: RouteConfig) -> Completion:
        frame = None
        try:
            async with (
                asyncio.timeout(self.deadline),
                self.client.stream(
                    "POST", "chat/completions", json=self.payload(request, route)
                ) as response,
            ):
                await check_status(response)
                frame = json.loads(await read_limited(response, 8_388_608))
                if is_safety_error(frame):
                    raise ProviderError("safety")
                completion = Completion.model_validate(frame)
                if self.name == "gemini":
                    for choice in completion.choices:
                        if choice.message.tool_calls and choice.finish_reason == "stop":
                            choice.model_extra["provider_finish_reason"] = "stop"
                            choice.finish_reason = "tool_calls"
                return completion
        except httpx.ConnectTimeout:
            raise ProviderError("connect_timeout", nonbillable=True) from None
        except httpx.ReadTimeout:
            raise ProviderError("read_timeout") from None
        except (TimeoutError, httpx.TimeoutException):
            raise ProviderError("timeout") from None
        except httpx.ConnectError:
            raise ProviderError("transport", nonbillable=True) from None
        except httpx.HTTPError:
            raise ProviderError("transport") from None
        except (ValueError, RecursionError):
            usage = None
            if isinstance(frame, dict) and frame.get("usage") is not None:
                try:
                    usage = Usage.model_validate(frame["usage"])
                except ValueError:
                    pass
            raise ProviderError("protocol", usage=usage) from None

    async def drain_stream_tail(
        self, response: httpx.Response, pieces: AsyncIterator[bytes], deadline: float
    ) -> None:
        # Only a complete logical SSE stream reaches here. The original byte
        # iterator must reach HTTP EOF before HTTPX can reuse the connection.
        # No extra data is interpreted or forwarded after the terminal event.
        now = asyncio.get_running_loop().time()
        if (
            not self.drain_seconds
            or deadline - now <= self.drain_seconds + DRAIN_DEADLINE_MARGIN_SECONDS
            or response.headers.get("content-encoding", "identity").casefold() != "identity"
        ):
            return
        remaining = MAX_STREAM_DRAIN_BYTES
        try:
            async with asyncio.timeout_at(now + self.drain_seconds):
                async for piece in pieces:
                    remaining -= len(piece)
                    if remaining <= 0:
                        return
        except (TimeoutError, httpx.HTTPError):
            # A timeout or broken HTTP tail after [DONE] only forfeits reuse.
            # External cancellation still propagates, and close runs in finally.
            pass

    async def stream(
        self, request: ChatRequest, route: RouteConfig, *, deadline: float | None = None
    ) -> AsyncGenerator[CompletionChunk]:
        provider_deadline = asyncio.get_running_loop().time() + self.deadline
        deadline = provider_deadline if deadline is None else min(deadline, provider_deadline)
        response = None
        events = None
        pieces = None
        logical_complete = False
        try:
            upstream_request = self.client.build_request(
                "POST",
                "chat/completions",
                json=self.payload(request, route),
                headers={"Accept": "text/event-stream"},
            )
            async with asyncio.timeout_at(deadline):
                response = await self.client.send(upstream_request, stream=True)
                await check_status(response)
            if (
                response.headers.get("content-type", "").split(";")[0].strip()
                != "text/event-stream"
            ):
                raise ProviderError("protocol")

            finished = False
            tool_indices: dict[int, dict[str, int]] = {}
            pieces = response.aiter_bytes()
            events = sse_events(pieces)
            while True:
                # Each timeout scope ends before yielding control to the HTTP response.
                async with asyncio.timeout_at(deadline):
                    event = await anext(events, None)
                if event == "[DONE]" and finished:
                    logical_complete = True
                    await self.drain_stream_tail(response, pieces, deadline)
                    return
                if event is None or event == "[DONE]":
                    raise ProviderError("protocol")
                frame = json.loads(event)
                if is_safety_error(frame):
                    raise ProviderError("safety")
                if not isinstance(frame, dict) or "error" in frame:
                    raise ProviderError("protocol")
                chunk = (
                    azure_stream_chunk(frame)
                    if self.name == "azure_openai"
                    else CompletionChunk.model_validate(frame)
                )
                if self.name == "gemini":
                    index_gemini_tools(chunk, tool_indices)
                elif any(
                    call.get("index") is None
                    for choice in chunk.choices
                    for call in choice.delta.tool_calls or []
                ):
                    raise ProviderError("protocol")
                finished |= any(
                    choice.index == 0 and choice.finish_reason for choice in chunk.choices
                )
                yield chunk
        except httpx.ConnectTimeout:
            raise ProviderError("connect_timeout", nonbillable=response is None) from None
        except httpx.ReadTimeout:
            raise ProviderError("read_timeout") from None
        except (TimeoutError, httpx.TimeoutException):
            raise ProviderError("timeout") from None
        except httpx.ConnectError:
            raise ProviderError("transport", nonbillable=response is None) from None
        except httpx.HTTPError:
            raise ProviderError("transport") from None
        except (ValueError, RecursionError):
            raise ProviderError("protocol") from None
        finally:
            if response is not None:
                with CancelScope(shield=True):
                    try:
                        if events is not None:
                            await events.aclose()
                        if pieces is not None:
                            await pieces.aclose()
                    finally:
                        try:
                            await response.aclose()
                        except httpx.HTTPError:
                            if not logical_complete:
                                raise

    async def aclose(self) -> None:
        await self.client.aclose()
