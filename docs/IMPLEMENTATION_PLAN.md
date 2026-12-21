# Implementation plan

| Phase | Deliverables | Evidence required before advancing |
| --- | --- | --- |
| 0 Foundation | Reproducible Python/Docker environment, async gateway and control plane, two persisted auth tables, provider transport, baseline PII, evaluator hooks, CI and live smoke harness | Migration round trip, health checks, auth and evaluator contracts, official SDK interoperability, deterministic SSE failure coverage, and separate live provider results. |
| 1 Routing and tools | Capability-aware ranking by price, latency or quality. Bounded retries, fallback, deployment-scoped Redis breakers, request-local evaluator chaos and tool continuation. | [Phase 1 implementation and verification](reports/PHASE_1_REPORT.md). |
| 2 Accounting | Per-key RPM and team token/INR budgets with concurrency-safe reserve, settle and reconciliation. Asynchronous trace events and worker persistence. | Multi-replica concurrency tests, HTTP 429 under pressure, idempotent retry and exact reconciliation from actual usage. |
| 3 Guardrails and cache | Nested redaction, blocked topics, schema validation and one repair. Azure OpenAI embeddings with tenant-safe semantic cache, configurable threshold and TTL. | PII and blocked-topic test corpus, schema repair count, tenant isolation and unsafe-cache prevention tests, hit rate and expiry metrics. |
| 4 Prompts and evaluation | Immutable prompt versions and variables, team datasets, Redis Streams jobs, two-version and two-model comparisons, accuracy/latency/cost metrics and promotion. | Repeatable dataset runs, idempotent evaluation delivery, verified live promotion and reconciled usage. |
| 5 Applications and performance | Refund agent with mock orders, admin and observability dashboard, Compute Engine and Firebase deployment. | End-to-end refund cases, request and attempt trace visibility, p50/p95 and error/spend reporting, and repeatable 50-stream p95 overhead measurement below 50 ms. |

Shadow evaluation, A/B metrics, read-only MCP analytics and Hindi PII detection follow when the underlying controls and evidence are available. Reuse the stable public and evaluator contracts across phases.
