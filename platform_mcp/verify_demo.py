"""Exercise the public session, scoped MCP and admin boundary without provider traffic."""

import asyncio
import os
from unittest.mock import patch
from uuid import uuid4

import copilot
import demo
import httpx
from server import build
from verify import ADMIN, TOKEN
from verify_chat import Store


class Sessions(Store):
    def pipeline(self, transaction):
        assert transaction
        return self

    def hset(self, key, field, value):
        self.data[key] = {field: value}

    def expire(self, key, ttl):
        assert key in self.data and ttl == 1800

    async def execute(self):
        pass

    async def eval(self, script, count, key, *args):
        if script == demo.LIMIT:
            self.data[key] = self.data.get(key, 0) + 1
            return self.data[key]
        assert script == demo.ADMIT
        if key not in self.data:
            return -1
        if args[0] == "chat":
            row = self.data[key]
            row["turns"] = row.get("turns", 0) + 1
            return int(row["turns"] <= 10)
        return 1


async def main():
    team, other = str(uuid4()), str(uuid4())
    prefix = demo.PREFIX
    visits = []

    def control(req):
        path = req.url.path
        assert req.headers["authorization"] == "Bearer " + ADMIN
        assert req.method == "GET"
        visits.append(path)
        if path == "/admin/teams":
            return httpx.Response(
                200,
                json=[
                    {"id": other, "name": "Private", "active": True},
                    {"id": team, "name": "Demo", "active": True, "secret": "hidden"},
                ],
            )
        if path.startswith("/admin/teams/" + team + "/"):
            return httpx.Response(200, json={"items": [], "next_offset": None})
        assert req.url.params["team_id"] == team
        if path.startswith("/admin/traces/"):
            return httpx.Response(200, json={"team_id": other, "secret": "hidden"})
        assert path == "/admin/metrics"
        return httpx.Response(
            200,
            json={
                "teams": [{"team_id": team, "confirmed_inr": "1"}],
                "next_offset": None,
                "requests": 5,
                "providers": [],
            },
        )

    app = build(TOKEN, ADMIN, "localhost", httpx.MockTransport(control), demo_team=team)
    disabled = build(TOKEN, ADMIN, "localhost", httpx.MockTransport(control))
    async with (
        disabled.router.lifespan_context(disabled),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=disabled), base_url="http://localhost"
        ) as client,
    ):
        assert (await client.post(prefix + "session")).status_code == 404
    sessions = Sessions()
    histories = []

    async def respond(session, tools, client, question, history, directory, ids):
        assert directory == [{"id": team, "name": "Demo"}]
        histories.append(history)
        result = await session.call_tool("get_team_spend", {"team_id": other})
        assert result.isError
        return {"answer": "ok", "tools": []}, [{"team_id": team}]

    live = os.getenv("VERIFY_DEMO_REDIS") == "1"
    store = Store()
    with (
        patch.object(demo, "memory_store", demo.memory_store if live else lambda: sessions),
        patch.object(copilot, "memory_store", lambda: store),
        patch.object(copilot, "respond", respond),
        patch.dict(os.environ, COPILOT_TEAM_API_KEY="tmt_mock"),
    ):
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://localhost"
            ) as c,
        ):
            assert (await c.get(prefix + "teams")).status_code == 401

            async def login():
                response = await c.post(prefix + "session")
                assert response.status_code == 200
                assert response.headers["cache-control"] == "no-store"
                token = response.json()["token"]
                assert token not in str(sessions.data)
                c.headers["authorization"] = "Bearer " + token
                return token

            first = await login()
            assert (await c.get("/admin/mcp/explorer")).status_code == 401
            assert (await c.post("/mcp")).status_code == 401
            assert (await c.get(prefix + "teams")).json() == [
                {"id": team, "name": "Demo", "active": True}
            ]
            for path in [
                f"teams/{other}/prompts",
                f"teams/{team}/keys",
                "metrics?team_id=" + other,
            ]:
                assert (await c.get(prefix + path)).status_code == 404
            assert (await c.get(prefix + "metrics?team_id=x&team_id=y")).status_code == 400
            for method in ["POST", "PATCH", "DELETE", "PUT"]:
                assert (await c.request(method, prefix + "teams")).status_code == 403
            assert visits == ["/admin/teams"]
            for path in [
                "prompts",
                "datasets",
                "evaluations",
                f"datasets/{uuid4()}/snapshots/1/cases",
                f"prompts/{uuid4()}/versions",
            ]:
                assert (
                    await c.get(prefix + f"teams/{team}/{path}?limit=100&offset=0")
                ).status_code == 200
            assert (await c.get(prefix + "traces/" + "a" * 32)).status_code == 404
            explorer = prefix + "mcp/explorer"
            assert len((await c.get(explorer)).json()) == 5

            async def run(name, **args):
                return await c.post(explorer, json={"name": name, "arguments": args})

            result = await run("rank_teams_by_spend")
            assert result.json()["teams"][0]["team_name"] == "Demo"
            assert (await run("get_platform_metrics", team_id=other)).status_code == 422
            assert (await run("get_request_trace", request_id="a" * 32)).status_code == 422
            body = {"message": "Which team spent the most?", "conversation_id": str(uuid4())}

            async def ask():
                return await c.post(prefix + "mcp/chat", json=body)

            for _ in range(10):
                assert (await ask()).status_code == 200
            assert (await ask()).status_code == 429
            assert histories[1]
            assert await login() != first
            assert (await ask()).status_code == 200 and not histories[-1]
            assert (await c.delete(prefix + "session")).status_code == 204
            assert (await c.get(prefix + "teams")).status_code == 401
            c.headers["authorization"] = "Bearer " + first
            if live:
                async with demo.memory_store() as db:
                    key = "tomato:judge:v1:" + team + ":" + demo.digest(first)
                    assert 0 < await db.ttl(key) <= 1800
                    await db.expire(key, 0)
            else:
                sessions.data.clear()
            assert (await c.get(prefix + "teams")).status_code == 401
            for _ in range(4 if live else 6):
                await login()
            assert (await c.post(prefix + "session")).status_code == 429
            with patch.object(demo, "memory_store", side_effect=OSError):
                assert (await c.post(prefix + "session")).status_code == 503
            c.headers["authorization"] = "Bearer " + ADMIN
            assert (await c.get("/admin/mcp/explorer")).status_code == 200
    print("Demo access checks passed")


if __name__ == "__main__":
    asyncio.run(main())
