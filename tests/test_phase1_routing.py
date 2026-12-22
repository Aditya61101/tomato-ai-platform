import asyncio
import json
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from uuid import uuid4

import httpx
import pytest
from openai import AsyncOpenAI

from tests.conftest import ROUTES, FakeHealth, FakePublisher, app_client, fake_admission
from tests.test_gateway import PROMPT
from tests.test_providers import CHUNK, COMPLETION
from tomato.db.keys import Principal
from tomato.gateway import app as gateway_app
from tomato.gateway.providers.config import GatewaySettings
from tomato.gateway.providers.transport import CompatibleProvider
from tomato.gateway.resilience.errors import ProviderError, retry_after_seconds
from tomato.gateway.routing.candidates import route_scope

AZURE = ROUTES[0] | {"provider": "azure_openai", "token_limit_parameter": "max_completion_tokens"}
GEMINI = ROUTES[1]
TERMINAL = {"index": 0, "delta": {}, "finish_reason": "stop"}
USAGE = {"prompt_tokens": 5, "completion_tokens": 2, "total_tokens": 7}


def completion(model, **overrides):
    return httpx.Response(200, json=COMPLETION | {"model": model} | overrides)


def sse(*frames, done=True):
    text = "".join(f"data: {json.dumps(frame)}\n\n" for frame in frames)
    return httpx.Response(
        200,
        headers={"Content-Type": "text/event-stream"},
        text=text + ("data: [DONE]\n\n" if done else ""),
    )


@asynccontextmanager
async def scenario(settings, monkeypatch, handler, *, routes=None, policy="cheapest", **options):
    config = GatewaySettings(
        _env_file=None,
        **(
            settings.model_dump()
            | {
                "provider_routes": routes or [AZURE, GEMINI],
                "azure_openai_chat_api_key": "test-azure-credential",
                "azure_openai_chat_base_url": "https://resource.openai.azure.com/openai/v1/",
            }
            | options
        ),
    )
    principal = Principal(uuid4(), uuid4(), policy)
    calls = []
    health = FakeHealth()

    async def authenticate(_session, token, _pepper):
        return principal if token == "test-key" else None

    def factory(name, config):
        async def dispatch(request):
            payload = json.loads(request.content)
            calls.append((name, payload))
            return await handler(name, payload)

        return CompatibleProvider(name, config, httpx.MockTransport(dispatch))

    monkeypatch.setattr(gateway_app, "authenticate", authenticate)
    app = gateway_app.create_app(
        config,
        provider_factory=factory,
        health_factory=lambda *_: health,
        admission_factory=fake_admission,
        publisher_factory=FakePublisher,
    )
    async with app_client(app) as client:
        client.headers["Authorization"] = "Bearer test-key"
        yield client, calls, health, app.state.router


async def chat(client, model="primary", **options):
    return await client.post("/v1/chat/completions", json=PROMPT | {"model": model} | options)


@pytest.mark.parametrize(
    ("policy", "model", "provider"),
    [
        ("cheapest", "unknown", "azure_openai"),
        ("fastest", "auto", "gemini"),
        ("best_quality", "auto", "openai"),
        ("fastest", "primary", "azure_openai"),
    ],
)
async def test_distinct_routing_policies(settings, monkeypatch, policy, model, provider):
    async def handle(name, _payload):
        return completion(name)

    routes = [
        AZURE | {"baseline_latency_ms": 100, "quality_score": 20},
        GEMINI | {"baseline_latency_ms": 10, "quality_score": 30},
        ROUTES[0]
        | {
            "alias": "quality",
            "baseline_latency_ms": 50,
            "quality_score": 90,
            "input_per_million": "5",
            "output_per_million": "5",
        },
    ]
    async with scenario(settings, monkeypatch, handle, routes=routes, policy=policy) as (
        client,
        calls,
        _,
        _,
    ):
        response = await chat(client, model)
    assert response.json()["model"] == provider
    assert [name for name, _ in calls] == [provider]


