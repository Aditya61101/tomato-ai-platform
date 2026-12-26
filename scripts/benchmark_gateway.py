"""Run the gateway benchmark from its isolated Compose driver container."""

import argparse
import asyncio
import json
import os
import platform
import ssl
import sys
from collections import Counter
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from decimal import Decimal
from time import monotonic_ns
from uuid import uuid4

import asyncpg
import httpx

from benchmarks.clock import require_shared_clock
from benchmarks.protocol import SYNTHETIC_EMAIL, UPSTREAM_KEY, USAGE, fragments

GATEWAY = "http://gateway:8000"
MOCK = "https://mock:8443"
CONTROL = "http://control:8000"
PRIMARY = "bench-primary"
SECONDARY = "bench-secondary"
COST = (Decimal("2.50") * 41 + Decimal("15.00") * 17) * 85 / 1_000_000
SQL_TIMEOUT = 5
CLIENT_MAX_CONNECTIONS = 60
MARKER_LETTERS = str.maketrans("0123456789", "ghijklmnop")


@dataclass
class Stream:
    marker: str
    start: int
    first: int | None = None
    done: int | None = None
    end: int = 0
    status: int | None = None
    request_id: str | None = None
    model: str | None = None
    contents: list[str] = field(default_factory=list)
    error: str | None = None
    problems: set[str] = field(default_factory=set)


def expect(condition, errors, label):
    if not condition:
        errors[label] += 1


async def stream(client, key=None, mode="ok"):
    marker = f"bench-{mode}-{uuid4().hex[:16].translate(MARKER_LETTERS)}"
    direct = key is None
    model = SECONDARY if mode == "fallback" else PRIMARY
    prompt = f"Summarize the synthetic ticket {marker}."
    if not direct:
        prompt += f" Contact {SYNTHETIC_EMAIL}."
    payload = {
        "model": PRIMARY if direct else "auto",
        "messages": [{"role": "user", "content": prompt}],
        "stream": True,
        "stream_options": {"include_usage": True},
        "max_tokens": 32,
    }
    headers = (
        {"api-key": UPSTREAM_KEY}
        if direct
        else {"Authorization": f"Bearer {key}", "X-Tomato-Cache": "bypass"}
    )
    url = f"{MOCK}/azure/chat/completions" if direct else f"{GATEWAY}/v1/chat/completions"
    result = Stream(marker, monotonic_ns())
    usage, finish, done = [], [], 0
    line_data = None
    try:
        async with (
            asyncio.timeout(30),
            client.stream("POST", url, headers=headers, json=payload) as r,
        ):
            result.status = r.status_code
            result.request_id = r.headers.get("x-request-id")
            if r.status_code != 200:
                result.problems.add("http_error")
                return result
            if r.headers.get("content-type", "").split(";")[0] != "text/event-stream":
                result.problems.add("malformed")
                return result
            async for line in r.aiter_lines():
                if line:
                    if line_data is not None or not line.startswith("data: "):
                        result.problems.add("malformed")
                    line_data = line.removeprefix("data: ")
                    continue
                if line_data is None:
                    continue
                data, line_data = line_data, None
                if done:
                    result.problems.add("event_after_done")
                if data == "[DONE]":
                    done += 1
                    result.done = result.done or monotonic_ns()
                    continue
                frame = json.loads(data)
                if "error" in frame:
                    result.error = frame["error"]["code"]
                    continue
                result.model = frame["model"]
                if result.model != model:
                    result.problems.add("wrong_model")
                for choice in frame["choices"]:
                    if content := choice["delta"].get("content"):
                        result.first = result.first or monotonic_ns()
                        result.contents.append(content)
                        if mode == "cancel":
                            return result
                    if choice["finish_reason"]:
                        finish.append(choice["finish_reason"])
                if frame.get("usage"):
                    usage.append(frame["usage"])
            if line_data is not None:
                result.problems.add("malformed")
            if not result.contents or result.contents != fragments(marker):
                result.problems.add("wrong_content")
            if done != 1 or finish != ["stop"]:
                result.problems.add("truncated" if done == 0 else "invalid_terminal")
            if usage != [USAGE]:
                result.problems.add("bad_usage")
            if result.error:
                result.problems.add("sse_error")
    except (TimeoutError, httpx.TimeoutException):
        result.problems.add("timeout")
    except httpx.HTTPError:
        result.problems.add("transport_error")
    except (ValueError, KeyError, TypeError, AttributeError):
        result.problems.add("malformed")
    finally:
        result.end = monotonic_ns()
    return result


