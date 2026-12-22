import json
from uuid import UUID, uuid4

import pytest
from openai import AsyncOpenAI

from tests.conftest import FakeHealth, FakePublisher, app_client, fake_admission
from tomato.db.keys import Principal
from tomato.gateway import app as gateway_app
from tomato.gateway.pii import redact_text

PROMPT = {"messages": [{"role": "user", "content": "Say OK."}]}


@pytest.fixture
async def gateway(settings, fake_providers, monkeypatch):
    async def authenticate(_session, token, _pepper):
        return Principal(uuid4(), uuid4()) if token == "test-key" else None

    monkeypatch.setattr(gateway_app, "authenticate", authenticate)
    providers, factory = fake_providers
    app = gateway_app.create_app(
        settings,
        provider_factory=factory,
        health_factory=FakeHealth,
        admission_factory=fake_admission,
        publisher_factory=FakePublisher,
    )
    async with app_client(app) as client:
        client.headers["Authorization"] = "Bearer test-key"
        yield client, providers
    assert providers and all(provider.closed for provider in providers.values())


@pytest.mark.parametrize(
    ("alias", "expected"),
    [
        ("primary", "test-openai-model"),
        ("secondary", "test-gemini-model"),
        ("auto", "test-openai-model"),
        ("unknown-model", "test-openai-model"),
    ],
)
async def test_routing_and_completion(gateway, alias, expected):
    client, _ = gateway
    response = await client.post("/v1/chat/completions", json=PROMPT | {"model": alias})
    assert response.status_code == 200
    assert UUID(response.headers["x-request-id"]).version == 4
    assert response.json() == {
        "id": "chatcmpl-test",
        "object": "chat.completion",
        "created": 1,
        "model": expected,
        "choices": [
            {"index": 0, "message": {"role": "assistant", "content": "OK"}, "finish_reason": "stop"}
        ],
        "usage": {"prompt_tokens": 11, "completion_tokens": 2, "total_tokens": 13},
    }


async def test_discovery_and_disabled_alias(gateway):
    client, _ = gateway
    assert (await client.get("/api/eval/providers")).json() == {"providers": ["gemini", "openai"]}
    response = await client.post("/v1/chat/completions", json=PROMPT | {"model": "disabled"})
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "provider_unavailable"


async def test_evaluator_routes_disabled(settings, fake_providers):
    _, factory = fake_providers
    app = gateway_app.create_app(
        settings.model_copy(update={"enable_eval_hooks": False}), provider_factory=factory
    )
    async with app_client(app) as client:
        assert (await client.get("/api/eval/providers")).status_code == 404
        assert (await client.post("/api/eval/team")).status_code == 404
        paths = (await client.get("/openapi.json")).json()["paths"]
        assert all(not path.startswith("/api/eval") for path in paths)


@pytest.mark.parametrize(
    "options",
    [
        {"max_tokens": 5, "max_completion_tokens": 5},
        {"stream_options": {"include_usage": True}},
        {"tool_choice": "required"},
        {"response_format": {"type": "json_schema"}},
        {"unknown_option": True},
        {"messages": [{"role": "user", "content": [{"type": "image_url", "image_url": {}}]}]},
    ],
)
async def test_malformed_request(gateway, options):
    client, providers = gateway
    response = await client.post(
        "/v1/chat/completions", json=PROMPT | {"model": "primary"} | options
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_request"
    assert not providers["openai"].requests


async def test_unsupported_format(gateway):
    client, providers = gateway
    response = await client.post(
        "/v1/chat/completions",
        json=PROMPT | {"model": "primary", "response_format": {"type": "json_object"}},
    )
    assert response.json()["error"]["code"] == "unsupported_parameter"
    assert not providers["openai"].requests


async def test_sse_and_official_sdk(gateway):
    client, _ = gateway
    sdk = AsyncOpenAI(
        base_url="http://tomato.test/v1", api_key="test-key", http_client=client, max_retries=0
    )
    completion = await sdk.chat.completions.create(model="auto", **PROMPT)
    assert completion.choices[0].message.content == "OK"
    assert completion.usage.total_tokens == 13

    stream = await sdk.chat.completions.create(
        model="auto", stream=True, stream_options={"include_usage": True}, **PROMPT
    )
    async with stream:
        chunks = [chunk async for chunk in stream]
    assert chunks[0].choices[0].delta.content == "OK"
    assert chunks[1].choices[0].finish_reason == "stop"
    assert chunks[2].usage.total_tokens == 13

    response = await client.post(
        "/v1/chat/completions", json=PROMPT | {"model": "auto", "stream": True}
    )
    assert response.headers["content-type"].startswith("text/event-stream")
    frames = response.text.strip().split("\n\n")
    assert frames[-1] == "data: [DONE]"
    assert all(
        json.loads(frame.removeprefix("data: "))["object"] == "chat.completion.chunk"
        for frame in frames[:-1]
    )


async def test_request_redaction_and_safe_errors(gateway, caplog):
    client, providers = gateway
    sensitive = "person@example.test, +91 98765 43210, 2345 6789 0123, ABCDE1234F"
    body = {
        "model": "auto",
        "messages": [
            {"role": "system", "content": sensitive},
            {"role": "user", "content": [{"type": "text", "text": sensitive}]},
        ],
    }
    response = await client.post("/v1/chat/completions", json=body)
    assert response.status_code == 200
    safe, _ = providers["openai"].requests[-1]
    expected = "[EMAIL], [PHONE], [AADHAAR], [PAN]"
    assert safe.messages[0].content == expected
    assert safe.messages[1].content[0].text == expected
    assert redact_text("service ID 123") == "service ID 123"
    assert redact_text("+919876543210 and 987-654-3210") == "[PHONE] and [PHONE]"
    bad = await client.post(
        "/v1/chat/completions", json=body, headers={"Authorization": "Bearer raw-secret"}
    )
    assert bad.status_code == 401
    assert bad.headers["www-authenticate"] == "Bearer"
    for secret in (sensitive, "person@example.test", "raw-secret", "test-key"):
        assert secret not in caplog.text + response.text + bad.text
