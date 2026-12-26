import asyncio
import hmac
from collections.abc import AsyncIterator, Callable
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Annotated
from uuid import UUID

from anyio import create_task_group
from fastapi import APIRouter, Depends, FastAPI, Request, Response
from fastapi.security import HTTPAuthorizationCredentials
from redis.asyncio import Redis
from starlette.background import BackgroundTask
from starlette.responses import JSONResponse

from tomato.accounting.service import Accounting
from tomato.contracts.chat import ChatRequest, Completion
from tomato.contracts.evaluation import ClaimRequest, PinnedModel
from tomato.contracts.registry import EvaluationCase, Identifier, PromptRun, PromptVersionView
from tomato.contracts.teams import (
    EvalProviders,
    EvalTeamCreate,
    EvalTeamCreated,
)
from tomato.db.keys import Principal, authenticate
from tomato.db.phase4 import DatasetCase, PromptVersion
from tomato.evaluations import accept_dispatch, key_principal
from tomato.gateway.cache import CacheRepository
from tomato.gateway.evaluator import ProvisioningRoute, provision
from tomato.gateway.flow import RequestFlow
from tomato.gateway.pii import protect
from tomato.gateway.providers.base import Provider
from tomato.gateway.providers.config import GatewaySettings, ProviderName
from tomato.gateway.providers.embedding import AzureEmbedding
from tomato.gateway.providers.transport import CompatibleProvider
from tomato.gateway.resilience.provider_rate_limit import ProviderQuotaLimiter
from tomato.gateway.resilience.rate_limit import RateLimiter
from tomato.gateway.resilience.state import RedisHealth
from tomato.gateway.routing.candidates import signature, validate_history
from tomato.gateway.routing.engine import RequestContext, Router
from tomato.gateway.streaming import ChatStream
from tomato.gateway.structured import Structured
from tomato.observability.events import EvaluationInvocation, PromptInvocation, RequestDetails
from tomato.observability.publisher import TraceMiddleware, TracePublisher
from tomato.registry import resolve_prompt
from tomato.runtime import (
    ApiError,
    Resources,
    SingleBearer,
    install_common_routes,
    open_resources,
    sessions,
)
from tomato.templates import render

team_bearer = SingleBearer(scheme_name="TeamBearer", auto_error=False)


