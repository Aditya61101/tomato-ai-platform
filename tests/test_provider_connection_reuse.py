"""Verified local TLS connections and the optional SSE EOF drain."""

import asyncio
import json
import shutil
import ssl
import subprocess
from contextlib import asynccontextmanager
from uuid import uuid4

import httpx
import pytest
from pydantic import SecretStr, ValidationError

from tests.conftest import FakeAdmission, FakeHealth, FakePublisher, app_client
from tests.test_gateway import PROMPT
from tests.test_providers import CHUNK
from tomato.contracts.chat import ChatRequest
from tomato.db.keys import Principal
from tomato.gateway import app as gateway_app
from tomato.gateway.providers.config import GatewaySettings
from tomato.gateway.providers.transport import MAX_STREAM_DRAIN_BYTES, CompatibleProvider
from tomato.runtime import ApiError

USAGE = {"prompt_tokens": 9, "completion_tokens": 3, "total_tokens": 12}


def event(frame):
    return b"data: " + json.dumps(frame).encode() + b"\n\n"


TERMINAL = (
    event(CHUNK)
    + event(CHUNK | {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]})
    + event(CHUNK | {"choices": [], "usage": USAGE})
    + b"data: [DONE]\n\n"
)
EXTRA = b"data: ignored after logical completion\n\n"


@pytest.fixture(scope="module")
def tls_contexts(tmp_path_factory):
    openssl = shutil.which("openssl")
    if not openssl:
        pytest.skip("The local TLS test requires an openssl executable.")
    directory = tmp_path_factory.mktemp("provider-tls")
    cert, key = directory / "cert.pem", directory / "key.pem"
    subprocess.run(
        [
            openssl,
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-days",
            "1",
            "-subj",
            "/CN=localhost",
            "-addext",
            "subjectAltName=IP:127.0.0.1",
            "-keyout",
            str(key),
            "-out",
            str(cert),
        ],
        check=True,
        capture_output=True,
        timeout=30,
    )
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server.load_cert_chain(cert, key)
    return server, ssl.create_default_context(cafile=str(cert))


def chunk(data):
    return f"{len(data):x}\r\n".encode() + data + b"\r\n"


@asynccontextmanager
async def tls_upstream(context, *, mode="normal"):
    connections = []
    tasks = set()

    async def handle(reader, writer):
        connections.append(writer)
        task = asyncio.current_task()
        tasks.add(task)
        try:
            while True:
                header = await reader.readuntil(b"\r\n\r\n")
                lengths = [
                    line.split(b":", 1)[1]
                    for line in header.splitlines()
                    if line.lower().startswith(b"content-length:")
                ]
                await reader.readexactly(int(lengths[0]))
                writer.write(
                    b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n"
                    b"Transfer-Encoding: chunked\r\n\r\n" + chunk(TERMINAL)
                )
                await writer.drain()
                # A distinct later transport read is required to consume HTTP EOF.
                await asyncio.sleep(0.01)
                if mode == "abrupt":
                    writer.close()
                    return
                if mode == "missing_eof":
                    await reader.read()
                    return
                writer.write(chunk(EXTRA) + b"0\r\nX-Test-Trailer: ok\r\n\r\n")
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError, ssl.SSLError):
            pass
        finally:
            writer.close()
            tasks.discard(task)

    async with await asyncio.start_server(handle, "127.0.0.1", 0, ssl=context) as server:
        yield server.sockets[0].getsockname()[1], connections
    for writer in connections:
        writer.close()
    for task in tuple(tasks):
        task.cancel()
    await asyncio.gather(*tuple(tasks), return_exceptions=True)


def route_config(settings, provider, port, seconds):
    route = next(route for route in settings.provider_routes if route.provider == provider)
    update = {
        f"{provider}_chat_base_url": f"https://127.0.0.1:{port}/v1/",
        f"{provider}_chat_api_key": SecretStr("local-test-provider-key"),
        "provider_stream_drain_seconds": seconds,
        "provider_max_connections": 100,
        "provider_max_keepalive_connections": 60,
        "provider_keepalive_expiry_seconds": 4,
    }
    return route, settings.model_copy(update=update)


async def collect(provider, route, *, deadline=None):
    request = ChatRequest.model_validate(PROMPT | {"model": route.alias, "stream": True})
    frames = [frame async for frame in provider.stream(request, route, deadline=deadline)]
    assert len(frames) == 3
    assert frames[-1].usage.total_tokens == 12