async def test_missing_pricing_and_tie_break(settings, monkeypatch):
    async def handle(_name, payload):
        return completion(payload["model"])

    routes = [
        AZURE | {"input_per_million": "0", "output_per_million": "0", "priority": 0},
        GEMINI | {"alias": "z"},
        GEMINI | {"alias": "a", "upstream_model": "gemini-a"},
    ]
    async with scenario(settings, monkeypatch, handle, routes=routes) as (client, _, _, _):
        assert (await chat(client, "auto")).json()["model"] == "gemini-a"


async def test_fastest_observed_latency_overrides_baseline(settings, monkeypatch):
    async def handle(name, _payload):
        return completion(name)

    routes = [AZURE | {"baseline_latency_ms": 5}, GEMINI | {"baseline_latency_ms": 90}]
    async with scenario(settings, monkeypatch, handle, routes=routes, policy="fastest") as (
        client,
        _,
        health,
        router,
    ):
        health.observations[route_scope(router.settings, router.routes["primary"]), "complete"] = (
            100
        )
        health.observations[
            route_scope(router.settings, router.routes["secondary"]), "complete"
        ] = 20
        assert (await chat(client, "auto")).json()["model"] == "gemini"


@pytest.mark.parametrize(
    "failure", [429, 500, 502, 503, "connect_timeout", "read_timeout", "network", "invalid"]
)
async def test_transient_errors_fall_back_and_translate_limit(settings, monkeypatch, failure):
    async def handle(name, _payload):
        if name == "gemini":
            return completion(name)
        if isinstance(failure, int):
            return httpx.Response(failure, json={"error": {"message": "private upstream error"}})
        if failure == "invalid":
            return httpx.Response(200, json={"invalid": True})
        exception = {
            "connect_timeout": httpx.ConnectTimeout,
            "read_timeout": httpx.ReadTimeout,
            "network": httpx.ReadError,
        }[failure]
        raise exception("private upstream error")

    async with scenario(settings, monkeypatch, handle) as (client, calls, health, _):
        response = await chat(client, max_completion_tokens=34)
    assert response.status_code == 200
    assert response.json()["model"] == "gemini"
    assert calls[0][1]["max_completion_tokens"] == calls[1][1]["max_tokens"] == 34
    assert "max_tokens" not in calls[0][1] and "max_completion_tokens" not in calls[1][1]
    assert [outcome for _, outcome in health.outcomes] == ["failure", "success"]


@pytest.mark.parametrize(
    ("status", "code", "names"),
    [
        (400, "invalid", ["azure_openai"]),
        (400, "content_filter", ["azure_openai"]),
        (401, "invalid", ["azure_openai", "gemini"]),
    ],
)
async def test_client_safety_and_credentials_failures(settings, monkeypatch, status, code, names):
    async def handle(name, _payload):
        if name == "gemini":
            return completion(name)
        return httpx.Response(status, json={"error": {"code": code, "message": "secret body"}})

    async with scenario(settings, monkeypatch, handle) as (client, calls, health, _):
        response = await chat(client)
    assert [name for name, _ in calls] == names
    assert response.status_code == (200 if status == 401 else 400)
    assert health.outcomes[0][1] == "neutral"
    assert "secret body" not in response.text


@pytest.mark.parametrize(
    "option", ["reasoning", "maximum", "role", "temperature", "schema", "tools", "stream"]
)
async def test_fallback_excludes_incompatible_routes(settings, monkeypatch, option):
    primary = AZURE | {"response_formats": ["text", "json_object"]}
    secondary = GEMINI | {
        "interchangeable_token_limits": False,
        "max_output_tokens": 40,
        "supports_temperature": False,
        "supports_tools": False,
        "supports_streaming": False,
    }
    options = {
        "reasoning": {"max_completion_tokens": 1},
        "maximum": {"max_tokens": 41},
        "role": {"messages": [{"role": "developer", "content": "Say OK."}]},
        "temperature": {"temperature": 0.4},
        "schema": {"response_format": {"type": "json_object"}},
        "tools": {"tools": [{"type": "function", "function": {"name": "lookup_order"}}]},
        "stream": {"stream": True},
    }

    async def handle(_name, _payload):
        return httpx.Response(429)

    async with scenario(
        settings, monkeypatch, handle, routes=[primary, secondary], max_provider_attempts=1
    ) as (client, calls, _, _):
        assert (await chat(client, **options[option])).status_code == 429
    assert [name for name, _ in calls] == ["azure_openai"]


