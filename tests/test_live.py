import json
import os
from urllib.parse import urlsplit

import httpx
import pytest
from openai import AsyncOpenAI
from pydantic import ValidationError

from scripts.smoke import MESSAGES, create_eval_key
from tomato.contracts.chat import ChatRequest
from tomato.gateway.providers.config import GatewaySettings

pytestmark = pytest.mark.live
LIMIT = 128
FUNCTION = {
    "type": "function",
    "function": {
        "name": "lookup_order",
        "description": "Look up a synthetic order by ID.",
        "parameters": {
            "type": "object",
            "properties": {"id": {"type": "string"}},
            "required": ["id"],
            "additionalProperties": False,
        },
    },
}
TOOL_PROMPT = [{"role": "user", "content": "Call lookup_order for synthetic order 42."}]


@pytest.fixture
async def live_gateway():
    if os.environ.get("TOMATO_RUN_LIVE") != "1":
        pytest.skip("Paid checks require TOMATO_RUN_LIVE=1.")
    settings = GatewaySettings()
    url = os.environ.get("TOMATO_LIVE_GATEWAY", "http://127.0.0.1:8000").rstrip("/")
    if urlsplit(url).hostname not in {"localhost", "127.0.0.1", "::1"}:
        pytest.fail("Use a loopback gateway for this live check.")
    async with httpx.AsyncClient(timeout=90, trust_env=False) as client:
        response = await client.get(f"{url}/api/eval/providers")
        assert response.status_code == 200, "Enable evaluator hooks on the isolated gateway."
        configured = {route.provider for route in settings.provider_routes if route.enabled}
        discovered = set(response.json()["providers"])
        assert configured == discovered, "Live gateway and local provider configurations differ."
        key = os.environ.get("TOMATO_TEAM_API_KEY") or await create_eval_key(client, url)
        yield settings, url, client, key, discovered


async def stream_events(client, url, key, payload, headers, provider):
    async with client.stream(
        "POST",
        f"{url}/v1/chat/completions",
        headers={"Authorization": f"Bearer {key}"} | headers,
        json=payload | {"stream": True},
    ) as response:
        assert response.status_code == 200, (
            f"{provider} streaming returned HTTP {response.status_code}."
        )
        assert response.headers["content-type"].startswith("text/event-stream")
        assert response.headers["x-tomato-provider"] == provider
        frames = [
            line.removeprefix("data: ")
            async for line in response.aiter_lines()
            if line.startswith("data: ")
        ]
    assert frames and frames[-1] == "[DONE]"
    return [json.loads(frame) for frame in frames[:-1]]


