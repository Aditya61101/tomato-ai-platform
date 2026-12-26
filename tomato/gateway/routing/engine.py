import asyncio
import logging
import random
from collections import Counter
from collections.abc import AsyncGenerator, Awaitable, Callable
from dataclasses import dataclass, field
from typing import Literal
from uuid import UUID, uuid4

from anyio import CancelScope

from tomato.accounting.service import Accounting, BudgetExceeded, Settlement
from tomato.contracts.chat import ChatRequest, Completion, CompletionChunk, Usage
from tomato.db.keys import Principal
from tomato.gateway.providers.base import Provider
from tomato.gateway.providers.config import GatewaySettings, ProviderName
from tomato.gateway.resilience.errors import Failure, ProviderError
from tomato.gateway.resilience.provider_rate_limit import ProviderQuotaError, ProviderQuotaLimiter
from tomato.gateway.resilience.state import Outcome, Permit, RedisHealth
from tomato.gateway.routing.candidates import Candidate, attach_route, prepare, route_scope
from tomato.gateway.routing.policies import rank_candidates
from tomato.observability.events import MAX_QUOTA_REJECTIONS, AttemptEvent, ProviderQuotaRejection
from tomato.runtime import ApiError

LOG = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class RequestContext:
    principal: Principal
    request_id: str
    alias: str
    streaming: bool
    chaos: ProviderName | None


@dataclass(slots=True)
class Attempt:
    number: int
    candidate: Candidate = field(repr=False)
    permit: Permit = field(repr=False)
    deadline: float
    fallback: bool = False
    seconds: float = 0
    first_meaningful_ms: float | None = None
    usage: Usage | None = None
    terminal: bool = False
    safety: bool = False
    failure: Failure | None = None
    upstream_status: int | None = None
    outcome: Outcome | None = None
    cancelled: bool = False
    reservation_id: UUID = field(default_factory=uuid4)
    settlement: Settlement | None = None
    nonbillable: bool = False
    observed_usage: Usage | None = None


@dataclass(slots=True)
class PreparedStream:
    attempt: Attempt
    source: AsyncGenerator[CompletionChunk]
    prefix: list[CompletionChunk]


def filtered(results: object) -> bool:
    return isinstance(results, dict) and any(
        isinstance(category, dict) and category.get("filtered") is True
        for category in results.values()
    )


def tool_fragment(call: dict) -> bool:
    function = call.get("function")
    return bool(call.get("id")) or (
        isinstance(function, dict) and bool(function.get("name") or function.get("arguments"))
    )


class Router:
    def __init__(
        self,
        settings: GatewaySettings,
        providers: dict[ProviderName, Provider],
        health: RedisHealth,
        accounting: Accounting,
        *,
        quota: ProviderQuotaLimiter | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        random_fraction: Callable[[], float] = random.random,
    ):
        self.settings = settings
        self.providers = providers
        self.health = health
        self.accounting = accounting
        self.quota = quota
        self.sleep = sleep
        self.random_fraction = random_fraction
        self.routes = {route.alias: route for route in settings.provider_routes}
        self.scopes = {
            route.alias: route_scope(settings, route)
            for route in self.routes.values()
            if route.enabled
        }

    def execution(
        self,
        context: RequestContext,
        request: ChatRequest,
        affinity: str | None,
        *,
        pinned_alias: str | None = None,
    ) -> "Execution":
        named = self.routes.get(context.alias)
        if named is not None and not named.enabled:
            raise ProviderError("unavailable")
        candidates = []
        excluded = {}
        for alias, scope in self.scopes.items():
            if pinned_alias is not None and alias != pinned_alias:
                continue
            route = self.routes[alias]
            if affinity is not None and scope != affinity:
                excluded[alias] = "tool_affinity"
                continue
            prepared, reason = prepare(request, route)
            if prepared is None:
                excluded[alias] = reason
                continue
            if prepared.max_tokens is None and prepared.max_completion_tokens is None:
                limit = min(
                    self.settings.default_output_tokens,
                    route.max_output_tokens or self.settings.default_output_tokens,
                )
                parameter = route.token_limit_parameter or (
                    "max_tokens" if route.provider == "gemini" else "max_completion_tokens"
                )
                setattr(prepared, parameter, limit)
            candidates.append(Candidate(route, scope, prepared))
        LOG.debug(
            "request=%s policy=%s excluded=%s",
            context.request_id,
            context.principal.policy,
            excluded,
        )
        if not candidates:
            if affinity is not None:
                raise ApiError(
                    400,
                    "tool_provider_affinity",
                    "The originating tool deployment is incompatible or missing.",
                )
            if excluded:
                raise ApiError(
                    400, "unsupported_parameter", "No model supports the request capabilities."
                )
            raise ProviderError("unavailable")
        return Execution(self, context, request, candidates)