async def test_retry_after_above_cap_skips_same_provider(settings, monkeypatch):
    async def handle(_name, _payload):
        return httpx.Response(429, headers={"Retry-After": "180"})

    async with scenario(settings, monkeypatch, handle) as (client, calls, _, _):
        assert (await chat(client)).status_code == 429
    assert [name for name, _ in calls] == ["azure_openai", "gemini"]
    now = datetime.now(UTC).replace(microsecond=0)
    assert retry_after_seconds(format_datetime(now + timedelta(seconds=5)), now=now) == 5
    assert retry_after_seconds("invalid", now=now) is None


async def test_retry_after_delays_same_provider_retry(settings, monkeypatch):
    visits = []

    async def handle(name, _payload):
        visits.append(asyncio.get_running_loop().time())
        return (
            httpx.Response(429, headers={"Retry-After": "1"})
            if len(visits) == 1
            else completion(name)
        )

    async with scenario(settings, monkeypatch, handle, routes=[AZURE], retry_max_seconds=1.1) as (
        client,
        calls,
        _,
        _,
    ):
        async with asyncio.timeout(3):
            assert (await chat(client)).status_code == 200
    assert len(calls) == 2 and visits[1] - visits[0] >= 0.99


async def test_backoff_and_attempt_limit(settings, monkeypatch):
    async def handle(_name, _payload):
        return httpx.Response(500)

    async with scenario(
        settings,
        monkeypatch,
        handle,
        routes=[AZURE],
        retry_initial_seconds=0.03,
        retry_max_seconds=0.05,
        max_provider_attempts=6,
        max_total_attempts=3,
    ) as (client, calls, _, router):
        sleeps = []

        async def sleep(seconds):
            sleeps.append(seconds)
            await asyncio.sleep(seconds)

        router.sleep = sleep
        router.random_fraction = lambda: 1.0
        assert (await chat(client)).status_code == 502
    assert len(calls) == 3
    assert sleeps == pytest.approx([0.03, 0.05], abs=0.015)


async def test_logical_deadline_and_cancellation(settings, monkeypatch):
    started = asyncio.Event()
    exited = asyncio.Event()

    async def handle(_name, _payload):
        started.set()
        try:
            await asyncio.sleep(10)
        finally:
            exited.set()

    async with scenario(settings, monkeypatch, handle, gateway_deadline_seconds=0.06) as (
        client,
        calls,
        _,
        _,
    ):
        async with asyncio.timeout(2):
            assert (await chat(client)).status_code == 504
        assert len(calls) == 1 and exited.is_set()
    started.clear()
    exited.clear()
    async with scenario(settings, monkeypatch, handle) as (client, calls, health, _):
        task = asyncio.create_task(chat(client))
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert exited.is_set() and len(calls) == 1
        assert [result for _, result in health.outcomes] == ["neutral"]


