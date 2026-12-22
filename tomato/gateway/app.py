from collections.abc import AsyncIterator, Callable
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Annotated
from uuid import uuid4

from anyio import create_task_group
from fastapi import Depends, FastAPI, Request, Response
from fastapi.security import HTTPAuthorizationCredentials
from redis.asyncio import Redis
from starlette.background import BackgroundTask
from starlette.responses import JSONResponse

from tomato.accounting.service import Accounting
from tomato.contracts.chat import ChatRequest, Completion
from tomato.contracts.teams import (
    EvalProviders,
    EvalTeamCreate,
    EvalTeamCreated,
    KeyCreate,
    TeamCreate,
)
from tomato.db.keys import Principal, authenticate, create_team, issue_key
from tomato.gateway.cache import CacheRepository
from tomato.gateway.flow import RequestFlow
from tomato.gateway.pii import protect
from tomato.gateway.providers.base import Provider
from tomato.gateway.providers.config import GatewaySettings, ProviderName
from tomato.gateway.providers.embedding import AzureEmbedding
from tomato.gateway.providers.transport import CompatibleProvider
from tomato.gateway.resilience.rate_limit import RateLimiter
from tomato.gateway.resilience.state import RedisHealth
from tomato.gateway.routing.candidates import validate_history
from tomato.gateway.routing.engine import RequestContext, Router
from tomato.gateway.streaming import ChatStream
from tomato.gateway.structured import Structured
from tomato.observability.events import RequestDetails
from tomato.observability.publisher import TraceMiddleware, TracePublisher
from tomato.runtime import (
    ApiError,
    Resources,
    SingleBearer,
    install_common_routes,
    open_resources,
    sessions,
)

team_bearer = SingleBearer(scheme_name="TeamBearer", auto_error=False)


def admission(resources: Resources, settings: GatewaySettings) -> tuple[RateLimiter, Accounting]:
    return RateLimiter(resources.redis), Accounting(
        resources.sessions, settings.accounting_timeout_seconds
    )


def create_app(
    settings: GatewaySettings | None = None,
    *,
    provider_factory: Callable[[ProviderName, GatewaySettings], Provider] = CompatibleProvider,
    health_factory: Callable[[Redis, GatewaySettings], RedisHealth] = RedisHealth,
    admission_factory: Callable[
        [Resources, GatewaySettings], tuple[RateLimiter, Accounting]
    ] = admission,
    publisher_factory: Callable[[Redis, GatewaySettings], TracePublisher] = TracePublisher,
    embedding_factory: Callable[[GatewaySettings], AzureEmbedding] = AzureEmbedding,
) -> FastAPI:
    settings = settings or GatewaySettings()
    provider_names = sorted({route.provider for route in settings.provider_routes if route.enabled})

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        async with AsyncExitStack() as stack:
            app.state.resources = await stack.enter_async_context(open_resources(settings))
            providers = {}
            for name in provider_names:
                client = provider_factory(name, settings)
                stack.push_async_callback(client.aclose)
                providers[name] = client
            app.state.rate_limiter, accounting = admission_factory(app.state.resources, settings)
            app.state.router = Router(
                settings, providers, health_factory(app.state.resources.redis, settings), accounting
            )
            app.state.cache = app.state.embedding = None
            if settings.semantic_cache_enabled:
                app.state.cache = CacheRepository(app.state.resources.sessions, settings)
                app.state.embedding = embedding_factory(settings)
                stack.push_async_callback(app.state.embedding.aclose)
            publisher = publisher_factory(app.state.resources.redis, settings)
            publisher.start()
            app.state.trace_publisher = publisher
            stack.push_async_callback(publisher.close)
            yield

    app = FastAPI(title="Tomato Gateway", lifespan=lifespan)
    app.add_middleware(TraceMiddleware)
    install_common_routes(app)

    async def authenticated(
        request: Request,
        credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(team_bearer)],
    ) -> Principal:
        token = credentials.credentials if credentials else None
        async with sessions(request)() as session:
            principal = await authenticate(session, token, settings.api_key_pepper)
        if principal is None:
            raise ApiError(401, "invalid_api_key", "A valid team API key is required.")
        request.state.principal = principal
        return principal

    @app.post(
        "/v1/chat/completions",
        response_model=Completion,
        responses={200: {"content": {"text/event-stream": {"schema": {"type": "string"}}}}},
    )
    async def complete(
        body: ChatRequest,
        request: Request,
        principal: Annotated[Principal, Depends(authenticated)],
    ) -> Response:
        request.state.streaming = body.stream
        details = request.state.details = RequestDetails()
        await request.app.state.rate_limiter.admit(
            principal.key_id, principal.rpm, request.state.request_id
        )
        chaos = None
        if settings.enable_eval_hooks and (headers := request.headers.getlist("X-Tomato-Chaos")):
            if len(headers) == 1:
                chaos = next(
                    (name for name in provider_names if headers[0] == f"fail-provider={name}"), None
                )
            if chaos is None:
                raise ApiError(
                    400,
                    "invalid_chaos_header",
                    "Use X-Tomato-Chaos: fail-provider=<enabled provider name>.",
                )
        affinity = validate_history(body, principal.team_id, settings.api_key_pepper)
        structured = None
        if body.response_format is not None and body.response_format.type == "json_schema":
            try:
                structured = Structured.compile(body.response_format)
            except ApiError:
                details.schema_status = "invalid"
                raise
        redaction = protect(body, principal.blocked_topics)
        details.redaction_count = redaction.count
        details.redactions = redaction.counts
        safe = redaction.request
        upstream = (
            safe.model_copy(update={"stream": False, "stream_options": None})
            if structured
            else safe
        )
        router: Router = request.app.state.router
        execution = router.execution(
            RequestContext(principal, request.state.request_id, body.model, body.stream, chaos),
            upstream,
            affinity,
        )
        request.state.execution = execution
        flow = RequestFlow(
            execution,
            safe,
            details,
            structured,
            request.app.state.cache,
            request.app.state.embedding,
            opt_out=request.headers.get("X-Tomato-Cache", "").strip().lower() == "bypass",
        )
        if body.stream:
            return ChatStream(flow.stream(), flow.selection_headers, flow.after_done)
        completion = None
        error = None
        async with create_task_group() as group:

            async def watch_disconnect() -> None:
                while (await request.receive())["type"] != "http.disconnect":
                    pass
                group.cancel_scope.cancel()

            group.start_soon(watch_disconnect)
            try:
                completion = await flow.complete()
            except ApiError as exc:
                error = exc
            finally:
                group.cancel_scope.cancel()
        if error is not None:
            raise error
        if completion is None:
            return Response(status_code=499)
        result = completion.model_dump(mode="json", exclude_unset=True)
        result.setdefault("usage", None)
        write_cache = BackgroundTask(flow.after_done) if flow.pending_content is not None else None
        return JSONResponse(
            result,
            headers={"Cache-Control": "no-store", **flow.selection_headers()},
            background=write_cache,
        )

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
