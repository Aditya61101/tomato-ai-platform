"""Benchmark-only ASGI instrumentation and network mock upstream."""

import asyncio
import os
import ssl
from collections import OrderedDict
from time import monotonic_ns

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

from benchmarks.clock import clock_identity
from benchmarks.protocol import MARKER, SYNTHETIC_EMAIL, UPSTREAM_KEY, USAGE, event, fragments
from tomato.gateway.app import create_app
from tomato.gateway.providers.config import GatewaySettings
from tomato.gateway.providers.transport import CompatibleProvider

CERTIFICATE = "/tls/cert.pem"


class StreamMeter:
    def __init__(self, app, paths, id_header):
        self.app = app
        self.paths = paths
        self.id_header = id_header
        self.spans = OrderedDict()
        self.in_flight = 0

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["path"] not in self.paths:
            await self.app(scope, receive, send)
            return
        span = {
            "start": monotonic_ns(),
            "contents": [],
            "done": None,
            "peer": scope.get("client"),
        }
        request_id = None
        self.in_flight += 1

        async def timestamp(message):
            nonlocal request_id
            if message["type"] == "http.response.start":
                raw = dict(message["headers"]).get(self.id_header)
                request_id = raw.decode("ascii") if raw else None
            if message["type"] == "http.response.body":
                body = message.get("body", b"")
                if body.startswith(b"data: [DONE]"):
                    span["done"] = monotonic_ns()
                elif body.startswith(b"data: ") and b'"content":"' in body:
                    span["contents"].append(monotonic_ns())
            await send(message)

        try:
            await self.app(scope, receive, timestamp)
        finally:
            self.in_flight -= 1
            if request_id:
                self.spans[request_id] = span
                if len(self.spans) > 20_000:
                    self.spans.popitem(last=False)

    def snapshot(self):
        return {
            **clock_identity(),
            "spans": self.spans,
            "in_flight": self.in_flight,
        }


def delay(name, default):
    seconds = float(os.getenv(name, default))
    if not 0 <= seconds <= 3:
        raise ValueError(f"{name} must be between 0 and 3 seconds.")
    return seconds


MOCK_TTFT = delay("BENCHMARK_TTFT_SECONDS", "0.06")
MOCK_CHUNK = delay("BENCHMARK_CHUNK_SECONDS", "0.11")
MOCK_SUSTAINED_CHUNK = delay("BENCHMARK_SUSTAINED_CHUNK_SECONDS", "2.0")
mock = FastAPI()
mock_app = StreamMeter(
    mock, {"/azure/chat/completions", "/gemini/chat/completions"}, b"x-benchmark-id"
)


@mock.get("/readyz")
async def ready():
    return {"status": "ready"}


@mock.get("/__benchmark")
async def mock_spans():
    return mock_app.snapshot() | {
        "ttft_delay": MOCK_TTFT,
        "chunk_delay": MOCK_CHUNK,
        "sustained_chunk_delay": MOCK_SUSTAINED_CHUNK,
    }


@mock.post("/{provider}/chat/completions")
async def upstream(provider: str, request: Request):
    route = {"azure": "bench-primary", "gemini": "bench-secondary"}.get(provider)
    if provider == "azure":
        authenticated = request.headers.get("api-key") == UPSTREAM_KEY
    else:
        authenticated = request.headers.get("authorization") == f"Bearer {UPSTREAM_KEY}"
    if not authenticated or not route:
        return JSONResponse({}, status_code=401)
    payload = await request.json()
    prompt = payload["messages"][-1]["content"]
    match = MARKER.search(prompt)
    if (
        not match
        or SYNTHETIC_EMAIL in prompt
        or payload["model"] != route
        or payload["stream"] is not True
        or payload.get("stream_options") != {"include_usage": True}
    ):
        return JSONResponse({}, status_code=400)
    marker, mode = match[0], match[1]
    headers = {"X-Benchmark-ID": f"{marker}:{route}"}
    if mode == "fallback" and provider == "azure":
        return JSONResponse({}, status_code=429, headers=headers | {"Retry-After": "3"})

    def frame(choices, usage=None):
        chunk = {
            "id": marker,
            "object": "chat.completion.chunk",
            "created": 1,
            "model": route,
            "choices": choices,
        }
        if usage:
            chunk["usage"] = usage
        return event(chunk)

    async def chunks():
        await asyncio.sleep(MOCK_TTFT)
        chunk_delay = MOCK_SUSTAINED_CHUNK if mode == "sustain" else MOCK_CHUNK
        for index, content in enumerate(fragments(marker)):
            yield frame([{"index": 0, "delta": {"content": content}, "finish_reason": None}])
            if mode == "cut":
                return
            await asyncio.sleep(
                max(chunk_delay, 1) if mode == "cancel" and index == 0 else chunk_delay
            )
        yield frame([{"index": 0, "delta": {}, "finish_reason": "stop"}])
        yield frame([], USAGE)
        yield event("[DONE]")

    return StreamingResponse(chunks(), media_type="text/event-stream", headers=headers)


def gateway_app():
    # Only the trust store differs from the stock HTTPX transport. The real adapter sends
    # requests over verified HTTPS on the isolated Compose network.
    context = ssl.create_default_context(cafile=CERTIFICATE)

    def provider(name, settings):
        return CompatibleProvider(name, settings, ssl_context=context)

    settings = GatewaySettings(_env_file=None)
    app = create_app(settings, provider_factory=provider)
    meter = StreamMeter(app, {"/v1/chat/completions"}, b"x-request-id")

    @app.get("/__benchmark")
    async def gateway_spans():
        engine = app.state.resources.sessions.kw["bind"]
        return meter.snapshot() | {
            "pool_checked_out": engine.pool.checkedout(),
            "provider_pool": {
                "max_connections": settings.provider_max_connections,
                "max_keepalive_connections": settings.provider_max_keepalive_connections,
                "keepalive_expiry_seconds": settings.provider_keepalive_expiry_seconds,
                "stream_drain_seconds": settings.provider_stream_drain_seconds,
            },
        }

    return meter