@pytest.mark.parametrize("started", [False, True])
async def test_stream_fallback_boundary_and_usage(settings, monkeypatch, started):
    annotation = CHUNK | {
        "id": "azure-private",
        "object": "",
        "choices": [],
        "prompt_filter_results": [],
    }
    azure_text = CHUNK | {"id": "azure-private"}
    gemini_text = CHUNK | {"id": "gemini-visible"}

    async def handle(name, payload):
        assert payload["stream_options"] == {"include_usage": True}
        if name == "azure_openai":
            return sse(*([annotation, azure_text] if started else [annotation]), done=False)
        return sse(
            gemini_text,
            gemini_text | {"choices": [TERMINAL]},
            gemini_text | {"choices": [], "usage": USAGE},
        )

    async with scenario(settings, monkeypatch, handle) as (client, calls, _, _):
        response = await chat(client, stream=True, max_completion_tokens=32)
    assert response.status_code == 200
    assert '"total_tokens"' not in response.text
    if started:
        assert "gemini-visible" not in response.text and "[DONE]" not in response.text
        assert "provider_protocol_error" in response.text and len(calls) == 1
    else:
        assert "azure-private" not in response.text and response.text.endswith("data: [DONE]\n\n")
        assert "gemini-visible" in response.text and len(calls) == 2


@pytest.mark.parametrize("limit", [1, 2])
async def test_precommit_buffer_bounds(settings, monkeypatch, limit):
    async def handle(name, _payload):
        if name == "azure_openai":
            if limit == 1:
                return sse(CHUNK | {"choices": [], "metadata": "x" * 2000}, CHUNK)
            return sse(CHUNK | {"choices": []}, CHUNK | {"choices": []}, CHUNK)
        return sse(CHUNK, CHUNK | {"choices": [TERMINAL]})

    async with scenario(
        settings, monkeypatch, handle, stream_precommit_events=limit, stream_precommit_bytes=1024
    ) as (client, calls, _, _):
        assert (await chat(client, stream=True)).text.endswith("data: [DONE]\n\n")
    assert [name for name, _ in calls] == ["azure_openai", "gemini"]


async def test_precommit_read_timeout_releases_upstream(settings, monkeypatch):
    closed = asyncio.Event()

    class Stalled(httpx.AsyncByteStream):
        async def __aiter__(self):
            frame = CHUNK | {"choices": [{"index": 0, "delta": {"role": "assistant"}}]}
            yield f"data: {json.dumps(frame)}\n\n".encode()
            await asyncio.sleep(10)

        async def aclose(self):
            closed.set()

    async def handle(name, _payload):
        if name == "azure_openai":
            return httpx.Response(
                200, headers={"Content-Type": "text/event-stream"}, stream=Stalled()
            )
        assert closed.is_set()
        return sse(CHUNK, CHUNK | {"choices": [TERMINAL]})

    async with scenario(settings, monkeypatch, handle, stream_precommit_seconds=0.03) as (
        client,
        calls,
        _,
        _,
    ):
        async with asyncio.timeout(2):
            assert (await chat(client, stream=True)).text.endswith("data: [DONE]\n\n")
    assert closed.is_set() and len(calls) == 2


async def test_health_store_unavailable_fails_before_provider(settings, monkeypatch):
    async def handle(*_args):
        pytest.fail("paid attempt started")

    async def unavailable(*_args):
        raise ProviderError("health_store")

    async with scenario(settings, monkeypatch, handle) as (client, _, health, _):
        health.acquire = unavailable
        for stream in (False, True):
            response = await chat(client, stream=stream)
            assert response.status_code == 503
            assert response.json()["error"]["code"] == "provider_health_unavailable"


@pytest.mark.parametrize("enabled", [True, False])
async def test_chaos_is_request_scoped_in_parallel(settings, monkeypatch, enabled):
    async def handle(name, payload):
        if payload["stream"]:
            frame = CHUNK | {"model": name}
            return sse(frame, frame | {"choices": [TERMINAL]})
        return completion(name)

    async with scenario(settings, monkeypatch, handle, enable_eval_hooks=enabled) as (
        client,
        calls,
        health,
        _,
    ):
        headers = {"X-Tomato-Chaos": "fail-provider=azure_openai"}
        if enabled:
            assert (await client.get("/api/eval/providers")).json() == {
                "providers": ["azure_openai", "gemini"]
            }
            for bad in ("azure_openai", "fail-provider=unknown", "fail-provider=Azure_OpenAI"):
                response = await client.post(
                    "/v1/chat/completions",
                    json=PROMPT | {"model": "auto"},
                    headers={"X-Tomato-Chaos": bad},
                )
                assert response.status_code == 400
        changed, stream, unchanged = await asyncio.gather(
            client.post("/v1/chat/completions", json=PROMPT | {"model": "auto"}, headers=headers),
            client.post(
                "/v1/chat/completions",
                json=PROMPT | {"model": "auto", "stream": True},
                headers=headers,
            ),
            chat(client, "auto"),
        )
        preferred = "gemini" if enabled else "azure_openai"
        assert changed.json()["model"] == preferred
        assert f'"model":"{preferred}"' in stream.text
        assert unchanged.json()["model"] == "azure_openai"
    assert sorted(name for name, _ in calls) == (
        ["azure_openai", "gemini", "gemini"] if enabled else ["azure_openai"] * 3
    )
    assert [result for _, result in health.outcomes] == ["success"] * 3


