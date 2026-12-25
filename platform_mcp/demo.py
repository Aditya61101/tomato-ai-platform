"""Public, temporary access to one explicitly published synthetic team's data."""

import hashlib
import re
import secrets
from datetime import UTC, datetime, timedelta
from uuid import UUID

from copilot import memory_store
from starlette.responses import JSONResponse, Response

PREFIX = "/admin/mcp/demo/"
TTL = 1800
ID = r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}"
RESOURCE = re.compile(
    rf"teams/({ID})/(prompts(?:/{ID}/versions)?|datasets(?:/{ID}/snapshots(?:/[1-9][0-9]*/cases)?)?|evaluations(?:/{ID}/(?:comparison|results))?|usage)"
)
TRACE = re.compile("[0-9a-f]{32}")
NO_STORE = {"Cache-Control": "no-store"}
# Keep the original expiration even on concurrent requests.
LIMIT = """
local n=redis.call('incr',KEYS[1])
if n==1 then redis.call('expire',KEYS[1],60) end
return n
"""
ADMIT = """
if redis.call('exists',KEYS[1])==0 then return -1 end
if redis.call('hincrby',KEYS[1],'reads',1)>600 then return 0 end
if ARGV[1]=='chat' and redis.call('hincrby',KEYS[1],'turns',1)>10 then return 0 end
return 1
"""


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def publish(row, fields):
    return {k: row[k] for k in fields.split() if k in row}


def scoped_reader(fetch, team):
    """Enforce scope for direct views, MCP calls and model-selected arguments."""
    team = str(UUID(team))

    async def read(path, **params):
        if params.get("team_id", team) != team:
            raise ValueError("Unknown team")
        if path == "teams":
            rows = await fetch(path)
            return [
                publish(t, "id name active budget_tokens budget_inr default_routing_policy")
                for t in rows
                if t["id"] == team and t["active"]
            ]
        if path in ("metrics", "traces") or (
            path.startswith("traces/") and TRACE.fullmatch(path[7:])
        ):
            params["team_id"] = team
            data = await fetch(path, **params)
            if path == "metrics":
                rows = data["teams"]
            elif path == "traces":
                rows = data["items"]
            else:
                rows = [data]
            if any(row["team_id"] != team for row in rows):
                raise ValueError("Unexpected scope")
            if path == "metrics":
                money = (
                    "confirmed_inr accounting_attempts unconfirmed_attempts "
                    "unpriced_confirmed_attempts"
                )
                return {
                    **publish(
                        data,
                        money + " start end requests p50_ms p95_ms errors error_rate "
                        "cache_hit_rate fallback_rate hits fallbacks next_offset",
                    ),
                    "teams": [publish(r, "team_id requests confirmed_inr") for r in rows],
                    "providers": [
                        publish(r, money + " provider embedding_inr generation_inr")
                        for r in data["providers"]
                    ],
                }
            public = []
            for row in rows:
                trace = publish(
                    row,
                    "request_id team_id occurred_at provider route policy stream http_status "
                    "error_code latency_ms cache_hit cache_status fallback attempt_count",
                )
                trace["attempts"] = [
                    publish(
                        a,
                        "provider route attempt operation_kind outcome failure "
                        "actual_tokens charge_inr latency_ms fallback",
                    )
                    for a in row.get("attempts", [])
                ]
                public.append(trace)
            if path == "traces":
                return {"items": public, "next_offset": data["next_offset"]}
            return public[0]
        match = RESOURCE.fullmatch(path)
        if not match or match[1] != team:
            raise ValueError("Unknown resource")
        data = await fetch(path, **params)
        kind = match[2]
        if kind == "usage":
            if data["team_id"] != team:
                raise ValueError("Unexpected scope")
            return data
        # Publish only display fields. Omit key IDs, raw answers and run internals.
        if kind.endswith("/comparison"):
            return [
                publish(
                    r,
                    "model prompt_version correct expected end_to_end_accuracy "
                    "p95_latency_ms confirmed_inr",
                )
                for r in data
            ]
        fields = "id identifier name production_version"
        if kind.endswith("/versions"):
            fields = "id version messages variables"
        elif kind.endswith("/snapshots"):
            fields = "id version case_count"
        elif kind.endswith("/cases"):
            fields = "identifier variables expected evaluator_type evaluator_config"
        elif kind.endswith("/results"):
            fields = (
                "case_identifier prompt_version model status correct "
                "score_reason failure request_id"
            )
        elif kind == "evaluations":
            fields = "id team_id status created_at progress"
        items = []
        for row in data["items"]:
            if row.get("team_id", team) != team:
                raise ValueError("Unexpected scope")
            item = publish(row, fields)
            if kind == "evaluations":
                item["spec"] = publish(row["spec"], "models versions")
            items.append(item)
        return {"items": items, "next_offset": data["next_offset"]}

    return read


async def authorize(request, path, team):
    root = "tomato:judge:v1:" + team + ":"
    async with memory_store() as db:
        if path == "session" and request.method == "POST":
            ip = request.headers.get("x-tomato-client-ip", "local")
            for key, cap in (("ip:" + digest(ip), 6), ("global", 30)):
                if await db.eval(LIMIT, 1, root + key) > cap:
                    return Response(status_code=429)
            token = "judge_" + secrets.token_hex(32)
            key = root + digest(token)
            async with db.pipeline(transaction=True) as pipe:
                pipe.hset(key, "reads", 0)
                pipe.expire(key, TTL)
                await pipe.execute()
            return JSONResponse({"token": token, "expires_in": TTL}, headers=NO_STORE)
        values = request.headers.getlist("authorization")
        if len(values) != 1 or not re.fullmatch("Bearer judge_[0-9a-f]{64}", values[0]):
            return Response(status_code=401)
        key = root + digest(values[0][7:])
        if path == "session" and request.method == "DELETE":
            await db.delete(key)
            return Response(status_code=204)
        chat = path == "mcp/chat" and request.method == "POST"
        result = await db.eval(ADMIT, 1, key, "chat" if chat else "read")
        if result != 1:
            return Response(status_code=401 if result == -1 else 429)
        request.state.memory_scope = key
    return None


async def handle(request, team, read, explore):
    path = request.url.path[len(PREFIX) :]
    if request.headers.get("sec-fetch-site") == "cross-site":
        return Response(status_code=403)
    try:
        denied = await authorize(request, path, team)
    except Exception:
        return Response(status_code=503)
    if denied is not None:
        return denied
    if (path == "mcp/explorer" and request.method in ("GET", "POST")) or (
        path == "mcp/chat" and request.method in ("POST", "DELETE")
    ):
        return await explore(request)
    if request.method != "GET" or path.endswith("/usage"):
        return Response(status_code=403)
    params = request.query_params
    if len(params.multi_items()) != len(params) or set(params) - {"limit", "offset", "team_id"}:
        return Response(status_code=400)
    for field, bound in (("limit", 100), ("offset", 10000)):
        if field in params and (
            not re.fullmatch("[0-9]{1,5}", params[field]) or int(params[field]) > bound
        ):
            return Response(status_code=400)
    try:
        query = dict(params)
        if path in ("metrics", "traces"):
            query["start"] = (datetime.now(UTC) - timedelta(days=30)).isoformat()
        data = await read(path, **query)
        return JSONResponse(data, headers=NO_STORE)
    except (KeyError, TypeError, ValueError):
        return Response(status_code=404)