async def closed_loop(client, count, concurrency, keys, *, mode="ok"):
    rows = []
    indices = iter(range(count))
    started = monotonic_ns()

    async def worker():
        for index in indices:
            rows.append(await stream(client, keys[index % len(keys)], mode))

    async with asyncio.TaskGroup() as group:
        for _ in range(concurrency):
            group.create_task(worker())
    return rows, (monotonic_ns() - started) / 1e9


async def staggered(client, count, keys, *, interval_ms, mode="sustain"):
    """Schedule independent arrivals; never hide overload behind a worker semaphore."""
    rows, lateness_ms = [], []
    loop = asyncio.get_running_loop()
    schedule_start = loop.time()
    started = monotonic_ns()

    async def request(index):
        deadline = schedule_start + index * interval_ms / 1000
        await asyncio.sleep(max(0.0, deadline - loop.time()))
        lateness_ms.append(max(0.0, loop.time() - deadline) * 1000)
        rows.append(await stream(client, keys[index % len(keys)], mode))

    async with asyncio.TaskGroup() as group:
        for index in range(count):
            group.create_task(request(index))
    return (
        rows,
        (monotonic_ns() - started) / 1e9,
        {
            "arrival_interval_ms": interval_ms,
            "scheduled_requests_per_second": 1000 / interval_ms,
            "schedule_lateness_ms": percentiles(lateness_ms),
            "scheduled_requests": count,
            "hard_concurrency_cap": None,
            "http_client_max_connections": CLIENT_MAX_CONNECTIONS,
        },
    )


def percentiles(values):
    ordered = sorted(values)
    if not ordered:
        return None
    results = {}
    for percentile in (50, 95, 99):
        index = (len(ordered) - 1) * percentile / 100
        low = int(index)
        value = ordered[low] + (ordered[min(low + 1, len(ordered) - 1)] - ordered[low]) * (
            index - low
        )
        results[f"p{percentile}"] = round(value, 3)
    return results


def peak(intervals):
    events = sorted(
        (time, step)
        for start, end in intervals
        if end > start
        for time, step in ((start, 1), (end, -1))
    )
    current = maximum = 0
    for _, delta in events:
        current += delta
        maximum = max(maximum, current)
    return maximum


def metrics(label, rows, duration, concurrency, mock, gateway):
    problems = Counter(problem for row in rows for problem in row.problems)
    successful = [row for row in rows if not row.problems]
    client_intervals = [(row.first, row.done) for row in successful]
    provider_intervals = []
    upstream_peers = []
    values = {}
    invalid = Counter()
    for row in successful:
        spans = mock["spans"]
        upstream = spans.get(f"{row.marker}:{PRIMARY}")
        observed = gateway["spans"].get(row.request_id) if gateway else None
        sample = {
            "client_eof": row.end - row.start,
            "client_ttft": row.first - row.start,
            "client_done": row.done - row.start,
        }
        if not upstream or len(upstream["contents"]) != 3 or not upstream["done"]:
            invalid["missing_mock_span"] += 1
        else:
            provider_intervals.append((upstream["contents"][0], upstream["done"]))
            if upstream.get("peer"):
                upstream_peers.append(tuple(upstream["peer"]))
            upstream_ttft = upstream["contents"][0] - upstream["start"]
            upstream_total = upstream["done"] - upstream["start"]
            sample |= {"provider_ttft": upstream_ttft, "provider_done": upstream_total}
            if gateway and (not observed or len(observed["contents"]) != 3 or not observed["done"]):
                invalid["missing_gateway_span"] += 1
            elif observed:
                sample |= {
                    "gateway_pre_provider": upstream["start"] - observed["start"],
                    "gateway_added_ttft": observed["contents"][0]
                    - observed["start"]
                    - upstream_ttft,
                    "gateway_added_done": observed["done"] - observed["start"] - upstream_total,
                    "gateway_post_provider": observed["done"] - upstream["done"],
                }
                forwarding = [
                    sent - received
                    for sent, received in zip(
                        observed["contents"], upstream["contents"], strict=True
                    )
                ]
                if min(forwarding) < 0:
                    invalid["negative_chunk_forwarding"] += 1
                else:
                    values.setdefault("chunk_forwarding", []).extend(
                        delay / 1e6 for delay in forwarding
                    )
        for name, nanos in sample.items():
            if nanos < 0:
                invalid[f"negative_{name}"] += 1
            else:
                values.setdefault(name, []).append(nanos / 1e6)
    return {
        "scenario": label,
        "requests": len(rows),
        "successful": len(successful),
        "configured_concurrency": concurrency,
        "seconds": round(duration, 3),
        "completion_rate": len(successful) / len(rows),
        "http_error_rate": problems["http_error"] / len(rows),
        "http_status_counts": Counter(str(row.status or "no_response") for row in rows),
        "successful_requests_per_second": round(len(successful) / duration, 2),
        "peak_client_in_flight": peak([(row.start, row.end) for row in rows]),
        "peak_client_streams": peak(client_intervals),
        "mean_client_streams": round(
            sum(end - start for start, end in client_intervals) / 1e9 / duration, 2
        ),
        "peak_mock_streams": peak(provider_intervals),
        # Distinct successful upstream HTTP connections seen in this scenario.
        # ASGI peer addresses cannot count failed TLS handshakes or distinguish
        # a newly opened socket from reuse of a socket from the previous stage.
        "upstream_connection_observations": len(upstream_peers),
        "upstream_distinct_connections": (
            len(set(upstream_peers))
            if upstream_peers and len(upstream_peers) == len(successful)
            else None
        ),
        "problems": problems,
        "invalid_timings": invalid,
        "samples_per_metric": {name: len(samples) for name, samples in values.items()},
        "milliseconds": {name: percentiles(samples) for name, samples in values.items()},
    }