@pytest.mark.parametrize("stream", [False, True])
async def test_sdk_tool_round_trip_and_opaque_metadata(settings, monkeypatch, stream):
    tools = [
        {
            "type": "function",
            "function": {
                "name": name,
                "parameters": {"type": "object", "properties": {"id": {"type": "string"}}},
            },
        }
        for name in ("lookup_order", "get_delivery")
    ]
    calls = [
        {
            "id": "call_order",
            "type": "function",
            "function": {"name": "lookup_order", "arguments": '{"id":"1"}'},
            "extra_content": {"google": {"thought_signature": "opaque-demo"}},
        },
        {
            "id": "call_delivery",
            "type": "function",
            "function": {"name": "get_delivery", "arguments": '{"id":"1"}'},
        },
    ]

    async def handle(name, payload):
        if name == "azure_openai":
            return httpx.Response(429)
        if payload["messages"][-1]["role"] == "tool":
            assert payload["messages"][-3]["tool_calls"] == calls
            return completion(
                name,
                choices=[
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": "Order found."},
                    }
                ],
            )
        assert (
            payload["tools"] == tools
            and payload["tool_choice"]["function"]["name"] == "lookup_order"
        )
        if not payload["stream"]:
            return completion(
                name,
                choices=[
                    {
                        "index": 0,
                        "finish_reason": "tool_calls",
                        "message": {"role": "assistant", "tool_calls": calls, "annotations": []},
                    }
                ],
            )
        fragments = [
            {**call, "function": call["function"] | {"arguments": '{"id":'}} for call in calls
        ]
        continuation = [{"index": index, "function": {"arguments": '"1"}'}} for index in range(2)]
        return sse(
            CHUNK | {"choices": [{"index": 0, "delta": {"tool_calls": fragments}}]},
            CHUNK
            | {
                "choices": [
                    {
                        "index": 0,
                        "delta": {"tool_calls": continuation},
                        "finish_reason": "stop",
                    }
                ]
            },
        )

    async with scenario(settings, monkeypatch, handle) as (client, seen, _, _):
        sdk = AsyncOpenAI(
            base_url="http://tomato.test/v1", api_key="test-key", http_client=client, max_retries=0
        )
        selection = {"type": "function", "function": {"name": "lookup_order"}}
        initial = await sdk.chat.completions.create(
            model="primary",
            messages=PROMPT["messages"],
            tools=tools,
            tool_choice=selection,
            stream=stream,
        )
        if stream:
            chunks = [chunk async for chunk in initial]
            first, last = (chunk.choices[0] for chunk in chunks)
            assert last.finish_reason == "tool_calls"
            assert last.provider_finish_reason == "stop"
            assembled = []
            for first_call, last_call in zip(
                first.delta.tool_calls, last.delta.tool_calls, strict=True
            ):
                call = first_call.model_dump(exclude_none=True)
                call.pop("index")
                call["function"]["arguments"] += last_call.function.arguments
                assembled.append(call)
            assistant = {"role": "assistant", "tool_calls": assembled}
        else:
            assert initial.choices[0].finish_reason == "tool_calls"
            assistant = initial.choices[0].message.model_dump(exclude_none=True)
        history = [
            *PROMPT["messages"],
            assistant,
            {"role": "tool", "tool_call_id": "call_delivery", "content": "On time"},
            {"role": "tool", "tool_call_id": "call_order", "content": "Found"},
        ]
        assert assistant["tool_calls"][0]["extra_content"]["tomato_route"]
        chaos = await client.post(
            "/v1/chat/completions",
            json={"model": "primary", "messages": history},
            headers={"X-Tomato-Chaos": "fail-provider=gemini"},
        )
        assert chaos.status_code == 503 and len(seen) == 2
        result = await sdk.chat.completions.create(model="primary", messages=history)
        assert result.choices[0].finish_reason == "stop"
        assert result.choices[0].message.content == "Order found."
        assert [name for name, _ in seen] == ["azure_openai", "gemini", "gemini"]
        invalid = await chat(
            client, messages=history[:-1] + [history[-1] | {"tool_call_id": "missing"}]
        )
        assert invalid.json()["error"]["code"] == "invalid_tool_history"
        assistant["tool_calls"][0]["extra_content"]["google"]["thought_signature"] = "changed"
        invalid = await chat(client, messages=history)
        assert invalid.json()["error"]["code"] == "tool_provider_affinity"
        assert len(seen) == 3


