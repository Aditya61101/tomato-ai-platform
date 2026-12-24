import asyncio
import json
import logging
import signal
import socket
import sys
from math import ceil
from time import perf_counter
from uuid import UUID, uuid4

import httpx
from redis.exceptions import RedisError, ResponseError
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from tomato.config import EvaluationSettings
from tomato.db.evaluation import EvaluationRun
from tomato.evaluation_scoring import score_reason
from tomato.evaluations import (
    HEARTBEAT,
    claim,
    complete_cell,
    continue_run,
    due_runs,
    pacing_candidates,
    recover,
)
from tomato.gateway.providers.transport import read_limited
from tomato.runtime import ApiError, open_resources
from tomato.worker_health import serve_worker_health

STREAM = "tomato:phase4:evaluations"
GROUP = "tomato-evaluation-workers"
LOG = logging.getLogger(__name__)
INSTANCE_HEARTBEAT = f"{HEARTBEAT}:{socket.gethostname()}"
RESPONSE_LIMIT = 256 * 1024
PACING_KEY = "tomato:eval:pace:v1"


class EvaluationWorker:
    def __init__(self, resources, client: httpx.AsyncClient, settings: EvaluationSettings):
        self.resources = resources
        self.client = client
        self.settings = settings
        self.consumer = uuid4().hex
        self.cursor = "0-0"

    async def initialize(self):
        (await self.client.get("/internal/evaluations/models")).raise_for_status()
        try:
            await self.resources.redis.xgroup_create(STREAM, GROUP, id="0-0", mkstream=True)
        except ResponseError as error:
            if not str(error).startswith("BUSYGROUP"):
                raise

    async def execute(self, cell_id, lease_id, case):
        started = perf_counter()
        reason = None
        correct, failure, uncertain = None, None, False
        try:
            async with (
                asyncio.timeout(self.settings.evaluation_request_seconds),
                self.client.stream(
                    "POST",
                    f"/internal/evaluations/cells/{cell_id}",
                    json={"lease_id": str(lease_id)},
                    headers={"X-Tomato-Cache": "bypass"},
                ) as response,
            ):
                if response.headers.get("X-Request-ID") != cell_id.hex:
                    uncertain, failure = True, "evaluation_gateway_uncorrelated"
                elif not response.is_success:
                    data = json.loads(await read_limited(response, RESPONSE_LIMIT))
                    code = data.get("error", {}).get("code")
                    if (
                        isinstance(code, str)
                        and 0 < len(code) <= 64
                        and code.isascii()
                        and (code.replace("_", "").isalnum())
                    ):
                        failure = code
                    else:
                        failure = "evaluation_gateway_error"
                else:
                    data = json.loads(await read_limited(response, RESPONSE_LIMIT))
                    choice = data["choices"][0]
                    content = choice["message"].get("content")
                    reason = score_reason(
                        case, content, choice["finish_reason"], choice["message"].get("refusal")
                    )
                    correct = reason == "matched"
        except (TimeoutError, httpx.HTTPError):
            uncertain, failure = True, "evaluation_gateway_interrupted"
        except (
            ApiError,
            AttributeError,
            KeyError,
            IndexError,
            TypeError,
            ValueError,
            RecursionError,
        ):
            uncertain, failure = True, "evaluation_gateway_protocol"
        latency = (perf_counter() - started) * 1000
        try:
            async with self.resources.sessions.begin() as session:
                await complete_cell(
                    session,
                    cell_id,
                    lease_id,
                    correct=correct,
                    score_reason=reason,
                    failure=failure,
                    uncertain=uncertain,
                    latency=latency,
                )
        except SQLAlchemyError:
            # Leave this lease for recovery without interrupting the other cells in the batch.
            LOG.warning("Evaluation result could not be persisted. The lease remains recoverable.")

    async def process(self, stream_id, fields):
        raw = fields.get(b"run_id") or fields.get("run_id")
        try:
            run_id = UUID(raw.decode("ascii") if isinstance(raw, bytes) else raw)
        except (ValueError, TypeError, AttributeError):
            run_id = None
        jobs = []
        admitted = None
        if run_id is not None and self.settings.evaluation_provider_rpm:
            admitted = await self.admit_cells(run_id)
        if run_id is not None and admitted != []:
            async with self.resources.sessions.begin() as session:
                jobs = await claim(
                    session,
                    run_id,
                    self.settings.evaluation_concurrency,
                    self.settings.evaluation_request_seconds + 15,
                    admitted=admitted,
                )
            async with asyncio.TaskGroup() as tasks:
                for job in jobs:
                    tasks.create_task(self.execute(*job))
        # The database retains unclaimed work and lease recovery even after stream trimming.
        if run_id is not None and jobs:
            async with self.resources.sessions.begin() as session:
                await continue_run(session, run_id)
        async with self.resources.redis.pipeline(transaction=True) as pipe:
            pipe.xack(STREAM, GROUP, stream_id)
            pipe.xdel(STREAM, stream_id)
            await pipe.execute()

    async def admit_cells(self, run_id: UUID) -> list[UUID]:
        async with self.resources.sessions() as session:
            candidates = await pacing_candidates(session, run_id)
        admitted = []
        deferred = set()
        for cell_id, provider in candidates:
            if provider in deferred:
                continue
            rpm = self.settings.evaluation_provider_rpm.get(provider)
            if rpm is not None:
                # This batch can use at most one permit for any configured provider.
                deferred.add(provider)
                try:
                    async with asyncio.timeout(1):
                        allowed = await self.resources.redis.set(
                            f"{PACING_KEY}:{provider}", "1", nx=True, px=ceil(60_000 / rpm)
                        )
                except (RedisError, OSError, TimeoutError):
                    LOG.warning("Evaluation pacing unavailable for provider=%s.", provider)
                    allowed = False
                if not allowed:
                    continue
            admitted.append(cell_id)
            if len(admitted) == self.settings.evaluation_concurrency:
                break
        # Deferred cells stay queued. The durable next-dispatch sweep revisits them.
        return admitted

    async def once(self):
        async with self.resources.sessions.begin() as session:
            await recover(session)
            pending = await due_runs(session, self.settings.evaluation_recovery_seconds)
        redis = self.resources.redis
        for run_id in pending:
            await redis.xadd(STREAM, {"run_id": str(run_id)}, maxlen=1024)
        ttl = self.settings.evaluation_request_seconds + 30
        await redis.set(INSTANCE_HEARTBEAT, self.consumer, ex=ttl)
        await redis.set(HEARTBEAT, "ready", ex=ttl)
        claimed = await redis.xautoclaim(
            STREAM,
            GROUP,
            self.consumer,
            self.settings.evaluation_claim_idle_seconds * 1000,
            start_id=self.cursor,
            count=1,
        )
        self.cursor = claimed[0]
        if claimed[1]:
            await self.process(*claimed[1][0])
            return
        entries = await redis.xreadgroup(
            GROUP,
            self.consumer,
            {STREAM: ">"},
            count=1,
            block=min(1500, int(self.settings.evaluation_poll_seconds * 1000)),
        )
        for _, batch in entries:
            for entry in batch:
                await self.process(*entry)

    async def run(self, stop: asyncio.Event):
        initialized = False
        while not stop.is_set():
            try:
                if not initialized:
                    await self.initialize()
                    initialized = True
                await self.once()
            except* (RedisError, SQLAlchemyError, OSError, TimeoutError, httpx.HTTPError):
                LOG.warning("Evaluation dependency unavailable. Work remains in PostgreSQL.")
                initialized = False
                try:
                    await asyncio.wait_for(stop.wait(), self.settings.evaluation_poll_seconds)
                except TimeoutError:
                    pass


