"""Offline protocol smoke test with the official client and synthetic control responses."""

import asyncio
import json
from datetime import UTC, datetime

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from tomato.platform_mcp.server import build, window

TEAM = "a" * 32
TOKEN = "x" * 40
ADMIN = "y" * 40


async def main():
    assert window("yesterday", datetime(2026, 12, 24, 20, tzinfo=UTC)) == {
        "start": "2026-12-24T00:00:00+05:30",
        "end": "2026-12-25T00:00:00+05:30",
    }
    calls = []
    other = "b" * 32
    idle = [str(i) * 32 for i in range(1, 6)]
    inactive = "c" * 32

    def control(req):
        calls.append(req.url.path)
        assert req.method == "GET" and req.headers["authorization"] == "Bearer " + ADMIN
        if req.url.path == "/admin/teams":
            return httpx.Response(
                200,
                json=[
                    {"id": TEAM, "name": "Support", "active": True},
                    {"id": other, "name": "Other", "active": True},
                    *[
                        {"id": tid, "name": f"Idle {i}", "active": True}
                        for i, tid in enumerate(idle)
                    ],
                    {"id": inactive, "name": "Inactive", "active": False},
                ],
            )
        second = req.url.params.get("offset") == "100"
        return httpx.Response(
            200,
            json={
                "teams": [
                    {
                        "team_id": TEAM if second else other,
                        "confirmed_inr": "10.000001" if second else "9.99",
                    },
                    *(
                        [{"team_id": inactive, "confirmed_inr": "8"}]
                        if second
                        else [{"team_id": idle[0], "confirmed_inr": None}]
                    ),
                ],
                "next_offset": None if second else 100,
                "requests": 4,
                "confirmed_tokens": 30,
                "providers": [{"provider": "gemini", "secret": "private"}],
                "attempts": [{"outcome": "success", "payload": "private"}],
                "secret": "private",
            },
        )

    app = build(TOKEN, ADMIN, "localhost", httpx.MockTransport(control))
    url = "http://localhost/mcp"
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app)) as client,
    ):
        assert (await client.get("http://localhost/healthz")).json() == {"status": "ok"}
        assert (await client.post(url)).status_code == 401
        client.headers["Authorization"] = "Bearer " + ADMIN
        assert (await client.post(url)).status_code == 401
        client.headers["Authorization"] = "Bearer " + TOKEN
        assert (await client.post(url, headers={"Origin": "https://unknown"})).status_code == 403
        endpoint = "http://localhost/admin/mcp/explorer"
        assert (await client.get(endpoint)).status_code == 401
        auth = {"Authorization": "Bearer " + ADMIN, "Origin": "https://localhost"}
        listing = await client.get(endpoint, headers=auth)
        assert len(listing.json()) == 5 and TOKEN not in listing.text
        body = {"name": "rank_teams_by_spend", "arguments": {"limit": 1}}
        answer = await client.post(endpoint, headers=auth, json=body)
        assert answer.json()["teams"][0]["team_name"] == "Support", answer
        assert ADMIN not in answer.text and TOKEN not in answer.text
        for bad in [body | {"name": "delete"}, body | {"url": "http://elsewhere"}]:
            assert (await client.post(endpoint, headers=auth, json=bad)).status_code == 400
        async with (
            streamable_http_client(url, http_client=client) as (rx, tx, _),
            ClientSession(rx, tx) as session,
        ):
            await session.initialize()
            tools = (await session.list_tools()).tools
            assert len(tools) == 5 and all(t.annotations.readOnlyHint for t in tools)
            for name, args, expected in [
                ("rank_teams_by_spend", {"limit": 1}, "Support"),
                ("get_platform_metrics", {}, "requests"),
                ("get_provider_metrics", {}, "gemini"),
                ("get_team_spend", {"team_id": TEAM}, "confirmed_tokens"),
                ("get_request_trace", {"request_id": TEAM}, "success"),
            ]:
                result = await session.call_tool(name, args)
                assert not result.isError and expected in str(result), result
                assert "private" not in str(result)
            for order, expected in (
                ("ascending", [*idle, other, TEAM]),
                ("descending", [TEAM, other, *idle]),
            ):
                complete = await session.call_tool(
                    "rank_teams_by_spend", {"population": "all_active", "order": order}
                )
                assert not complete.isError, complete
                facts = complete.structuredContent or json.loads(complete.content[0].text)
                assert [row["team_id"] for row in facts["teams"]] == expected
                assert all(
                    row["confirmed_inr"] == "0" for row in facts["teams"] if row["team_id"] in idle
                )
                assert inactive not in str(facts)
            legacy = await session.call_tool("rank_teams_by_spend", {"limit": 5})
            assert not legacy.isError, legacy
            facts = legacy.structuredContent or json.loads(legacy.content[0].text)
            assert [row["team_id"] for row in facts["teams"]] == [
                TEAM,
                other,
                inactive,
            ]
            active = await session.call_tool(
                "rank_teams_by_spend", {"population": "active_positive", "order": "ascending"}
            )
            assert not active.isError, active
            facts = active.structuredContent or json.loads(active.content[0].text)
            assert [row["team_id"] for row in facts["teams"]] == [other, TEAM]
            count = len(calls)
            assert (await session.call_tool("get_request_trace", {"request_id": "../"})).isError
            assert len(calls) == count
    print("MCP protocol checks passed")


if __name__ == "__main__":
    asyncio.run(main())
