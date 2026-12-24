"""Exercise admin HTTP → MCP SDK → control with simulated model and storage."""

import asyncio
import json
import os
from unittest.mock import patch
from uuid import uuid4

import copilot
import httpx
from server import build
from verify import ADMIN, TOKEN


class Store:
    def __init__(self):
        self.data = {}

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass

    async def set(self, key, value, ex, nx=False):
        assert ex == (90 if nx else 1800)
        if nx and key in self.data:
            return False
        self.data[key] = value
        return True

    async def get(self, key):
        return self.data.get(key)

    async def delete(self, key):
        self.data.pop(key, None)

    async def eval(self, script, count, key, owner):
        assert self.data[key] == owner
        await self.delete(key)


async def main():
    team = str(uuid4())
    store = Store()
    recent = []
    reads = []

    def control(request):
        if request.url.path == "/admin/teams":
            return httpx.Response(200, json=[{"id": team, "name": "Support", "active": True}])
        reads.append(request.url.params)
        return httpx.Response(
            200,
            json={
                "teams": [{"team_id": team, "confirmed_inr": "12.34"}],
                "next_offset": None,
                "providers": [],
            },
        )

    def model(request):
        body = json.loads(request.content)
        data = json.loads(body["messages"][-1]["content"])
        choice = {"finish_reason": "stop", "message": {"content": "Support spent INR 12.34."}}
        if "tools" in body:
            recent.append(data["recent"])
            if data["question"] == "limit":
                return httpx.Response(429)
            function = {"name": "rank_teams_by_spend", "arguments": '{"limit":1}'}
            if data["recent"]:
                function = {
                    "name": "get_provider_metrics",
                    "arguments": json.dumps({"team_id": data["recent"][-1]["top_team_id"]}),
                }
            choice = {
                "finish_reason": "tool_calls",
                "message": {"tool_calls": [{"function": function}]},
            }
        return httpx.Response(
            200, json={"choices": [choice]}, headers={"x-request-id": uuid4().hex}
        )

    app = build(TOKEN, ADMIN, "localhost", httpx.MockTransport(control))

    def mock_gateway(key):
        assert key == "tmt_test"
        return httpx.AsyncClient(base_url="http://gateway", transport=httpx.MockTransport(model))

    with (
        patch.dict(os.environ, COPILOT_TEAM_API_KEY="tmt_test"),
        patch.object(copilot, "gateway", mock_gateway),
        patch.object(copilot, "memory_store", lambda: store),
    ):
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://localhost"
            ) as client,
        ):
            url = "/admin/mcp/chat"
            cid = str(uuid4())
            body = {"conversation_id": cid, "message": "highest yesterday"}
            assert (await client.post(url, json=body)).status_code == 401
            client.headers["Authorization"] = "Bearer " + ADMIN
            first = await client.post(url, json=body)
            assert first.status_code == 200, first.text
            assert len(first.json()["gateway_request_ids"]) == 2
            assert "12.34" not in str(store.data) and "highest yesterday" not in str(store.data)
            follow = await client.post(url, json=body | {"message": "providers for that team?"})
            assert follow.status_code == 200 and reads[-1]["team_id"] == team
            assert (
                await client.post(url, json=body | {"conversation_id": str(uuid4())})
            ).is_success
            assert recent[-1] == []
            assert (await client.request("DELETE", url, json={"conversation_id": cid})).is_success
            assert (await client.post(url, json=body | {"message": "limit"})).status_code == 429
            assert recent[-1] == []
    print("Copilot integration checks passed")


if __name__ == "__main__":
    asyncio.run(main())


async def verify_redis():
    # Only touch a fresh, random conversation in the configured store.
    import hmac

    app = build(
        TOKEN, ADMIN, "localhost", httpx.MockTransport(lambda req: httpx.Response(200, json=[]))
    )
    cid = uuid4()
    key = "tomato:copilot:" + hmac.digest(ADMIN.encode(), cid.bytes, "sha256").hex()
    body = {"conversation_id": str(cid), "message": "metrics"}

    async def fake_response(session, tools, client, question, history, directory, ids):
        return {"answer": str(len(history)), "tools": []}, [
            *history,
            {"name": "get_platform_metrics"},
        ][-6:]

    with (
        patch.dict(os.environ, COPILOT_TEAM_API_KEY="tmt_offline"),
        patch.object(copilot, "respond", fake_response),
    ):
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://localhost",
                headers={"Authorization": "Bearer " + ADMIN},
            ) as client,
            copilot.memory_store() as db,
        ):
            url = "/admin/mcp/chat"
            try:
                for i in range(8):
                    result = await client.post(url, json=body)
                    assert result.json()["answer"] == str(min(i, 6))
                assert 0 < await db.ttl(key) <= 1800
                assert await db.set(key + ":turn", "test", ex=10, nx=True)
                assert (await client.post(url, json=body)).status_code == 409
                await db.delete(key + ":turn")
                assert (
                    await client.request("DELETE", url, json={"conversation_id": str(cid)})
                ).is_success
                assert not await db.exists(key)
            finally:
                await db.delete(key, key + ":turn")
    print("Redis context, lease, expiry setting and clear passed")


if __name__ == "__main__" and os.getenv("VERIFY_COPILOT_REDIS") == "1":
    asyncio.run(verify_redis())
