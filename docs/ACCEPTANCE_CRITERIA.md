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

The full Phase 2 non-live suite passed **129 tests** with both integration services enabled. Four paid cases were deselected. The operator separately verified provider-reported token counts and exact INR charges for Azure OpenAI and Gemini in both streaming and non-streaming requests. The streaming trace repair was verified over loopback with mocked providers. M7's dashboard remains planned. [Phase 2 evidence and PowerShell verification](reports/PHASE_2_REPORT.md#verification)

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

## Later milestones

- Display request and attempt traces, p50/p95 latency, error rate and team spend in the admin dashboard.
- [Refund backend](reports/PHASE_5A_REPORT.md) passed focused mocked gateway checks. Demonstrate a live resolution and inspect its gateway request IDs before marking M8 complete.
- Verify that a declined quote cannot be confirmed and that the next offer carries a fresh reference. Covered by the focused PostgreSQL conversation test.
- Publish the hardware, traffic generator, provider baseline and method alongside the 50-stream overhead measurement.

## Final submission checklist

| Requirement | Evidence or remaining action |
| --- | --- |
| Repository is public | Verify anonymous access at submission. |
| Repository created after the brief unlock | Pending comparison of GitHub creation metadata with the official unlock time. |
| Default branch is `main` | Confirmed by the operator. |
| Meaningful commits across the five-day competition window | Pending evidence across the full window. |
| Secrets audit of current content and Git history | See the [Phase 3 audit](reports/PHASE_3_REPORT.md#secret-audit). Repeat against the final submission refs and files. |
| README setup, feature status and links | [README](../README.md) documents setup, status and evaluator endpoints. Demo access is pending. |
| Root architecture diagram, data model and trade-offs | [Architecture](../ARCHITECTURE.md). |
| Environment template | [`.env.example`](../.env.example) with empty credential fields. |
| AI usage log | [AI usage log](AI_USAGE_LOG.md). Update as later phases are verified. |
| Test login or restricted demo access | Pending Phase 5. Verify intentionally restricted access from outside the development environment. |
| Required endpoints and tool names | [Chat and evaluator contracts](API_CONTRACTS.md#mandatory-evaluator-contracts) verified locally. Verify required refund tool names when M8 lands and check the deployed contracts at submission. |
| Mandatory M1–M8 | M1–M3 have local and provider evidence as documented. M4–M5 have local infrastructure evidence and operator-reported Phase 3 live verification. M6 has local registry and evaluation evidence and an operator-verified live two-version, two-model comparison. The M7 dashboard and M8 remain pending. |
| Live deployment and incognito check | Pending Phase 5 deployment and anonymous browser verification. |
| Mobile usability | Pending Phase 5 UI and checks. |
| Final load-test results | Pending G2. Publish the baseline, reproducible workload and measured p95 gateway overhead. |
| Walkthrough | Phase 3 answers are in [architecture](../ARCHITECTURE.md#walkthrough). Refresh them after Phases 4–5 and benchmark verification. |
