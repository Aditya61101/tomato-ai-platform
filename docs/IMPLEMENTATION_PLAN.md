# Implementation plan

| Phase | Deliverables | Evidence required before advancing |
| --- | --- | --- |
| 0 Foundation | Reproducible Python/Docker environment, async gateway and control plane, two persisted auth tables, provider transport, baseline PII, evaluator hooks, CI and live smoke harness | Migration round trip, health checks, auth and evaluator contracts, official SDK interoperability, deterministic SSE failure coverage, and separate live provider results. |
| 1 Routing and tools | Capability-aware ranking by price, latency or quality. Bounded retries, fallback, deployment-scoped Redis breakers, request-local evaluator chaos and tool continuation. | [Phase 1 implementation and verification](reports/PHASE_1_REPORT.md). |
| 2 Accounting and observability | Per-key RPM, team token/INR budgets, durable accounting and reconciliation, Redis Stream worker and admin reads. | [Phase 2 implementation and verification](reports/PHASE_2_REPORT.md). |
| 3 Guardrails and cache | Nested redaction, blocked topics, schema validation and one repair. Azure OpenAI embeddings with tenant-safe semantic cache, configurable threshold and TTL. | [Phase 3 implementation and verification](reports/PHASE_3_REPORT.md). |
| 4 Turn 1 Registry and datasets | Immutable prompt versions and bounded variables, atomic promotion and rollback, gateway invocation, immutable dataset snapshots and synthetic refund fixtures. | Service-boundary tests, migration integrity and [local verification](reports/PHASE_4_REPORT.md). |
| 4 Turn 2 Evaluation | Redis Streams jobs, scoring and two-version, two-model comparisons on accuracy, latency and cost. | Repeatable runs referencing immutable inputs, idempotent delivery and reconciled usage. |
| 5A Refund service | Gateway-only refund agent, customer-scoped mock tools and explicit decisions. | [Backend and operator live verification](reports/PHASE_5A_REPORT.md) |
| 5B Applications | Admin and observability console, customer refund UI and isolated temporary sessions. | [Browser, backend and operator evidence](reports/PHASE_5B_REPORT.md) |
| 6A Release integration | Integrate both feature branches, run regressions and prepare the release topology. | [Release report](reports/PHASE_6A_REPORT.md) |
| 6B.1 Deployment preparation | Evaluator abuse protection, private refund bootstrap and a single-VM release and HTTPS runbook. | Local regression and isolated release verification. |
| 6B Public deployment | GCE, public IP certificate, verified demo and evaluator access, live link. | External runtime, renewal and incognito verification. |
| 6C Performance | Reproducible 50-stream benchmark with baseline. | Measured p95 gateway overhead excluding upstream time, against the 50 ms target. |

Shadow evaluation, A/B metrics, read-only MCP analytics and Hindi PII detection follow when the underlying controls and evidence are available. Reuse the stable public and evaluator contracts across phases.
