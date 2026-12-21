from collections.abc import AsyncIterator, Callable
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Annotated
from uuid import uuid4

from fastapi import Depends, FastAPI, Request, Response
from fastapi.security import HTTPAuthorizationCredentials
from starlette.responses import JSONResponse

from tomato.contracts.chat import ChatRequest, Completion
from tomato.contracts.teams import (
    EvalProviders,
    EvalTeamCreate,
    EvalTeamCreated,
    KeyCreate,
    TeamCreate,
)
from tomato.db.keys import authenticate, create_team, issue_key
from tomato.gateway.pii import redact_messages
from tomato.gateway.providers.base import Provider
from tomato.gateway.providers.config import GatewaySettings, ProviderName, RouteConfig
from tomato.gateway.providers.transport import CompatibleProvider
from tomato.gateway.streaming import ChatStream
from tomato.runtime import ApiError, SingleBearer, install_common_routes, open_resources, sessions

team_bearer = SingleBearer(scheme_name="TeamBearer", auto_error=False)


def check_capabilities(request: ChatRequest, route: RouteConfig) -> None:
    uses_tools = request.tools or any(
        message.tool_calls or message.role == "tool" for message in request.messages
    )
    checks = (
        (request.stream and not route.supports_streaming, "stream"),
        (uses_tools and not route.supports_tools, "tools"),
        (
            request.stream_options is not None
            and request.stream_options.include_usage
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
            route.token_limit_parameter == "max_tokens"
            and request.max_completion_tokens is not None,
            "max_completion_tokens",
        ),
        (
            route.token_limit_parameter == "max_completion_tokens"
            and request.max_tokens is not None,
            "max_tokens",
        ),
    )
    for unsupported, parameter in checks:
        if unsupported:
            raise ApiError(
                400, "unsupported_parameter", f"This model does not support {parameter}."
            )


def create_app(
    settings: GatewaySettings | None = None,
    *,
    provider_factory: Callable[[ProviderName, GatewaySettings], Provider] = CompatibleProvider,
) -> FastAPI:
    settings = settings or GatewaySettings()
    routes = {route.alias: route for route in settings.provider_routes}
    enabled = sorted(
        (route for route in routes.values() if route.enabled),
        key=lambda route: (route.priority, route.alias),
    )
    default = enabled[0] if enabled else None
    provider_names = sorted({route.provider for route in enabled})

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        async with AsyncExitStack() as stack:
            app.state.resources = await stack.enter_async_context(open_resources(settings))
            providers = {}
            for name in provider_names:
                client = provider_factory(name, settings)
                stack.push_async_callback(client.aclose)
                providers[name] = client
            app.state.providers = providers
            yield

    app = FastAPI(title="Tomato Gateway", lifespan=lifespan)
    install_common_routes(app)

    @app.post(
        "/v1/chat/completions",
        response_model=Completion,
        responses={200: {"content": {"text/event-stream": {"schema": {"type": "string"}}}}},
    )
    async def complete(
        body: ChatRequest,
        request: Request,
        credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(team_bearer)],
    ) -> Response:
        token = credentials.credentials if credentials else None
        async with sessions(request)() as session:
            principal = await authenticate(session, token, settings.api_key_pepper)
        if principal is None:
            raise ApiError(401, "invalid_api_key", "A valid team API key is required.")

        route = routes.get(body.model, default)
        if route is None or not route.enabled:
            raise ApiError(
                503,
                "provider_unavailable",
                "No provider is available for this model.",
                "server_error",
            )
        check_capabilities(body, route)
        safe = redact_messages(body)
        provider: Provider = request.app.state.providers[route.provider]
        if body.stream:
            return ChatStream(provider.stream(safe, route))
        completion = await provider.complete(safe, route)
        result = completion.model_dump(mode="json", exclude_unset=True)
        result.setdefault("usage", None)
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    if settings.enable_eval_hooks:

        @app.post("/api/eval/team")
        async def eval_team(
            request: Request, response: Response, body: EvalTeamCreate | None = None
        ) -> EvalTeamCreated:
            data = body or EvalTeamCreate()
            async with sessions(request).begin() as session:
                team = create_team(
                    session,
                    TeamCreate(
                        name=f"Evaluator {uuid4()}",
                        budget_inr=data.budget_inr,
                        blocked_topics=data.blocked_topics or [],
                    ),
                )
                await session.flush()
                _, plaintext = issue_key(
                    session,
                    team.id,
                    KeyCreate(name="Evaluator key", rpm=data.rpm if data.rpm is not None else 60),
                    settings.api_key_pepper,
                )
            response.headers["Cache-Control"] = "no-store"
            return EvalTeamCreated(api_key=plaintext)

        @app.get("/api/eval/providers")
        async def eval_providers() -> EvalProviders:
            return EvalProviders(providers=provider_names)

    return app