@pytest.mark.parametrize("choice", ["auto", "none", "required"])
async def test_function_choice_preserved(settings, monkeypatch, choice):
    async def handle(name, payload):
        assert payload["tool_choice"] == choice
        assert len(payload["tools"]) == 2
        return completion(name)

    async with scenario(settings, monkeypatch, handle) as (client, calls, _, _):
        response = await chat(
            client,
            tool_choice=choice,
            tools=[
                {"type": "function", "function": {"name": "lookup_order"}},
                {"type": "function", "function": {"name": "lookup_delivery"}},
            ],
        )
    assert response.status_code == 200 and len(calls) == 1


@pytest.mark.parametrize(
    "invalid",
    [
        {"id": ""},
        {"type": "custom"},
        {"function": {"name": "lookup", "arguments": 3}},
    ],
)
async def test_malformed_upstream_tools_fall_back(settings, monkeypatch, invalid):
    async def handle(name, _payload):
        if name == "gemini":
            return completion(name)
        call = {
            "id": "tool_1",
            "type": "function",
            "function": {"name": "lookup", "arguments": "{}"},
        } | invalid
        return completion(
            name,
            choices=[
                {
                    "index": 0,
                    "finish_reason": "tool_calls",
                    "message": {"role": "assistant", "tool_calls": [call]},
                }
            ],
        )

    async with scenario(settings, monkeypatch, handle) as (client, calls, health, _):
        assert (await chat(client)).json()["model"] == "gemini"
    assert [provider for provider, _ in calls] == ["azure_openai", "gemini"]
    assert health.outcomes[0][1] == "failure"


@pytest.mark.parametrize("committed", [False, True])
async def test_malformed_streamed_tool_after_commit_cannot_switch(settings, monkeypatch, committed):
    async def handle(name, _payload):
        ordinary = CHUNK | {"model": name}
        if name == "gemini":
            return sse(ordinary, ordinary | {"choices": [TERMINAL]})
        malformed = ordinary | {
            "choices": [
                {
                    "index": 0,
                    "delta": {
                        "tool_calls": [
                            {"index": -1, "id": "tool_1", "function": {"name": "lookup"}}
                        ]
                    },
                }
            ]
        }
        frames = [ordinary, malformed] if committed else [malformed]
        return sse(*frames)

    async with scenario(settings, monkeypatch, handle) as (client, calls, _, _):
        response = await chat(client, stream=True)
    if committed:
        assert "provider_protocol_error" in response.text and "[DONE]" not in response.text
        assert len(calls) == 1
    else:
        assert "gemini" in response.text and "[DONE]" in response.text and len(calls) == 2
