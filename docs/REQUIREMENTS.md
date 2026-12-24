# Platform requirements

Tomato centralizes LLM access for 40 product teams. The gateway serves OpenAI Chat Completions and registered prompt invocation. The control plane manages teams, credentials, policies, prompts and evaluation datasets. Priorities include correctness under concurrency, measurable reliability, privacy and reproducible deployment.

| Milestone | Requirement | Current status |
| --- | --- | --- |
| M1 | OpenAI-compatible chat completions and SSE, tool calls, two real generation providers, per-team API keys | Text, streaming, tool calls and tool continuation implemented. Deployment-specific opaque metadata retains its origin. See the Phase 1 report for live evidence. |
| M2 | Cheapest, fastest and best-quality routing, fallback on 429, 5xx and timeout, bounded retry/backoff, circuit breaker and per-request chaos | Implemented with a shared logical deadline and Redis-backed provider health. See the Phase 1 report for verification. |
| M3 | INR and token budgets, per-key RPM and HTTP 429 enforcement, settlement with actual usage | Distributed admission, monthly reservations, durable settlement and reconciliation implemented. [Phase 2 evidence](reports/PHASE_2_REPORT.md). |
| M4 | Semantic cache, similarity threshold, TTL, tenant isolation, cache safety and hit-rate measurement | Tenant-scoped pgvector cache for supported low-risk definitions, with exact and semantic hits, embedding accounting and metrics. [Phase 3 report](reports/PHASE_3_REPORT.md). |
| M5 | Redact phone, email, Aadhaar and PAN before calls and logging. Enforce blocked topics, validate output JSON schema, run exactly one repair on invalid output | Nested pattern redaction, phrase matching and bounded schema validation with one affordable repair opportunity. [Phase 3 report](reports/PHASE_3_REPORT.md). |
| M6 | Immutable prompt versions and variables, reusable datasets, background comparisons over two versions and two models, accuracy/latency/cost, promotion without redeploy | Registry and immutable datasets with durable background evaluation, deterministic scoring and ledger-backed comparisons. [Phase 4 report](reports/PHASE_4_REPORT.md) |
| M7 | Asynchronous persistence of request and provider-attempt traces, p50/p95 latency, error rate and per-team expenditure dashboard | Authenticated read APIs and the operator dashboard are implemented. See the Phase 2 backend and Phase 5B browser evidence. |
| M8 | Refund-resolution agent with mock orders tools and exclusive LLM access through gateway | Implemented with a separate customer app and isolated synthetic sessions. See Phase 5A operator provider verification and Phase 5B browser verification. |

The admin UI manages teams, keys, budgets and policies. Additional work includes shadow traffic and comparison reports, a read-only MCP analytics server, A/B routing with online metrics and optional Hindi PII detection. Phase 6C targets 50 concurrent streams with gateway p95 overhead below 50 ms excluding upstream time, measured with a reproducible harness.

The [evaluator contracts](API_CONTRACTS.md#mandatory-evaluator-contracts) are mandatory. Phase 6B.1 adds independently configurable provisioning limits and an aggregate durable evaluator INR cap. Complete the public ingress checks before enabling the competition endpoints. [Deployment runbook](DEPLOYMENT.md) · [Final submission checklist](ACCEPTANCE_CRITERIA.md#final-submission-checklist)