async def request_json(client, method, url, **kwargs):
    response = await client.request(method, url, **kwargs)
    response.raise_for_status()
    return response.json()


async def create_teams(client, count):
    headers = {"Authorization": f"Bearer {os.environ['ADMIN_TOKEN']}"}
    teams, keys = [], []
    for _ in range(count):
        team = await request_json(
            client,
            "POST",
            f"{CONTROL}/admin/teams",
            headers=headers,
            json={
                "name": f"Benchmark {uuid4().hex[:8]}",
                "default_routing_policy": "best_quality",
                "budget_tokens": 10_000_000,
                "budget_inr": "10000",
                "blocked_topics": ["prohibited synthetic test topic"],
            },
        )
        key = await request_json(
            client,
            "POST",
            f"{CONTROL}/admin/teams/{team['id']}/keys",
            headers=headers,
            json={"name": "Synthetic workload", "rpm": 30_000},
        )
        teams.append(team["id"])
        keys.append(key["api_key"])
    return teams, keys


async def trace_records(connection, ids):
    deadline = asyncio.get_running_loop().time() + 30
    while True:
        records = await connection.fetch(
            """SELECT request_id, route, provider, fallback, error_code, http_status, attempt_count,
                      details->>'cache_status' AS cache_status,
                      (details->>'redaction_count')::integer AS redactions
                 FROM traces WHERE request_id = ANY($1)""",
            ids,
            timeout=SQL_TIMEOUT,
        )
        if len(records) >= len(ids) or asyncio.get_running_loop().time() >= deadline:
            return {row["request_id"]: row for row in records}
        await asyncio.sleep(0.25)


@asynccontextmanager
async def server_pressure(connection, enabled):
    pressure = Counter()
    if not enabled:
        yield pressure
        return
    stop = asyncio.Event()

    async def collect():
        while not stop.is_set():
            rows = await connection.fetch(
                """SELECT coalesce(wait_event_type || '/' || wait_event, 'runnable') AS wait,
                          CASE
                            WHEN query LIKE 'SELECT teams.%FOR UPDATE%' THEN 'team_lock'
                            WHEN query LIKE 'SELECT usage_reservations.%FOR UPDATE%'
                              THEN 'reservation_lock'
                            ELSE 'other'
                          END AS operation, count(*) AS backends
                     FROM pg_stat_activity
                    WHERE datname = current_database() AND backend_type = 'client backend'
                      AND state = 'active' AND pid <> pg_backend_pid()
                    GROUP BY 1, 2""",
                timeout=SQL_TIMEOUT,
            )
            pressure["samples"] += 1
            for row in rows:
                pressure[f"{row['operation']}:{row['wait']}"] += row["backends"]
            try:
                async with asyncio.timeout(0.05):
                    await stop.wait()
            except TimeoutError:
                pass

    async with asyncio.TaskGroup() as tasks:
        tasks.create_task(collect())
        try:
            yield pressure
        finally:
            stop.set()


