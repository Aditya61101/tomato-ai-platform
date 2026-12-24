# Tomato AI Platform performance hardening

## Summary

Evaluation workers can now share a Redis dispatch ceiling by provider while preserving the existing gateway
retry and accounting behavior. Replacing worker health-check imports with checks on the running workers
and staggering app probes cut total sampled idle CPU from 135.73% to 25.51% on Docker Desktop.
The final benchmark reached 50 simultaneous open streams and completed all 400 measured gateway
requests with complete tracing and correct ledger settlement. Gateway-added p95 was 3,641 and 4,014 ms
across the two sustained trials. The competition's 50 ms target remains unmet.

## Evaluation pacing

The deployed 64-cell comparison used 16 cases, two prompt versions, two model routes, a dedicated 60-RPM key
and two worker execution slots. The historical export records 46 scored cells and 18 failed cells. Failures
comprised 10 provider-unavailable responses, four gateway RPM rejections, two upstream RPM rejections and
two content-filter outcomes. It recorded 51 attempts and five unconfirmed holds. The operator also observed a
Gemini dashboard peak below 15 RPM. That snapshot and the mixed failure codes do not establish a single cause.
An earlier, separate Phase 4 run completed all 64 cells, scoring 55 correctly. [Production evidence](PRODUCTION_VERIFICATION.md#refund-classification-benchmark) · [Phase 4 evidence](PHASE_4_REPORT.md#turn-2-live-evaluation)

PostgreSQL owns the evaluation matrix and due-run schedule. Redis Streams wake workers and distribute pending
deliveries. Before this change, each worker claimed a batch under a short run lock, then concurrently submitted
every cell to the gateway. Multiple replicas could independently consume the entire provider allowance.
A numerical worker-concurrency limit bounds simultaneous work per worker but allows a burst of fast responses.
The gateway loads immutable inputs, checks the frozen alias/deployment fingerprint, commits its lease fence and
applies the team's RPM, budgets and guardrails. It retries transient problems within its bounded same-alias
policy, honors an upstream Retry-After that fits its backoff budget, and prevents cross-model fallback.
The worker sends each leased cell once.

A configured worker now reads queued candidates, closes the database session, and acquires a Redis
`SET NX PX` key per provider. The key expires after `ceil(60000/RPM)` ms. Every replica sharing Redis
competes for the same key. The expiry slides from admission and avoids fixed-minute bursts. The worker claims
only admitted cell IDs under the existing PostgreSQL run lock. If claiming loses a race, the slot expires
naturally. It never returns a permit for immediate reuse. Waiting cells hold neither a lease nor a transaction
nor an execution slot. The existing asynchronous Redis block and durable recovery scan revisit queued work.
A saturated provider is skipped for the rest of a batch, so other models can progress. Run ordering still
uses the oldest due timestamp. This favors due work across runs without promising strict FIFO across replicas.
When Redis admission times out or fails, configured providers remain queued. An unavailable shared Redis
connection can pause worker delivery until recovery. A lost Redis key during restore can reset the pacing clock.

The limiter covers evaluation dispatches across all pinned aliases of a provider. The gateway may make more
than one upstream attempt per dispatch through bounded retries or structured repair. Evaluation cache bypass
prevents embedding attempts and alias pinning prevents cross-model fallback. Other gateway traffic, direct
provider calls, token quotas and daily limits remain outside this dispatch mechanism. Periodic scanning, worker
availability and consumed permits on claim races can yield fewer dispatches than the configured ceiling.

The worker stores definitive gateway codes such as `provider_rate_limit`, `rate_limit_exceeded`,
`inr_budget_exceeded`, `token_budget_exceeded`, and dependency failures on the applicable cells. Team
rate-limit responses carry a Retry-After for gateway clients. The evaluation worker records that rejection
once, preserving its no-replay behavior. Permanent budget errors do not invoke providers. An ambiguous response
after dispatch remains indeterminate. A crashed worker can reclaim an expired pre-dispatch cell. An expired
dispatched cell enters the indeterminate state and stays eligible for accounting reconciliation, with scoring
denominators unchanged. Cancelled runs still stop queued or claimed cells and let already accepted work settle.
The comparison API exposes failed and indeterminate counts separately from incorrect scores. The console
shows cell failure codes before score reasons and uses all planned cells for its headline accuracy.
Detailed comparison counts remain available under Configuration and accounting.
[Evaluation contract](../API_CONTRACTS.md#background-evaluations) · [Durable evaluations ADR](../adr/0007-durable-evaluations.md)

The operator's Gemini account displayed 15 requests/minute, 250,000 input tokens/minute and 500 requests/day.
For that deployment, start with `EVALUATION_PROVIDER_RPM='{"gemini":10}'` on every worker replica.
Planning headroom is five evaluation dispatches per minute below the observed 15-RPM account limit, before
gateway retry or repair attempts and other traffic. Azure has a separate optional `azure_openai` entry.
Supply an Azure value from the actual account limits and measured customer traffic. Valid provider keys are
`gemini`, `azure_openai` and `openai`, with integer values from 1 to 6,000. Omit a provider or use `{}`
to preserve unpaced behavior. `EVALUATION_CONCURRENCY` still caps work per replica. Only the evaluation worker
in Compose receives pacing settings.

## Idle CPU

The operator observed load averages of 1.87, 1.75 and 1.66 and about 1.1 GiB of RAM in use on the two-vCPU
production VM. One Docker snapshot showed 32.47% gateway CPU, 54.63% evaluation worker CPU, 56.79% trace
worker CPU and 52.52% control CPU. Other snapshots were lower. The local comparison used a warm release-layout
Compose stack, with no dashboard, queued evaluation or gateway traffic. The developer's existing containers
remained running. No inference about sustained production CPU is made from either environment.

The trace worker already blocks on Redis Streams reads for up to one second and makes a bounded pending-message
recovery scan. The evaluation worker blocks for up to one second at the configured poll interval, scans PostgreSQL
for expired claims and due runs, and refreshes Redis heartbeats. The idle baseline observed about two combined
Redis read and recovery calls per second. Reconciliation and semantic cache expiration run every 15 seconds.
Production Uvicorn has no reload process or access logging. Clients and pools are constructed once in the long-lived
processes. The periodic Compose worker probes were the exception. Each launched a fresh interpreter, imported
the worker dependency tree, opened resources and repeated DB/Redis checks.

Five isolated executions of each original probe used an average of 8,520 ms of child process CPU for the trace
worker and 10,874 ms for the evaluation worker. The original HTTP readiness command used 973 ms per execution.
The slimmer HTTP client with site imports disabled used 577 ms per execution. These Docker Desktop measurements
include interpreter startup and are sensitive to host and VM conditions.

Docker now invokes a small local socket probe. Readiness executes inside the running worker, with the original
schema checks, Redis check and evaluation gateway/instance heartbeat check on shared pools. The checks have a
three-second deadline and the socket stays private to each container. Docker still uses bounded probe timeouts
and failure thresholds. HTTP readiness still calls the same `/readyz` endpoints. Gateway/control/refund intervals
are 11/13/17 seconds and worker intervals are 11/13 seconds, reducing aligned starts. The nominal interval
for detecting consecutive failures stays roughly one to two minutes, with scheduling and probe duration
affecting the exact detection time. The evaluation sweep cadence and trace recovery window are preserved.
`WORKER_HEALTH_SOCKET` is set internally by Compose. Direct worker runs without a socket and the original
manual `--check` command remain supported.

### Paired idle measurements

Both samples used the same release layout on Windows 11 Docker Desktop, with an eight-vCPU WSL2 VM
allocated 9.60 GiB. The Docker CLI sampled at a requested two-second interval after readiness and warm-up.
The baseline lasted 120.1 seconds with 56 samples. The updated stack lasted 121.5 seconds with 55 samples.
CPU values are percentages of a single logical CPU. All eight containers stayed healthy with zero restarts.
The sampler had no Linux host CPU counter on Windows. The production GCP VM has two vCPUs, 8 GB of RAM and
runs Ubuntu 24.04. These local numbers do not establish its sustained idle utilization.

| Container | CPU before mean / peak % | CPU after mean / peak % | RAM before mean / peak MiB | RAM after mean / peak MiB |
| --- | ---: | ---: | ---: | ---: |
| Gateway | 13.22 / 86.71 | 6.19 / 75.64 | 72.46 / 84.26 | 71.92 / 80.76 |
| Control | 12.46 / 94.51 | 3.37 / 77.01 | 73.66 / 85.63 | 72.84 / 83.71 |
| Evaluation worker | 46.45 / 106.89 | 3.78 / 32.46 | 92.53 / 143.50 | 71.84 / 72.86 |
| Trace worker | 43.44 / 104.23 | 2.00 / 26.49 | 80.97 / 124.40 | 63.87 / 64.48 |
| Refund agent | 12.51 / 76.50 | 4.20 / 49.69 | 64.09 / 76.17 | 63.10 / 73.85 |
| Edge | 1.10 / 8.31 | 1.06 / 6.00 | 10.23 / 12.02 | 8.06 / 9.74 |
| Redis | 2.40 / 11.51 | 1.89 / 9.87 | 4.40 / 5.15 | 4.28 / 5.01 |
| PostgreSQL | 4.14 / 23.99 | 3.01 / 27.52 | 49.38 / 51.98 | 32.31 / 33.12 |

Combined mean container CPU fell from 135.73% to 25.51%, an 81.2% reduction in the sampled means.
Docker's recent probe logs showed median trace-worker probe wall time falling from 7,231 ms to 310 ms and
evaluation-worker probe wall time from 8,376 ms to 363 ms. Some application probe CPU spikes remained visible.
Container memory reflects the service restarts and cache state as well as the lighter probes.

The baseline and updated samples recorded 237 and 234 Redis blocking reads, with the same counts for
pending-message recovery scans. Heartbeat SET commands were 228 and 226. Redis PING commands fell from
81 to 64. PostgreSQL recorded 174 commits and 179 rollbacks in the baseline and 158 commits and 180
rollbacks after the change. Transaction counters include infrastructure checks and are not SQL statement
counts. The worker polling cadence remained comparable. Job pickup still follows the existing Redis
block and PostgreSQL due sweep.

Stopping the isolated Redis service made both worker probes return failure. Both regained readiness
after Redis restarted. The socket catches unavailable dependencies without waiting for a heartbeat to
expire. All eight services also reached readiness after switching the isolated stack back to the
previous backend image under the new Compose configuration. Its fallback runs the original worker check
when the socket probe module is absent.

## Gateway load and optimization

The benchmark uses real HTTPS adapter calls to a deterministic mock, normal team authentication and Redis
RPM, PostgreSQL/pgvector accounting, PII redaction, explicit cache bypass and Redis Streams trace delivery.
One key on one team carries the primary workload. Client tasks maintain up to 50 requests in flight and
measure actual open streams from content through DONE. Gateway overhead uses per-request correlated
monotonic measurements of the gateway and mock ASGI spans. Client latency, forwarding delay and database
waits are reported separately. [Benchmark methodology and trial data](../benchmarks/GATEWAY_LOAD_TEST.md)

PostgreSQL observations during the two baseline sustained runs averaged 4.03 and 3.84 backends waiting
on team-row locks. The distribution of expensive time was strongly weighted toward pre-provider budget
admission and post-provider accounting. The benchmark saw much smaller incremental chunk forwarding
delay. Dispatch acquired the same team lock even though generation already held a durable reservation.
A trial reduced this locking and cut a lookup round trip. It produced mixed sustained latency and the
second short-stream burst returned 32 `accounting_unavailable` failures. The accounting experiment was reverted.
A ten-team trial reduced sampled team lock waits substantially while its latency increased on this host.
These observations support lock contention as a baseline contributor and leave host scheduling and
other database pressure relevant.

The final configuration retained the original accounting transactions and the new readiness probes. In two
fresh-store trials it completed 200/200 requests at a true peak of 50 open streams in each trial.
Gateway-added p95 was 3,641/4,014 ms versus 3,072/2,707 ms at baseline. Final PostgreSQL samples averaged
4.28/4.63 backends waiting for team locks. The final workload audited all 450 traces and confirmed attempts
including warm-up, with 26,100 tokens, ₹13.674375 in fixture charges and no financial holds. The separate
fallback, cancellation and interrupted-stream cases passed. The 50 ms target remains unmet. Neither the
lighter probes nor the discarded accounting experiment established a sustained latency improvement on
this shared host.

For production scaling, reproduce the single-team workload with the final probes on production-equivalent
Linux. Profile pool checkout, lock holding time and WAL flushes during synchronized arrivals and completions.
Shortening or combining SQL within the budget admission and settlement critical sections is the next
candidate if the same lock profile recurs. Keep durable reservation fencing, atomic tenant budgets and
idempotent settlement as the acceptance criteria for any such change.

## Verify and roll back

The final locked Python 3.13.15 run passed **324 non-live tests in 256.01 seconds**. Five live tests were
deselected and no selected test was skipped. The suite used a verified empty dedicated PostgreSQL 17.10
database with pgvector 0.8.2 and isolated Redis 7.4.12. Alembic upgrade, downgrade, re-upgrade and drift
checks passed. The initial run reached all selected tests and uncovered one asynchronous assertion error
in the new pacing test. After correction, both the isolated focused check and the full rerun passed.
Ruff lint, Ruff format, and the development, release and benchmark Compose validations passed. The idle
readiness failure and recovery checks, rollback compatibility and the mock network resilience cases also
passed.

### Windows PowerShell

Run from the repository root with PowerShell 7. The release layout below keeps only its edge on loopback port
18988. Use a separate Compose project and check that port and the release bridge subnet are free. Build the
revision under test. For paired comparisons, use the same edge image and allow at least 25 seconds after full
readiness before sampling.

```powershell
$d = @('compose','--env-file','benchmarks/idle.env','-p','tomato-perf-idle','-f','compose.yaml','-f','deploy/compose.release.yaml')
docker @d config --quiet
docker @d build gateway edge
docker @d up -d --wait db redis
docker @d run --rm -T migrate
docker @d up -d --no-build --wait --wait-timeout 240
Start-Sleep -Seconds 25
python scripts/profile_idle.py --project tomato-perf-idle --duration 120 --interval 2 --output idle.json
```

For database and stream activity, run these commands immediately before and after sampling.

```powershell
docker @d exec -T db psql -U tomato -d tomato -Atc "SELECT xact_commit, xact_rollback FROM pg_stat_database WHERE datname = current_database()"
docker @d exec -T redis redis-cli INFO commandstats | Select-String 'cmdstat_(xreadgroup|xautoclaim|ping|set):'
```

When finished, clean up the disposable idle project with `docker @d down --volumes`.

For a fresh regression run, use isolated PostgreSQL 17/pgvector and Redis containers on unused ports. Confirm
the container labels or names, loopback bindings, database identity and an empty public schema before running
tests. The suite owns the database's migration round trip. The following starts only disposable stores with
synthetic credentials.

```powershell
docker run -d --name tomato-perf-test-db -p 127.0.0.1:55437:5432 -e POSTGRES_USER=tomato_regression -e POSTGRES_PASSWORD=isolated-performance-regression -e POSTGRES_DB=tomato_perf_regression_test pgvector/pgvector:0.8.2-pg17
docker run -d --name tomato-perf-test-redis -p 127.0.0.1:56387:6379 redis:7.4.12-alpine
docker port tomato-perf-test-db
docker port tomato-perf-test-redis
docker exec tomato-perf-test-db psql -U tomato_regression -d tomato_perf_regression_test -Atc "select current_database(), current_user, (select count(*) from pg_tables where schemaname='public');"
docker exec tomato-perf-test-redis redis-cli DBSIZE
$env:TOMATO_TEST_DATABASE_URL = 'postgresql+asyncpg://tomato_regression:isolated-performance-regression@127.0.0.1:55437/tomato_perf_regression_test'
$env:TOMATO_TEST_REDIS_URL = 'redis://127.0.0.1:56387/0'
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked python -m pytest -ra -m "not live"
docker rm -f -v tomato-perf-test-db tomato-perf-test-redis
```

Wait for PostgreSQL to finish initialization before reading identity or running tests. The expected table and
Redis key counts are both zero.

### Linux production operator checks

Capture idle CPU and memory on the GCP VM with the read-only sampler before the release and repeat after a
warm-up period of at least 25 seconds. Run each sample during a comparable idle window. The script records
per-container samples, restart counts, recent probe durations and Linux host CPU from `/proc/stat`.
Use the established deployment runbook and a new tag for any production rollout. [Deployment runbook](../DEPLOYMENT.md)

```bash
cd /opt/tomato
sudo python3 scripts/profile_idle.py --project tomato-production --duration 120 --interval 2 --output idle.json
sudo bash deploy/release.sh verify
sudo docker compose --env-file /etc/tomato/production.env -p tomato-production \
  -f compose.yaml -f deploy/compose.release.yaml exec -T eval-worker python -S -m tomato.worker_health
sudo docker compose --env-file /etc/tomato/production.env -p tomato-production \
  -f compose.yaml -f deploy/compose.release.yaml exec -T trace-worker python -S -m tomato.worker_health
```

After enabling pacing, confirm replica settings match and use the current team/route limits to plan an
operator-approved evaluation. Compare failure codes, scoring coverage, provider attempts and ledger evidence
against the historical production run. Confirm the gateway latency and idle findings on production-equivalent
hardware before making a capacity claim.

Disable pacing by removing the entries or setting `EVALUATION_PROVIDER_RPM={}` and recreating evaluation
workers with the usual release configuration. No migration is required. To roll back all changes, run
`sudo bash deploy/release.sh rollback "$PREVIOUS_TAG"` with the retained images and the protected deployment
environment. The Compose worker health command uses the original standalone check on an older image.
Existing reservations and cell claims follow the standard recovery and reconciliation paths.

No paid provider calls were made during this work. All benchmark upstreams were synthetic services on an
isolated internal Docker network. No changes were deployed to GCP.