@pytest.mark.parametrize("name", ["azure_openai", "gemini"])
@pytest.mark.parametrize(("seconds", "expected_connections"), [(0, 2), (0.25, 1)])
async def test_verified_tls_reuse(settings, tls_contexts, name, seconds, expected_connections):
    server_context, client_context = tls_contexts
    async with tls_upstream(server_context) as (port, connections):
        route, config = route_config(settings, name, port, seconds)
        provider = CompatibleProvider(name, config, ssl_context=client_context)
        try:
            async with asyncio.timeout(10):
                await collect(provider, route)
                await collect(provider, route)
                assert len(connections) == expected_connections
        finally:
            await provider.aclose()


async def test_idle_connection_expires_before_the_next_request(settings, tls_contexts):
    # Leave the server connection open so a replacement proves client-side expiry.
    server_context, client_context = tls_contexts
    async with tls_upstream(server_context) as (port, connections):
        route, config = route_config(settings, "gemini", port, 0.25)
        provider = CompatibleProvider("gemini", config, ssl_context=client_context)
        try:
            async with asyncio.timeout(15):
                await collect(provider, route)
                await collect(provider, route)
                assert len(connections) == 1
                await asyncio.sleep(config.provider_keepalive_expiry_seconds + 0.1)
                assert not connections[0].is_closing()
                await collect(provider, route)
                assert len(connections) == 2
        finally:
            await provider.aclose()


@pytest.mark.parametrize("mode", ["missing_eof", "abrupt"])
async def test_unusable_tls_tail_closes_without_failing(settings, tls_contexts, mode):
    server_context, client_context = tls_contexts
    async with tls_upstream(server_context, mode=mode) as (port, connections):
        route, config = route_config(settings, "gemini", port, 0.05)
        provider = CompatibleProvider("gemini", config, ssl_context=client_context)
        try:
            async with asyncio.timeout(10):
                await collect(provider, route)
                await collect(provider, route)
                assert len(connections) == 2
        finally:
            await provider.aclose()


async def test_fifty_concurrent_tls_connections_are_reused(settings, tls_contexts):
    server_context, client_context = tls_contexts
    async with tls_upstream(server_context) as (port, connections):
        route, config = route_config(settings, "gemini", port, 0.25)
        provider = CompatibleProvider("gemini", config, ssl_context=client_context)
        try:
            async with asyncio.timeout(30):
                await asyncio.gather(*(collect(provider, route) for _ in range(50)))
                assert len(connections) == 50
                await asyncio.gather(*(collect(provider, route) for _ in range(50)))
                assert len(connections) == 50
        finally:
            await provider.aclose()


class Tail(httpx.AsyncByteStream):
    def __init__(self, mode):
        self.mode = mode
        self.entered = asyncio.Event()
        self.closed = False
        self.read_past_cap = False

    async def __aiter__(self):
        yield TERMINAL
        self.entered.set()
        if self.mode == "slow":
            await asyncio.Future()
        if self.mode == "error":
            raise httpx.ReadError("private upstream tail")
        if self.mode in {"oversize", "exact_cap"}:
            yield b"x" * (MAX_STREAM_DRAIN_BYTES + (self.mode == "oversize"))
            self.read_past_cap = True
            raise AssertionError("Read past the drain cap")
        yield EXTRA

    async def aclose(self):
        self.closed = True
        if self.mode == "close_error":
            raise httpx.CloseError("private upstream close")


def make_provider(settings, tail):
    async def handle(_request):
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=tail)

    return CompatibleProvider("gemini", settings, httpx.MockTransport(handle))


@pytest.mark.parametrize("mode", ["slow", "error", "oversize", "exact_cap", "close_error"])
async def test_tail_failures_are_cleanup_only(settings, mode):
    tail = Tail(mode)
    provider = make_provider(settings, tail)
    try:
        async with asyncio.timeout(2):
            await collect(provider, settings.provider_routes[1])
        assert tail.entered.is_set()
        assert tail.closed
        assert not tail.read_past_cap
    finally:
        await provider.aclose()


async def test_skip_optional_drain_when_attempt_deadline_is_near(settings):
    tail = Tail("slow")
    settings = settings.model_copy(update={"provider_stream_drain_seconds": 0.25})
    provider = make_provider(settings, tail)
    try:
        deadline = asyncio.get_running_loop().time() + 0.20
        async with asyncio.timeout_at(deadline):
            await collect(provider, settings.provider_routes[1], deadline=deadline)
        assert not tail.entered.is_set()
        assert tail.closed
    finally:
        await provider.aclose()


