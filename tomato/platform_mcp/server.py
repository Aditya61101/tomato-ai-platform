"""Read-only operations with separate operator and single-team demo tool registries."""

import asyncio
import hmac
import json
import os
import secrets
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID, uuid4

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from pydantic import AwareDatetime, Field
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from tomato.platform_mcp import demo
from tomato.platform_mcp.copilot import chat, failure_response

IST = timezone(timedelta(hours=5, minutes=30))
Period = Literal["yesterday", "today", "last_24h", "last_7d"]
RankOrder = Literal["descending", "ascending"]
RankPopulation = Literal["positive", "active_positive", "all_active"]
MAX_ACTIVE_TEAMS = 100
READ = ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False)
MONEY = "confirmed_inr accounting_attempts unconfirmed_attempts unpriced_confirmed_attempts"


def select(data, fields):
    return {key: data[key] for key in fields.split() if key in data}


def window(period, now):
    midnight = now.astimezone(IST).replace(hour=0, minute=0, second=0, microsecond=0)
    start, end = {
        "yesterday": (midnight - timedelta(days=1), midnight),
        "today": (midnight, now),
        "last_24h": (now - timedelta(days=1), now),
        "last_7d": (now - timedelta(days=7), now),
    }[period]
    return {"start": start.isoformat(), "end": end.isoformat()}


def anchor_time(as_of):
    now = datetime.now(UTC)
    if as_of is not None and as_of > now + timedelta(seconds=5):
        raise ValueError("Future analytics window")
    return as_of or now


