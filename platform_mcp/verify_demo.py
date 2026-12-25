"""Exercise the public session, scoped MCP and admin boundary without provider traffic."""

import asyncio
import json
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
        row = self.data[key]
        turns = row.get("turns", 0)
        if args[0] == "chat":
            if turns >= args[1]:
                return -3
            row["turns"] = turns = turns + 1
        return 1 + args[1] - turns


async def main():
    team, other = str(uuid4()), str(uuid4())
    second, inactive = str(uuid4()), str(uuid4())
    env = {"ADMIN_DEMO_TEAM_ID": other}
    assert demo.configured_teams(env) == (other,)
    env["ADMIN_DEMO_TEAM_IDS"] = "[]"
    assert not demo.configured_teams(env)
    for bad in ("null", "[1]", "{}", '["invalid"]'):
        try:
            demo.configured_teams({"ADMIN_DEMO_TEAM_IDS": bad})
        except ValueError:
            continue
        raise AssertionError("Invalid allowlist accepted")
    env["ADMIN_DEMO_TEAM_IDS"] = json.dumps([second, team, team, inactive])
    allowed = demo.configured_teams(env)
    assert set(allowed) == {team, second, inactive}
    assert demo.session_prefix(allowed) != demo.session_prefix((team,))
    prefix = demo.PREFIX
    visits = []
    unavailable = False

    def control(req):
        path = req.url.path
        assert req.headers["authorization"] == "Bearer " + ADMIN
        assert req.method == "GET"
        visits.append(path)
        if unavailable or req.url.params.get("offset") == "98":
            return httpx.Response(503)
        if path == "/admin/teams":
            return httpx.Response(
                200,
                json=[
                    {"id": second, "name": "Support", "active": True},
                    {"id": inactive, "name": "Hidden", "active": False},
                    {"id": other, "name": "Private", "active": True},
                    {"id": team, "name": "Demo", "active": True, "secret": "hidden"},
                ],
            )
        if path.startswith("/admin/teams/" + team + "/"):
            return httpx.Response(200, json={"items": [], "next_offset": None})
        ids = req.url.params.get_list("team_ids")
        assert ids and set(ids) <= {team, second}
        if path.startswith("/admin/traces/"):
            return httpx.Response(
                200, json={"applied_team_ids": ids, "team_id": other, "secret": "hidden"}
            )
        assert path == "/admin/metrics"
        amounts = {other: 900, team: 3, second: 2}
        data = {
            "teams": [{"team_id": tid, "confirmed_inr": str(amounts[tid])} for tid in ids],
            "confirmed_inr": str(sum(amounts[tid] for tid in ids)),
            "next_offset": None,
            "requests": 5,
            "providers": [],
        }
        if req.url.params.get("offset") != "99":
            data["applied_team_ids"] = ids
        return httpx.Response(200, json=data)

    app = build(TOKEN, ADMIN, "localhost", httpx.MockTransport(control), demo_team=allowed)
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
        assert {t["id"] for t in directory} == {team, second}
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
                {"id": second, "name": "Support", "active": True},
                {"id": team, "name": "Demo", "active": True},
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
            assert (await c.get(prefix + "metrics?team_ids=" + other)).status_code == 400
            assert (await c.get(prefix + "metrics?offset=99")).status_code == 503
            assert (await c.get(prefix + "metrics?offset=98")).status_code == 503
            assert (await c.get(prefix + "metrics")).json()["confirmed_inr"] == "5"
            assert (await c.get(prefix + "metrics?team_id=" + second)).json()[
                "confirmed_inr"
            ] == "2"
            assert (await c.get(prefix + "metrics?team_id=" + inactive)).status_code == 404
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
            assert [r["team_name"] for r in result.json()["teams"]] == ["Demo", "Support"]
            assert (await run("get_platform_metrics", team_id=other)).status_code == 422
            assert (await run("get_request_trace", request_id="a" * 32)).status_code == 422
            unavailable = True
            assert (await run("rank_teams_by_spend")).status_code == 503
            assert (await c.get(prefix + "teams")).status_code == 503
            unavailable = False
            body = {"message": "Which team spent the most?", "conversation_id": str(uuid4())}

            async def ask():
                return await c.post(prefix + "mcp/chat", json=body)

            assert (await c.get(prefix + "session")).json()["remaining"] == 20
            for i in range(20):
                assert (await ask()).status_code == 200
                assert (await c.get(prefix + "session")).json()["remaining"] == 19 - i
            blocked = await ask()
            assert blocked.status_code == 429
            assert blocked.json()["error"]["code"] == "demo_chat_limit"
            assert (
                await c.request(
                    "DELETE", prefix + "mcp/chat", json={"conversation_id": body["conversation_id"]}
                )
            ).status_code == 200
            assert (await c.get(prefix + "session")).json()["remaining"] == 0
            assert histories[1]
            assert await login() != first
            assert (await ask()).status_code == 200 and not histories[-1]
            assert (await c.delete(prefix + "session")).status_code == 204
            assert (await c.get(prefix + "teams")).status_code == 401
            c.headers["authorization"] = "Bearer " + first
            if live:
                async with demo.memory_store() as db:
                    key = demo.session_prefix(allowed) + demo.digest(first)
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
