# Phase 6A · Release integration

The local branch `release/phase-6a` starts at `origin/main` (`d053da5c1da0e6a41db58febd06fedee24189be1`). It has separate, conflict-free merge commits for `origin/feature/phase-5-refund-agent` (`1633e27d92cd647fd09167ee34ae2802090ab288`) and `origin/feature/admin-console` (`2df50f8aac532a30e1e88d5e012ff4a61fd30c16`). The operator independently verified both feature tips before integration.

## Regression verification

- The final locked Python 3.13.15 run passed **262 non-live tests in 248.11 seconds**, with five paid cases deselected and zero selected tests skipped. The lockfile check, Ruff lint and Ruff formatting passed.
- The first locked non-live run selected 262 tests and passed 260. The temporary-session test assumed a legacy order was still open after an earlier test refunded it. It now compares the legacy state before and after demo activity. The cancellation test now waits on provider entry with a bounded deadline and always cancels its request task.
- The locked npm install and production build passed. All six Playwright cases passed against the integration worktree on an alternate Vite port, using installed Chrome and mocked APIs.
- PostgreSQL 17.10 with pgvector 0.8.2 on loopback port 55433 and Redis 7.4.12 on port 56380 were identified as dedicated test containers. The `tomato_test` database started with an empty Alembic marker. The test fixture owns its migration round trip and cleanup.
- The Docker builds produced a shared Python 3.13.15 service image and a separate Nginx image containing the static build. In a separate local Compose project, Alembic applied the chain through `0009_refund_memory` and detected no drift. PostgreSQL, Redis, gateway, control, refund, both workers and the edge all reported healthy. Nginx configuration validation passed.
- The loopback edge smoke exercised both app entry points, the administrator bearer boundary, the unauthenticated evaluator response shapes, request-local chaos, zero-budget and RPM rejections, and incremental SSE with `[DONE]`. The mock provider's usage committed to the ledger and the trace worker delivered the matching trace. Temporary customer order isolation and both edge throttles were exercised through the same origin.
- Replacing the PostgreSQL and Redis containers in the isolated project preserved the saved trace, customer orders and a Redis AOF marker. The project and its disposable volumes were removed after verification.

Earlier paid provider evidence comes from the operator. The [Phase 5A live refund run](PHASE_5A_REPORT.md#operator-verification) passed eight checks with 13 Gemini gateway requests, 5,505 confirmed tokens and ₹0.1626305 confirmed usage. The [Phase 5B report](PHASE_5B_REPORT.md) records the separate browser mocks and operator live frontend walkthrough. Phase 6A made zero paid provider calls.

## Files changed during release preparation

| Area | Files |
| --- | --- |
| Release configuration | `.dockerignore`, `.env.example`, `compose.yaml`, `deploy/Frontend.Dockerfile`, `deploy/compose.release.yaml`, `deploy/nginx.conf` |
| Regression tests | `tests/test_phase2.py`, `tests/test_refund.py`, `frontend/playwright.config.ts` |
| Setup and requirements | `README.md`, `ARCHITECTURE.md`, `frontend/README.md`, `docs/REQUIREMENTS.md`, `docs/IMPLEMENTATION_PLAN.md`, `docs/ACCEPTANCE_CRITERIA.md`, `docs/AI_USAGE_LOG.md` |
| Phase evidence | `docs/reports/PHASE_3_REPORT.md`, `docs/reports/PHASE_5A_REPORT.md`, `docs/reports/PHASE_5B_REPORT.md`, `docs/reports/PHASE_6A_REPORT.md` |

## Security review

| Area | Finding and release action |
| --- | --- |
| Evaluator | `POST /api/eval/team` accepts an omitted body and can issue new teams without an INR cap. The release proxy forwards the existing evaluator routes and chaos header. Phase 6B needs an evaluator ingress or equivalent network isolation and a provider spend ceiling appropriate to that environment. The hooks retain their unauthenticated contracts. |
| Demo abuse | A temporary session can use the shared refund team's gateway allowance. The edge limits session issuance to 6/minute per client IP and 30/minute per proxy with bursts of 4 and 8. Chat uses separate limits of 12/minute per client IP and 60/minute per proxy with bursts of 4 and 12. Provision a low INR and token budget and low key RPM for the refund team before enabling the demo. Configure client IP handling at the trusted ingress and use shared edge enforcement if deploying multiple replicas. |
| Credentials | The gateway transport sends provider authentication headers. The control plane owns the admin credential. The refund service holds its gateway key and legacy customer tokens. Browser sessions hold their own bearers in memory. The release build copies named source inputs and serves no environment file. Restrict external operator access and load independent secrets into services. |
| Same-origin routing and SSE | The release edge serves `/`, `/admin` and `/refund`, routes API subpaths to the correct service, disables gateway response buffering and proxy retries, and allows a 105-second upstream read interval. Preserve these properties at the external TLS ingress. |
| Accounting and worker compatibility | Gateway admission uses the PostgreSQL ledger and the Redis RPM limiter. Settlement precedes successful stream completion. Trace delivery and recovery run separately. The worker health deadline now includes Python startup and import time. The probes retain their own bounded dependency I/O. Apply the migration and roll out the gateway, control plane, refund service and both workers from the same backend image. |
| Persistence | The release override removes host port bindings for PostgreSQL, Redis and the Python services. PostgreSQL keeps its named data volume and Redis uses AOF on its own named volume. Use persistent production storage and verify backups and recovery in Phase 6B. |

Gitleaks v8.30.0 reported zero findings in the reachable history and in an export of the staged submission files. Local `.env` files and ignored build artifacts are outside the submission scan. Git tracks `.env.example` with empty credential fields.

## Submission evidence and remaining work

- Anonymous Git access and the GitHub API confirmed the public repository and default `main` branch. GitHub reports creation at `2026-12-21T16:27:24Z` (21:57 IST). The published Round 2 unlock date is Dec 21. Confirm the exact unlock time in the portal and verify the final commit timeline before submission. The verified feature history currently spans Dec 21–23 IST. [Repository metadata](https://api.github.com/repos/Aditya61101/tomato-ai-platform) · [Competition rules](https://acciojob.com/aiopen/rules)
- The release includes the setup, environment template, feature status, demo instructions, AI usage log, architecture diagram, data model and trade-offs. The evaluator endpoint shapes, chaos syntax and six refund tool names stay as specified. [Submission checklist](../ACCEPTANCE_CRITERIA.md#final-submission-checklist)
- Phase 6B will verify TLS, external routing, evaluator access, operator access, runtime secrets, public demo quotas, provider configuration and incognito mobile and desktop workflows. Add the live link and three-line submission summary, and recheck anonymous access and Git history after publishing the reviewed release. [Competition rules](https://acciojob.com/aiopen/rules)
- Phase 6C will publish a reproducible 50-stream workload, the upstream baseline, test environment and measured p95 gateway overhead. G3 and the bonus features remain future scope.
