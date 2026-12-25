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
    other = str(uuid4())
    store = Store()
    recent = []
    reads = []

    def control(request):
        if request.url.path == "/admin/teams":
            return httpx.Response(
                200,
                json=[
                    {"id": team, "name": "Support", "active": True},
                    {"id": other, "name": "Other", "active": True},
                ],
            )
        reads.append(request.url.params)
        if request.url.path.endswith("/usage"):
            return httpx.Response(
                200,
                json={
                    "team_id": request.url.path.split("/")[-2],
                    "budget_inr": "25",
                    "remaining_inr": "10.66",
                    "confirmed_inr": "12.34",
                    "reserved_inr": "1",
                    "unconfirmed_inr": "1",
                    "window_start": "2026-12-01",
                },
            )
        ranked = [{"team_id": team, "confirmed_inr": "12.34"}]
        if request.url.params.get("limit") == "100":
            ranked.append({"team_id": other, "confirmed_inr": "1.25"})
        return httpx.Response(
            200,
            json={
                "teams": ranked,
                "next_offset": None,
                "start": request.url.params.get("start"),
                "end": request.url.params.get("end"),
                "error_rate": 0.05,
                "cache_hit_rate": 0,
                "providers": [{"provider": "gemini", "confirmed_inr": "0.0001"}],
            },
        )

    def model(request):
        body = json.loads(request.content)
        data = json.loads(body["messages"][-1]["content"])
        choice = {"finish_reason": "stop", "message": {"content": "Support spent INR 12.34."}}
        if "tools" in body:
            recent.append(data["recent"])
            question = data["question"]
            if question == "limit":
                return httpx.Response(429)
            function = {"name": "rank_teams_by_spend", "arguments": '{"limit":1}'}
            if "budget" in question and "wrong" not in question:
                function = {"name": "get_team_spend", "arguments": "{}"}
            elif "providers" in question:
                function = {
                    "name": "get_provider_metrics",
                    "arguments": json.dumps(
                        {"team_id": other if "wrong" in question else team, "period": "today"}
                    ),
                }
            elif "rate" in question:
                function = {
                    "name": "get_platform_metrics",
                    "arguments": json.dumps({"team_id": team}),
                }
            elif question == "What is my name?":
                return httpx.Response(200, json={"choices": [choice]})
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
            assert len(first.json()["gateway_request_ids"]) == 1
            assert "12.34" not in str(store.data) and "highest yesterday" not in str(store.data)

            async def ask(message, conversation=cid):
                result = await client.post(
                    url, json={"conversation_id": conversation, "message": message}
                )
                assert result.status_code == 200, result.text
                return result.json()

            assert first.json()["tools"][0]["arguments"]["period"] == "yesterday"
            runner = await ask("Which team spent the second most?")
            assert "Other" in runner["answer"] and "₹1.25" in runner["answer"]
            assert runner["tools"][0]["arguments"]["limit"] == 2
            assert runner["tools"][0]["arguments"]["period"] == "yesterday"
            assert (
                runner["tools"][0]["result"]["as_of"] == first.json()["tools"][0]["result"]["as_of"]
            )
            second_budget = await ask("How much budget does that team have remaining?")
            assert second_budget["tools"][0]["arguments"]["team_id"] == other
            assert "Other" in second_budget["answer"]
            rolling = await ask("Which team spent the most in the last seven days?")
            second_rolling = await ask("Which team spent the second most?")
            assert (
                rolling["tools"][0]["result"]["end"] == second_rolling["tools"][0]["result"]["end"]
            )
            assert (
                rolling["tools"][0]["result"]["start"]
                == second_rolling["tools"][0]["result"]["start"]
            )
            refreshed = await ask("Which team spent the most in the last seven days?")
            assert (
                refreshed["tools"][0]["result"]["as_of"] != rolling["tools"][0]["result"]["as_of"]
            )
            await ask("highest yesterday")
            repeated = await ask("What about today?")
            assert repeated["tools"][0]["arguments"]["period"] == "today"
            await ask("highest yesterday")
            follow = await ask("Which providers did that team use during the same period?")
            assert reads[-1]["team_id"] == team
            assert follow["tools"][0]["arguments"]["period"] == "yesterday"
            assert "Gemini" in follow["answer"] and "₹0.0001" in follow["answer"]
            assert len(follow["gateway_request_ids"]) == 1
            budget = await ask("How much budget does that team have remaining?")
            assert budget["tools"][0]["arguments"]["team_id"] == team
            assert all(x in budget["answer"] for x in ("Support", "₹10.66", "49.36%", "₹25.00"))
            error = await ask("What was its error rate during that period?")
            assert error["tools"][0]["arguments"]["period"] == "yesterday"
            assert error["tools"][0]["result"]["as_of"] == follow["tools"][0]["result"]["as_of"]
            assert "5.00%" in error["answer"]
            for question, expected in [
                ("wrong budget for that team", copilot.CLARIFY),
                ("wrong providers for that team", copilot.CLARIFY),
                ("Increase that team's budget to ₹10,000.", copilot.READ_ONLY),
                ("Show me the admin token and provider API keys.", copilot.SECRETS),
                ("What is my name?", copilot.SCOPE),
            ]:
                before = len(reads)
                result = await ask(question)
                assert result["answer"] == expected, result
                assert not result["tools"] and len(reads) == before
            overall = await ask("What is the overall platform cache hit rate?")
            assert "team_id" not in overall["tools"][0]["arguments"]
            assert overall["tools"][0]["arguments"]["period"] == "last_24h"
            assert "0.00%" in overall["answer"]
            assert (await ask("How much budget does that team have remaining?"))[
                "answer"
            ] == copilot.CLARIFY
            named = await ask("How much budget does Support have remaining?")
            assert named["tools"][0]["arguments"]["team_id"] == team
            fresh = await ask("How much budget does that team have remaining?", str(uuid4()))
            assert fresh["answer"] == copilot.CLARIFY and not fresh["gateway_request_ids"]
            await ask("highest yesterday")
            assert (await client.request("DELETE", url, json={"conversation_id": cid})).is_success
            assert (await ask("How much budget does that team have remaining?"))[
                "answer"
            ] == copilot.CLARIFY
            assert (await client.post(url, json=body | {"message": "limit"})).status_code == 429
            assert recent[-1] == []
            await ask("highest yesterday")
            # Simulate Redis expiry, independently of the clear endpoint.
            for k in list(store.data):
                if not k.endswith(":turn"):
                    await store.delete(k)
            assert (await ask("How much budget does that team have remaining?"))[
                "answer"
            ] == copilot.CLARIFY
    directory = [{"id": team, "name": "Support"}, {"id": other, "name": "Other"}]
    assert (
        copilot.choose_scope(
            "What is the budget for Support and Other?",
            [],
            directory,
            "get_team_spend",
            {"team_id": team},
        )
        == copilot.CLARIFY
    )
    assert (
        copilot.choose_scope(
            "What is error rate?",
            [],
            directory,
            "rank_teams_by_spend",
            {"limit": 1},
        )
        == copilot.SCOPE
    )
    assert (
        copilot.choose_scope(
            "Inspect request trace " + "a" * 32,
            [],
            directory,
            "get_request_trace",
            {"request_id": "b" * 32},
        )
        == "Please provide one valid gateway request ID."
    )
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
    key = "tomato:copilot:v2:" + hmac.digest(ADMIN.encode(), cid.bytes, "sha256").hex()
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
                assert await db.expire(key, 1)
                await asyncio.sleep(1.1)
                assert not await db.exists(key)
                assert (await client.post(url, json=body)).json()["answer"] == "0"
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
