import hmac
import json
from dataclasses import dataclass, field
from functools import cached_property
from uuid import UUID

from pydantic import SecretStr

from tomato.accounting.pricing import estimated_input_tokens
from tomato.contracts.chat import ChatRequest, NamedToolChoice, ToolCall
from tomato.gateway.providers.config import GatewaySettings, RouteConfig
from tomato.runtime import ApiError

AFFINITY = "tomato_route"


@dataclass(frozen=True)
class Candidate:
    route: RouteConfig
    scope: str
    request: ChatRequest = field(repr=False)

    @cached_property
    def input_tokens(self) -> int:
        return estimated_input_tokens(self.request)


def signature(pepper: SecretStr, *fields: object) -> str:
    data = json.dumps(fields, sort_keys=True, separators=(",", ":")).encode()
    return hmac.digest(pepper.get_secret_value().encode(), data, "sha256").hex()


def route_scope(settings: GatewaySettings, route: RouteConfig) -> str:
    endpoint = getattr(settings, f"{route.provider}_chat_base_url")
    key = getattr(settings, f"{route.provider}_chat_api_key")
    return signature(
        settings.api_key_pepper,
        "failure-domain",
        route.provider,
        str(endpoint).rstrip("/"),
        key.get_secret_value() if key else "",
        route.upstream_model,
    )[:32]


def validate_history(request: ChatRequest, team: UUID, pepper: SecretStr) -> str | None:
    pending: set[str] = set()
    scopes: set[str] = set()
    for message in request.messages:
        if message.role == "tool":
            if message.tool_call_id not in pending:
                raise ApiError(
                    400, "invalid_tool_history", "A tool result must match a pending tool call."
                )
            pending.remove(message.tool_call_id)
            continue
        if pending:
            raise ApiError(
                400, "invalid_tool_history", "Supply all pending tool results before continuing."
            )
        for call in message.tool_calls or []:
            if not call.id or call.id in pending:
                raise ApiError(
                    400, "invalid_tool_history", "Tool call IDs within a turn must be unique."
                )
            pending.add(call.id)
            scope = metadata_scope(call, team, pepper)
            if scope is not None:
                scopes.add(scope)
    if pending:
        raise ApiError(
            400, "invalid_tool_history", "Supply all pending tool results before continuing."
        )
    if len(scopes) > 1:
        raise ApiError(
            400, "tool_provider_affinity", "Tool metadata requires a single originating deployment."
        )
    return next(iter(scopes), None)


def metadata_scope(call: ToolCall, team: UUID, pepper: SecretStr) -> str | None:
    if not call.extra_content:
        return None
    metadata = dict(call.extra_content)
    marker = metadata.pop(AFFINITY, None)
    if isinstance(marker, str):
        scope, _, digest = marker.partition(".")
        expected = signature(pepper, "tool-affinity", team.hex, scope, metadata)
        if (
            len(scope) == 32
            and len(digest) == 64
            and digest.isascii()
            and hmac.compare_digest(digest, expected)
        ):
            return scope
    raise ApiError(
        400, "tool_provider_affinity", "Opaque tool metadata needs valid gateway route information."
    )


def attach_route(calls: list[dict] | None, team: UUID, scope: str, pepper: SecretStr) -> None:
    for call in calls or []:
        extra = call.get("extra_content")
        if isinstance(extra, dict) and extra:
            extra.pop(AFFINITY, None)
            digest = signature(pepper, "tool-affinity", team.hex, scope, extra)
            extra[AFFINITY] = f"{scope}.{digest}"


def prepare(request: ChatRequest, route: RouteConfig) -> tuple[ChatRequest | None, str | None]:
    tools = bool(request.tools or any(m.tool_calls or m.role == "tool" for m in request.messages))
    output_limit = request.max_completion_tokens or request.max_tokens
    original = (
        "max_completion_tokens"
        if request.max_completion_tokens is not None
        else "max_tokens"
        if request.max_tokens is not None
        else None
    )
    parameter = route.token_limit_parameter or (
        "max_tokens" if route.provider == "gemini" else original
    )
    checks = (
        (request.stream and not route.supports_streaming, "stream"),
        (tools and not route.supports_tools, "tools"),
        (
            any(m.role == "tool" for m in request.messages) and not route.supports_tool_results,
            "tool_results",
        ),
        (
            request.tool_choice == "required" and not route.supports_required_tool_choice,
            "tool_choice",
        ),
        (
            isinstance(request.tool_choice, NamedToolChoice)
            and not route.supports_named_tool_choice,
            "tool_choice",
        ),
        (
            bool(request.stream_options and request.stream_options.include_usage)
            and not route.supports_stream_usage,
            "stream_options.include_usage",
        ),
        (request.temperature is not None and not route.supports_temperature, "temperature"),
        (
            request.response_format is not None
            and request.response_format.type not in route.response_formats,
            "response_format",
        ),
        (
            output_limit is not None
            and route.max_output_tokens is not None
            and output_limit > route.max_output_tokens,
            "output_token_limit",
        ),
        (
            original is not None
            and original != parameter
            and not route.interchangeable_token_limits,
            "output_token_semantics",
        ),
        (
            route.provider == "gemini" and any(m.role == "developer" for m in request.messages),
            "developer_role",
        ),
    )
    for unsupported, parameter_name in checks:
        if unsupported:
            return None, parameter_name
    translated = request.model_copy(deep=True)
    if parameter is not None and output_limit is not None:
        translated.max_completion_tokens = None
        translated.max_tokens = None
        setattr(translated, parameter, output_limit)
    for message in translated.messages:
        message.annotations = None
        for call in message.tool_calls or []:
            call.index = None
            if call.extra_content:
                call.extra_content.pop(AFFINITY, None)
    return translated, None
