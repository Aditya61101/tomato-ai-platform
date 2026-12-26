"""The LangChain adapter uses the gateway wire contract, not provider SDKs."""

import json
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from langchain_core.messages import HumanMessage, SystemMessage, ToolMessage

from tomato.contracts.chat import ChatRequest
from tomato.platform_mcp.gateway_model import GatewayModelError, TomatoChatModel, direct_turn

PLANS = {
    "read_metric": {
        "description": "Read a specific verified metric.",
        "parameters": {
            "type": "object",
            "properties": {"metric": {"type": "string", "enum": ["spend", "requests"]}},
            "required": ["metric"],
            "additionalProperties": False,
        },
    },
}


def call(name="read_metric", arguments='{"metric":"spend"}'):
    return {
        "id": "call_1",
        "type": "function",
        "function": {"name": name, "arguments": arguments},
        "extra_content": {"tomato_route": {"opaque": "signed-route-metadata"}},
    }


def completion(calls, finish="tool_calls"):
    return {"choices": [{"finish_reason": finish, "message": {"tool_calls": calls}}]}


async def test_direct_return_is_one_gateway_call_with_no_second_model_or_prose():
    rid = uuid4().hex
    requests = []

    def gateway(request):
        assert request.url.path == "/v1/chat/completions"
        assert request.headers["authorization"] == "Bearer tmt_test"
        assert request.headers["x-tomato-cache"] == "bypass"
        body = json.loads(request.content)
        ChatRequest.model_validate(body)
        requests.append(body)
        assert body["model"] == "auto"
        assert body["tool_choice"] == "required"
        assert body["tools"][0]["function"]["parameters"] == PLANS["read_metric"]["parameters"]
        response = completion([call()])
        response["choices"][0]["message"]["content"] = "An invented financial total"
        return httpx.Response(200, json=response, headers={"x-request-id": rid})

    dispatch = AsyncMock(return_value={"verified": "1.25"})
    ids = []
    async with httpx.AsyncClient(
        base_url="http://gateway.test",
        transport=httpx.MockTransport(gateway),
        headers={"Authorization": "Bearer tmt_test", "X-Tomato-Cache": "bypass"},
    ) as client:
        result = await direct_turn(
            client, "auto", ids, "Read only.", "How much was spent?", PLANS, dispatch
        )
    assert result == {"verified": "1.25"}
    assert len(requests) == 1 and ids == [rid]
    dispatch.assert_awaited_once_with("read_metric", {"metric": "spend"})


@pytest.mark.parametrize(
    ("payload", "kind"),
    [
        (completion([call(), call()]), "plan"),
        (completion([call("write_budget")]), "plan"),
        (completion([], "stop"), "plan"),
        (completion([call()], "length"), "plan"),
        (completion([call(arguments='{"metric":"secrets"}')]), "arguments"),
        (completion([call(arguments='{"metric":"spend","team":"private"}')]), "arguments"),
        (completion([call(arguments='{"metric":"spend","metric":"requests"}')]), "arguments"),
        (completion([call(arguments="[]")]), "arguments"),
        (completion([call(arguments="{")]), "arguments"),
        (completion([call(arguments="{}")]), "arguments"),
    ],
)
async def test_bad_tool_choices_fail_before_dispatch(payload, kind):
    ids = []
    rid = uuid4().hex
    dispatch = AsyncMock()

    def gateway(request):
        return httpx.Response(200, json=payload, headers={"x-request-id": rid})

    async with httpx.AsyncClient(
        base_url="http://gateway.test", transport=httpx.MockTransport(gateway)
    ) as client:
        with pytest.raises(GatewayModelError) as exc:
            await direct_turn(client, "auto", ids, "Read only.", "Question", PLANS, dispatch)
    assert exc.value.kind == kind and ids == [rid]
    dispatch.assert_not_awaited()


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (429, "token_budget_exceeded"),
        (429, "provider_quota_exceeded"),
        (400, "provider_quota_request_too_large"),
        (503, "provider_quota_unavailable"),
    ],
)
async def test_gateway_limit_is_sanitized_and_retains_trace_id(status, code):
    ids = []
    rid = uuid4().hex
    dispatch = AsyncMock()

    def gateway(request):
        return httpx.Response(
            status,
            json={"error": {"message": "private upstream data", "code": code}},
            headers={"x-request-id": rid},
        )

    async with httpx.AsyncClient(
        base_url="http://gateway.test", transport=httpx.MockTransport(gateway)
    ) as client:
        with pytest.raises(GatewayModelError) as exc:
            await direct_turn(client, "auto", ids, "Read only.", "Question", PLANS, dispatch)
    assert exc.value.status == status and exc.value.code == code
    assert str(exc.value) == "http" and ids == [rid]
    dispatch.assert_not_awaited()


async def test_signed_tool_metadata_replays_without_reconstruction():
    # Production direct-return agents do not need a second completion, but the
    # adapter must remain wire-compatible for future bounded continuations.
    requests = []
    raw = call()

    def gateway(request):
        body = json.loads(request.content)
        ChatRequest.model_validate(body)
        requests.append(body)
        return httpx.Response(200, json=completion([raw]))

    async with httpx.AsyncClient(
        base_url="http://gateway.test", transport=httpx.MockTransport(gateway)
    ) as client:
        model = TomatoChatModel(client=client, model_name="primary", request_ids=[], max_calls=2)
        bound = model.bind_tools(
            [{"type": "function", "function": {"name": "read_metric", **PLANS["read_metric"]}}]
        )
        history = [SystemMessage(content="Read only."), HumanMessage(content="Question")]
        first = await bound.ainvoke(history)
        history += [first, ToolMessage(content="verified", tool_call_id="call_1")]
        await bound.ainvoke(history)
        with pytest.raises(GatewayModelError):
            await bound.ainvoke(history)
    assert len(requests) == 2
    assert requests[1]["messages"][2]["tool_calls"] == [raw]
    assert requests[1]["messages"][3]["tool_call_id"] == raw["id"]
