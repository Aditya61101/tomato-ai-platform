# Phase 1 implementation report

Phase 1 adds policy-based routing, bounded resilience and tool-call interoperability to the reviewed Phase 0 gateway. Azure OpenAI and Gemini were verified live for text, SSE, function calls, tool-result continuation, streamed tool arguments and both directions of request-scoped chaos fallback.

## Delivered

- Authentication reads the current team policy alongside the team and key IDs. The gateway closes the database session before calling Redis or a generation provider.
- Compatible named routes are preferred. `auto` and unknown aliases rank by estimated INR cost, shared provider latency or configured quality. Stable priority and alias ordering break ties.
- Typed attempt outcomes distinguish throttling, upstream server responses, connect/read and overall timeouts, transport errors, malformed protocol, provider credentials, caller errors, safety, and cancellation. The execution context records attempts, observed usage, latency, selected routes and simulated exclusions in memory.
- Redis owns deployment-scoped breaker state and latency EWMAs. Lua transitions use Redis time, generation fencing and one expiring half-open probe.
- SSE commits after content, refusal, tool data or a valid terminal choice. Eligible failures before commitment discard the old provider's buffer. Failures after commitment send an error and end the stream. Upstream usage is captured when supported, with usage-only events disclosed when requested.
- Function tools support selection, parallel call IDs, streamed argument fragments and continuation. Opaque provider metadata is bound to its tenant and originating deployment. Replay rejects histories with missing results, incorrect IDs, or mismatched metadata.

## Review findings and resolutions

| Finding | Resolution |
| --- | --- |
| A — Output-limit flags broke compatible fallback | The planner derives one requested limit and builds a per-deployment payload. A route with different reasoning-token semantics can require its native parameter. |
| B — An Azure annotation could commit the HTTP stream | Buffer metadata until a substantive chunk or terminal choice. Bound the wait, event count and bytes. Once committed, retain the selected provider and preserve filter outcomes. |
| C — Several upstream errors shared HTTP 502 | Keep upstream status, typed categories, retryability and sanitized retry delay internally. Preserve the stable public error envelope. |
| D — Tool continuations could lose provider context | Sign vendor metadata for the originating deployment. Strip the routing marker and output-only assistant annotations before replay. Live verification found Gemini tool deltas without indices and a `stop` reason for tool calls. The adapter supplies stable delta indices and presents `tool_calls` while retaining the original reason. |
| E — Reporting, Azure configuration and placeholder prices | Fixed Phase 0 report links and reconciled its test status. Existing Azure key and endpoint names are aliases for canonical v1 settings. Two zero prices or missing pricing sort behind priced candidates. |

[Provider compatibility and pricing](../adr/0001-provider-compatibility.md), [SSE commitment](../adr/0002-stream-commitment.md), and [Redis breaker design](../adr/0003-distributed-circuit-breaker.md) record the decisions and alternatives considered.

## Failure policy and state

| Condition | Behavior |
| --- | --- |
| HTTP 429, 5xx, network and timeout failures, or invalid upstream protocol | Count as genuine upstream failures. Prefer a healthy alternative. Delay retries to the same provider using capped exponential jitter and eligible Retry-After. |
| Provider authentication or deployment configuration failure | Exclude that provider for the logical request. Try a compatible alternative if available. Breaker counts stay unchanged. |
| Invalid request, unsupported capabilities, refusal, content filtering, or client cancellation | Stop or return the provider's terminal outcome. Breaker counts stay unchanged. |
| Open breaker or active half-open probe | Skip that deployment without an upstream call. |
| Redis admission or required latency read fails | Return a sanitized 503 before the next upstream attempt. The probe lease recovers abandoned state. |

Defaults are two attempts per provider, four total attempts, a 75-second execution deadline, 200 ms base jitter and a two-second backoff cap. Each upstream attempt fits within the remaining execution deadline, and a recovery probe fits within its lease. With a Retry-After above the cap, skip that provider for the rest of the logical request.

For example, if `primary` receives HTTP 429 with Retry-After of one second, an eligible Gemini route can be attempted immediately. A repeat of `primary` would wait at least one second and still consume the shared attempt budget. If Azure emits an annotation and times out before any meaningful output, the downstream response can start with Gemini's stream. If Azure already emitted content, the response ends on Azure with a sanitized SSE error.

Breaker hashes are stored under `tomato:phase1:breaker:<scope>`, with state, generation, consecutive failures and either the cooldown deadline or lease expiry. The scope represents provider, endpoint, credentials and deployment. `tomato:phase1:latency:<metric>:<scope>` records the completion, first-meaningful-event or stream-duration EWMA. Redis time and fenced atomic operations prevent concurrent or stale probe results from incorrectly resetting a breaker.

## Files