class Execution:
    def __init__(
        self,
        router: Router,
        context: RequestContext,
        request: ChatRequest,
        candidates: list[Candidate],
    ):
        self.router = router
        self.settings = router.settings
        self.context = context
        self.request = request
        self.candidates = candidates
        self.attempts: list[Attempt] = []
        self.embedding_attempt: AttemptEvent | None = None
        self.quota_rejections: list[ProviderQuotaRejection] = []
        self.chaos_excluded = [
            c.route.alias for c in candidates if c.route.provider == context.chaos
        ]
        self.clock = asyncio.get_running_loop().time
        self.deadline = self.clock() + self.settings.gateway_deadline_seconds

    async def complete(self, repair: Candidate | None = None) -> Completion:
        completion = await self.run(self.generate, repair=repair)
        attempt = self.attempts[-1]
        await self.finish(attempt, "neutral" if attempt.safety else "success")
        return completion

    def selection_headers(self) -> dict[str, str]:
        if not self.settings.enable_eval_hooks or not self.attempts:
            return {}
        route = self.attempts[-1].candidate.route
        return {"X-Tomato-Provider": route.provider, "X-Tomato-Model-Alias": route.alias}

    async def run[T](
        self, operation: Callable[[Attempt], Awaitable[T]], *, repair: Candidate | None = None
    ) -> T:
        last: ProviderError | None = None
        budget_error: BudgetExceeded | None = None
        quota_error: ProviderQuotaError | None = None
        counters = Counter(attempt.candidate.route.provider for attempt in self.attempts)
        ready_at: dict[ProviderName, float] = {}
        skipped: set[str] = set()
        unaffordable: set[str] = set()
        quota_denied: set[str] = set()
        tried: set[str] = set()
        planned = [repair] if repair else self.candidates
        candidates = [c for c in planned if c.route.provider != self.context.chaos]
        try:
            async with asyncio.timeout_at(self.deadline):
                observed = {}
                if self.context.principal.policy == "fastest":
                    metric = "first" if self.request.stream else "complete"
                    observed = await self.router.health.latencies(
                        [c.scope for c in candidates], metric
                    )
                ordered = rank_candidates(
                    planned,
                    self.context.principal.policy,
                    self.request,
                    self.settings,
                    observed,
                )
                preferred = ordered[0][0].route.alias
                ranked = [
                    (c, score) for c, score in ordered if c.route.provider != self.context.chaos
                ]
                LOG.debug(
                    "request=%s requested=%s policy=%s scores=%s chaos_excluded=%s",
                    self.context.request_id,
                    self.context.alias if self.context.alias in self.router.routes else "automatic",
                    self.context.principal.policy,
                    [(c.route.alias, score) for c, score in ranked],
                    self.chaos_excluded,
                )
                while len(self.attempts) < self.settings.max_total_attempts:
                    remaining = [
                        c
                        for c, _ in ranked
                        if c.scope not in skipped
                        and c.route.alias not in unaffordable
                        and c.route.alias not in quota_denied
                        and counters.get(c.route.provider, 0) < self.settings.max_provider_attempts
                        and ready_at.get(c.route.provider, 0) < self.deadline
                    ]
                    if not remaining:
                        break
                    now = self.clock()
                    available = [c for c in remaining if ready_at.get(c.route.provider, 0) <= now]
                    if not available:
                        next_at = min(ready_at[c.route.provider] for c in remaining)
                        await self.router.sleep(max(0, next_at - now))
                        continue
                    candidate = min(available, key=lambda c: c.scope in tried)
                    permit = await self.router.health.acquire(candidate.scope)
                    if permit is None:
                        skipped.add(candidate.scope)
                        LOG.debug(
                            "request=%s alias=%s breaker_unavailable",
                            self.context.request_id,
                            candidate.route.alias,
                        )
                        continue
                    name = candidate.route.provider
                    limit = self.settings.provider_deadline_seconds
                    if permit.probe:
                        limit = min(limit, self.settings.breaker_probe_lease_seconds)
                    attempt = Attempt(
                        len(self.attempts) + 1 + int(self.embedding_attempt is not None),
                        candidate,
                        permit,
                        min(self.deadline, self.clock() + limit),
                        candidate.route.alias != preferred,
                    )
                    try:
                        await self.admit_quota(attempt, repair=repair is not None)
                    except ProviderQuotaError as exc:
                        quota_denied.add(candidate.route.alias)
                        # Unknown capacity takes precedence. Among possible retries, pick
                        # the candidate with the earliest capacity, ignoring permanent denials.
                        if quota_error is None or (-exc.status, exc.retry_ms) < (
                            -quota_error.status,
                            quota_error.retry_ms,
                        ):
                            quota_error = exc
                        if permit.probe:
                            await self.finish_health(attempt, "neutral")
                        continue
                    except BaseException:
                        if permit.probe:
                            await self.finish_health(attempt, "neutral")
                        raise
                    try:
                        await self.admit(attempt)
                    except BudgetExceeded as exc:
                        unaffordable.add(candidate.route.alias)
                        if (
                            budget_error is None
                            or budget_error.code == "budget_pricing_unavailable"
                        ):
                            budget_error = exc
                        continue
                    tried.add(candidate.scope)
                    counters[name] = counters.get(name, 0) + 1
                    self.attempts.append(attempt)
                    try:
                        async with asyncio.timeout_at(attempt.deadline):
                            return await operation(attempt)
                    except TimeoutError:
                        last = ProviderError("timeout")
                    except ProviderError as exc:
                        last = exc
                    except asyncio.CancelledError:
                        attempt.cancelled = True
                        await self.finish(attempt, "neutral")
                        raise
                    except BaseException:
                        await self.finish(attempt, "neutral")
                        raise
                    if attempt.safety and last.retryable:
                        last = ProviderError("safety")
                    await self.failed(attempt, last)
                    if repair:
                        raise last
                    if last.category == "upstream_auth":
                        counters[name] = self.settings.max_provider_attempts
                    elif last.retryable:
                        maximum = self.settings.retry_max_seconds
                        delay = min(
                            maximum, self.settings.retry_initial_seconds * 2 ** (counters[name] - 1)
                        )
                        delay *= self.router.random_fraction()
                        delay = max(delay, last.retry_after or 0)
                        ready_at[name] = self.clock() + delay if delay <= maximum else self.deadline
                    else:
                        raise last
        except TimeoutError:
            raise ProviderError("deadline") from None
        if budget_error or last or skipped:
            raise budget_error or last or ProviderError("unavailable")
        raise quota_error or ProviderError("unavailable")

    async def admit_quota(self, attempt: Attempt, *, repair: bool) -> None:
        quota = self.router.quota
        candidate = attempt.candidate
        provider = candidate.route.provider
        if quota is None or (limit := quota.limits.get(provider)) is None:
            return
        tokens = 0
        if limit.tpm is not None:
            tokens = candidate.input_tokens
            if limit.token_mode == "input_and_max_output":
                tokens += candidate.request.max_completion_tokens or candidate.request.max_tokens
        try:
            await quota.admit(provider, attempt.reservation_id, tokens, attempt.deadline)
        except ProviderQuotaError as error:
            self.record_quota_rejection(
                provider, candidate.route.alias, "repair" if repair else "generation", error
            )
            raise

    def record_quota_rejection(
        self,
        provider: ProviderName,
        alias: str,
        operation: Literal["generation", "repair", "embedding"],
        error: ProviderQuotaError,
    ) -> None:
        if len(self.quota_rejections) >= MAX_QUOTA_REJECTIONS:
            return
        self.quota_rejections.append(
            ProviderQuotaRejection(
                provider=provider,
                route=alias,
                operation=operation,
                reason=error.reason,
                retry_after=error.retry_after,
            )
        )
        LOG.debug(
            "request=%s provider=%s alias=%s operation=%s quota=%s reason=%s retry_after=%s",
            self.context.request_id,
            provider,
            alias,
            operation,
            error.code,
            error.reason,
            error.retry_after,
        )

    async def admit(self, attempt: Attempt) -> None:
        accounting = self.router.accounting
        try:
            await accounting.reserve(
                attempt.reservation_id,
                self.context.principal,
                self.context.request_id,
                attempt.number,
                attempt.candidate,
                self.settings.usd_to_inr,
                self.settings.gateway_deadline_seconds
                + self.settings.accounting_timeout_seconds
                + 10,
            )
            await accounting.dispatch(attempt.reservation_id)
            if self.clock() >= attempt.deadline:
                raise ProviderError("deadline")
        except BudgetExceeded:
            await self.release_quota(attempt)
            await self.finish_health(attempt, "neutral")
            raise
        except BaseException:
            # The provider was never invoked, even if the dispatch commit raced cancellation.
            with CancelScope(shield=True):
                await self.release_quota(attempt)
                try:
                    await accounting.settle(
                        attempt.reservation_id, None, "undispatched", nonbillable=True
                    )
                except ApiError:
                    pass
                finally:
                    await self.finish_health(attempt, "neutral")
            raise

    async def release_quota(self, attempt: Attempt) -> None:
        quota = self.router.quota
        provider = attempt.candidate.route.provider
        if quota is not None and provider in quota.limits:
            await quota.release(provider, attempt.reservation_id, self.deadline)

    async def finish(self, attempt: Attempt, outcome: Outcome) -> None:
        with CancelScope(shield=True):
            try:
                attempt.settlement = await self.router.accounting.settle(
                    attempt.reservation_id,
                    attempt.usage,
                    "cancelled" if attempt.cancelled else attempt.failure or outcome,
                    nonbillable=attempt.nonbillable,
                )
            except ApiError:
                if not attempt.cancelled:
                    raise
            finally:
                await self.finish_health(attempt, outcome)

    async def finish_health(self, attempt: Attempt, outcome: Outcome) -> None:
        attempt.outcome = outcome
        route = attempt.candidate.route
        LOG.debug(
            "request=%s attempt=%s provider=%s alias=%s fallback=%s outcome=%s "
            "failure=%s upstream_status=%s cancelled=%s",
            self.context.request_id,
            attempt.number,
            route.provider,
            route.alias,
            attempt.fallback,
            outcome,
            attempt.failure,
            attempt.upstream_status,
            attempt.cancelled,
        )
        # Cleanup is best effort. Probe fencing and lease expiry recover if Redis is unreachable.
        with CancelScope(shield=True):
            try:
                async with asyncio.timeout(0.15):
                    await self.router.health.finish(
                        attempt.candidate.scope, attempt.permit, outcome
                    )
                    if outcome == "success":
                        scope = attempt.candidate.scope
                        if attempt.first_meaningful_ms is not None:
                            await self.router.health.observe(
                                scope, "first", attempt.first_meaningful_ms
                            )
                        metric = "stream_total" if self.request.stream else "complete"
                        await self.router.health.observe(scope, metric, attempt.seconds * 1000)
            except (ProviderError, TimeoutError):
                LOG.debug("request=%s health_update_unavailable", self.context.request_id)

    async def failed(self, attempt: Attempt, error: ProviderError) -> None:
        attempt.failure = error.category
        attempt.upstream_status = error.upstream_status
        attempt.nonbillable = error.nonbillable
        if not self.request.stream and error.usage is not None:
            attempt.usage = error.usage
        await self.finish(attempt, "failure" if error.retryable else "neutral")

    async def generate(self, attempt: Attempt) -> Completion:
        candidate = attempt.candidate
        provider = self.router.providers[candidate.route.provider]
        started = self.clock()
        try:
            completion = await provider.complete(candidate.request, candidate.route)
        finally:
            attempt.seconds = self.clock() - started
        attempt.usage = completion.usage
        for choice in completion.choices:
            attempt.safety |= (
                choice.finish_reason == "content_filter"
                or bool(choice.message.refusal)
                or filtered(choice.model_extra.get("content_filter_results"))
            )
            attach_route(
                choice.message.tool_calls,
                self.context.principal.team_id,
                candidate.scope,
                self.settings.api_key_pepper,
            )
        return completion

    async def read(
        self, attempt: Attempt, source: AsyncGenerator[CompletionChunk]
    ) -> CompletionChunk | None:
        started = self.clock()
        try:
            async with asyncio.timeout_at(attempt.deadline):
                chunk = await anext(source, None)
        finally:
            attempt.seconds += self.clock() - started
        if chunk is None:
            return None
        for field_name in ("prompt_filter_results", "prompt_annotations"):
            for annotation in getattr(chunk, field_name, None) or []:
                if isinstance(annotation, dict):
                    attempt.safety |= filtered(annotation.get("content_filter_results"))
        for choice in chunk.choices:
            attempt.terminal |= choice.index == 0 and bool(choice.finish_reason)
            attempt.safety |= (
                choice.finish_reason == "content_filter"
                or bool(getattr(choice.delta, "refusal", None))
                or filtered(getattr(choice, "content_filter_results", None))
            )
            attach_route(
                choice.delta.tool_calls,
                self.context.principal.team_id,
                attempt.candidate.scope,
                self.settings.api_key_pepper,
            )
        if chunk.usage is not None:
            attempt.observed_usage = chunk.usage
            if attempt.terminal:
                attempt.usage = chunk.usage
        return chunk

    async def precommit(self, attempt: Attempt) -> PreparedStream:
        candidate = attempt.candidate
        source = self.router.providers[candidate.route.provider].stream(
            candidate.request, candidate.route, deadline=attempt.deadline
        )
        prefix: list[CompletionChunk] = []
        size = 0
        try:
            async with asyncio.timeout(self.settings.stream_precommit_seconds):
                for _ in range(self.settings.stream_precommit_events):
                    chunk = await self.read(attempt, source)
                    if chunk is None:
                        break
                    size += len(chunk.model_dump_json(exclude_unset=True).encode())
                    if size > self.settings.stream_precommit_bytes:
                        break
                    prefix.append(chunk)
                    if attempt.terminal or any(
                        c.delta.content
                        or c.delta.refusal
                        or any(tool_fragment(call) for call in c.delta.tool_calls or [])
                        for c in chunk.choices
                    ):
                        attempt.first_meaningful_ms = attempt.seconds * 1000
                        return PreparedStream(attempt, source, prefix)
            raise ProviderError("protocol")
        except BaseException:
            with CancelScope(shield=True):
                await source.aclose()
            raise

    async def stream(self) -> AsyncGenerator[CompletionChunk]:
        selected = await self.run(self.precommit)
        attempt, source = selected.attempt, selected.source
        outcome: Outcome = "neutral"
        try:
            for chunk in selected.prefix:
                if (public := self.public_chunk(chunk)) is not None:
                    yield public
            while (chunk := await self.read(attempt, source)) is not None:
                if (public := self.public_chunk(chunk)) is not None:
                    yield public
            if not attempt.terminal:
                raise ProviderError("protocol")
            # A complete upstream stream can report usage before its terminal event.
            attempt.usage = attempt.usage or attempt.observed_usage
            outcome = "neutral" if attempt.safety else "success"
        except (asyncio.CancelledError, GeneratorExit):
            attempt.cancelled = True
            raise
        except (TimeoutError, ProviderError) as exc:
            error = ProviderError("timeout") if isinstance(exc, TimeoutError) else exc
            if attempt.safety and error.retryable:
                error = ProviderError("safety")
            attempt.failure = error.category
            attempt.upstream_status = error.upstream_status
            attempt.nonbillable = error.nonbillable
            outcome = "failure" if error.retryable else "neutral"
            raise error from None
        finally:
            with CancelScope(shield=True):
                try:
                    await source.aclose()
                finally:
                    await self.finish(attempt, outcome)

    def public_chunk(self, chunk: CompletionChunk) -> CompletionChunk | None:
        if chunk.usage is None or (
            self.request.stream_options and self.request.stream_options.include_usage
        ):
            return chunk
        if not chunk.choices and not (
            {"prompt_annotations", "prompt_filter_results"} & (chunk.model_extra or {}).keys()
        ):
            return None
        sanitized = chunk.model_copy()
        sanitized.usage = None
        return sanitized
