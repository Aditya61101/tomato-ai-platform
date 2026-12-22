import asyncio
import json
from uuid import uuid4

import httpx
import pytest

from tests.conftest import ROUTES, FakeHealth, FakePublisher, app_client, fake_admission
from tests.test_gateway import PROMPT
from tomato.contracts.chat import ChatRequest, CompletionChunk
from tomato.db.keys import Principal
from tomato.gateway import app as gateway_app
from tomato.gateway.providers.base import ProviderError
from tomato.gateway.providers.config import GatewaySettings, RouteConfig
from tomato.gateway.providers.transport import CompatibleProvider
from tomato.gateway.streaming import ChatStream

TOOL_CALL = {
    "id": "call_lookup",
    "type": "function",
    "function": {"name": "lookup", "arguments": '{"id":"101"}'},
}
COMPLETION = {
    "id": "upstream-id",
    "object": "chat.completion",
    "created": 1,
    "model": "reported-model",
    "choices": [
        {
            "index": 0,
            "message": {"role": "assistant", "content": None, "tool_calls": [TOOL_CALL]},
            "finish_reason": "tool_calls",
        }
    ],
}
CHUNK = {
    "id": "upstream-id",
    "object": "chat.completion.chunk",
    "created": 1,
    "model": "reported-model",
    "choices": [
        {"index": 0, "delta": {"role": "assistant", "content": "OK"}, "finish_reason": None}
    ],
}


@pytest.mark.parametrize("index", [0, 1, 2])
async def test_provider_transport_and_tool_messages(settings, index):
    route = RouteConfig.model_validate(ROUTES[index])
    if route.provider == "azure_openai":
        settings = GatewaySettings(
            _env_file=None,
            **settings.model_dump(
                exclude={"azure_openai_chat_base_url", "azure_openai_chat_api_key"}
            ),
            azure_openai_chat_base_url="https://resource.openai.azure.com/openai/v1/",
            azure_openai_chat_api_key="dummy-azure-credential",
        )
    expected_path = {
        "openai": "/v1/chat/completions",
        "gemini": "/v1beta/openai/chat/completions",
        "azure_openai": "/openai/v1/chat/completions",
    }[route.provider]
    body = {
        "model": route.alias,
        "messages": [
            {"role": "assistant", "tool_calls": [TOOL_CALL]},
            {"role": "tool", "tool_call_id": "call_lookup", "content": "Found."},
        ],
        "tools": [{"type": "function", "function": {"name": "lookup"}}],
        "tool_choice": {"type": "function", "function": {"name": "lookup"}},
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": "fmt", "schema": {"type": "object"}},
        },
    }

    async def handle(request: httpx.Request) -> httpx.Response:
        assert request.url.path == expected_path
        if route.provider == "azure_openai":
            assert request.headers["api-key"] == "dummy-azure-credential"
        else:
            assert (
                request.headers["authorization"]
                == f"Bearer test-{route.provider}-provider-credential"
            )
        payload = json.loads(request.content)
        assert payload == body | {"model": route.upstream_model, "stream": False}
        return httpx.Response(200, json=COMPLETION)

    provider = CompatibleProvider(route.provider, settings, httpx.MockTransport(handle))
    try:
        response = await provider.complete(ChatRequest.model_validate(body), route)
        assert response.usage is None
        assert response.model == "reported-model"
        assert response.choices[0].message.tool_calls == [TOOL_CALL]
    finally:
        await provider.aclose()
    assert provider.client.is_closed


@pytest.mark.parametrize(
    ("status", "expected", "code"),
    [
        (400, 400, "provider_rejected_request"),
        (401, 502, "provider_error"),
        (429, 429, "provider_rate_limit"),
        (500, 502, "provider_error"),
        (504, 504, "provider_timeout"),
        (200, 502, "provider_protocol_error"),
        (None, 504, "provider_timeout"),
    ],
)
async def test_provider_errors_are_safe(settings, status, expected, code, caplog):
    route = settings.provider_routes[0]
    calls = 0

    async def handle(request: httpx.Request):
        nonlocal calls
        calls += 1
        if status is None:
            raise httpx.ReadTimeout("unsafe-upstream-timeout", request=request)
        return httpx.Response(status, json={"error": {"message": "upstream-secret"}})

    provider = CompatibleProvider("openai", settings, httpx.MockTransport(handle))
    try:
        with pytest.raises(ProviderError) as exc:
            await provider.complete(ChatRequest.model_validate(PROMPT | {"model": "auto"}), route)
        assert exc.value.status == expected
        assert exc.value.body["error"]["code"] == code
        if status is None:
            assert exc.value.category == "read_timeout"
        elif status != 200:
            assert exc.value.upstream_status == status
        assert calls == 1
        for secret in (
            "upstream-secret",
            "unsafe-upstream-timeout",
            "test-openai-provider-credential",
        ):
            assert secret not in caplog.text + str(exc.value.body)
    finally:
        await provider.aclose()