def admission(resources: Resources, settings: GatewaySettings) -> tuple[RateLimiter, Accounting]:
    return RateLimiter(resources.redis), Accounting(
        resources.sessions, settings.accounting_timeout_seconds, settings.eval_aggregate_budget_inr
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
                settings,
                providers,
                health_factory(app.state.resources.redis, settings),
                accounting,
                quota=(
                    ProviderQuotaLimiter(app.state.resources.redis, settings)
                    if settings.provider_rate_limits
                    else None
                ),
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

    async def admit_request(
        request: Request, principal: Principal, streaming: bool
    ) -> RequestDetails:
        request.state.streaming = streaming
        details = request.state.details = RequestDetails()
        await request.app.state.rate_limiter.admit(
            principal.key_id, principal.rpm, request.state.request_id
        )
        return details

    async def execute_chat(
        body: ChatRequest,
        request: Request,
        principal: Principal,
        details: RequestDetails,
        *,
        prompt_version: str | None = None,
        pinned_alias: str | None = None,
    ) -> Response:
        chaos = None
        if (
            pinned_alias is None
            and settings.enable_eval_hooks
            and (headers := request.headers.getlist("X-Tomato-Chaos"))
        ):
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
            pinned_alias=pinned_alias,
        )
        request.state.execution = execution
        flow = RequestFlow(
            execution,
            safe,
            details,
            structured,
            request.app.state.cache,
            request.app.state.embedding,
            opt_out=pinned_alias is not None
            or request.headers.get("X-Tomato-Cache", "").strip().lower() == "bypass",
            prompt_version=prompt_version,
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
        details = await admit_request(request, principal, body.stream)
        return await execute_chat(body, request, principal, details)

    @app.post(
        "/v1/prompts/{prompt_identifier}/run",
        response_model=Completion,
        responses={200: {"content": {"text/event-stream": {"schema": {"type": "string"}}}}},
    )
    async def run_prompt(
        prompt_identifier: Identifier,
        body: PromptRun,
        request: Request,
        principal: Annotated[Principal, Depends(authenticated)],
    ) -> Response:
        details = await admit_request(request, principal, body.stream)
        try:
            async with asyncio.timeout(3), sessions(request)() as session:
                prompt, version = await resolve_prompt(
                    session, principal.team_id, prompt_identifier, body.version
                )
        except TimeoutError:
            raise ApiError(
                503,
                "prompt_lookup_timeout",
                "The prompt registry is temporarily unavailable.",
                "server_error",
            ) from None
        details.prompt = PromptInvocation(
            prompt_id=prompt.id,
            version_id=version.id,
            version=version.version,
            resolution="production" if body.version == "production" else "explicit",
        )
        messages = render(PromptVersionView.model_validate(version), body.variables)
        options = body.model_dump(
            by_alias=True, exclude_unset=True, exclude={"version", "variables"}
        )
        chat = ChatRequest.model_validate(
            options
            | {"model": body.model, "messages": [message.model_dump() for message in messages]}
        )
        return await execute_chat(
            chat, request, principal, details, prompt_version=f"{prompt.id.hex}:{version.id.hex}"
        )

    if settings.evaluation_token is not None:

        async def trusted_worker(
            credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(team_bearer)],
        ) -> None:
            if credentials is None or not hmac.compare_digest(
                credentials.credentials.encode(),
                settings.evaluation_token.get_secret_value().encode(),
            ):
                raise ApiError(
                    401, "invalid_api_key", "Evaluation service credentials are required."
                )

        def pinned_model(router: Router, alias: str) -> PinnedModel:
            route = router.routes[alias]
            data = route.model_dump(mode="json")
            data["response_formats"] = sorted(route.response_formats)
            return PinnedModel(
                provider=route.provider,
                deployment=route.upstream_model,
                fingerprint=signature(
                    settings.api_key_pepper,
                    "evaluation-route-v1",
                    router.scopes[alias],
                    data,
                    str(settings.usd_to_inr),
                ),
                max_output_tokens=route.max_output_tokens,
            )

        @app.get(
            "/internal/evaluations/models",
            dependencies=[Depends(trusted_worker)],
            include_in_schema=False,
        )
        async def evaluation_models(request: Request) -> dict[str, PinnedModel]:
            router = request.app.state.router
            return {alias: pinned_model(router, alias) for alias in router.scopes}

        @app.post(
            "/internal/evaluations/cells/{cell_id}",
            dependencies=[Depends(trusted_worker)],
            include_in_schema=False,
        )
        async def evaluate_cell(cell_id: UUID, body: ClaimRequest, request: Request) -> Response:
            async with sessions(request).begin() as session:
                run, cell, stamp = await accept_dispatch(session, cell_id, body.lease_id)
                router = request.app.state.router
                principal = await key_principal(session, run.team_id, run.key_id)
                version = await session.get(PromptVersion, cell.prompt_version_id)
                case = await session.get(DatasetCase, (run.snapshot_id, cell.case_identifier))
                cell.status, cell.started_at = "dispatched", stamp
                if cell.model in router.scopes:
                    identity = pinned_model(router, cell.model).model_dump(mode="json")
                else:
                    identity = None
                pin_matches = identity == run.deployments[cell.model]
                cell.execution = identity if pin_matches else None
            request.state.request_id = cell.request_id
            if principal is None:
                raise ApiError(
                    401, "evaluation_key_unavailable", "The evaluation key is unavailable."
                )
            request.state.principal = principal
            details = request.state.details = RequestDetails(
                prompt=PromptInvocation(
                    prompt_id=run.prompt_id,
                    version_id=cell.prompt_version_id,
                    version=cell.prompt_version,
                    resolution="explicit",
                ),
                evaluation=EvaluationInvocation(
                    run_id=run.id,
                    cell_id=cell.id,
                    case_identifier=cell.case_identifier,
                    model=cell.model,
                ),
                cache_status="bypass",
                cache_reason="opt_out",
            )
            await request.app.state.rate_limiter.admit(
                principal.key_id, principal.rpm, cell.request_id
            )
            if not pin_matches:
                raise ApiError(
                    409,
                    "evaluation_deployment_changed",
                    "The selected gateway deployment has changed.",
                )
            if run.scoring_strategy != "deterministic_v1":
                raise ApiError(
                    409, "evaluation_scorer_changed", "This scoring revision is unavailable."
                )
            messages = render(
                PromptVersionView.model_validate(version),
                EvaluationCase.model_validate(case.data).variables,
            )
            route = router.routes[cell.model]
            parameter = route.token_limit_parameter or (
                "max_tokens" if route.provider == "gemini" else "max_completion_tokens"
            )
            chat = ChatRequest.model_validate(
                {
                    "model": cell.model,
                    "messages": [message.model_dump() for message in messages],
                    parameter: run.spec["max_output_tokens"],
                }
            )
            return await execute_chat(chat, request, principal, details, pinned_alias=cell.model)

    if settings.enable_eval_hooks:
        provisioning = APIRouter(route_class=ProvisioningRoute)

        @provisioning.post("/api/eval/team")
        async def eval_team(
            request: Request, response: Response, body: EvalTeamCreate | None = None
        ) -> EvalTeamCreated:
            resources = request.app.state.resources
            accounting = Accounting(resources.sessions, settings.accounting_timeout_seconds)
            plaintext = await provision(request, body or EvalTeamCreate(), settings, accounting)
            response.headers["Cache-Control"] = "no-store"
            return EvalTeamCreated(api_key=plaintext)

        app.include_router(provisioning)

        @app.get("/api/eval/providers")
        async def eval_providers() -> EvalProviders:
            return EvalProviders(providers=provider_names)

    return app
