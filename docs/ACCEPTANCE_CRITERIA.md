# Acceptance criteria

## Phase 0 verification

| Check | Evidence |
| --- | --- |
| Reproducible repository setup | Python 3.13.15, `uv.lock`, Docker image build, and `uv sync --locked`. |
| PostgreSQL and Redis | Compose starts with persistent volumes, health checks and loopback host bindings. |
| Migrations | Upgrade, downgrade, re-upgrade, pgvector presence and Alembic drift check on a dedicated database. |
| Local service startup | Gateway and control plane expose `/healthz` and pass `/readyz` after migration. |
| Evaluator and auth | Exact enabled and disabled route behavior, no-body and optional-field provisioning, one key per team, and invalid, disabled and expired credential rejection. |
| Chat and provider compatibility | SDK non-stream and SSE interoperability with a deterministic provider, mocked HTTP protocol checks for all three upstreams, and live tests per configured provider. |
| Privacy | Generated secrets kept out of source, docs and logs. PII regex tests and validation/upstream failure tests cover response and log exposure. |
| Automation | Local and CI commands use the same lockfile and Ruff and Pytest configuration. Default CI uses no paid credentials. |

Live provider calls require configured generation credentials and explicit opt-in. Deterministic tests cannot establish account-level deployment compatibility or quota availability.

### Local verification record

The backend image built with Python 3.13.15. The dedicated Compose stack started PostgreSQL and Redis, applied the migration explicitly, and both FastAPI services passed liveness and readiness. Over loopback, evaluator provisioning issued a key, the gateway accepted it, and the control plane read the same team from PostgreSQL. The dedicated PostgreSQL test schema passed the Alembic round trip and drift check.

The initial Phase 0 run passed 53 tests. The final Phase 0 run passed 56 tests after adding Azure SSE annotation coverage. Separate Azure OpenAI text and SSE smoke checks passed. The default suite skipped paid checks. [Phase 0 evidence](reports/PHASE_0_REPORT.md)

## Phase 1 verification

