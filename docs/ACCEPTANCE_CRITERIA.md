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

## Later milestones

- Confirm all routing policies and fallback conditions under controlled failures, including per-request chaos isolation.
- Verify enforceable RPM, token and INR limits under concurrency, and reconcile successful and failed provider attempts with actual usage.
- Measure cache hit rate and verify TTL, policy fingerprints and cross-tenant isolation.
- Verify nested redaction, blocked topics, JSON-schema output and exactly one repair on invalid output.
- Compare two prompt versions and two models on a fixed dataset and promote a version without redeployment.
- Report durable request and attempt traces, p50/p95 and error rate plus team spend.
- Demonstrate refund resolution with all generation calls going through the gateway.
- Publish the hardware, traffic generator, provider baseline and method alongside the 50-stream overhead measurement.