async def verify(connection, rows, teams):
    errors = Counter()
    ids = [row.request_id for row in rows if row.request_id]
    expect(len(ids) == len(rows) == len(set(ids)), errors, "missing_or_duplicate_ids")
    traces = await trace_records(connection, sorted(set(ids)))
    expect(len(traces) == len(rows), errors, "incomplete_trace_delivery")
    attempts = await connection.fetch(
        """SELECT r.request_id, r.state AS reservation_state, r.route, r.operation_kind,
                  l.state AS ledger_state, l.prompt_tokens, l.completion_tokens, l.total_tokens,
                  l.charge_inr
             FROM usage_reservations r LEFT JOIN usage_ledger l ON r.id = l.reservation_id
            WHERE r.team_id = ANY($1::uuid[])""",
        teams,
        timeout=SQL_TIMEOUT,
    )
    expect(
        Counter(row["request_id"] for row in attempts) == Counter(ids),
        errors,
        "attempt_cardinality",
    )
    confirmed_charge = Decimal(0)
    for row in attempts:
        expect(
            row["reservation_state"] == row["ledger_state"] == "confirmed", errors, "financial_hold"
        )
        expect(
            all(row[field] == usage for field, usage in USAGE.items()),
            errors,
            "ledger_token_mismatch",
        )
        expect(row["charge_inr"] == COST, errors, "ledger_charge_mismatch")
        expect(
            row["route"] == "primary" and row["operation_kind"] == "generation",
            errors,
            "extra_route",
        )
        confirmed_charge += row["charge_inr"] or Decimal(0)
    for row in traces.values():
        expect(row["http_status"] == 200 and row["error_code"] is None, errors, "trace_error")
        expect(row["error_code"] != "client_cancelled", errors, "false_client_cancellation")
        expect(
            row["route"] == "primary"
            and row["provider"] == "azure_openai"
            and not row["fallback"]
            and row["attempt_count"] == 1,
            errors,
            "unexpected_fallback",
        )
        expect(
            row["cache_status"] == "bypass" and row["redactions"] == 1, errors, "cache_or_guardrail"
        )
    balances = await connection.fetchrow(
        """SELECT sum(confirmed_tokens) AS tokens, sum(confirmed_inr) AS inr,
                  sum(reserved_tokens + unconfirmed_tokens + unpriced_attempts) AS token_holds,
                  sum(reserved_inr + unconfirmed_inr) AS inr_holds
             FROM team_usage_windows WHERE team_id = ANY($1::uuid[])""",
        teams,
        timeout=SQL_TIMEOUT,
    )
    expect(balances["tokens"] == USAGE["total_tokens"] * len(rows), errors, "aggregate_tokens")
    expect(balances["inr"] == COST * len(rows), errors, "aggregate_charge")
    expect(balances["inr_holds"] == balances["token_holds"] == 0, errors, "aggregate_holds")
    return {
        "requests_including_warmup": len(rows),
        "traces": len(traces),
        "ledger_attempts": len(attempts),
        "confirmed_inr": str(confirmed_charge),
        "confirmed_tokens": int(balances["tokens"]) if balances["tokens"] is not None else None,
        "errors": errors,
    }


