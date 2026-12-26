import asyncio
import logging
import time
from contextlib import suppress

from redis.asyncio import Redis
from redis.exceptions import RedisError
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from tomato.config import InfrastructureSettings
from tomato.observability.events import AttemptEvent, RequestDetails, TraceEvent, utc_now

STREAM = "tomato:phase2:traces"
LOG = logging.getLogger(__name__)


class TracePublisher:
    def __init__(self, redis: Redis, settings: InfrastructureSettings):
        self.redis = redis
        self.queue: asyncio.Queue[TraceEvent] = asyncio.Queue(maxsize=settings.trace_queue_capacity)
        self.maxlen = settings.trace_stream_maxlen
        self.failed = 0
        self.dropped = 0
        self.published = 0
        self.task: asyncio.Task[None] | None = None

    def start(self) -> None:
        self.task = asyncio.create_task(self.run())

    def enqueue(self, event: TraceEvent) -> None:
        try:
            self.queue.put_nowait(event)
        except asyncio.QueueFull:
            self.dropped += 1

    async def run(self) -> None:
        reported = 0
        while True:
            event = await self.queue.get()
            try:
                for attempt in range(3):
                    try:
                        async with asyncio.timeout(1):
                            await self.redis.xadd(
                                STREAM, {"event": event.model_dump_json()}, maxlen=self.maxlen
                            )
                        self.published += 1
                        break
                    except (RedisError, OSError, TimeoutError):
                        self.failed += 1
                        if attempt < 2:
                            await asyncio.sleep(0.1 * 2**attempt)
                else:
                    self.dropped += 1
                if self.dropped > reported:
                    if not reported or self.dropped >= 2 * reported:
                        LOG.warning(
                            "Trace publication totals dropped=%d failed=%d",
                            self.dropped,
                            self.failed,
                        )
                        reported = self.dropped
            except asyncio.CancelledError:
                self.dropped += 1
                raise
            finally:
                self.queue.task_done()

    async def close(self) -> None:
        if self.task is None:
            return
        try:
            async with asyncio.timeout(3):
                await self.queue.join()
        except TimeoutError:
            self.dropped += self.queue.qsize()
        finally:
            self.task.cancel()
            with suppress(asyncio.CancelledError):
                await self.task
            LOG.info(
                "Trace publication totals published=%d dropped=%d failed=%d",
                self.published,
                self.dropped,
                self.failed,
            )


class TraceMiddleware:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path = scope["path"]
        prompt_run = (
            scope.get("method") == "POST"
            and path.startswith("/v1/prompts/")
            and path.endswith("/run")
            and path.count("/") == 4
        )
        evaluation = (
            scope.get("method") == "POST"
            and path.startswith("/internal/evaluations/cells/")
            and path.count("/") == 4
        )
        if path != "/v1/chat/completions" and not prompt_run and not evaluation:
            await self.app(scope, receive, send)
            return
        state = scope.setdefault("state", {})
        occurred_at, started = utc_now(), time.perf_counter()
        status = None
        first_event = None
        response_complete = False

        async def measure(message: Message) -> None:
            nonlocal status, first_event, response_complete
            await send(message)
            if message["type"] == "http.response.start":
                status = message["status"]
                if status == 200 and state.get("streaming"):
                    first_event = (time.perf_counter() - started) * 1000
            elif message["type"] == "http.response.body" and not message.get("more_body", False):
                response_complete = True

        try:
            await self.app(scope, receive, measure)
        except asyncio.CancelledError:
            if not response_complete:
                state.setdefault("error_code", "client_cancelled")
            raise
        except Exception:
            state["error_code"] = "internal_error"
            raise
        finally:
            if (principal := state.get("principal")) is not None:
                publisher = scope["app"].state.trace_publisher
                execution = state.get("execution")
                attempts = []
                details = state.get("details") or RequestDetails()
                error = state.get("error_code")
                if status is None:
                    status = 499 if error == "client_cancelled" else 500
                if error is None and status >= 400:
                    error = "client_cancelled" if status == 499 else "request_failed"
                try:
                    if execution is not None:
                        details.provider_quota_rejections = execution.quota_rejections
                    for item in execution.attempts if execution else ():
                        result, usage = item.settlement, item.usage
                        attempts.append(
                            AttemptEvent(
                                attempt=item.number,
                                reservation_id=item.reservation_id,
                                provider=item.candidate.route.provider,
                                route=item.candidate.route.alias,
                                latency_ms=item.seconds * 1000,
                                first_meaningful_ms=item.first_meaningful_ms,
                                outcome="cancelled"
                                if item.cancelled
                                else item.outcome or "neutral",
                                failure=item.failure,
                                fallback=item.fallback,
                                usage_state=result.state if result else "outstanding",
                                actual_prompt_tokens=usage.prompt_tokens if usage else None,
                                actual_completion_tokens=usage.completion_tokens if usage else None,
                                actual_tokens=usage.total_tokens if usage else None,
                                charge_inr=result.charge_inr if result else None,
                                held_tokens=result.held_tokens if result else 0,
                                held_inr=result.held_inr if result else None,
                            )
                        )
                    chosen = attempts[-1] if attempts else None
                    if execution is not None and execution.embedding_attempt is not None:
                        attempts.insert(0, execution.embedding_attempt)
                    details.guardrail_rejected = error in {"blocked_topic", "sensitive_structure"}
                    publisher.enqueue(
                        TraceEvent(
                            request_id=state["request_id"],
                            occurred_at=occurred_at,
                            team_id=principal.team_id,
                            key_id=principal.key_id,
                            provider=chosen.provider if chosen else None,
                            route=chosen.route if chosen else None,
                            policy=principal.policy,
                            stream=state.get("streaming", False),
                            http_status=status,
                            error_code=error,
                            latency_ms=(time.perf_counter() - started) * 1000,
                            first_event_ms=first_event,
                            fallback=any(item.fallback for item in attempts),
                            cache_hit=details.cache_status in {"exact", "semantic"},
                            details=details,
                            attempts=attempts,
                        )
                    )
                except (ValueError, KeyError):
                    publisher.dropped += 1