| Area | Files |
| --- | --- |
| Routing | [`tomato/gateway/routing/`](../../tomato/gateway/routing/) |
| Resilience | [`tomato/gateway/resilience/`](../../tomato/gateway/resilience/) |
| Gateway and protocol | [`app.py`](../../tomato/gateway/app.py), [`streaming.py`](../../tomato/gateway/streaming.py), [providers](../../tomato/gateway/providers/), [chat contract](../../tomato/contracts/chat.py) |
| Authentication and configuration | [`keys.py`](../../tomato/db/keys.py), [Compose](../../compose.yaml), [environment template](../../.env.example) |
| Automated coverage | [routing and SDK tests](../../tests/test_phase1_routing.py), [Redis integration tests](../../tests/test_redis_breaker.py), [live checks](../../tests/test_live.py), and the existing gateway, provider, settings and PostgreSQL tests |
| Documentation | [README](../../README.md), [architecture](../ARCHITECTURE.md), [API contracts](../API_CONTRACTS.md), [data model](../DATA_MODEL.md), [requirements](../REQUIREMENTS.md), [implementation plan](../IMPLEMENTATION_PLAN.md), [acceptance criteria](../ACCEPTANCE_CRITERIA.md), and the three ADRs |

## Verification

A subsequent operator-run consolidated live check passed Azure OpenAI, Gemini and bidirectional chaos. The direct OpenAI case was skipped because its route was unconfigured. The results below record the separate Phase 1 implementation runs.

The deterministic and real-service suite passed **101 tests**, with **4 opt-in live cases skipped** by default. PostgreSQL tests covered the current policy taking effect on the next request. Real Redis tests verified concurrency, shared state between gateway instances, cooldowns, failed and successful probes, expired leases, and stale results. Ruff lint, formatting, lock validation and Compose configuration checks passed. Both service images built and passed readiness in temporary Compose containers.

| Live check | Evidence across the opt-in runs |
| --- | --- |
| Azure OpenAI | Text completion and SSE passed. An initial assistant replay failed request validation. After accepting response-only annotations and discarding them upstream, a fresh function call, replayed tool result, and streamed arguments passed. |
| Gemini | Text completion, SSE, function call and tool-result continuation passed. Streamed calls initially omitted the OpenAI index and reported a different finish reason. The targeted recheck verified normalized indices, arguments, `tool_calls` and `[DONE]`. |
| Chaos and automatic routing | Live Azure-to-Gemini and Gemini-to-Azure fallback both passed. Each excluded provider was the requested eligible route. A separate `model: "auto"` call succeeded. |
| Direct OpenAI | Live case skipped because this deployment has no enabled direct OpenAI route. Deterministic OpenAI coverage passed. |

The first paid run surfaced the Azure replay and Gemini streaming cases. The focused follow-up passed Azure replay and streaming, then a final Gemini call verified its normalized finish reason. These results are cumulative across the approved runs. The entire paid suite was not repeated after the fixes.

Commands run from the repository root included:

```powershell
uv run --locked --offline --cache-dir .uv-cache python -m pytest -q --tb=short
.\.venv\Scripts\python.exe -m pytest -q -ra --tb=short
uv run --locked --offline --cache-dir .uv-cache ruff check .
uv run --locked --offline --cache-dir .uv-cache ruff format --check .
uv lock --check --offline --cache-dir .uv-cache
docker compose config --quiet
docker compose build gateway control
```

The full deterministic command used `TOMATO_TEST_DATABASE_URL` for a disposable PostgreSQL database and `TOMATO_TEST_REDIS_URL` for the Compose Redis instance. Live verification used a separate loopback gateway and test database with evaluator hooks enabled, one attempt per logical request and a 128-token output limit. The opt-in commands were:

```powershell
.\.venv\Scripts\python.exe -m pytest -q -ra -s --tb=short tests/test_live.py
# After setting TOMATO_LIVE_TOOLS_ONLY=1
.\.venv\Scripts\python.exe -m pytest -q -ra -s --tb=short tests/test_live.py
.\.venv\Scripts\python.exe -m pytest -q -ra -s --tb=short 'tests/test_live.py::test_live_provider_through_gateway[gemini]'
```

### Reproduce manually

Follow the [README](../../README.md#local-setup) to configure the stack, create a team key, and set the test database URLs. To verify the local Compose stack and run the deterministic suite:

```powershell
docker compose up -d --wait db redis
docker compose run --build --rm migrate
docker compose up -d --wait --build gateway control
Invoke-RestMethod http://127.0.0.1:8000/readyz
Invoke-RestMethod http://127.0.0.1:8001/readyz
uv run --locked python -m pytest -ra -m "not live"
```

For live evaluation, configure `ENABLE_EVAL_HOOKS=true`, `MAX_PROVIDER_ATTEMPTS=1`, and `MAX_TOTAL_ATTEMPTS=1` on the loopback gateway. Apply the settings and opt in from PowerShell:

```powershell
docker compose up -d --wait gateway
$env:TOMATO_RUN_LIVE = "1"
uv run --locked python -m pytest -ra -m live
Remove-Item Env:TOMATO_RUN_LIVE
```

## Readiness for Phase 2

The gateway has bounded admission and attempt execution with actual usage evidence available at each attempt boundary. Phase 2 can attach budget reservation and settlement there. Failed attempts without provider usage remain of unknown cost. Distributed RPM and budget enforcement, usage persistence, nested PII redaction, blocked-topic enforcement, schema repair, and durable traces remain later work. Latency scores are operational observations, and quality scores are operator inputs. No throughput or latency benchmark is claimed.

The implementation changes are on `feature/phase-1-gateway-resilience` for review.