async def resilience(client, connection):
    _, keys = await create_teams(client, 1)
    fallback, cut, cancelled = [
        await stream(client, keys[0], mode) for mode in ("fallback", "cut", "cancel")
    ]
    ids = [r.request_id for r in (fallback, cut, cancelled) if r.request_id]
    traces = await trace_records(connection, ids)
    errors = Counter()
    f, t, c = [traces.get(r.request_id) for r in (fallback, cut, cancelled)]
    expect(
        not fallback.problems
        and f
        and f["fallback"]
        and f["attempt_count"] == 2
        and f["provider"] == "gemini",
        errors,
        "fallback",
    )
    expect(
        cut.contents == fragments(cut.marker)[:1]
        and not cut.done
        and cut.error == "provider_protocol_error"
        and t
        and not t["fallback"]
        and t["attempt_count"] == 1,
        errors,
        "midstream_interruption",
    )
    expect(
        cancelled.first
        and not cancelled.done
        and c
        and c["error_code"] == "client_cancelled"
        and not c["fallback"]
        and c["attempt_count"] == 1,
        errors,
        "client_cancellation",
    )
    attempts = await connection.fetch(
        """SELECT r.request_id, r.attempt, r.state, l.charge_inr FROM usage_reservations r
             JOIN usage_ledger l ON r.id = l.reservation_id
            WHERE r.request_id = ANY($1) ORDER BY r.attempt""",
        ids,
        timeout=SQL_TIMEOUT,
    )
    states = {
        name: [row["state"] for row in attempts if row["request_id"] == result.request_id]
        for name, result in (("fallback", fallback), ("cut", cut), ("cancel", cancelled))
    }
    expect(
        states
        == {
            "fallback": ["unconfirmed", "confirmed"],
            "cut": ["unconfirmed"],
            "cancel": ["unconfirmed"],
        },
        errors,
        "resilience_ledger_states",
    )
    expect(
        [row["charge_inr"] for row in attempts if row["state"] == "confirmed"] == [COST / 10],
        errors,
        "fallback_charge",
    )
    return {"ledger_states": states, "correlated_traces": len(traces), "errors": errors}