async def test_external_cancellation_during_drain_is_not_swallowed(settings):
    tail = Tail("slow")
    settings = settings.model_copy(update={"provider_stream_drain_seconds": 0.25})
    provider = make_provider(settings, tail)
    try:
        task = asyncio.create_task(collect(provider, settings.provider_routes[1]))
        await asyncio.wait_for(tail.entered.wait(), 2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert tail.closed
    finally:
        await provider.aclose()


@pytest.mark.parametrize("mode", ["slow", "error", "oversize"])
@pytest.mark.parametrize("settlement_fails", [False, True])
async def test_drain_preserves_gateway_terminal_and_accounting(
    settings, monkeypatch, mode, settlement_fails
):
    tail = Tail(mode)
    attempts = []
    settlements = []

    async def authenticate(*_args):
        return Principal(uuid4(), uuid4())

    class Accounting(FakeAdmission):
        async def settle(self, reservation_id, usage, outcome, *, nonbillable=False):
            settlements.append((reservation_id, usage, outcome))
            if settlement_fails:
                raise ApiError(
                    503, "accounting_unavailable", "Accounting unavailable.", "server_error"
                )
            return await super().settle(reservation_id, usage, outcome, nonbillable=nonbillable)

    def accounting_factory(*_args):
        accounting = Accounting()
        return accounting, accounting

    def factory(name, config):
        async def handle(_request):
            attempts.append(name)
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=tail)

        return CompatibleProvider(name, config, httpx.MockTransport(handle))

    monkeypatch.setattr(gateway_app, "authenticate", authenticate)
    app = gateway_app.create_app(
        settings,
        provider_factory=factory,
        health_factory=FakeHealth,
        admission_factory=accounting_factory,
        publisher_factory=FakePublisher,
    )

    async def confirm_settlement_before_terminal(scope, receive, send):
        async def checked_send(message):
            if message.get("body", b"") == b"data: [DONE]\n\n":
                assert len(settlements) == 1
                assert settlements[0][1].total_tokens == 12
            await send(message)

        await app(scope, receive, checked_send)

    async with app_client(app) as client:
        # Keep the application lifespan, instrument only the HTTP send path.
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=confirm_settlement_before_terminal),
            base_url=str(client.base_url),
        ) as checked:
            response = await checked.post(
                "/v1/chat/completions",
                json=PROMPT | {"model": "secondary", "stream": True},
            )
    assert attempts == ["gemini"]
    assert len(settlements) == 1
    assert settlements[0][1].total_tokens == 12
    assert settlements[0][2] == "success"
    assert tail.closed
    assert "private upstream tail" not in response.text
    if settlement_fails:
        assert "accounting_unavailable" in response.text
        assert "[DONE]" not in response.text
    else:
        assert response.text.endswith("data: [DONE]\n\n")
        assert "ignored after logical completion" not in response.text


def test_pool_defaults_and_environment(settings, monkeypatch):
    pool_fields = {
        "provider_max_connections",
        "provider_max_keepalive_connections",
        "provider_keepalive_expiry_seconds",
        "provider_stream_drain_seconds",
    }
    for field in pool_fields:
        monkeypatch.delenv(field.upper(), raising=False)
    base = settings.model_dump(exclude=pool_fields)
    defaults = GatewaySettings(_env_file=None, **base)
    assert defaults.provider_max_connections == 100
    assert defaults.provider_max_keepalive_connections == 60
    assert defaults.provider_keepalive_expiry_seconds == 4
    assert defaults.provider_stream_drain_seconds == 0.05
    monkeypatch.setenv("PROVIDER_MAX_CONNECTIONS", "25")
    monkeypatch.setenv("PROVIDER_MAX_KEEPALIVE_CONNECTIONS", "12")
    monkeypatch.setenv("PROVIDER_KEEPALIVE_EXPIRY_SECONDS", "5")
    monkeypatch.setenv("PROVIDER_STREAM_DRAIN_SECONDS", "0")
    config = GatewaySettings(_env_file=None, **base)
    assert config.provider_max_connections == 25
    assert config.provider_max_keepalive_connections == 12
    assert config.provider_keepalive_expiry_seconds == 5
    assert config.provider_stream_drain_seconds == 0


@pytest.mark.parametrize(
    "invalid",
    [
        {"provider_max_connections": 0},
        {"provider_max_connections": 20, "provider_max_keepalive_connections": 21},
        {"provider_max_keepalive_connections": -1},
        {"provider_keepalive_expiry_seconds": 0},
        {"provider_stream_drain_seconds": -0.01},
        {"provider_stream_drain_seconds": 0.251},
    ],
)
def test_pool_validation(settings, invalid):
    with pytest.raises(ValidationError):
        GatewaySettings(_env_file=None, **(settings.model_dump() | invalid))