@pytest.mark.parametrize(
    "outcome", ["success", "truncated", "error_frame", "rejected", "no_finish"]
)
async def test_real_transport_sse_through_gateway(settings, monkeypatch, outcome):
    async def authenticate(*_args):
        return Principal(uuid4(), uuid4())

    async def handle(request: httpx.Request):
        assert request.headers["accept"] == "text/event-stream"
        assert json.loads(request.content)["stream_options"] == {"include_usage": True}
        if outcome == "rejected":
            return httpx.Response(429, json={"error": {"message": "private upstream error"}})

        frames = [CHUNK]
        if outcome in {"success", "truncated"}:
            frames.extend(
                [
                    CHUNK | {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
                    CHUNK
                    | {
                        "choices": [],
                        "usage": {"prompt_tokens": 9, "completion_tokens": 3, "total_tokens": 12},
                    },
                ]
            )
        if outcome == "error_frame":
            frames.append({"error": {"message": "private upstream error"}})
        data = "".join(f"data: {json.dumps(frame)}\n\n" for frame in frames)
        if outcome in {"success", "no_finish"}:
            data += "data: [DONE]\n\n"
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, text=data)

    def factory(name, config):
        return CompatibleProvider(name, config, httpx.MockTransport(handle))

    monkeypatch.setattr(gateway_app, "authenticate", authenticate)
    async with app_client(
        gateway_app.create_app(
            settings,
            provider_factory=factory,
            health_factory=FakeHealth,
            admission_factory=fake_admission,
            publisher_factory=FakePublisher,
        )
    ) as client:
        response = await client.post(
            "/v1/chat/completions",
            json=PROMPT
            | {"model": "primary", "stream": True, "stream_options": {"include_usage": True}},
        )
        assert response.headers.get("x-request-id")
    assert "private upstream error" not in response.text
    if outcome == "rejected":
        assert response.status_code == 429
        assert response.json()["error"]["code"] == "provider_rate_limit"
    elif outcome == "success":
        assert response.text.endswith("data: [DONE]\n\n")
        assert '"total_tokens":12' in response.text
    else:
        assert response.status_code == 200
        assert "provider_protocol_error" in response.text
        assert "[DONE]" not in response.text


@pytest.mark.parametrize(
    ("prompt_field", "finish_reason"),
    [
        ("prompt_filter_results", "stop"),
        ("prompt_annotations", "content_filter"),
        ("prompt_filter_results", None),
    ],
)
async def test_azure_sse_preserves_filter_annotations(
    settings, monkeypatch, prompt_field, finish_reason
):
    config = GatewaySettings(
        _env_file=None,
        **(
            settings.model_dump()
            | {
                "provider_routes": [ROUTES[2] | {"alias": "azure", "enabled": True}],
                "azure_openai_chat_base_url": "https://resource.openai.azure.com/openai/v1/",
                "azure_openai_chat_api_key": "dummy-azure-credential",
            }
        ),
    )
    blank = {"id": "", "object": "", "created": 0, "model": "", "usage": None}
    filters = {"hate": {"filtered": finish_reason == "content_filter"}}
    prompt_annotation = [{"prompt_index": 0, "content_filter_results": filters}]
    annotation_choice = {
        "index": 0,
        "finish_reason": finish_reason if finish_reason == "content_filter" else None,
        "content_filter_offsets": {"check_offset": 2, "start_offset": 0, "end_offset": 2},
        "content_filter_results": filters,
    }
    frames = [blank | {prompt_field: prompt_annotation, "choices": []}, CHUNK]
    if finish_reason == "stop":
        frames.append(CHUNK | {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]})
    frames.append(blank | {"choices": [annotation_choice]})

    async def handle(_request):
        data = "".join(f"data: {json.dumps(frame)}\n\n" for frame in frames) + "data: [DONE]\n\n"
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, text=data)

    async def authenticate(*_args):
        return Principal(uuid4(), uuid4())

    def factory(name, settings):
        return CompatibleProvider(name, settings, httpx.MockTransport(handle))

    monkeypatch.setattr(gateway_app, "authenticate", authenticate)
    async with app_client(
        gateway_app.create_app(
            config,
            provider_factory=factory,
            health_factory=FakeHealth,
            admission_factory=fake_admission,
            publisher_factory=FakePublisher,
        )
    ) as client:
        response = await client.post(
            "/v1/chat/completions", json=PROMPT | {"model": "azure", "stream": True}
        )
    assert response.status_code == 200
    events = [line.removeprefix("data: ") for line in response.text.splitlines() if line]
    chunks = [json.loads(event) for event in events[:-1]]
    assert chunks[0] == (frames[0] | {"object": "chat.completion.chunk"})
    assert chunks[1] == CHUNK
    assert chunks[-1]["object"] == "chat.completion.chunk"
    assert chunks[-1]["choices"] == [annotation_choice | {"delta": {}}]
    if finish_reason is None:
        assert json.loads(events[-1])["error"]["code"] == "provider_protocol_error"
    else:
        assert events[-1] == "[DONE]"


@pytest.mark.parametrize("after_first_chunk", [False, True])
async def test_disconnect_closes_stream(after_first_chunk):
    waiting = asyncio.Event()
    closed = asyncio.Event()
    finish = asyncio.Event()
    sent = []

    async def chunks():
        try:
            if after_first_chunk:
                yield CompletionChunk.model_validate(CHUNK)
            waiting.set()
            await finish.wait()
        finally:
            closed.set()

    async def receive():
        await waiting.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        sent.append(message)

    async with asyncio.timeout(2):
        await ChatStream(chunks())({"type": "http"}, receive, send)
    assert closed.is_set()
    assert len(sent) == (2 if after_first_chunk else 0)