async def ready(resources, client):
    try:
        async with asyncio.timeout(3):
            async with resources.sessions() as session:
                await session.execute(select(EvaluationRun.id).limit(0))
            await resources.redis.ping()
            response = await client.get("/internal/evaluations/models")
            return response.is_success and bool(await resources.redis.exists(INSTANCE_HEARTBEAT))
    except (RedisError, SQLAlchemyError, httpx.HTTPError, OSError, TimeoutError):
        return False


async def main():
    settings = EvaluationSettings()
    if settings.evaluation_token is None:
        raise SystemExit("Set EVALUATION_TOKEN before starting the evaluation worker.")
    origin = str(settings.evaluation_gateway_url)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    async with (
        open_resources(settings) as resources,
        httpx.AsyncClient(
            base_url=origin,
            trust_env=False,
            timeout=httpx.Timeout(settings.evaluation_request_seconds, connect=5),
            headers={"Authorization": f"Bearer {settings.evaluation_token.get_secret_value()}"},
        ) as client,
    ):
        if sys.argv[1:] == ["--check"]:
            if not await ready(resources, client):
                raise SystemExit("Evaluation worker or gateway is unready.")
            return
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for signum in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(signum, stop.set)
            except NotImplementedError:
                signal.signal(signum, lambda *_: loop.call_soon_threadsafe(stop.set))
        async with serve_worker_health(lambda: ready(resources, client)):
            await EvaluationWorker(resources, client, settings).run(stop)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(main())
