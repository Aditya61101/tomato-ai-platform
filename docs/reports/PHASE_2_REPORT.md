# Phase 2 implementation report

Phase 2 adds distributed per-key RPM limits, independent team token and INR budgets, a durable provider-attempt ledger, and asynchronous request tracing. It delivers M3's enforcement and accounting and the backend portion of M7. The control plane exposes the usage and observability data for a future dashboard. The work is on `feature/phase-2-accounting-observability`, based on the reviewed Phase 1 commit `d29a170`.

## Request lifecycle

1. The gateway authenticates the API key and reads its team, policy and RPM. It validates the chat request and applies baseline redaction before admission.
2. Redis admits the logical request once. The existing router ranks compatible candidates, checks the breaker and excludes request-scoped chaos targets. Each eligible candidate must commit its own PostgreSQL reservation and dispatch marker before the upstream call begins.
3. The gateway finalizes the attempt's accounting before returning a completion or deciding whether to retry. An unaffordable candidate can be skipped in favor of a compatible affordable candidate. A settlement failure halts routing and returns a sanitized error. A committed SSE stream ends on its selected provider with an error event and EOF, omitting `[DONE]`.
4. At request completion, the gateway enqueues metadata locally. A background publisher sends it to Redis Streams. A separate worker persists traces and runs expired-reservation recovery on an independent schedule.

## Database and migrations

Revision `0002_accounting_observability` adds five tables. The upgrade preserves existing team and key records. Downgrading to `0001_foundation` removes Phase 2 accounting and trace data, so the migration round trip used disposable databases.

| Table | Purpose |
| --- | --- |
| `team_usage_windows` | One row per team and UTC calendar month, with confirmed spend, active reservations, unconfirmed holds and a count of unresolved unpriced attempts. |
| `usage_reservations` | A unique request and attempt number, team and key, deployment, estimated prompt tokens, output limit, lease, state, original month and the price and FX snapshot. |
| `usage_ledger` | One settlement row per reservation. Stores actual prompt, completion and total counts, known INR charge, outcome and reconciliation evidence. The reservation FK preserves the price snapshot. |
| `traces` | One row per logical request ID, with authenticated identity, route, policy, timing, outcome and usage summary. |
| `trace_attempts` | One metadata row per trace and attempt number. |