def build(token, admin, host, transport=None, *, scope=None, demo_team=None):
    if min(len(token), len(admin)) < 32 or token == admin or not host:
        raise ValueError("Configure separate MCP and control credentials and an allowed host")
    expected = ("Bearer " + token).encode()
    server = FastMCP(
        "Tomato Operations",
        stateless_http=True,
        json_response=True,
        log_level="ERROR",
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True, allowed_hosts=[host], allowed_origins=[]
        ),
    )

    async def read(path, **params):
        try:
            async with httpx.AsyncClient(
                base_url="http://control:8000/admin/",
                trust_env=False,
                transport=transport,
                headers={"Authorization": "Bearer " + admin},
                timeout=4,
            ) as client:
                response = await client.get(path, params=params)
                response.raise_for_status()
                return response.json()
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 404:
                raise ValueError("Unknown resource") from None
            raise demo.ControlUnavailable() from None
        except (httpx.HTTPError, ValueError):
            raise demo.ControlUnavailable() from None

    if scope:
        read = demo.scoped_reader(read, scope)

    @server.tool(annotations=READ)
    async def get_platform_metrics(
        period: Period = "last_24h", team_id: UUID | None = None, as_of: AwareDatetime | None = None
    ) -> dict:
        """Platform or team latency, errors, cache and confirmed INR for a period. Days use IST."""
        params = {"team_id": str(team_id)} if team_id else {}
        anchor = anchor_time(as_of)
        data = await read("metrics", **window(period, anchor), **params)
        return {
            "as_of": anchor.isoformat(),
            **select(
                data,
                MONEY + " start end requests p50_ms p95_ms errors error_rate "
                "cache_hit_rate fallback_rate hits fallbacks",
            ),
        }

    @server.tool(annotations=READ)
    async def get_team_spend(team_id: UUID) -> dict:
        """Read a team's current UTC billing month, token totals, holds and remaining budgets."""
        data = await read(f"teams/{team_id}/usage", limit=1)
        return select(
            data,
            "team_id window_start window_timezone budget_inr budget_tokens "
            "confirmed_inr confirmed_tokens "
            "reserved_inr reserved_tokens unconfirmed_inr unconfirmed_tokens "
            "remaining_inr remaining_tokens unpriced_attempts",
        )

    @server.tool(annotations=READ)
    async def rank_teams_by_spend(
        period: Period = "yesterday",
        limit: Annotated[int, Field(ge=1, le=50)] = 5,
        as_of: AwareDatetime | None = None,
        order: RankOrder = "descending",
        population: RankPopulation = "positive",
    ) -> dict:
        """Rank confirmed INR spend. All active includes zero-spend teams, ignores limit (max 100).
        Active positive ranks only active teams with positive spend. Days use IST."""
        anchor = anchor_time(as_of)
        interval = window(period, anchor)
        offset = 0
        rows = []
        async with asyncio.timeout(15):
            for _ in range(10):
                data = await read("metrics", **interval, limit=100, offset=offset)
                rows.extend(select(row, "team_id confirmed_inr") for row in data["teams"])
                offset = data["next_offset"]
                if offset is None:
                    break
            else:
                raise ValueError("Too many teams for a complete ranking")
            directory = await read("teams") if rows or population != "positive" else []
            names = {
                r["id"]: r["name"] for r in directory if population == "positive" or r.get("active")
            }
            if population != "positive":
                if len(names) > MAX_ACTIVE_TEAMS:
                    raise ValueError("Too many active teams for a complete ranking")
                rows = [row for row in rows if row["team_id"] in names]
            if population == "all_active":
                # An absent metrics row means no recorded confirmed spend in this window.
                # Unconfirmed/unpriced counters still describe the whole visible scope.
                existing = {r["team_id"] for r in rows}
                for row in rows:
                    if row["confirmed_inr"] is None:
                        row["confirmed_inr"] = "0"
                rows.extend(
                    {"team_id": tid, "confirmed_inr": "0"} for tid in names.keys() - existing
                )
            else:
                rows = [r for r in rows if Decimal(r["confirmed_inr"] or "0") > 0]
            direction = -1 if order == "descending" else 1
            rows.sort(key=lambda r: (direction * Decimal(r["confirmed_inr"] or "0"), r["team_id"]))
            selected = rows if population == "all_active" else rows[:limit]
            for row in selected:
                row["team_name"] = names.get(row["team_id"])
            return {
                "as_of": anchor.isoformat(),
                **interval,
                "teams": selected,
                "order": order,
                "population": population,
                **select(data, "unconfirmed_attempts unpriced_confirmed_attempts"),
            }

    @server.tool(annotations=READ)
    async def get_provider_metrics(
        period: Period = "last_24h", team_id: UUID | None = None, as_of: AwareDatetime | None = None
    ) -> dict:
        """Provider costs, optionally for one team. Calendar periods use IST."""
        params = {"team_id": str(team_id)} if team_id else {}
        anchor = anchor_time(as_of)
        data = await read("metrics", **window(period, anchor), **params)
        return {
            "as_of": anchor.isoformat(),
            **select(data, "start end"),
            "providers": [
                select(row, MONEY + " provider embedding_inr generation_inr")
                for row in data["providers"]
            ],
        }

    @server.tool(annotations=READ)
    async def get_request_trace(
        request_id: Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")],
    ) -> dict:
        """Inspect one gateway request and its attempts without prompts or response bodies."""
        data = await read(f"traces/{request_id}")
        result = select(
            data,
            "request_id team_id occurred_at provider route http_status "
            "error_code latency_ms cache_hit fallback attempt_count",
        )
        result["attempts"] = [
            select(
                row,
                "provider route attempt operation_kind outcome failure "
                "actual_tokens charge_inr latency_ms fallback",
            )
            for row in data["attempts"][:32]
        ]
        return result

    app = server.streamable_http_app()

    async def explore(request: Request):
        headers = {"Cache-Control": "no-store"}
        payload = None
        copilot = request.url.path in (chat_path, demo.PREFIX + "mcp/chat")
        if copilot:
            request.state.copilot_ids = []
            request.state.copilot_reference = uuid4().hex
        if not copilot and request.method == "POST":
            try:
                payload = await request.json()
                if not isinstance(payload, dict) or set(payload) != {"name", "arguments"}:
                    raise ValueError
                if not isinstance(payload["arguments"], dict):
                    raise ValueError
            except (ValueError, RecursionError):
                return Response(status_code=400)
        # Fixed in-process transport: no client-selected destination, headers or RPC method.
        try:
            async with (
                asyncio.timeout(65 if copilot else 18),
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app),
                    headers={"Authorization": "Bearer " + token, "Host": host},
                ) as client,
                streamable_http_client("http://localhost/mcp", http_client=client) as (rx, tx, _),
                ClientSession(rx, tx) as session,
            ):
                await session.initialize()
                tools = [
                    t
                    for t in (await session.list_tools()).tools
                    if t.annotations and t.annotations.readOnlyHint is True
                ]
                if copilot:
                    return await chat(
                        request,
                        session,
                        tools,
                        read,
                        request.state.memory_scope if scope else admin,
                    )
                if payload is None:
                    return JSONResponse(
                        [
                            t.model_dump(
                                include={"name", "description", "inputSchema"}, mode="json"
                            )
                            for t in tools
                        ],
                        headers=headers,
                    )
                if payload["name"] not in [t.name for t in tools]:
                    return Response(status_code=400)
                result = await session.call_tool(payload["name"], payload["arguments"])
                if result.isError:
                    unavailable = any(
                        "Control service unavailable" in getattr(c, "text", "")
                        for c in result.content
                    )
                    return Response(status_code=503 if unavailable else 422)
                data = result.structuredContent
                if data is None:
                    data = json.loads(result.content[0].text)
                return JSONResponse(data, headers=headers)
        except TimeoutError:
            if copilot:
                return failure_response(request, "copilot_timeout")
            return Response(status_code=504)
        except Exception:
            if copilot:
                return failure_response(request, "mcp_unavailable")
            return Response(status_code=502)

    chat_path = "/admin/mcp/chat"
    app.add_route(chat_path, explore, methods=["POST", "DELETE"])
    explorer_path = "/admin/mcp/explorer"
    app.add_route(explorer_path, explore, methods=["GET", "POST"])

    if scope:

        async def visit(request):
            return await demo.handle(request, scope, read, explore)

        app.state.visit = visit

    if demo_team:
        # Isolated tool registry and transport. The guest app is never mounted publicly.
        guest = build(secrets.token_hex(32), admin, host, transport, scope=demo_team)
        original = app.router.lifespan_context

        @asynccontextmanager
        async def lifespan(application):
            async with original(application) as state, guest.router.lifespan_context(guest):
                yield state

        app.router.lifespan_context = lifespan

    async def authenticate(request: Request, call_next):
        if request.method == "GET" and request.url.path == "/healthz":
            return JSONResponse({"status": "ok"})
        if demo_team and request.url.path.startswith(demo.PREFIX):
            async with asyncio.timeout(70):
                return await guest.state.visit(request)
        exploring = request.url.path in {explorer_path, chat_path}
        if not exploring and request.url.path != "/mcp":
            return Response(status_code=404)
        if not exploring and request.headers.getlist("origin"):
            return Response(status_code=403)
        values = request.headers.getlist("authorization")
        if len(values) != 1 or not hmac.compare_digest(
            values[0].encode(), ("Bearer " + admin).encode() if exploring else expected
        ):
            return Response(status_code=401, headers={"WWW-Authenticate": "Bearer"})
        async with asyncio.timeout(
            70 if request.url.path in (chat_path, demo.PREFIX + "mcp/chat") else 20
        ):
            return await call_next(request)

    app.add_middleware(BaseHTTPMiddleware, dispatch=authenticate)
    return app


def create_app():
    return build(
        os.environ["MCP_TOKEN"],
        os.environ["ADMIN_TOKEN"],
        os.environ["MCP_HOST"],
        demo_team=demo.configured_teams(os.environ),
    )