@pytest.mark.parametrize("provider", ["azure_openai", "openai", "gemini"])
async def test_live_provider_through_gateway(live_gateway, provider):
    settings, url, client, key, discovered = live_gateway
    if provider not in discovered:
        pytest.skip(f"No enabled route for {provider}. Configure its model and credentials.")
    other = discovered - {provider}
    if len(other) > 1:
        pytest.fail("Use at most two generation providers for the isolated live smoke.")
    headers = {"X-Tomato-Chaos": f"fail-provider={next(iter(other))}"} if other else {}
    routes = [
        route
        for route in settings.provider_routes
        if route.enabled
        and route.provider == provider
        and route.supports_tools
        and route.supports_tool_results
        and route.supports_streaming
    ]
    if not routes:
        pytest.fail(f"{provider} needs a route supporting streaming and tool continuation.")
    route = min(routes, key=lambda item: (item.priority, item.alias))
    limit = route.token_limit_parameter or (
        "max_tokens" if provider == "gemini" else "max_completion_tokens"
    )
    model_kwargs = {"model": route.alias, limit: LIMIT}
    sdk = AsyncOpenAI(base_url=f"{url}/v1", api_key=key, http_client=client, max_retries=0)
    targeted = os.environ.get("TOMATO_LIVE_TOOLS_ONLY") == "1"
    if not targeted:
        raw = await sdk.chat.completions.with_raw_response.create(
            **model_kwargs, messages=MESSAGES, extra_headers=headers
        )
        assert raw.headers["x-tomato-provider"] == provider
        text = raw.parse()
        assert text.choices[0].message.content and text.choices[0].finish_reason == "stop"
        assert text.usage is not None, f"{provider} returned no actual non-streaming usage."
        assert text.usage.total_tokens > 0

        stream_usage = (
            {"stream_options": {"include_usage": True}} if route.supports_stream_usage else {}
        )
        frames = await stream_events(
            client,
            url,
            key,
            model_kwargs | {"messages": MESSAGES} | stream_usage,
            headers,
            provider,
        )
        assert any(c["delta"].get("content") for frame in frames for c in frame["choices"])
        assert any(c.get("finish_reason") == "stop" for frame in frames for c in frame["choices"])
        usages = [frame["usage"] for frame in frames if frame.get("usage") is not None]
        if route.supports_stream_usage:
            assert usages, f"{provider} returned no actual streaming usage."
        assert all(usage["total_tokens"] > 0 for usage in usages)
        counts = usages[-1]["total_tokens"] if usages else "unavailable"
        print(
            f"{provider}: actual total tokens completion={text.usage.total_tokens}, "
            f"stream={counts}."
        )

    tool_choice = {"type": "function", "function": {"name": "lookup_order"}}
    if not route.supports_named_tool_choice:
        tool_choice = "required" if route.supports_required_tool_choice else "auto"
    tool_kwargs = {"messages": TOOL_PROMPT, "tools": [FUNCTION], "tool_choice": tool_choice}
    if not targeted or provider == "azure_openai":
        raw = await sdk.chat.completions.with_raw_response.create(
            **model_kwargs, **tool_kwargs, extra_headers=headers
        )
        assert raw.headers["x-tomato-provider"] == provider
        assistant = raw.parse().choices[0].message
        assert assistant.tool_calls
        assert all(
            call.function.name == "lookup_order" and call.id for call in assistant.tool_calls
        )
        assert all(
            json.loads(call.function.arguments)["id"] == "42" for call in assistant.tool_calls
        )
        tool_results = [
            {"role": "tool", "tool_call_id": call.id, "content": "Order 42 was delivered."}
            for call in assistant.tool_calls
        ]
        messages = TOOL_PROMPT + [assistant.model_dump(exclude_none=True)] + tool_results
        try:
            ChatRequest.model_validate(model_kwargs | {"messages": messages, "tools": [FUNCTION]})
        except ValidationError as exc:
            pytest.fail(
                f"Replay schema errors: {[item['loc'] for item in exc.errors()]}", pytrace=False
            )
        raw = await sdk.chat.completions.with_raw_response.create(
            **model_kwargs,
            messages=messages,
            tools=[FUNCTION],
            tool_choice="none",
            extra_headers=headers,
        )
        assert raw.headers["x-tomato-provider"] == provider
        assert "delivered" in raw.parse().choices[0].message.content.lower()
        print(f"{provider}: function call and tool-result continuation verified.")
    frames = await stream_events(client, url, key, model_kwargs | tool_kwargs, headers, provider)
    arguments = {}
    ids = {}
    for frame in frames:
        for choice in frame["choices"]:
            for delta in choice["delta"].get("tool_calls") or []:
                index = delta["index"]
                if delta.get("id"):
                    ids[index] = delta["id"]
                arguments[index] = arguments.get(index, "") + delta.get("function", {}).get(
                    "arguments", ""
                )
    assert ids.keys() == arguments.keys() and arguments
    assert all(json.loads(value)["id"] == "42" for value in arguments.values())
    assert any(c.get("finish_reason") == "tool_calls" for frame in frames for c in frame["choices"])
    print(f"{provider}: streamed tool IDs and arguments verified.")


async def test_live_bidirectional_chaos_and_auto(live_gateway):
    if os.environ.get("TOMATO_LIVE_TOOLS_ONLY") == "1":
        pytest.skip("Targeted tool-only verification.")
    settings, url, client, key, discovered = live_gateway
    if discovered != {"azure_openai", "gemini"}:
        pytest.skip("Enable Azure OpenAI and Gemini for the isolated bidirectional chaos check.")
    aliases = {
        provider: min(
            (
                r
                for r in settings.provider_routes
                if r.provider == provider and r.enabled and r.interchangeable_token_limits
            ),
            key=lambda item: (item.priority, item.alias),
            default=None,
        )
        for provider in discovered
    }
    assert all(aliases.values()), "Live chaos requires compatible output-limit semantics."
    for preferred, fallback in [("azure_openai", "gemini"), ("gemini", "azure_openai")]:
        response = await client.post(
            f"{url}/v1/chat/completions",
            json={
                "model": aliases[preferred].alias,
                "messages": MESSAGES,
                "max_completion_tokens": LIMIT,
            },
            headers={
                "Authorization": f"Bearer {key}",
                "X-Tomato-Chaos": f"fail-provider={preferred}",
            },
        )
        assert response.status_code == 200, (
            f"{preferred} chaos returned HTTP {response.status_code}."
        )
        assert response.headers["x-tomato-provider"] == fallback
        assert response.json()["choices"][0]["message"]["content"]
    result = await client.post(
        f"{url}/v1/chat/completions",
        json={"model": "auto", "messages": MESSAGES, "max_completion_tokens": LIMIT},
        headers={"Authorization": f"Bearer {key}"},
    )
    assert result.status_code == 200 and result.headers["x-tomato-provider"] in discovered
    assert result.json()["choices"][0]["message"]["content"]
    print("Azure-to-Gemini, Gemini-to-Azure and automatic routing verified.")
