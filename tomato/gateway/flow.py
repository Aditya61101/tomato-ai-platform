from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncGenerator
from decimal import Decimal
from uuid import uuid4

from anyio import CancelScope
from sqlalchemy.exc import SQLAlchemyError

from tomato.accounting.service import BudgetExceeded, OperationQuote
from tomato.contracts.chat import ChatRequest, Completion, CompletionChunk, Message
from tomato.db.phase3 import SemanticEntry
from tomato.gateway.cache import CacheRepository, identify
from tomato.gateway.pii import cache_safe_output, protect
from tomato.gateway.providers.embedding import AzureEmbedding, unit_vector
from tomato.gateway.resilience.errors import ProviderError
from tomato.gateway.resilience.provider_rate_limit import ProviderQuotaError
from tomato.gateway.routing.candidates import Candidate
from tomato.gateway.routing.engine import Execution, filtered
from tomato.gateway.structured import Structured, structured_error
from tomato.observability.events import AttemptEvent, RequestDetails
from tomato.runtime import ApiError

CACHE_FAILURES = (SQLAlchemyError, TimeoutError, OSError)
REPAIR_INSTRUCTION = (
    "Generate the requested final answer again. Return exactly one JSON value matching the "
    "response schema. Do not include markdown fences or explanatory text."
)


async def completion_chunks(
    completion: Completion,
    include_usage: bool,
    *,
    include_content: bool = True,
) -> AsyncGenerator[CompletionChunk]:
    base = {
        "id": completion.id,
        "model": completion.model,
        "created": completion.created,
        "object": "chat.completion.chunk",
    }
    deltas = []
    for choice in completion.choices:
        delta = choice.message.model_dump(
            exclude_none=True, include={"role", "content", "refusal", "tool_calls"}
        )
        if not include_content:
            # Preserve refusal and terminal status without emitting partial structured content.
            delta.pop("content", None)
        if choice.message.tool_calls:
            delta["tool_calls"] = [
                call | {"index": index} for index, call in enumerate(choice.message.tool_calls)
            ]
        deltas.append({"index": choice.index, "delta": delta})
    yield CompletionChunk.model_validate(base | {"choices": deltas})
    yield CompletionChunk.model_validate(
        base
        | {
            "choices": [
                {"index": choice.index, "delta": {}, "finish_reason": choice.finish_reason}
                for choice in completion.choices
            ]
        }
    )
    if include_usage and completion.usage is not None:
        yield CompletionChunk.model_validate(
            base
            | {
                "choices": [],
                "usage": completion.usage.model_dump(exclude_none=True),
            }
        )


