"""Read-only operational tools for trusted, platform-wide operators."""

import asyncio
import hmac
import json
import os
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

import httpx
from copilot import chat
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from pydantic import Field
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

IST = timezone(timedelta(hours=5, minutes=30))
Period = Literal["yesterday", "today", "last_24h", "last_7d"]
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


def build(token, admin, host, transport=None):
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
        except (httpx.HTTPError, ValueError):
            raise ValueError("Control data unavailable or identifier unknown") from None

    @server.tool(annotations=READ)
    async def get_platform_metrics(
        period: Period = "last_24h", team_id: UUID | None = None
    ) -> dict:
        """Platform or team latency, errors, cache and confirmed INR for a period. Days use IST."""
        params = {"team_id": str(team_id)} if team_id else {}
        data = await read("metrics", **window(period, datetime.now(UTC)), **params)
        return select(
            data,
            MONEY + " start end requests p50_ms p95_ms errors error_rate "
            "cache_hit_rate fallback_rate hits fallbacks",
        )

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
        period: Period = "yesterday", limit: Annotated[int, Field(ge=1, le=50)] = 5
    ) -> dict:
        """Rank positive confirmed INR spend. Yesterday is the prior IST calendar day."""
        interval = window(period, datetime.now(UTC))
        offset = 0
        rows = []
        async with asyncio.timeout(15):
            for _ in range(10):
                data = await read("metrics", **interval, limit=100, offset=offset)
                rows.extend(
                    select(row, "team_id confirmed_inr")
                    for row in data["teams"]
                    if Decimal(row["confirmed_inr"] or "0") > 0
                )
                offset = data["next_offset"]
                if offset is None:
                    break
            else:
                raise ValueError("Too many teams for a complete ranking")
            rows.sort(key=lambda r: (-Decimal(r["confirmed_inr"]), r["team_id"]))
            if rows:
                names = {r["id"]: r["name"] for r in await read("teams")}
                for row in rows[:limit]:
                    row["team_name"] = names.get(row["team_id"])
            return {
                **interval,
                "teams": rows[:limit],
                **select(data, "unconfirmed_attempts unpriced_confirmed_attempts"),
            }

    @server.tool(annotations=READ)
    async def get_provider_metrics(
        period: Period = "last_24h", team_id: UUID | None = None
    ) -> dict:
        """Provider costs, optionally for one team. Calendar periods use IST."""
        params = {"team_id": str(team_id)} if team_id else {}
        data = await read("metrics", **window(period, datetime.now(UTC)), **params)
        return {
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
        copilot = request.url.path == chat_path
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
                    return await chat(request, session, tools, read, admin)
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
                    return Response(status_code=422)
                data = result.structuredContent
                if data is None:
                    data = json.loads(result.content[0].text)
                return JSONResponse(data, headers=headers)
        except Exception:
            return Response(status_code=502)

    chat_path = "/admin/mcp/chat"
    app.add_route(chat_path, explore, methods=["POST", "DELETE"])
    explorer_path = "/admin/mcp/explorer"
    app.add_route(explorer_path, explore, methods=["GET", "POST"])

    async def authenticate(request: Request, call_next):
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
        async with asyncio.timeout(70 if request.url.path == chat_path else 20):
            return await call_next(request)

    app.add_middleware(BaseHTTPMiddleware, dispatch=authenticate)
    return app


def create_app():
    return build(os.environ["MCP_TOKEN"], os.environ["ADMIN_TOKEN"], os.environ["MCP_HOST"])
