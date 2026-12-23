# Implementation plan

| Phase | Deliverables | Evidence required before advancing |
| --- | --- | --- |
| 0 Foundation | Reproducible Python/Docker environment, async gateway and control plane, two persisted auth tables, provider transport, baseline PII, evaluator hooks, CI and live smoke harness | Migration round trip, health checks, auth and evaluator contracts, official SDK interoperability, deterministic SSE failure coverage, and separate live provider results. |
| 1 Routing and tools | Capability-aware ranking by price, latency or quality. Bounded retries, fallback, deployment-scoped Redis breakers, request-local evaluator chaos and tool continuation. | [Phase 1 implementation and verification](reports/PHASE_1_REPORT.md). |
| 2 Accounting and observability | Per-key RPM, team token/INR budgets, durable accounting and reconciliation, Redis Stream worker and admin reads. | [Phase 2 implementation and verification](reports/PHASE_2_REPORT.md). |
| 3 Guardrails and cache | Nested redaction, blocked topics, schema validation and one repair. Azure OpenAI embeddings with tenant-safe semantic cache, configurable threshold and TTL. | [Phase 3 implementation and verification](reports/PHASE_3_REPORT.md). |
| 4 Turn 1 Registry and datasets | Immutable prompt versions and bounded variables, atomic promotion and rollback, gateway invocation, immutable dataset snapshots and synthetic refund fixtures. | Service-boundary tests, migration integrity and [local verification](reports/PHASE_4_REPORT.md). |
| 4 Turn 2 Evaluation | Redis Streams jobs, scoring and two-version, two-model comparisons on accuracy, latency and cost. | Repeatable runs referencing immutable inputs, idempotent delivery and reconciled usage. |
| 5 Applications and performance | Refund agent with mock orders, admin and observability dashboard, Compute Engine and Firebase deployment. | End-to-end refund cases, request and attempt trace visibility, p50/p95 and error/spend reporting, and repeatable 50-stream p95 overhead measurement below 50 ms. |

Shadow evaluation, A/B metrics, read-only MCP analytics and Hindi PII detection follow when the underlying controls and evidence are available. Reuse the stable public and evaluator contracts across phases.
