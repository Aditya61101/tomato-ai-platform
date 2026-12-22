# Platform requirements

Tomato centralizes LLM access for 40 product teams. The gateway serves the OpenAI Chat Completions contract, and the control plane manages teams, credentials, policies and eventually prompt and evaluation configuration. Priorities include correctness under concurrency, measurable reliability, privacy and reproducible deployment.

| Milestone | Requirement | Current status |
| --- | --- | --- |
| M1 | OpenAI-compatible chat completions and SSE, tool calls, two real generation providers, per-team API keys | Text, streaming, tool calls and tool continuation implemented. Deployment-specific opaque metadata retains its origin. See the Phase 1 report for live evidence. |
| M2 | Cheapest, fastest and best-quality routing, fallback on 429, 5xx and timeout, bounded retry/backoff, circuit breaker and per-request chaos | Implemented with a shared logical deadline and Redis-backed provider health. See the Phase 1 report for verification. |
| M3 | INR and token budgets, per-key RPM and HTTP 429 enforcement, settlement with actual usage | Distributed admission, monthly reservations, durable settlement and reconciliation implemented. [Phase 2 evidence](reports/PHASE_2_REPORT.md). |
| M4 | Semantic cache, similarity threshold, TTL, tenant isolation, cache safety and hit-rate measurement | pgvector enabled by migration. Azure OpenAI embeddings, safe lookup and metrics planned. |
| M5 | Redact phone, email, Aadhaar and PAN before calls and logging. Enforce blocked topics, validate output JSON schema, run exactly one repair on invalid output | Basic text redaction and stored topics implemented. Nested content, topic enforcement and schema repair planned. |
| M6 | Immutable prompt versions and variables, reusable datasets, background comparisons over two versions and two models, accuracy/latency/cost, promotion without redeploy | Planned. |
| M7 | Asynchronous persistence of request and provider-attempt traces, p50/p95 latency, error rate and per-team expenditure dashboard | Trace pipeline and authenticated read APIs implemented. The dashboard remains planned. |
| M8 | Refund-resolution agent with mock orders tools and exclusive LLM access through gateway | Planned. |

Additional planned work includes an admin UI for teams, keys, budgets and policies, shadow traffic and comparison reports, a read-only MCP analytics server, A/B routing with online metrics and optional Hindi PII detection. The performance target is 50 concurrent streams with gateway p95 overhead below 50 ms excluding upstream time, measured with a reproducible harness.

The [evaluator contracts](API_CONTRACTS.md#mandatory-evaluator-contracts) are mandatory. Phase 0 remains local or isolated while budget enforcement, rate limits and platform-wide safeguards are pending.