async def run(args):
    context = ssl.create_default_context(cafile="/tls/cert.pem")
    dsn = os.environ["DATABASE_URL"].replace("postgresql+asyncpg://", "postgresql://", 1)
    db = await asyncpg.connect(dsn, timeout=SQL_TIMEOUT, command_timeout=SQL_TIMEOUT)
    try:
        async with httpx.AsyncClient(
            verify=context,
            trust_env=False,
            timeout=httpx.Timeout(15, connect=5),
            limits=httpx.Limits(
                max_connections=CLIENT_MAX_CONNECTIONS, max_keepalive_connections=55
            ),
        ) as client:
            if await db.fetchval("SELECT current_database()") != "tomato_benchmark":
                raise RuntimeError("Expected isolated tomato_benchmark database.")
            pg_version = await db.fetchval("SHOW server_version")
            pgvector_version = await db.fetchval(
                "SELECT extversion FROM pg_extension WHERE extname='vector'"
            )
            clock_at_start = require_shared_clock(
                await request_json(client, "GET", f"{MOCK}/__benchmark"),
                await request_json(client, "GET", f"{GATEWAY}/__benchmark"),
            )
            teams, keys = await create_teams(client, args.teams)
            direct_warmup, _ = await closed_loop(client, 50, 10, [None])
            all_rows, _ = await closed_loop(client, 50, 10, keys)
            warmup_issues = Counter(
                f"{label}:{row.status}:{problem}"
                for label, rows in (("direct", direct_warmup), ("gateway", all_rows))
                for row in rows
                for problem in row.problems
            )
            if warmup_issues:
                print(f"Warm-up issues: {warmup_issues}", file=sys.stderr)
            scenarios = []
            for trial in range(1, args.trials + 1):
                stages = [("direct-50", 50, 100, [None])]
                if not args.sustained_only:
                    stages += [(f"gateway-{c}", c, max(25, 2 * c), keys) for c in (1, 10, 25, 50)]
                stages += [("sustained-50", 50, args.sustained, keys)]
                for label, concurrency, count, workload in stages:
                    mode = "sustain" if label == "sustained-50" else "ok"
                    paced = mode == "sustain" and args.arrival_pattern == "staggered"
                    arrival = None
                    async with server_pressure(
                        db, args.sample_db and mode == "sustain"
                    ) as pressure:
                        if paced:
                            rows, duration, arrival = await staggered(
                                client, count, workload, interval_ms=args.arrival_interval_ms
                            )
                            label = "staggered-50"
                        else:
                            rows, duration = await closed_loop(
                                client, count, concurrency, workload, mode=mode
                            )
                    mock = await request_json(client, "GET", f"{MOCK}/__benchmark")
                    gateway = None
                    if workload is keys:
                        all_rows.extend(rows)
                        await trace_records(
                            db, sorted({row.request_id for row in rows if row.request_id})
                        )
                        gateway = await request_json(client, "GET", f"{GATEWAY}/__benchmark")
                    clock = require_shared_clock(mock, gateway) if gateway else None
                    scenario = metrics(label, rows, duration, concurrency, mock, gateway)
                    scenario["load_pattern"] = "staggered" if paced else "closed-loop"
                    scenario["clock"] = clock
                    if paced:
                        # 50 is the nominal scenario target, not a configured cap.
                        scenario["target_open_streams"] = scenario["configured_concurrency"]
                        scenario["configured_concurrency"] = None
                        scenario["arrival"] = arrival
                    scenarios.append(scenario | {"trial": trial, "postgres_activity": pressure})
                    latency = scenario["milliseconds"].get("gateway_added_done", {})
                    print(
                        f"{label} trial {trial}: {scenario['successful']}/{count} complete, "
                        f"peak {scenario['peak_client_streams']} open SSE, "
                        f"gateway-added DONE p95 {latency.get('p95', 'n/a')} ms",
                        file=sys.stderr,
                    )
            integrity = await verify(db, all_rows, teams)
            state = await request_json(client, "GET", f"{GATEWAY}/__benchmark")
            integrity["gateway_pool_checked_out"] = state["pool_checked_out"]
            integrity["gateway_in_flight"] = state["in_flight"]
            integrity["mock_in_flight"] = (
                await request_json(client, "GET", f"{MOCK}/__benchmark")
            )["in_flight"]
            for name in ("gateway_pool_checked_out", "gateway_in_flight", "mock_in_flight"):
                expect(integrity[name] == 0, integrity["errors"], name)
            failed = any(s["problems"] or s["invalid_timings"] for s in scenarios)
            failed |= any(row.problems for row in direct_warmup + all_rows)
            resilience_report = await resilience(client, db) if args.resilience else None
            return {
                "environment": {
                    "platform": platform.platform(),
                    "python": platform.python_version(),
                    "postgresql": pg_version,
                    "pgvector": pgvector_version,
                    "clock_at_start": clock_at_start,
                    "provider_pool": state.get("provider_pool"),
                },
                "mock": {
                    "ttft_seconds": mock["ttft_delay"],
                    "inter_chunk_seconds": mock["chunk_delay"],
                    "sustained_inter_chunk_seconds": mock["sustained_chunk_delay"],
                    "usage": USAGE,
                },
                "sustained_arrival_pattern": args.arrival_pattern,
                "teams": len(teams),
                "rpm_per_key": 30_000,
                "direct_warmup_requests": len(direct_warmup),
                "gateway_warmup_requests": 50,
                "scenarios": scenarios,
                "integrity": integrity,
                "resilience": resilience_report,
            }, bool(
                failed or integrity["errors"] or (resilience_report and resilience_report["errors"])
            )
    finally:
        await db.close(timeout=SQL_TIMEOUT)


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trials", type=int, default=2)
    parser.add_argument(
        "--sustained", type=int, default=200, help="Requests per sustained 50-stream trial."
    )
    parser.add_argument("--sustained-only", action="store_true")
    parser.add_argument(
        "--teams", type=int, default=1, help="Diagnostic only. Default keeps one shared team."
    )
    parser.add_argument("--resilience", action="store_true")
    parser.add_argument(
        "--sample-db", action="store_true", help="Sample PostgreSQL waits during sustained load."
    )
    parser.add_argument(
        "--arrival-pattern",
        choices=("closed-loop", "staggered"),
        default="closed-loop",
        help="Arrival schedule for sustained trials only (warm-up and sweep stay closed-loop).",
    )
    parser.add_argument(
        "--arrival-interval-ms",
        type=float,
        default=120.0,
        help="Fixed interarrival interval in milliseconds for staggered trials.",
    )
    args = parser.parse_args(argv)
    if not (1 <= args.trials <= 5 and 50 <= args.sustained <= 1000 and 1 <= args.teams <= 10):
        parser.error("Require 1–5 trials, 50–1,000 sustained requests and 1–10 teams.")
    if not 1 <= args.arrival_interval_ms <= 1000:
        parser.error("Require a staggered arrival interval between 1 and 1,000 ms.")
    return args


def main():
    args = parse_args()
    report, failed = asyncio.run(run(args))
    print(json.dumps(report, indent=2))
    print(f"Normal-path integrity: {report['integrity']['errors'] or 'passed'}", file=sys.stderr)
    if report["resilience"]:
        print(f"Resilience: {report['resilience']['errors'] or 'passed'}", file=sys.stderr)
    raise SystemExit(1 if failed else 0)


if __name__ == "__main__":
    main()
