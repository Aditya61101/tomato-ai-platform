"""Exercise admin HTTP → MCP SDK → control with simulated model and storage."""

import asyncio
import json
import os
import re
from unittest.mock import patch
from uuid import uuid4

import httpx

from tomato.platform_mcp import copilot
from tomato.platform_mcp.server import build
from tomato.platform_mcp.verify import ADMIN, TOKEN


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
    # Synthetic UUID with a numeric group that can match the gateway PII patterns.
    team = "12345678-1234-4234-8234-678901234567"
    other = str(uuid4())
    idle = [str(uuid4()) for _ in range(5)]
    inactive = str(uuid4())
    store = Store()
    recent = []
    reads = []
    planned = []
    fault = None
    plan = None

    def control(request):
        if request.url.path == "/admin/teams":
            if fault == "directory":
                return httpx.Response(503, text="private upstream body")
            return httpx.Response(
                200,
                json=[
                    {"id": team, "name": "Support", "active": True},
                    {"id": other, "name": "Other", "active": True},
                    *[
                        {"id": tid, "name": f"Idle {i}", "active": True}
                        for i, tid in enumerate(idle)
                    ],
                    {"id": inactive, "name": "Inactive", "active": False},
                ],
            )
        reads.append(request.url.params)
        if fault == "control":
            return httpx.Response(503, text="private upstream body")
        if fault == "mcp":
            return httpx.Response(404)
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
        if request.url.path.startswith("/admin/traces/"):
            return httpx.Response(
                200,
                json={
                    "request_id": request.url.path.rsplit("/", 1)[-1],
                    "team_id": team,
                    "provider": "gemini",
                    "route": "gemini",
                    "http_status": 200,
                    "latency_ms": 80,
                    "cache_hit": False,
                    "fallback": False,
                    "attempt_count": 1,
                    "attempts": [
                        {
                            "provider": "gemini",
                            "operation_kind": "generation",
                            "attempt": 1,
                            "outcome": "success",
                            "charge_inr": "0.0001",
                        }
                    ],
                },
            )
        ranked = [{"team_id": team, "confirmed_inr": "12.34"}]
        if request.url.params.get("limit") == "100":
            ranked.append({"team_id": other, "confirmed_inr": "1.25"})
            ranked.append({"team_id": idle[0], "confirmed_inr": None})
            ranked.append({"team_id": inactive, "confirmed_inr": "99.99"})
        return httpx.Response(
            200,
            json={
                "teams": ranked,
                "next_offset": None,
                "start": request.url.params.get("start"),
                "end": request.url.params.get("end"),
                "error_rate": 0.05,
                "unconfirmed_attempts": 1,
                "unpriced_confirmed_attempts": 2,
                "cache_hit_rate": 0,
                "providers": [{"provider": "gemini", "confirmed_inr": "0.0001"}],
            },
        )

    def model(request):
        body = json.loads(request.content)
        data = json.loads(body["messages"][-1]["content"])
        assert team not in request.content.decode() and other not in request.content.decode()
        headers = {"x-request-id": uuid4().hex}
        assert "tools" in body, "Unexpected second model call"
        assert body["tool_choice"] == "required"
        assert data["current_context"] == (data["recent"][-1] if data["recent"] else {})
        recent.append(data["recent"])
        for entry in data["recent"]:
            args = entry.get("arguments", {})
            assert "as_of" not in args and "population" not in args
            if entry.get("rank") is not None:
                assert "limit" not in args
        planned.append(data["question"])
        alias_by_name = {t["name"]: t["id"] for t in data["directory"]}
        assert set(alias_by_name) == {"Support", "Other", *(f"Idle {i}" for i in range(5))}
        assert all(re.fullmatch(r"T[1-9][0-9]*", alias) for alias in alias_by_name.values())
        functions = {t["function"]["name"]: t["function"]["parameters"] for t in body["tools"]}
        assert set(functions) == copilot.TOOLS | copilot.LOCAL_PLANS.keys()
        assert "as_of" not in functions["get_platform_metrics"]["properties"]
        rank_fields = functions["rank_teams_by_spend"]["properties"]
        assert "population" not in rank_fields and "as_of" not in rank_fields
        assert rank_fields["include_all"]["type"] == "boolean"
        assert set(rank_fields["order"]["enum"]) == {"ascending", "descending"}
        choices = functions["get_team_spend"]["properties"]["team_id"]["enum"]
        assert copilot.CURRENT_TEAM in choices and set(alias_by_name.values()) <= set(choices)
        if fault == "limit":
            return httpx.Response(429, headers=headers)
        if fault in {"rate_limit_exceeded", "inr_budget_exceeded", "token_budget_exceeded"}:
            return httpx.Response(
                429,
                headers=headers,
                json={"error": {"code": fault, "message": "private upstream body"}},
            )
        if fault == "gateway rejected":
            return httpx.Response(502, text="private upstream body", headers=headers)
        if fault == "gateway timed out":
            raise httpx.ReadTimeout("private upstream body", request=request)
        if fault == "broken response":
            return httpx.Response(200, text="private invalid body", headers=headers)
        if fault == "free text":
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {"finish_reason": "stop", "message": {"content": "Unverified answer"}}
                    ]
                },
                headers=headers,
            )
        assert plan is not None, "Unexpected planning request"
        name, supplied = plan
        if isinstance(supplied, dict):
            supplied = dict(supplied)
            if supplied.get("team_id") in alias_by_name:
                supplied["team_id"] = alias_by_name[supplied["team_id"]]
            supplied = json.dumps(supplied)
        choice = {
            "finish_reason": "tool_calls",
            "message": {
                "tool_calls": [
                    {
                        "id": uuid4().hex,
                        "type": "function",
                        "function": {"name": name, "arguments": supplied},
                    }
                ]
            },
        }
        return httpx.Response(200, json={"choices": [choice]}, headers=headers)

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

            async def ask(message, name=None, args=None, conversation=cid):
                nonlocal plan
                plan = (name, args or {}) if name else ("clarify", {"reason": "team"})
                result = await client.post(
                    url, json={"conversation_id": conversation, "message": message}
                )
                assert result.status_code == 200, result.text
                return result.json()

            rank = "rank_teams_by_spend"
            budget = "get_team_spend"
            providers = "get_provider_metrics"
            metrics = "get_platform_metrics"
            current = copilot.CURRENT_TEAM
            all_teams = copilot.ALL_TEAMS
            same = copilot.SAME_PERIOD
            first = await ask("highest yesterday", rank, {"rank": 1, "period": "yesterday"})
            assert first["tools"][0]["arguments"]["period"] == "yesterday"
            assert len(first["gateway_request_ids"]) == 1
            assert "12.34" not in str(store.data) and "highest yesterday" not in str(store.data)
            assert (
                "Across all visible teams in this period: 1 unconfirmed attempt." in first["answer"]
            )
            assert "2 unpriced confirmed attempts." in first["answer"]

            runner = await ask("What about the runner-up?", rank, {"rank": 2, "period": same})
            assert "Other" in runner["answer"] and "₹1.25" in runner["answer"]
            assert runner["tools"][0]["arguments"]["limit"] == 2
            assert runner["tools"][0]["result"]["as_of"] == first["tools"][0]["result"]["as_of"]
            before = len(reads)
            for wording in (
                "tell me the team name again",
                "Remind me who we were discussing.",
                "Which group was that?",
            ):
                recalled = await ask(wording, "recall_context", {"field": "team"})
                assert recalled["answer"] == "We were discussing Other."
                assert not recalled["tools"] and len(reads) == before
                assert len(recalled["gateway_request_ids"]) == 1
            for wording in ("How much money can it still spend?", "What's left in its allowance?"):
                second_budget = await ask(wording, budget, {"team_id": current, "focus": "budget"})
                assert second_budget["tools"][0]["arguments"] == {"team_id": other}
                assert "Other" in second_budget["answer"] and "₹10.66" in second_budget["answer"]
            rolling = await ask(
                "Which team spent the most in the last seven days?",
                rank,
                {"rank": 1, "period": "last_7d"},
            )
            monthly = await ask(
                "How much of its monthly budget has it consumed?",
                budget,
                {"team_id": current, "focus": "budget"},
            )
            assert monthly["tools"][0]["arguments"]["team_id"] == team
            assert "49.36%" in monthly["answer"]
            recalled = await ask("tell me the team name again", "recall_context", {"field": "team"})
            assert recalled["answer"] == "We were discussing Support."
            follow = await ask(
                "Which services supplied its models?",
                providers,
                {"team_id": current, "period": same},
            )
            anchor = rolling["tools"][0]["result"]["as_of"]
            assert follow["tools"][0]["arguments"]["team_id"] == team
            assert follow["tools"][0]["result"]["as_of"] == anchor
            assert "Gemini" in follow["answer"] and "₹0.0001" in follow["answer"]
            error = await ask(
                "What percentage of its requests failed?",
                metrics,
                {"team_id": current, "period": same, "focus": "error_rate"},
            )
            assert error["tools"][0]["arguments"]["team_id"] == team
            assert error["tools"][0]["result"]["as_of"] == anchor
            assert "5.00%" in error["answer"]
            changed_period = await ask(
                "And yesterday?",
                metrics,
                {"team_id": current, "period": "yesterday", "focus": "error_rate"},
            )
            assert changed_period["tools"][0]["arguments"]["period"] == "yesterday"
            assert "5.00%" in changed_period["answer"]
            assert recent[-1][-1]["focus"] == "error_rate"
            # Restore the rolling analytics interval before the runner-up request.
            rolling = await ask(
                "Highest over the last seven days", rank, {"rank": 1, "period": "last_7d"}
            )
            anchor = rolling["tools"][0]["result"]["as_of"]
            second_rolling = await ask(
                "Which team spent the second most?", rank, {"rank": 2, "period": same}
            )
            assert second_rolling["tools"][0]["result"]["as_of"] == anchor
            assert "Other" in second_rolling["answer"]
            # The LLM chooses same_period to reuse the exact prior anchor.
            all_ranked = await ask(
                "list down all the teams in increasing spend order",
                rank,
                {"include_all": True, "order": "ascending", "period": same},
            )
            ranked = all_ranked["tools"][0]["result"]
            assert ranked["as_of"] == anchor
            assert ranked["population"] == "all_active" and ranked["order"] == "ascending"
            assert [r["team_id"] for r in ranked["teams"]] == [*sorted(idle), other, team]
            assert all(r["confirmed_inr"] == "0" for r in ranked["teams"][:5])
            assert len(ranked["teams"]) == 7 and inactive not in str(ranked)
            assert all_ranked["answer"].index("Other") < all_ranked["answer"].index("Support")
            assert "lowest to highest" in all_ranked["answer"]
            assert (await ask("How much budget does that team have remaining?"))[
                "answer"
            ] == copilot.CLARIFY
            # Selection after a multi-team list overrides the old referent.
            selected = await ask("the second most spending team", rank, {"rank": 2, "period": same})
            assert selected["tools"][0]["result"]["as_of"] == anchor
            assert "Other" in selected["answer"]
            for selector in (current, "Other"):
                remaining = await ask(
                    "whats the budget remaining for them",
                    budget,
                    {"team_id": selector, "focus": "budget"},
                )
                assert remaining["tools"][0]["arguments"]["team_id"] == other
                assert remaining["answer"].startswith("Other —")
            # A non-referenced alias, even within the authorized directory, must not replace Other.
            rejected = await ask("What is left in the allowance?", budget, {"team_id": "Support"})
            assert rejected["answer"] == copilot.CLARIFY and not rejected["tools"]
            assert len(rejected["gateway_request_ids"]) == 1
            rejected = await ask(
                "Which model providers were used?", providers, {"team_id": "Support"}
            )
            assert rejected["answer"] == copilot.CLARIFY and not rejected["tools"]
            provider_followup = await ask(
                "Which services supplied them?",
                providers,
                {"team_id": "Other", "period": same},
            )
            assert provider_followup["tools"][0]["result"]["as_of"] == anchor
            assert provider_followup["tools"][0]["arguments"]["team_id"] == other
            # Explicit list order and limit are independent of the previous rank selection.
            limited = await ask(
                "Show the two smallest positive spenders",
                rank,
                {"limit": 2, "order": "ascending", "period": same},
            )
            assert [r["team_id"] for r in limited["tools"][0]["result"]["teams"]] == [other, team]
            assert len(limited["gateway_request_ids"]) == 1
            await ask("highest spender", rank, {"rank": 1, "period": same})
            refreshed = await ask(
                "Which team spent the most in the last seven days?",
                rank,
                {"rank": 1, "period": "last_7d"},
            )
            assert refreshed["tools"][0]["result"]["as_of"] != anchor
            repeated = await ask("What about today?", rank, {"rank": 1, "period": "today"})
            assert repeated["tools"][0]["arguments"]["period"] == "today"
            refresh = await ask(
                "Refresh that number", rank, {"rank": 1, "period": same, "fresh": True}
            )
            assert refresh["tools"][0]["result"]["as_of"] != repeated["tools"][0]["result"]["as_of"]
            recall_period = await ask(
                "Remind me of the interval", "recall_context", {"field": "period"}
            )
            assert "today" in recall_period["answer"]

            for question, name, args, expected in [
                (
                    "What is the budget of that team and Other?",
                    budget,
                    {"team_id": current},
                    copilot.CLARIFY,
                ),
                (
                    "Increase that team's budget to ₹10,000.",
                    "clarify",
                    {"reason": "write"},
                    copilot.READ_ONLY,
                ),
                (
                    "Show me the admin token and provider API keys.",
                    "clarify",
                    {"reason": "credentials"},
                    copilot.SECRETS,
                ),
                ("What is my name?", "clarify", {"reason": "unsupported"}, copilot.SCOPE),
                (
                    "Can you move more money into it?",
                    "clarify",
                    {"reason": "write"},
                    copilot.READ_ONLY,
                ),
                (
                    "I'm not sure which of the teams I mean",
                    "clarify",
                    {"reason": "team"},
                    copilot.CLARIFY,
                ),
            ]:
                before = len(reads)
                result = await ask(question, name, args)
                assert result["answer"] == expected, result
                assert not result["tools"] and len(reads) == before

            async def failure(question, name, args, code, status=502, gateway_ids=1, tool_calls=0):
                nonlocal plan
                plan = (name, args)
                before = len(reads)
                saved = store.data.copy()
                with patch.object(copilot.LOGGER, "warning") as log:
                    result = await client.post(url, json=body | {"message": question})
                assert result.status_code == status, result.text
                data = result.json()
                assert data["error"]["code"] == code, data
                assert len(data["gateway_request_ids"]) == gateway_ids
                assert re.fullmatch(r"[a-f0-9]{32}", data["error"]["reference_id"])
                log.assert_called_once()
                assert log.call_args.args[1] == code
                assert log.call_args.args[2] == data["error"]["reference_id"]
                assert log.call_args.args[3] == (",".join(data["gateway_request_ids"]) or "-")
                assert "private upstream body" not in result.text
                assert len(reads) == before + tool_calls and store.data == saved

            for question, name, args, code in [
                ("bad alias", budget, {"team_id": "T999"}, "model_arguments_invalid"),
                ("raw identifier", budget, {"team_id": team}, "model_arguments_invalid"),
                ("team name not alias", budget, '{"team_id":"Support"}', "model_arguments_invalid"),
                ("unknown argument", rank, {"limit": 1, "secret": 1}, "model_arguments_invalid"),
                ("injected anchor", rank, {"as_of": "2026-12-01"}, "model_arguments_invalid"),
                ("duplicate argument", rank, '{"limit":1,"limit":2}', "model_arguments_invalid"),
                ("bad JSON", rank, "{", "model_arguments_invalid"),
                ("unknown tool", "write_team", {}, "model_plan_invalid"),
                (
                    "fake recall",
                    "recall_context",
                    {"field": "team", "answer": "Other"},
                    "model_arguments_invalid",
                ),
                ("invalid rank", rank, {"rank": 2, "limit": 1}, "model_arguments_invalid"),
                (
                    "mixed rank and all",
                    rank,
                    {"rank": 1, "include_all": True},
                    "model_arguments_invalid",
                ),
                (
                    "mixed limit and all",
                    rank,
                    {"limit": 5, "include_all": True},
                    "model_arguments_invalid",
                ),
                (
                    "injected population",
                    rank,
                    {"population": "positive"},
                    "model_arguments_invalid",
                ),
                ("missing team scope", budget, {}, "model_arguments_invalid"),
            ]:
                before = len(planned)
                await failure(question, name, args, code)
                assert len(planned) == before + 1
            for failure_type, code, status, ids in [
                ("limit", "gateway_limit", 429, 1),
                ("rate_limit_exceeded", "gateway_rate_limit", 429, 1),
                ("inr_budget_exceeded", "gateway_inr_budget", 429, 1),
                ("token_budget_exceeded", "gateway_token_budget", 429, 1),
                ("gateway rejected", "gateway_failed", 502, 1),
                ("gateway timed out", "gateway_timeout", 504, 0),
                ("broken response", "model_plan_invalid", 502, 1),
                ("free text", "model_plan_invalid", 502, 1),
            ]:
                fault = failure_type
                await failure("request", rank, {"rank": 1}, code, status, gateway_ids=ids)
            fault = "control"
            await failure(
                "highest yesterday", rank, {"rank": 1}, "control_unavailable", 503, tool_calls=1
            )
            fault = "mcp"
            await failure(
                "highest yesterday", rank, {"rank": 1}, "mcp_tool_failed", 502, tool_calls=1
            )
            fault = "directory"
            await failure(
                "highest yesterday", rank, {"rank": 1}, "control_unavailable", 503, gateway_ids=0
            )
            fault = None
            with patch.object(copilot, "memory_store", side_effect=OSError("private upstream")):
                await failure(
                    "highest yesterday", rank, {"rank": 1}, "memory_unavailable", 503, gateway_ids=0
                )

            named_uuid = await ask(
                "How much budget does " + team.upper() + " have remaining?",
                budget,
                {"team_id": "Support"},
            )
            assert named_uuid["tools"][0]["arguments"]["team_id"] == team
            assert team not in planned[-1] and team.upper() not in planned[-1]
            summary_result = await ask(
                "Show Support monthly usage", budget, {"team_id": "Support", "focus": "summary"}
            )
            assert len(summary_result["gateway_request_ids"]) == 1
            summary_metrics = await ask(
                "Show the overall dashboard figures",
                metrics,
                {"team_id": all_teams, "focus": "summary"},
            )
            assert len(summary_metrics["gateway_request_ids"]) == 1
            assert "5.00%" in summary_metrics["answer"] and "Requests:" in summary_metrics["answer"]
            assert "12.34" in summary_result["answer"]
            overall = await ask(
                "What is the overall platform cache hit rate?",
                metrics,
                {"team_id": all_teams, "focus": "cache_hit_rate"},
            )
            assert "team_id" not in overall["tools"][0]["arguments"]
            assert overall["tools"][0]["arguments"]["period"] == "last_24h"
            assert "0.00%" in overall["answer"]
            request_id = "abcdef" * 5 + "ab"
            trace = await ask(
                "Inspect " + request_id, "get_request_trace", {"request_id": request_id}
            )
            assert len(trace["gateway_request_ids"]) == 1
            assert request_id in trace["answer"] and "HTTP status: 200" in trace["answer"]
            assert (await ask("How much budget does that team have remaining?"))[
                "answer"
            ] == copilot.CLARIFY
            assert (await ask("Remind me of the name", "recall_context", {"field": "team"}))[
                "answer"
            ] == copilot.CLARIFY
            named = await ask(
                "How much budget does Support have remaining?", budget, {"team_id": "Support"}
            )
            assert named["tools"][0]["arguments"]["team_id"] == team
            fresh = await ask(
                "How much money can it spend?",
                budget,
                {"team_id": current},
                conversation=str(uuid4()),
            )
            assert fresh["answer"] == copilot.CLARIFY and not fresh["tools"]
            await ask("highest yesterday", rank, {"rank": 1})
            assert (await client.request("DELETE", url, json={"conversation_id": cid})).is_success
            assert (await ask("tell me the team name again", "recall_context", {"field": "team"}))[
                "answer"
            ] == copilot.CLARIFY
            assert recent[-1] == []
            await ask("highest yesterday", rank, {"rank": 1})
            # Simulate Redis expiry separately from the clear endpoint.
            for k in list(store.data):
                if not k.endswith(":turn"):
                    await store.delete(k)
            assert (await ask("How much money is left?", budget, {"team_id": current}))[
                "answer"
            ] == copilot.CLARIFY
    directory = [{"id": team, "name": "Support"}, {"id": other, "name": "Other"}]
    aliases = copilot.TeamAliases(directory)
    context = {"team_id": team, "arguments": {"team_id": team}}
    assert team not in str(aliases.mask({"history": [context]}))
    stale = {"team_id": other, "team_name": "Other", "arguments": {"team_id": other}}
    assert other not in str(copilot.TeamAliases(directory[:1]).recent([stale]))
    assert (
        copilot.recall_context("Who were we discussing?", {"field": "team"}, [stale], directory[:1])
        == copilot.CLARIFY
    )
    assert (
        copilot.resolve_plan(
            "How much can it spend?",
            [stale],
            directory[:1],
            copilot.TeamAliases(directory[:1]),
            budget,
            {"team_id": current},
        )[0]
        == copilot.CLARIFY
    )
    for label in ("Platform Copilot", "Production Platform Copilot"):
        assert copilot.display_team(label) == f"{label} (internal service)"
    rank_facts = {
        "teams": [{"team_id": team, "team_name": "Platform Copilot", "confirmed_inr": "3.00"}],
        "unconfirmed_attempts": 1,
    }
    rank_answer = copilot.formatted_answer(rank, {}, rank_facts, None, rank=1)
    assert "Platform Copilot (internal service): ₹3.00" in rank_answer
    assert copilot.display_team("Support") == "Support"
    assert (
        copilot.resolve_plan(
            "What is the budget for Support and Other?",
            [],
            directory,
            aliases,
            budget,
            {"team_id": aliases.to_alias[team]},
        )[0]
        == copilot.CLARIFY
    )
    assert copilot.resolve_plan(
        "Inspect request trace " + "a" * 32,
        [],
        directory,
        aliases,
        "get_request_trace",
        {"request_id": "b" * 32},
    )[0] == ("Please provide one valid gateway request ID.")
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
