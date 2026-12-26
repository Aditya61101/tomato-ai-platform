"""Async LangChain model binding for Tomato's existing OpenAI-compatible gateway.

Keep the raw gateway tool calls for signed provider-routing metadata replay.
Only the injected authenticated HTTPX client can dispatch a model request.
"""

import json
import re
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
from jsonschema import ValidationError, validate
from langchain.agents import create_agent
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.tools import StructuredTool
from langchain_core.utils.function_calling import convert_to_openai_tool
from langsmith import tracing_context
from pydantic import Field, PrivateAttr


class GatewayModelError(Exception):
    """Stable categories only; never expose upstream payloads or secrets."""

    def __init__(self, kind: str, *, status: int | None = None, code: str | None = None):
        self.kind = kind
        self.status = status
        self.code = code
        super().__init__(kind)


def unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate JSON arguments")
    return result


def wire_message(message):
    if not isinstance(message.content, str):
        raise GatewayModelError("plan")
    if isinstance(message, SystemMessage):
        return {"role": "system", "content": message.content}
    if isinstance(message, HumanMessage):
        return {"role": "user", "content": message.content}
    if isinstance(message, ToolMessage):
        return {
            "role": "tool",
            "content": message.content,
            "tool_call_id": message.tool_call_id,
        }
    if isinstance(message, AIMessage):
        result = {"role": "assistant", "content": message.content}
        if message.tool_calls:
            raw = message.additional_kwargs.get("tomato_tool_calls")
            if not raw or [c["id"] for c in raw] != [c["id"] for c in message.tool_calls]:
                raise GatewayModelError("plan")
            # Do not reconstruct calls from LangChain's normalized ToolCall:
            # the gateway signs opaque provider metadata in extra_content.
            result["tool_calls"] = raw
            result["content"] = message.content or None
        return result
    raise GatewayModelError("plan")


class TomatoChatModel(BaseChatModel):
    client: Any = Field(exclude=True, repr=False)
    model_name: str
    request_ids: Any = Field(exclude=True, repr=False)
    max_calls: int = 1
    _calls: int = PrivateAttr(default=0)

    @property
    def _llm_type(self) -> str:
        return "tomato-gateway"

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        raise NotImplementedError("Tomato agent model is async only")

    def bind_tools(self, tools, *, tool_choice=None, **kwargs):
        definitions = [convert_to_openai_tool(tool) for tool in tools]
        # LangChain can request parallel tool calls or other provider options.
        # The gateway contract and direct-return agents accept only one call.
        return self.bind(tools=definitions, tool_choice=tool_choice or "required")

    async def _agenerate(self, messages, stop=None, run_manager=None, **kwargs):
        if self._calls >= self.max_calls:
            raise GatewayModelError("plan")
        self._calls += 1
        tools = kwargs.get("tools") or []
        body = {
            "model": self.model_name,
            "messages": [wire_message(message) for message in messages],
        }
        if tools:
            body.update(tools=tools, tool_choice=kwargs.get("tool_choice") or "required")
        try:
            response = await self.client.post("/v1/chat/completions", json=body)
        except httpx.TimeoutException:
            raise GatewayModelError("timeout") from None
        except httpx.HTTPError:
            raise GatewayModelError("transport") from None
        rid = response.headers.get("x-request-id", "")
        if re.fullmatch(r"[a-fA-F0-9]{32}", rid):
            self.request_ids.append(rid)
        if not response.is_success:
            code = None
            if response.status_code in (400, 429, 503):
                try:
                    candidate = response.json()["error"]["code"]
                    if candidate in (
                        "rate_limit_exceeded",
                        "inr_budget_exceeded",
                        "token_budget_exceeded",
                        "provider_quota_exceeded",
                        "provider_quota_request_too_large",
                        "provider_quota_unavailable",
                    ):
                        code = candidate
                except (ValueError, KeyError, TypeError):
                    pass
            raise GatewayModelError("http", status=response.status_code, code=code)
        try:
            choice = response.json()["choices"][0]
            message = choice["message"]
            calls = message.get("tool_calls") or []
            if message.get("refusal") or not isinstance(calls, list):
                raise ValueError
            if not tools:
                if choice["finish_reason"] != "stop" or calls:
                    raise ValueError
                content = message["content"]
                if not isinstance(content, str) or not content.strip():
                    raise ValueError
                return ChatResult(generations=[ChatGeneration(message=AIMessage(content=content))])
            if choice["finish_reason"] != "tool_calls" or len(calls) != 1:
                raise ValueError
            raw = calls[0]
            if raw["type"] != "function" or not isinstance(raw["id"], str) or not raw["id"]:
                raise ValueError
            name = raw["function"]["name"]
            definitions = {tool["function"]["name"]: tool["function"] for tool in tools}
            if name not in definitions:
                raise ValueError
        except (ValueError, KeyError, TypeError, IndexError, AttributeError):
            raise GatewayModelError("plan") from None
        try:
            args = json.loads(raw["function"]["arguments"], object_pairs_hook=unique_object)
            if not isinstance(args, dict):
                raise ValueError
            validate(args, definitions[name]["parameters"])
        except (ValueError, KeyError, TypeError, RecursionError, ValidationError):
            raise GatewayModelError("arguments") from None
        return ChatResult(
            generations=[
                ChatGeneration(
                    message=AIMessage(
                        content="",
                        tool_calls=[
                            {"name": name, "args": args, "id": raw["id"], "type": "tool_call"}
                        ],
                        additional_kwargs={"tomato_tool_calls": calls},
                    )
                )
            ]
        )


async def direct_turn(
    client: httpx.AsyncClient,
    model: str,
    ids: list[str],
    system: str,
    user: str,
    plans: dict,
    dispatch: Callable[[str, dict], Awaitable[Any]],
):
    """One semantic decision, one validated local tool, no model summarization.

    Application-owned state and dispatch functions remain authoritative.
    LangChain does not receive provider credentials, admin credentials or a store.
    """
    completed = []
    dispatched = False

    def make_tool(name, spec):
        async def execute(**args):
            nonlocal dispatched
            if dispatched:
                raise GatewayModelError("plan")
            dispatched = True
            completed.append(await dispatch(name, args))
            return "The server handled the requested operation."

        return StructuredTool.from_function(
            coroutine=execute,
            name=name,
            description=spec["description"],
            args_schema=spec["parameters"],
            return_direct=True,
            infer_schema=False,
        )

    tools = [make_tool(name, spec) for name, spec in plans.items()]
    agent = create_agent(
        model=TomatoChatModel(client=client, model_name=model, request_ids=ids, cache=False),
        tools=tools,
        system_prompt=system,
    )
    # Never forward customer/operational messages to external tracing services.
    with tracing_context(enabled=False):
        await agent.ainvoke(
            {"messages": [HumanMessage(content=user)]}, config={"recursion_limit": 4}
        )
    if len(completed) != 1:
        raise GatewayModelError("plan")
    return completed[0]
