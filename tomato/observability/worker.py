import asyncio
import logging
import signal
import sys
from uuid import uuid4

from pydantic import ValidationError
from redis.asyncio import Redis
from redis.exceptions import RedisError, ResponseError
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tomato.accounting.service import Accounting, AccountingUnavailable
from tomato.config import InfrastructureSettings
from tomato.db.phase2 import Trace, TraceAttempt, UsageReservation
from tomato.db.phase3 import SemanticEntry
from tomato.gateway.cache import expire_entries
from tomato.observability.events import TraceEvent
from tomato.observability.publisher import STREAM
from tomato.runtime import open_resources
from tomato.worker_health import serve_worker_health

GROUP = "tomato-trace-workers"
DEAD_LETTER = "tomato:phase2:traces:dead"
LOG = logging.getLogger(__name__)


async def wait_for_stop(stop: asyncio.Event, seconds: float) -> None:
    try:
        async with asyncio.timeout(seconds):
            await stop.wait()
    except TimeoutError:
        pass


class TraceWorker:
    def __init__(
        self,
        redis: Redis,
        sessions: async_sessionmaker[AsyncSession],
        settings: InfrastructureSettings,
    ):
        self.redis = redis
        self.sessions = sessions
        self.settings = settings
        self.consumer = uuid4().hex
        self.cursor = "0-0"

    async def group(self) -> None:
        try:
            await self.redis.xgroup_create(STREAM, GROUP, id="0-0", mkstream=True)
        except ResponseError as exc:
            if not str(exc).startswith("BUSYGROUP"):
                raise

    async def persist(self, event: TraceEvent) -> None:
        values = event.model_dump(exclude={"attempts", "details"})
        values.update(
            details=event.details.model_dump(mode="json"),
            attempt_count=len(event.attempts),
            usage=event.usage_totals(),
        )
        async with (
            asyncio.timeout(self.settings.accounting_timeout_seconds),
            self.sessions.begin() as session,
        ):
            inserted = await session.scalar(
                insert(Trace)
                .values(**values)
                .on_conflict_do_nothing(index_elements=["request_id"])
                .returning(Trace.request_id)
            )
            if inserted is not None and event.attempts:
                await session.execute(
                    insert(TraceAttempt),
                    [
                        {
                            "request_id": event.request_id,
                            "attempt": item.attempt,
                            "evidence": item.model_dump(mode="json"),
                        }
                        for item in event.attempts
                    ],
                )

    async def discard(self, stream_id: bytes | str, reason: str, diagnostic: str) -> None:
        async with self.redis.pipeline(transaction=True) as pipe:
            pipe.xadd(
                DEAD_LETTER,
                {"source_id": stream_id, "reason": reason, "diagnostic": diagnostic},
                maxlen=1000,
            )
            pipe.xack(STREAM, GROUP, stream_id)
            pipe.xdel(STREAM, stream_id)
            await pipe.execute()
        LOG.warning("Trace event rejected. reason=%s diagnostic=%s", reason, diagnostic)

    async def handle(self, stream_id: bytes | str, fields: dict) -> None:
        raw = fields.get(b"event") or fields.get("event")
        if not isinstance(raw, (str, bytes)):
            await self.discard(stream_id, "invalid_event", "missing_payload")
            return
        if len(raw) > 131_072:
            await self.discard(stream_id, "invalid_event", "payload_too_large")
            return
        try:
            event = TraceEvent.model_validate_json(raw)
        except ValidationError as exc:
            error_types = {
                item["type"]
                for item in exc.errors(
                    include_input=False, include_context=False, include_url=False
                )
            }
            diagnostic = "schema_mismatch"
            if "json_invalid" in error_types:
                diagnostic = "invalid_json"
            elif "extra_forbidden" in error_types:
                diagnostic = "unexpected_field"
            await self.discard(stream_id, "invalid_event", diagnostic)
            return
        try:
            await self.persist(event)
        except (SQLAlchemyError, OSError, TimeoutError):
            pending = await self.redis.xpending_range(STREAM, GROUP, stream_id, stream_id, 1)
            if pending and pending[0]["times_delivered"] >= self.settings.trace_max_deliveries:
                await self.discard(stream_id, "persistence_failed", "delivery_limit_reached")
            return
        # The database transaction must commit before any acknowledgement.
        await self.redis.xack(STREAM, GROUP, stream_id)
        await self.redis.xdel(STREAM, stream_id)

    async def once(self, stop: asyncio.Event | None = None) -> None:
        claimed = await self.redis.xautoclaim(
            STREAM,
            GROUP,
            self.consumer,
            int(self.settings.trace_claim_idle_seconds * 1000),
            start_id=self.cursor,
            count=16,
        )
        self.cursor = claimed[0]
        if claimed[2]:
            LOG.warning("Redis trimmed %d pending trace entries.", len(claimed[2]))
        for stream_id, fields in claimed[1]:
            if stop is not None and stop.is_set():
                return
            await self.handle(stream_id, fields)
        if stop is not None and stop.is_set():
            return
        streams = await self.redis.xreadgroup(
            GROUP, self.consumer, {STREAM: ">"}, count=16, block=1000
        )
        for _, entries in streams:
            for stream_id, fields in entries:
                if stop is not None and stop.is_set():
                    return
                await self.handle(stream_id, fields)

    async def run(self, stop: asyncio.Event) -> None:
        initialized = False
        while not stop.is_set():
            try:
                if not initialized:
                    await self.group()
                    initialized = True
                await self.once(stop)
            except (RedisError, OSError, TimeoutError):
                LOG.warning("Trace stream temporarily unavailable.")
                initialized = False
                await wait_for_stop(stop, 2)


async def reconcile_periodically(
    accounting: Accounting, stop: asyncio.Event, interval: float
) -> None:
    while not stop.is_set():
        try:
            async with asyncio.timeout(5):
                count = await accounting.recover_expired()
            if count:
                LOG.info("Recovered %d expired usage reservations.", count)
        except (AccountingUnavailable, TimeoutError):
            LOG.warning("Usage reconciliation temporarily unavailable.")
        try:
            await expire_entries(accounting.sessions)
        except (SQLAlchemyError, TimeoutError, OSError):
            LOG.warning("Cache expiration temporarily unavailable.")
        await wait_for_stop(stop, interval)


async def ready(resources) -> bool:
    try:
        async with asyncio.timeout(3):
            async with resources.sessions() as session:
                await session.execute(select(Trace.details).limit(0))
                await session.execute(select(TraceAttempt.request_id).limit(0))
                await session.execute(select(UsageReservation.id).limit(0))
                await session.execute(select(SemanticEntry.id).limit(0))
            await resources.redis.ping()
        return True
    except (RedisError, SQLAlchemyError, OSError, TimeoutError):
        return False


async def main() -> None:
    settings = InfrastructureSettings()
    if sys.argv[1:] == ["--check"]:
        async with open_resources(settings) as resources:
            if not await ready(resources):
                raise SystemExit("Trace worker dependencies are unready.")
        return
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(signum, stop.set)
        except NotImplementedError:
            signal.signal(signum, lambda *_: loop.call_soon_threadsafe(stop.set))
    async with (
        open_resources(settings) as resources,
        serve_worker_health(lambda: ready(resources)),
        asyncio.TaskGroup() as tasks,
    ):
        tasks.create_task(TraceWorker(resources.redis, resources.sessions, settings).run(stop))
        tasks.create_task(
            reconcile_periodically(
                Accounting(resources.sessions, settings.accounting_timeout_seconds),
                stop,
                settings.reconciliation_interval_seconds,
            )
        )


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(main())
