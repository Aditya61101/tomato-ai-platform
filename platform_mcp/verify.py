"""Offline protocol smoke test with the official client and synthetic control responses."""

import asyncio
from datetime import UTC, datetime

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from server import build, window

TEAM = "a" * 32
TOKEN = "x" * 40
ADMIN = "y" * 40


async def main():
    assert window("yesterday", datetime(2026, 12, 24, 20, tzinfo=UTC)) == {
        "start": "2026-12-24T00:00:00+05:30",
        "end": "2026-12-25T00:00:00+05:30",
    }
    calls = []

    def control(req):
        calls.append(req.url.path)
        assert req.method == "GET" and req.headers["authorization"] == "Bearer " + ADMIN
        if req.url.path == "/admin/teams":
            return httpx.Response(200, json=[{"id": TEAM, "name": "Support"}])
        second = req.url.params.get("offset") == "100"
        return httpx.Response(
            200,
            json={
                "teams": [
                    {
                        "team_id": TEAM if second else "b" * 32,
                        "confirmed_inr": "10.000001" if second else "9.99",
                    }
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
            count = len(calls)
            assert (await session.call_tool("get_request_trace", {"request_id": "../"})).isError
            assert len(calls) == count
    print("MCP protocol checks passed")


if __name__ == "__main__":
    asyncio.run(main())