class RequestFlow:
    def __init__(
        self,
        execution: Execution,
        request: ChatRequest,
        details: RequestDetails,
        structured: Structured | None,
        cache: CacheRepository | None,
        embedding: AzureEmbedding | None,
        *,
        opt_out: bool,
        prompt_version: str | None = None,
    ):
        self.execution = execution
        self.request = request
        self.details = details
        self.structured = structured
        self.cache = cache
        self.embedding = embedding
        self.key = None
        self.vector = None
        self.cached: SemanticEntry | None = None
        self.pending_content: str | None = None

        message = request.messages[-1]
        reason = next(
            (
                label
                for bypass, label in (
                    (cache is None, "disabled"),
                    (opt_out, "opt_out"),
                    (execution.context.chaos is not None, "chaos"),
                    (details.redaction_count > 0, "pii"),
                    (request.temperature is not None and request.temperature > 0.2, "temperature"),
                    (
                        request.tools or request.tool_choice or request.response_format,
                        "unsupported_features",
                    ),
                    (
                        len(request.messages) != 1
                        or message.role != "user"
                        or message.name is not None,
                        "context",
                    ),
                    (not isinstance(message.content, str), "unsupported_content"),
                )
                if bypass
            ),
            None,
        )
        if reason is None:
            if (
                len(message.content.encode("utf-8", errors="surrogatepass"))
                <= execution.settings.cache_max_embedding_input_bytes
            ):
                self.key = identify(execution, message.content, prompt_version)
            reason = None if self.key else "unsupported_intent"
        if reason:
            self.bypass(reason)

    def bypass(self, reason: str) -> None:
        self.details.cache_status = "bypass"
        self.details.cache_reason = reason

    def selection_headers(self) -> dict[str, str]:
        if self.cached is not None and self.execution.settings.enable_eval_hooks:
            return {
                "X-Tomato-Provider": self.cached.provider,
                "X-Tomato-Model-Alias": self.cached.route,
            }
        return self.execution.selection_headers()

    async def embed(self, text: str) -> list[float] | None:
        execution = self.execution
        accounting = execution.router.accounting
        settings, context = execution.settings, execution.context
        reservation = uuid4()
        quote = OperationQuote(
            "azure_openai",
            "azure_embedding",
            self.key.deployment,
            len(text.encode("utf-8", errors="surrogatepass")) + 64,
            0,
            settings.embedding_input_per_million,
            Decimal(0),
            settings.embedding_price_currency,
            "embedding",
        )
        quota = execution.router.quota
        if quota is not None and quote.provider in quota.limits:
            try:
                await quota.admit(
                    "azure_openai", reservation, quote.input_tokens, execution.deadline
                )
            except ProviderQuotaError as error:
                execution.record_quota_rejection("azure_openai", quote.route, "embedding", error)
                self.bypass(
                    {
                        "unavailable": "embedding_quota_unavailable",
                        "too_large": "embedding_quota_request_too_large",
                    }.get(error.reason, "embedding_quota_exceeded")
                )
                return None
        else:
            quota = None
        try:
            await accounting.reserve_operation(
                reservation,
                context.principal,
                context.request_id,
                1,
                quote,
                settings.usd_to_inr,
                settings.gateway_deadline_seconds + settings.accounting_timeout_seconds + 10,
            )
        except BudgetExceeded:
            if quota is not None:
                await quota.release("azure_openai", reservation, execution.deadline)
            self.bypass("embedding_budget")
            return None
        except BaseException:
            with CancelScope(shield=True):
                if quota is not None:
                    await quota.release("azure_openai", reservation, execution.deadline)
                try:
                    await accounting.settle(reservation, None, "undispatched", nonbillable=True)
                except ApiError:
                    pass
            raise

        started = execution.clock()
        dispatched = False
        cancelled = False
        usage = failure = settlement = None
        nonbillable = False
        try:
            await accounting.dispatch(reservation)
            if execution.clock() >= execution.deadline:
                raise ProviderError("deadline")
            async with asyncio.timeout_at(execution.deadline):
                dispatched = True
                result = await self.embedding.embed(text)
            usage = result.usage
            return unit_vector(result.vector, self.key.dimensions)
        except asyncio.CancelledError:
            cancelled = True
            raise
        except ProviderError as error:
            usage = error.usage
            nonbillable = error.nonbillable
            failure = error.category
        except TimeoutError:
            failure = "timeout"
        except (ValueError, OverflowError):
            failure = "protocol"
        finally:
            with CancelScope(shield=True):
                if not dispatched and quota is not None:
                    await quota.release("azure_openai", reservation, execution.deadline)
                try:
                    settlement = await accounting.settle(
                        reservation,
                        usage,
                        "cancelled"
                        if cancelled
                        else failure or ("success" if dispatched else "undispatched"),
                        nonbillable=nonbillable or not dispatched,
                    )
                except ApiError:
                    if not cancelled:
                        raise
                finally:
                    execution.embedding_attempt = (
                        AttemptEvent(
                            attempt=1,
                            reservation_id=reservation,
                            operation_kind="embedding",
                            provider="azure_openai",
                            route="azure_embedding",
                            latency_ms=(execution.clock() - started) * 1000,
                            first_meaningful_ms=None,
                            outcome=(
                                "cancelled"
                                if cancelled
                                else "failure"
                                if failure or not dispatched
                                else "success"
                            ),
                            failure=failure,
                            fallback=False,
                            usage_state=settlement.state if settlement else "outstanding",
                            actual_prompt_tokens=usage.prompt_tokens if usage else None,
                            actual_completion_tokens=usage.completion_tokens if usage else None,
                            actual_tokens=usage.total_tokens if usage else None,
                            charge_inr=settlement.charge_inr if settlement else None,
                            held_tokens=settlement.held_tokens if settlement else 0,
                            held_inr=settlement.held_inr if settlement else None,
                        )
                        if dispatched
                        else None
                    )
        self.bypass("embedding_unavailable")
        return None

    def hit(self, entry: SemanticEntry, *, similarity: float | None = None) -> Completion | None:
        if not self.key.verifies(entry) or not self.safe_to_cache(entry.content):
            return None
        self.cached = entry
        self.details.cache_status = "exact" if similarity is None else "semantic"
        self.details.similarity = similarity
        self.details.cached_provider = entry.provider
        self.details.cached_route = entry.route
        return Completion.model_validate(
            {
                "id": f"chatcmpl-{uuid4().hex}",
                "object": "chat.completion",
                "created": int(time.time()),
                "model": entry.model,
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": entry.content},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
            }
        )

    async def lookup(self) -> Completion | None:
        if self.key is None:
            return None
        started = self.execution.clock()
        try:
            exact = await self.cache.exact(self.key)
            if exact is not None and (completion := self.hit(exact)) is not None:
                return completion
            self.vector = await self.embed(self.request.messages[-1].content)
            if self.vector is None:
                return None
            neighbors = await self.cache.neighbors(self.key, self.vector)
            for entry, similarity in neighbors:
                completion = self.hit(entry, similarity=similarity)
                if completion is not None:
                    return completion
            self.details.cache_status = "miss"
            if neighbors:
                self.details.cache_reason = "candidate_rejected"
        except CACHE_FAILURES:
            self.bypass("cache_unavailable")
            self.vector = None
        finally:
            self.details.lookup_ms = (self.execution.clock() - started) * 1000
        return None

    async def structured_completion(self) -> Completion:
        completion = await self.execution.complete()
        status = (
            "refusal" if self.execution.attempts[-1].safety else self.structured.result(completion)
        )
        self.details.schema_status = status
        if status in {"valid", "tool_call", "refusal"}:
            return completion
        if status == "mixed_tool":
            raise structured_error()
        attempt = self.execution.attempts[-1]
        previous = attempt.candidate
        message = Message(role="user", content=REPAIR_INSTRUCTION)
        safe = protect(
            previous.request.model_copy(update={"messages": [*previous.request.messages, message]}),
            self.execution.context.principal.blocked_topics,
        ).request
        count = len(self.execution.attempts)
        self.details.repair = "attempted"
        try:
            completion = await self.execution.complete(
                Candidate(previous.route, previous.scope, safe)
            )
        except ApiError as error:
            self.details.repair = (
                "failed" if len(self.execution.attempts) > count else "unavailable"
            )
            if isinstance(error, ProviderError):
                raise structured_error() from None
            raise
        status = (
            "refusal" if self.execution.attempts[-1].safety else self.structured.result(completion)
        )
        self.details.schema_status = status
        self.details.repair = "success" if status == "valid" else "failed"
        if status in {"valid", "refusal"}:
            return completion
        raise structured_error()

    def safe_to_cache(self, content: str) -> bool:
        try:
            fits = 0 < len(content.encode()) <= self.execution.settings.cache_max_entry_bytes
        except UnicodeError:
            return False
        return fits and cache_safe_output(content, self.execution.context.principal.blocked_topics)

    async def store(self, content: str) -> None:
        if self.vector is None or not self.safe_to_cache(content):
            return
        attempt = self.execution.attempts[-1]
        if (
            attempt.outcome != "success"
            or not attempt.settlement
            or attempt.settlement.state != "confirmed"
        ):
            return
        route = attempt.candidate.route
        try:
            await self.cache.store(
                self.key, self.vector, content, route.provider, route.alias, route.upstream_model
            )
        except CACHE_FAILURES:
            self.details.cache_reason = "cache_write_unavailable"

    async def after_done(self) -> None:
        if self.pending_content is not None:
            await self.store(self.pending_content)

    async def complete(self) -> Completion:
        hit = await self.lookup()
        if hit is not None:
            return hit
        if self.structured:
            return await self.structured_completion()
        completion = await self.execution.complete()
        if self.vector is not None and len(completion.choices) == 1:
            choice = completion.choices[0]
            if (
                choice.finish_reason == "stop"
                and choice.message.content
                and not choice.message.tool_calls
                and not filtered(choice.model_extra.get("content_filter_results"))
            ):
                self.pending_content = choice.message.content
        return completion

    async def stream(self) -> AsyncGenerator[CompletionChunk]:
        hit = await self.lookup()
        if hit is not None or self.structured is not None:
            completion = hit if hit is not None else await self.structured_completion()
            async for chunk in completion_chunks(
                completion,
                bool(self.request.stream_options and self.request.stream_options.include_usage),
                include_content=self.details.schema_status != "refusal",
            ):
                yield chunk
            return
        parts = []
        size = 0
        eligible = self.vector is not None
        terminal = False
        source = self.execution.stream()
        try:
            async for chunk in source:
                if eligible:
                    for choice in chunk.choices:
                        if choice.index != 0 or choice.delta.tool_calls or choice.delta.refusal:
                            eligible = False
                        if choice.finish_reason:
                            terminal = choice.finish_reason == "stop"
                        if choice.delta.content:
                            size += len(
                                choice.delta.content.encode("utf-8", errors="surrogatepass")
                            )
                            if size <= self.execution.settings.cache_max_entry_bytes:
                                parts.append(choice.delta.content)
                            else:
                                eligible = False
                yield chunk
        finally:
            with CancelScope(shield=True):
                await source.aclose()
        if eligible and terminal:
            self.pending_content = "".join(parts)