- The public gateway tests cover all three policies, immediate team policy updates, known and unknown aliases, compatibility filtering, and token-limit translation.
- Real Redis tests cover concurrent recovery admission, generation fencing, lease expiry, failed and successful probes, and shared breaker state across gateway instances.
- Provider mocks verify transient fallback, retry timing and budgets, output commitment and truncation, usage handling, cancellation, tool replay, and isolated chaos. Live Azure OpenAI and Gemini checks exercised text, streaming, function calls and replay, plus both directions of chaos fallback. [Phase 1 evidence and limitations](reports/PHASE_1_REPORT.md#verification)

## Phase 2 verification

| Check | Evidence |
| --- | --- |
| Distributed per-key RPM | Real Redis and two gateway instances admitted only the configured number of concurrent requests. Tests verified rolling expiry, `Retry-After`, key isolation, admin updates, one admission across retries and fail-closed Redis errors. |
| Team quotas and durable accounting | Real PostgreSQL tests verified zero token and INR budgets, evaluator limits, concurrent admissions across keys, tenant isolation, and exact Decimal settlement. Tests confirmed overrun handling, original-window settlement, independent retry accounting, conservative recovery, idempotency and safe streaming termination when settlement fails. Confirmed unpriced usage blocked INR admission until an administrator supplied an authoritative charge. Concurrent replays left the token and INR totals correct. |
| Asynchronous observability | Tests verified trace redelivery, commit before acknowledgement, deduplicated writes, bounded backpressure, metadata privacy and accounting independence. Loopback HTTP tests verified a zero error rate for mixed successful responses and accurate traces for early disconnect, terminal write failure and committed provider failure. Authenticated APIs returned ledger-derived spend, team/provider summaries, percentiles and rates, with pagination and defined empty results. |
| Reproducible infrastructure | Python 3.13.15 and the existing uv lockfile passed dependency and lint checks. Alembic round trips preserved Phase 1 team and key rows and passed drift checks. The gateway, control plane and worker built and passed readiness against PostgreSQL and Redis in an isolated Compose stack. |

The full Phase 2 non-live suite passed **129 tests** with both integration services enabled. Four paid cases were deselected. The operator separately verified provider-reported token counts and exact INR charges for Azure OpenAI and Gemini in both streaming and non-streaming requests. The streaming trace repair was verified over loopback with mocked providers. The dashboard was verified with mocked browser APIs in Phase 5B. [Phase 2 evidence and PowerShell verification](reports/PHASE_2_REPORT.md#verification)

## Phase 3 verification

| Check | Evidence |
| --- | --- |
| Nested guardrails | Tests cover Unicode-aware phrase policy, topic updates, evaluator provisioning, authenticated tenant isolation, escaped PII, signed tool history and sanitized provider input. |
| Structured output and SSE | Pydantic-produced local references and nullable alternatives cross mocked Azure OpenAI and Gemini transports intact. Unsupported schemas and over-limit expansions are rejected before dispatch. Tests verify one affordable repair dispatch at most, distinct usage accounting, safe handling of refusals, validated SSE and genuine loopback disconnects during buffering. Native stream regression tests pass. |
| Semantic cache and spend | Real pgvector tests verify exact-first lookup, independent tenant and deployment scopes, expiry, concurrency and ledger-derived embedding spend. On the 70 labelled cases, 20 of 25 equivalent pairs hit and all 25 high-similarity near neighbors were rejected. The 25 exact controls dispatched no upstream work. |
| Infrastructure | Isolated Compose built and passed readiness for all services. Alembic upgrade, downgrade and re-upgrade preserved seeded Phase 2 data and passed drift checks. |

The latest non-live suite passed **198 tests** with real PostgreSQL/pgvector, a separate Redis instance and mocked providers. Five paid cases were deselected. The operator reported a successful live Phase 3 verification after the timeout fix. Real Azure calibration selected 0.80, with 12/15 held-out equivalent pairs accepted and zero held-out wrong hits. The operator verified an embedding-only billed hit and repeated all 12 live checks at threshold 0.80; the near-neighbor was rejected by the verifier and all attempts were confirmed. [Phase 3 evidence and PowerShell commands](reports/PHASE_3_REPORT.md)

## Phase 4 Turn 1 verification

| Check | Evidence |
| --- | --- |
| Prompt registry and promotion | Real PostgreSQL tests verify concurrent immutable numbering, tenant scoping, same-prompt production constraints, expected-current conflicts, rollback and in-flight version pinning. |
| Rendering and invocation | Unit and service-boundary tests verify bounded single-pass rendering, guardrails after substitution, scoped cache hits, one RPM admission across fallback, budget enforcement, SSE cancellation and sanitized persisted trace metadata. |
| Immutable datasets | Tests verify concurrent snapshots, bounded cases and evaluator paths, PII rejection, and repeatable seeding with 16 synthetic labels. |
| Migration | A populated disposable database round trip preserves Phase 3 team, key, trace, cache and durable accounting data. |

The operator verified the Turn 1 registry against Azure OpenAI. All 14 checks passed, including production promotion and rollback. Three matched responses had confirmed charges totaling INR 0.1094375. [Phase 4 report and PowerShell walkthrough](reports/PHASE_4_REPORT.md)

## Phase 4 Turn 2 verification

The evaluation path compares immutable versions across explicit model aliases, including the 64-cell refund fixture. The complete non-live suite passed 253 tests with mocked providers, PostgreSQL with pgvector and isolated Redis. Compose worker readiness and the populated migration round trip also passed. The operator's eight-cell smoke rerun and 64-cell Azure OpenAI and Gemini comparison passed trace and accounting checks. The full run scored 55/64 correctly with INR 1.399865 in confirmed charges. [Phase 4 report](reports/PHASE_4_REPORT.md#turn-2-live-evaluation)

## Phase 5 application verification

| Check | Evidence |
| --- | --- |
| M7 dashboard and G1 operator workflows | The console shows request and attempt traces, p50/p95 latency, error rate and confirmed spend. Playwright checks desktop and mobile workflows using mocked APIs. Backend accounting and trace APIs are covered by real PostgreSQL and Redis tests. |
| M8 gateway-only refund workflow | The operator passed eight live checks with 13 Gemini gateway requests, 5,505 confirmed tokens and ₹0.1626305 confirmed usage. Focused PostgreSQL tests verify order ownership, idempotent confirmation, stale references and decline. [Phase 5A](reports/PHASE_5A_REPORT.md) |
| Isolated customer demo | Eight focused backend tests passed against temporary PostgreSQL. Six Playwright tests passed with mocked APIs. The operator separately verified live eligibility, confirmation, escalation, isolation, rejection, decline and immediate message rendering. [Phase 5B](reports/PHASE_5B_REPORT.md) |

The integrated Phase 6A branch passed **262 non-live Python tests** with dedicated PostgreSQL/pgvector and Redis. Five live tests were deselected. The production frontend build and six API-mocked Playwright cases passed. The isolated release stack reached readiness at migration `0009_refund_memory`, with no Alembic drift. [Phase 6A report](reports/PHASE_6A_REPORT.md)

## Phase 6B.1 deployment preparation

| Check | Evidence |
| --- | --- |
| Public evaluator protection | The locked suite checks provisioning pause, body bounds, atomic per-IP and global rolling admission, durable team capacity and aggregate accounting across different teams. Existing zero-budget, RPM and Bearer behavior remains covered. |
| Refund readiness | Backend session isolation and confirmation contracts are covered by the locked suite. The console and refund browser suite passed six cases. |
| Local release checks | Eight services reached readiness in the isolated release. Two client IPs retained separate rate buckets through both proxies, and spoofed headers did not bypass the limit. Mock SSE and its durable ledger entry and trace were verified. [Phase 6B.1 report](reports/PHASE_6B_REPORT.md) |
| Deployment follow-up | Production guard validation, stage-aware recovery, preservation of the previous release marker, post-bootstrap backups and private readiness passed local regression checks. A real Compose release restored an initialized archive to a disposable database and reported private backend failure while the edge stayed live. [Follow-up evidence](reports/PHASE_6B_REPORT.md#deployment-follow-up) |
| GCE and ACME | Pending VM provisioning, public ingress and incognito smoke, live certificate issuance and renewal rehearsal. |

## Phase 6C performance hardening

| Check | Evidence |
| --- | --- |
| Evaluation pacing and regressions | Distributed Redis admission, spacing, independent provider progress, cancellation, failure handling and configuration pass the evaluation checks. The full locked suite passed 324 non-live tests against isolated PostgreSQL/pgvector and Redis. Five live tests were deselected and zero selected tests were skipped. [Performance report](reports/PERFORMANCE_HARDENING_REPORT.md#verify-and-roll-back) |
| Idle CPU and readiness | Paired Docker Desktop samples measured combined mean container CPU of 135.73% before and 25.51% after. Both worker probes failed during an isolated Redis outage and recovered afterward. Eight services reached readiness with the preceding backend image under the updated Compose configuration. [Performance report](reports/PERFORMANCE_HARDENING_REPORT.md#idle-cpu) |
| 50 open gateway streams | The final isolated benchmark completed 400/400 measured requests across two trials, reaching 50 open streams in each. All 450 gateway requests including warm-up reconciled with traces and confirmed ledger entries. Gateway-added p95 was 3,641 and 4,014 ms. The 50 ms target remains unmet. [Benchmark report](benchmarks/GATEWAY_LOAD_TEST.md#sustained-comparison) |

## Final submission checklist

| Requirement | Evidence or remaining action |
| --- | --- |
| Repository public/default main | Full anonymous clone and GitHub metadata verified on Dec 26. |
| Fresh repository after brief unlock | Prior GitHub metadata: Dec 21, 21:57 IST; confirm exact portal unlock time. [Rules](https://acciojob.com/aiopen/rules) specify Dec 21. |
| Meaningful commits across five days | 50 main-reachable commits across Dec 22–26 IST by committer timestamp, pre-final merge. [Audit](reports/SUBMISSION_COMPLIANCE_AUDIT.md#commit-history-ist). |
| No secrets in repository/history | Full fetched-ref Gitleaks (two reviewed synthetic fixture matches per scan) and all-blob pattern scan (706 blobs; zero recognizable live-key matches). Repeat after frontend/final merge. [Scope and limitations](reports/SUBMISSION_COMPLIANCE_AUDIT.md#credential-hygiene). |
| README and required documentation | [README](../README.md), [environment template](../.env.example), [architecture/data model/trade-offs](../ARCHITECTURE.md), [AI usage](AI_USAGE_LOG.md), [judge access](JUDGE_ACCESS.md). |
| Test login, required endpoints and tools | Read-only judge/auth paths paired with independent public evaluator hooks; final operator desktop walkthrough and 6/6 evaluator smoke passed. Tool names retained. |
| Final production provider quotas | 16/16 checks with verified billing/trace evidence, 2 confirmed attempts, zero reservations for rejected request. Active configuration and limits documented in [final verification](reports/FINAL_PRODUCTION_VERIFICATION.md). |
| Final CI, evaluator ledger and frontend | Base commit CI passed; evaluator trace/accounting verification and synthetic test-team deactivation pending. Mobile sidebar defect reported; fix and post-deploy regression pending. |
| Final load-test results | GCP comparison 4,000/4,000 sustained streams across 20 trials; under-50 ms p95 target remains unmet. [Measured results](reports/GATEWAY_INTEGRATION_REPORT.md#final-paired-gcp-comparison-26-december-2026). |
| Live link and submission | Desktop [live link](https://34.93.135.170/) passed operator incognito checks. Recheck final merged deployment and mobile, keep available through Jan 31. Submit by Dec 26, 23:59 IST and complete operator walkthrough. [Rules](https://acciojob.com/aiopen/rules). |

## Scoped Copilot follow-up regression

Offline sidecar protocol, admin chat and demo access checks passed, including the
complete public-session dialogue from ranking to budget, provider and error-rate
follow-ups, second-place selection, aggregate scope, refused writes and secrets,
and clear. The public-dialogue test executes the real chat handler with synthetic
MCP/control results and a deliberately invalid model reference on any unnecessary
follow-up planning. Model-facing aliases, stale/foreign team rejection, invalid
plans/arguments, scoped aggregate reads, upstream and Redis failure categories
and error trace-ID retention pass the targeted checks. The frontend build passed.
Six targeted browser tests could not start Chromium. Real Redis and the live judge
dialogue must be rechecked after rebuilding the sidecar. No paid calls were made.

## Typed Copilot intent resolution

The three offline sidecar scripts passed using synthetic HTTP/MCP upstreams
and mocked storage. The admin and public demo dialogues exercise typed local
context recall, natural-language paraphrase plans, verified current-team
and anchored-period binding, rank selection, aggregate/clear behavior,
stale and foreign team rejection, strict argument/schema checks, failures
and sanitized trace IDs. The planner must return exactly one allowed
operation; free-text planning replies cannot become factual answers.
CI includes the sidecar regression scripts and opt-in Redis storage checks
against logical database 14. The external MCP tool list is unchanged.
Provider intent classification has not been measured by these mocks;
rebuild the sidecar and perform a bounded live walkthrough before submission.
No paid provider requests or production changes were made.


## Complete rankings and selected-team resolution

All three offline MCP/HTTP integration scripts and Ruff checks passed.
Synthetic paginated rankings preserve legacy defaults, sort in either order,
include all seven active teams on explicit all-team requests (including missing
or null priced charges), exclude inactive teams from Copilot rankings, and
preserve demo authorization boundaries. Tests exercise selecting a rank after
an all-team list, the subsequent budget/provider read with a verified current
alias or symbol, clarification without a singular team, concrete-label period
reuse, explicit refresh, conflicting scopes/arguments, and separately sanitized
rate/INR/token quota failures. The existing real Redis CI checks still apply.
No gateway, deployment, database migration or provider quota changes were
needed. Live planner and provider behavior must still be verified.


## Conversational agents (LangChain refactor)

- Both chat services use the shared async gateway adapter and LangChain
  direct-return tools. They make one gateway completion for normal chat turns,
  with no separate classifier, phrase/regex intent dispatch or summary call.
- Mocked provider outputs exercise paraphrased refund and Copilot conversations,
  clarification, scope refusal, context recall and clearing, ranked selection,
  exact period anchoring, malformed tool calls, and trace ID retention.
- The server, not the model, enforces order/customer isolation, eligibility,
  recorded price, locked offer creation, reference fencing and explicit
  confirmation. Copilot still has only read-only MCP access filtered by the
  existing authenticated/demo scope.
- Gateway, ledger, cache, schema repair, guardrails and streaming contracts
  remain unchanged. See the [refactor verification report](reports/CONVERSATIONAL_AGENTS_REPORT.md)
  for actual local test counts. Semantic accuracy on live providers is a
  separate operator acceptance step; mocked tool choices cannot establish it.

## Benchmark and submission refinement

The benchmark validates shared Linux boot and monotonic offsets rather than namespace identity; it fails closed on missing or unequal clock evidence. Native fixed-arrival scheduling is opt-in and the default closed-loop workload is unchanged. The 25 December GCP baseline is documented with both workloads and the operator-provided measurements. See [submission compliance audit](reports/SUBMISSION_COMPLIANCE_AUDIT.md) for actual tests, current limitations and release gates. No gateway hot-path or production evaluator settings changed.

## MCP package consolidation

Shared Python 3.13.15/uv lock, package-qualified imports and one backend image
with separate MCP runtime and unchanged tool/HTTP contracts. The full
selected non-live suite passed **368 tests** (zero skipped, five paid tests
deselected) against disposable PostgreSQL 17.12/pgvector 0.8.0 and Redis
8.0.2. The 18 synthetic release lifecycle tests and actual Compose config
checks passed. Pinned-image CI and real deployed cutover/browser verification
remain separate checks. [Report](reports/MCP_CONSOLIDATION_REPORT.md)

## Gateway connection reuse

The verified loopback TLS regression completed 100 streams in two 50-request
waves over 50 connections. Azure and Gemini also reused a single TLS socket
for two sequential streams with draining enabled, compared with two
connections when disabled. Tests cover incomplete HTTP tails after a valid SSE
terminal, cancellation, and settlement before successful downstream DONE.
The workspace non-live selection passed 300 tests; 98 real-store cases were
skipped and five paid tests deselected. Locked CI and matched GCP benchmarks
were evaluated in the final integrated comparison below. The under-50 ms p95 objective remains unmet.
[Connection reuse report](reports/GATEWAY_CONNECTION_REUSE_REPORT.md)

## Gateway accounting optimization

The locked non-live suite passed **372 tests** against isolated PostgreSQL,
pgvector and Redis. New tests verified one winning dispatch, idempotent
settlement, recovery on both sides of the dispatch commit, and confirmed ledger
state visible from a separate session before a successful streaming DONE.
The suite also exercised concurrent team and evaluator budgets, provider
attempt accounting, cancellation, missing usage, embedding and structured
repair. See the [accounting report](reports/ACCOUNTING_OPTIMIZATION_REPORT.md)
for the earlier benchmark status; the final GCP comparison is recorded below.

## Integrated gateway optimization

Both optimizations are present together; the durable three-transaction
accounting contract and successful DONE boundary are unchanged. The integration
regression extends the separate-session settlement test to real HTTPX provider
stream tails that stall, fail or exceed the drain budget. See the
[integration report](reports/GATEWAY_INTEGRATION_REPORT.md) for the combined
verification status. Matched GCP load tests are complete; the under-50 ms
p95 objective remains unmet on the target host.

### Idle keepalive refinement

The initial GCP 30-second candidate failed the closed-loop normal-path
integrity gate with three unexpected fallbacks. The four-second diagnostic
passed 1,000/1,000 sustained streams (1,050/1,050 confirmed normal attempts
and traces including warm-up), zero holds, zero invalid timing spans and
zero failed-attempt records, with 50 distinct upstream peer connections
per 200-request trial. The default is now four seconds of idle time, not an
active stream timeout. The targeted regression checks both reuse within the
idle lifetime and replacement after expiry with the server connection
still open. Final paired corrected-candidate measurements are complete; the
under-50 ms objective remains open.
[Detailed GCP results](reports/GATEWAY_INTEGRATION_REPORT.md#gcp-matched-input-comparison-and-keepalive-diagnostic-26-december-2026)

### Final paired GCP verification

All 20 isolated trials completed successfully (4,000 sustained streams;
5,000 normal gateway requests including warm-up, reconciled exactly with
traces and confirmed ledger attempts). Both intentional resilience sets
passed separately. No unexpected fallbacks or normal accounting anomalies.
Median trial gateway-added DONE p95 was 2,514.846 ms closed loop and
122.244 ms staggered for the corrected candidate (6.4% and 59.5% lower
than baseline). The correctness/comparison gate passes; the under-50 ms
latency requirement does not. [Final paired benchmark](reports/GATEWAY_INTEGRATION_REPORT.md#final-paired-gcp-comparison-26-december-2026)

## Distributed provider quota

| Check | Verification |
| --- | --- |
| Shared rolling RPM and estimated TPM | Real Redis tests verified atomic concurrent admissions across separate clients, weighted rejections, replay, expiry, release and bounded store failure. Gateway tests exercised independent replicas, team keys and aliases with shared capacity. |
| Routing and financial boundaries | Mocked upstreams with real PostgreSQL and Redis verified compatible fallback, pinned evaluation and tool affinity, neutral breaker handling, pre-commit SSE denial, exact and semantic cache paths, repair admission, pre-invocation release and retained quota after invocation. Denied candidates produced zero financial reservations and upstream attempts. |
| Regression and release checks | The final locked Linux run selected 464 tests, with 464 passed, zero failed, zero skipped and five live tests deselected. Development, production and benchmark Compose configuration, the shared image build, release lifecycle and MCP checks passed. |
| Mock benchmark | Both 50-stream staggered trials completed and reconciled 100 requests, traces and ledger attempts each, including warm-up. The single pair is descriptive and the under-50 ms p95 target remains open. [Measurements and rollout](reports/PROVIDER_RATE_LIMITING_REPORT.md) |

## Final frontend responsiveness

Local Chromium checks verified the administrator and read-only mobile drawers, desktop navigation, console detail views and the refund application from 320px through 1440px. The type check and production build passed. All 24 Playwright cases passed against both the development server and the optimized bundle with mocked APIs. Verification on the production deployment remains pending. [Frontend responsiveness report](reports/FRONTEND_RESPONSIVENESS_REPORT.md)

## Final operator production acceptance (26 December)

- 16/16 provider RPM/fallback/accounting assertions passed, with two confirmed provider attempts, ₹0.008041 confirmed total and zero reserved/unconfirmed usage.
- The external evaluator provisioned a key using the documented one-field response, discovered Azure and Gemini, and passed 6/6 response checks (generation, automatic routing, chaos, SSE DONE and blocked topic). Its separate ledger/trace check remains pending.
- Operator desktop judge and customer walkthroughs passed; the mobile navigation backdrop/sidebar defect remains open until a separate frontend fix is verified on the deployed release.
- [Detailed evidence, limits and remaining gates](reports/FINAL_PRODUCTION_VERIFICATION.md).