The schema includes unique attempt identities, foreign keys, state and nonnegative-value constraints, and team/window, time and expiry indexes. See the [data model](../DATA_MODEL.md#phase-2-persistence) and [Alembic revision](../../migrations/versions/0002_accounting_observability_accounting_and_observability.py).

## Distributed RPM

An atomic Redis Lua operation uses server time to remove admissions at least 60 seconds old, count the remaining entries and add the logical request ID if capacity exists. Sorted sets are scoped by immutable key UUID and expire after 60 seconds of inactivity. Rejected calls add no entry. `Retry-After` measures when enough admissions will expire under the key's current RPM. Admin changes apply on the next authenticated request. A Redis admission failure returns `rate_limit_unavailable` (503) before generation. Budget rejections can consume a successful RPM admission. [Redis EVAL reference](https://redis.io/docs/latest/commands/eval/)

## Budget reservation and settlement

- **Admission.** Each attempt locks the team row for a short transaction and tests confirmed use, active reservations and unconfirmed holds against both configured limits. `null` means unlimited and zero means zero allowance. PostgreSQL `clock_timestamp()` determines the UTC calendar month. The reservation keeps that month through expiry, late settlement and reconciliation. Provider I/O and client streaming run outside the transaction. [PostgreSQL locking](https://www.postgresql.org/docs/current/explicit-locking.html) · [PostgreSQL time functions](https://www.postgresql.org/docs/current/functions-datetime.html)
- **Estimate and pricing.** The input estimate uses serialized UTF-8 byte length plus fixed per-message and envelope overhead. It can diverge from deployment tokenization or provider-added context. The gateway enforces the requested output limit or `DEFAULT_OUTPUT_TOKENS` (512 by default), subject to the configured cap and the route's native token parameter. Configure both deployment prices per million tokens in `PROVIDER_ROUTES`, choose `price_currency`, and set `USD_TO_INR` for USD pricing. Missing prices or two zero placeholders make a route unavailable for an INR-budgeted team. An unresolved unpriced attempt also prevents admitting a new INR charge in that window.
- **Confirmed and released.** Successful and failed attempts with reported usage preserve all three counts as received. The token budget uses the provider's total. The INR charge uses `((prompt_tokens × input_price) + (completion_tokens × output_price)) × fx_to_inr / 1,000,000`, using `Decimal` and the saved snapshot. Settlement replaces the reservation with actual usage and charges, frees unused capacity and preserves overruns. Definitely undispatched or nonbillable attempts release the hold.
- **Unconfirmed.** Potentially billable attempts without conclusive usage retain the estimated capacity separately from confirmed spend. Missing actual values are null. An interrupted stream with only an interim usage sample retains a hold. Expiry releases undispatched reservations and quarantines potentially dispatched attempts. The dispatch marker is conservative if a process stops between recording dispatch and sending upstream.
- **Recovery.** The trace worker periodically scans expired reservations, independent of its Redis consumer. The admin API can resolve an unconfirmed hold using authoritative usage or evidence of non-billability. Confirming an unpriced hold requires the authoritative INR charge along with usage. A confirmed attempt with a missing charge can be reconciled using `outcome: "confirmed"`, `charge_inr` and `evidence_ref`. That operation preserves actual token counts and applies the charge to the original window. A repeated identical resolution is idempotent. Conflicting repeats receive HTTP 409. Settlement storage failure leaves the durable reservation available for recovery.

## Trace pipeline

The request path uses a non-blocking in-process queue with a default capacity of 1,024. A single publisher retries each event up to three times with bounded timeouts and logs published, failed and dropped counts. The worker reads a Redis consumer group, claims abandoned pending entries with `XAUTOCLAIM`, inserts the request and its attempts in one transaction, and acknowledges after commit. Unique identities make redelivery idempotent. Malformed events and exhausted persistence retries go to a bounded dead-letter stream containing only the source entry ID and reason. [Redis XAUTOCLAIM reference](https://redis.io/docs/latest/commands/xautoclaim/)

The trace schema allowlists IDs, configured route and provider labels, timings, sanitized outcomes, usage evidence and the cache-hit field, which defaults to false. It excludes prompt and completion bodies, tool inputs and opaque metadata, credentials, upstream errors and arbitrary client model labels. Beyond attempt details, each trace includes a logical usage summary. Traffic metrics count each matching trace once. Phase 2 does not reconstruct historical traces. Abrupt exits, Redis outages, queue saturation and stream trimming can lose telemetry. Vendor spend and quota enforcement use PostgreSQL accounting independently of this pipeline.

## API contracts

The gateway retains the OpenAI-compatible error envelope. RPM exhaustion returns 429 with `rate_limit_exceeded` and `Retry-After`. Budget rejections return 429 with `token_budget_exceeded`, `inr_budget_exceeded` or `budget_pricing_unavailable`. Accounting storage failure returns `accounting_unavailable` as HTTP 503 before response commitment or as a sanitized SSE error after commitment. Evaluator paths, response shapes and chaos headers are unchanged.

| Control plane path | Data |
| --- | --- |
| `GET /admin/teams/{team_id}/usage` | Limits, confirmed usage, active reservations, unconfirmed holds, remaining capacity and paginated Accounting attempts for the chosen month. |
| `POST /admin/teams/{team_id}/usage/{reservation_id}/reconcile` | Evidence-backed resolution of an unconfirmed hold or a missing confirmed INR charge. |
| `GET /admin/traces` and `GET /admin/traces/{request_id}` | Paginated metadata with team/time filtering, or a single trace with its attempts and optional team scope. |
| `GET /admin/metrics` | Request and attempt counts, team and provider breakdowns, p50/p95 request latency, error/fallback/cache rates and ledger-based spend. Rates divide matching outcomes by all matching traces. Empty traffic yields null rates and percentiles. |

All admin calls require the existing bearer token. List endpoints allow up to 100 rows per page. Trace and metrics ranges default to 24 hours and accept up to 31 days. INR values are decimal strings. See the [API contracts](../API_CONTRACTS.md#control-plane).

## Phase 1 review findings

Complete upstream tool calls now validate IDs, types, function names and argument strings. Stream deltas validate the fields present, then use the provider adapter to normalize supported fragments. Malformed responses use the existing protocol error and SSE commitment policy. Opaque tool metadata remains bound to the originating team and deployment. Replay of that metadata cannot be redirected to a different provider.

Live tests now require positive provider-reported usage in non-streaming calls. They also require usage in streaming calls when a route declares `supports_stream_usage`. The operator's consolidated Phase 1 run passed Azure OpenAI, Gemini and both directions of chaos fallback. Direct OpenAI was skipped because it was unconfigured. The operator's later Phase 2 accounting verification is recorded below. [Phase 1 verification](PHASE_1_REPORT.md#verification)

## Operator live accounting verification

| Provider | Non-streaming | Streaming |
| --- | --- | --- |
| Azure OpenAI | Completed and provider-reported usage and the exact INR charge matched the durable ledger. | Received `[DONE]`. Provider-reported usage and the exact INR charge matched the durable ledger. |
| Gemini | Completed and provider-reported usage and the exact INR charge matched the durable ledger. | Received `[DONE]`. Provider-reported usage and the exact INR charge matched the durable ledger. |

The two live streams originally produced `client_cancelled` traces despite confirmed accounting and receipt of `[DONE]`, which inflated the four-request sample's error rate to 50%. A loopback HTTP test with mocked providers reproduced that behavior when Uvicorn's normal `http.disconnect` notification arrived while the final ASGI `send()` was still unwinding. The watcher previously treated that notification as an early disconnect. The gateway now lets the terminal write finish, and the trace records completion after ASGI accepts the final body. An early disconnect still cancels the active stream, a failed terminal write marks cancellation, and a known provider error retains its classification. The request trace is enqueued once. ASGI acceptance is the application-visible delivery boundary. [ASGI response body and disconnect events](https://asgi.readthedocs.io/en/latest/specs/www.html#disconnect-receive-event)

The repair was verified using mocked providers. The live results above are operator evidence from before the repair. The historic trace rows still reflect the earlier bug.

### Operator post-fix streaming check

The operator verified Azure OpenAI and Gemini streams after the repair. Both returned HTTP 200 with no trace error code. The two requests produced two confirmed attempts and zero errors, with a total confirmed charge of INR 0.008279. These are operator-provided live results.

## Confirmed usage with a missing price

Review of `2c2deaf` found that an unlimited INR team could accrue confirmed usage at an unpriced deployment, then be blocked by the unresolved charge when it enabled an INR budget. The admin endpoint now accepts an evidence-backed authoritative charge for that confirmed attempt. Under the existing team lock it adds the charge to the original window and decrements the unpriced count exactly once. It preserves the provider outcome, prompt, completion and total counts, and original settlement time. The budget continues to reject admission while any unpriced attempt remains unresolved in that window.

Revision `0003_usage_charge_evidence` adds nullable fields for separate charge evidence and its timestamp. These fields preserve the usage evidence on legacy entries that were manually confirmed before the charge was available. New reconciliations of unconfirmed, unpriced usage require both authoritative usage and a charge, including an explicit zero when supported by evidence.

## Verification

| Check | Observed result |
| --- | --- |
| Reviewed Phase 1 baseline | 94 passed, with database/Redis integration and paid cases skipped in that baseline run. |
| Full Phase 2 non-live suite | **129 passed, 4 live cases deselected** with `uv run --locked python -m pytest -ra -m "not live"` on Python 3.13.15, disposable PostgreSQL and real Redis. Providers were mocked in deterministic tests. |
| Unpriced charge reconciliation | Integration tests verified fail-closed INR admission, the exact charge applied to the original window, concurrent idempotent reconciliation, preserved usage and evidence, and admission resuming for a priced route. Conflicting and cross-team requests returned 409 and 404 respectively. |
| SSE lifecycle regressions | Real loopback HTTP tests reproduced the original false cancellation and verified the repair. Four mixed requests produced one trace each, four confirmed attempts and a 0% error rate. Tests also verified cleanup cancellation after the terminal write, genuine early disconnect, failed terminal writes with confirmed upstream usage, and preservation of a committed provider error. |
| Manual verification script | The PowerShell blocks parsed. The embedded Python verifier accepted an exact synthetic INR charge in both JSON and SSE responses and rejected a difference of `0.00000000000000000001` INR. |
| Lock and lint | `uv sync --locked`, `uv lock --check`, `uv run --locked ruff check .` and `uv run --locked ruff format --check .` passed. |
| Migrations | Full downgrade/re-upgrade and drift checks passed against a disposable database. A Phase 1-to-Phase 2 round trip preserved the seeded team and key and retained pgvector. A separate `0002` → `0003` → `0002` → `0003` round trip preserved a seeded confirmed-but-unpriced ledger row, its evidence and its window counters. `alembic check` passed. |
| Docker Compose | `docker compose config --quiet` and `docker compose build gateway control trace-worker` passed. An isolated project with empty provider configuration passed health checks for PostgreSQL, Redis, gateway, control plane and trace worker. Gateway and control returned HTTP 200 for `/healthz` and `/readyz`. The authenticated control metrics endpoint also returned HTTP 200. |

The integration suite exercises real Redis admission across two gateway instances, evaluator RPM and INR limits, concurrent multi-key budgets, tenant isolation, exact price/FX settlement, late settlement, overrun, expiry, idempotency, interrupted streams, accounting fail-stop and trace redelivery. It also covers privacy, rates, percentiles and ledger-derived spend. One early concurrency run exposed shared ASGI request state. The gateway now assigns a distinct request ID per request, verified through the concurrent chat API test. [Phase 2 tests](../../tests/test_phase2.py)

A local run of the trace redelivery test ended with two pending entries. The original test used a fixed Python sleep before a single worker cycle. A Redis probe reproduced the two-entry pending state when the worker's idle threshold had yet to elapse. Once both entries qualified, Redis claimed them and kept them pending until acknowledgement. The test now polls Redis for both entries to pass the configured threshold, with a five-second deadline, then runs a single worker cycle. The worker commits the trace transaction before acknowledgement, and the test still checks that a simulated write failure leaves both entries pending. [Redis XPENDING](https://redis.io/docs/latest/commands/xpending/) · [Redis XAUTOCLAIM](https://redis.io/docs/latest/commands/xautoclaim/) · [Redis XACK](https://redis.io/docs/latest/commands/xack/)

After this test change, the trace redelivery test passed in all three `uv run --locked python -m pytest -ra -m "not live"` runs. Each run used a fresh disposable PostgreSQL database and the local Redis instance.

| Run | Full-suite result | Other failure |
| --- | --- | --- |
| 1 | 122 passed, 4 deselected | None |
| 2 | 121 passed, 1 failed, 4 deselected | The distributed breaker test received two probe permits with different epochs during a batch that expected one. |
| 3 | 121 passed, 1 failed, 4 deselected | The RPM test observed 60,268 ms remaining on an expiry set to 60,000 ms. |

A separate 15-second sample of the local Redis clock captured two backward steps, the largest 782 ms. That confirms a local clock instability that can delay trace eligibility and extend an observed TTL. The original trace failure did not record Redis idle times or ownership, so its exact cause cannot be reconstructed. Redis stores expiry times as wall-clock timestamps. [Redis expiry accuracy](https://redis.io/docs/latest/commands/expire/#expires-and-persistence)

## Remaining limitations

- Reservation estimates cannot guarantee a hard bound on provider-reported tokens or cost. The ledger records any overrun and later admissions see the reduced balance. Charges reflect the configured unit prices and FX. Vendor invoices can include additional billing categories.
- Traffic aggregates depend on persisted traces. Invalid JSON rejected before authentication, unauthenticated calls and telemetry lost before persistence do not enter those aggregates. Ledger-derived spend continues to reflect recorded settlements.
- The team row serializes accounting writers for that team. No throughput benchmark or incremental latency estimate was measured. Phase 2 retains baseline redaction. Expanded guardrails and the dashboard remain later work.

## Manual PowerShell verification

For readiness only, run the following from the repository root. It applies migrations to the configured local Compose database.

```powershell
docker compose up -d --wait db redis
docker compose run --build --rm migrate
docker compose up -d --wait --build gateway control trace-worker
Invoke-RestMethod http://127.0.0.1:8000/readyz
Invoke-RestMethod http://127.0.0.1:8001/readyz
docker compose ps
```

The next block deliberately makes four potentially billable requests. Use an isolated loopback gateway with only Azure OpenAI and Gemini enabled. Configure their actual deployment prices in `.env` and set `ENABLE_EVAL_HOOKS=true`, `MAX_PROVIDER_ATTEMPTS=1` and `MAX_TOTAL_ATTEMPTS=1`, then run `docker compose up -d --wait gateway`. The example assumes aliases `primary` for Azure and `gemini` for Gemini. Adjust the aliases, token fields and streaming usage flags to the routes configured on your gateway. PowerShell passes the raw bodies to Python, which parses usage and pricing and compares the charge exactly with `Decimal`.

```powershell
$gateway = 'http://127.0.0.1:8000'
$control = 'http://127.0.0.1:8001'
$adminToken = uv run --locked python -c "from dotenv import dotenv_values; print(dotenv_values('.env')['ADMIN_TOKEN'])"
$admin = @{ Authorization = "Bearer $adminToken" }
$team = Invoke-RestMethod -Method Post -Uri "$control/admin/teams" -Headers $admin -ContentType 'application/json' -Body '{"name":"Phase 2 usage verification"}'
$key = Invoke-RestMethod -Method Post -Uri "$control/admin/teams/$($team.id)/keys" -Headers $admin -ContentType 'application/json' -Body '{"name":"Usage verification"}'
$routes = @(
    @{ Provider = 'azure_openai'; Alias = 'primary'; TokenField = 'max_completion_tokens'; StreamUsage = $true; Exclude = 'gemini' },
    @{ Provider = 'gemini'; Alias = 'gemini'; TokenField = 'max_tokens'; StreamUsage = $true; Exclude = 'azure_openai' }
)
$verifyUsage = @'
import json
import sys
from decimal import Decimal, localcontext

sys.stdin.reconfigure(encoding="utf-8")
check = json.load(sys.stdin)

def parse(raw):
    return json.loads(raw, parse_float=Decimal)

if check["stream"]:
    frames = [line[6:] for line in check["chat_body"].splitlines() if line.startswith("data: ")]
    if frames[-1:] != ["[DONE]"]:
        sys.exit("The stream did not complete.")
    chunks = [parse(frame) for frame in frames[:-1]]
    actual = next((chunk["usage"] for chunk in reversed(chunks) if chunk.get("usage") is not None), None)
else:
    actual = parse(check["chat_body"]).get("usage")

attempts = [row for row in parse(check["ledger_body"])["attempts"] if row["request_id"] == check["request_id"]]
if len(attempts) != 1 or attempts[0]["provider"] != check["provider"]:
    sys.exit("Expected one durable attempt for the selected provider.")
entry = attempts[0]
counts = ("prompt_tokens", "completion_tokens", "total_tokens")
if actual is None:
    if entry["state"] != "unconfirmed" or any(entry[field] is not None for field in (*counts, "charge_inr")):
        sys.exit("Missing usage was not represented as an unconfirmed attempt.")
    if not check["stream"] or check["expect_stream_usage"]:
        sys.exit(f"Reported usage missing for {check['provider']}.")
else:
    if entry["state"] != "confirmed" or any(entry[field] != actual[field] for field in counts):
        sys.exit("Provider usage and ledger usage disagree.")
    if entry["charge_inr"] is None:
        sys.exit("Configure both deployment prices before verifying charge.")
    price = entry["pricing"]
    with localcontext() as context:
        context.prec = 64
        cost = (
            actual["prompt_tokens"] * Decimal(price["input_per_million"])
            + actual["completion_tokens"] * Decimal(price["output_per_million"])
        ) * Decimal(price["fx_to_inr"]) / 1_000_000
    if Decimal(entry["charge_inr"]) != cost:
        sys.exit(f"Recorded INR charge {entry['charge_inr']} differs from exact cost {cost}.")

result = {field: entry[field] for field in ("provider", "state", *counts, "charge_inr")}
print(json.dumps(result | {"stream": check["stream"]}, default=str))
'@

foreach ($route in $routes) {
    foreach ($stream in @($false, $true)) {
        $headers = @{
            Authorization = "Bearer $($key.api_key)"
            'X-Tomato-Chaos' = "fail-provider=$($route.Exclude)"
        }
        $body = @{
            model = $route.Alias
            messages = @(@{ role = 'user'; content = 'Reply with the single word OK.' })
            stream = $stream
        }
        $body[$route.TokenField] = 64
        if ($stream -and $route.StreamUsage) { $body.stream_options = @{ include_usage = $true } }

        $reply = Invoke-WebRequest -Method Post -Uri "$gateway/v1/chat/completions" -Headers $headers -ContentType 'application/json' -Body ($body | ConvertTo-Json -Depth 5 -Compress)
        if ($reply.Headers['X-Tomato-Provider'][0] -ne $route.Provider) { throw 'Unexpected provider.' }
        $requestId = $reply.Headers['X-Request-ID'][0]
        $balance = Invoke-WebRequest -Headers $admin -Uri "$control/admin/teams/$($team.id)/usage"
        @{
            provider = $route.Provider
            stream = $stream
            expect_stream_usage = $route.StreamUsage
            request_id = $requestId
            chat_body = $reply.Content
            ledger_body = $balance.Content
        } | ConvertTo-Json -Compress | uv run --locked python -c $verifyUsage
        if ($LASTEXITCODE -ne 0) { throw "Accounting verification failed for $requestId." }
    }
}
```

## Readiness for Phase 3

Phase 3 can attach cache decisions before paid routing and use the reservation and settlement boundary for separately billable upstream work. Trace contracts already carry cache-hit state and distinguish request activity from spend across multiple attempts. Cache eligibility, retention, tenant isolation and safety must be verified before enabling cache hits.
