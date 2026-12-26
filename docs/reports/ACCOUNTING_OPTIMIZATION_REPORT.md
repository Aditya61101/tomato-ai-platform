# Gateway accounting optimization

Branch `perf/accounting-optimization` started at `3022999c53d980231378e33c9adcf551d4702e4f`, verified against GitHub main before implementation. The earlier gateway investigation measured accounting as the dominant cost for the worst burst requests, with contention across three transactions sharing a team lock and the gateway connection pool. Its merged-dispatch and larger-pool experiments had mixed burst results. This branch reduces work while keeping the existing state transitions.

## Implementation

| Transaction | Previous path | Optimized path |
| --- | --- | --- |
| Reserve | Load team ORM entity, read existing reservation, read database clock, then read the window | Lock and project the four team policy fields. In a fresh statement, use one database clock sample to derive the UTC month and fetch replay identity and the matching window. Apply the existing budget checks and persist the hold. |
| Dispatch | Look up the owning team ID, lock its ORM entity, lock and load the reservation, read the clock, then update | Join by reservation ID to lock only the owning team and obtain evaluator status. Lock the reservation by ID, then update a still-live `reserved` row with database time and `RETURNING`. |
| Settle | Look up the team ID, lock the team and reservation, read the ledger and window, then read the clock and write the changes | Use the same narrower team lookup. Read the locked reservation and any ledger row, apply exact numeric deltas in PostgreSQL without fetching the window, and write database time with the normal ledger write. An evidence-bearing reconciliation still captures one database instant for both timestamps. |

The team lock precedes the optional evaluator advisory lock and any reservation or window lock. Reads of mutable accounting state use a new SQL statement after taking the corresponding earlier lock, so they can see commits made while waiting. Dispatch checks the lease after acquiring the reservation lock. A duplicate dispatch receives `accounting_unavailable` and authorizes no second outbound request. Reconciliation filters by owning team before locking. Same-team budget admission, provider-reported counts, pricing snapshots, the original UTC window, and the ledger's idempotent replay rules remain authoritative. The gateway, embeddings and structured-output repair continue to share this accounting path.

There are still three durable commits for each normal provider attempt. The change reduces SQL round trips and ORM materialization while holding the locks and using a pool connection. It leaves worker count, pool capacity, Redis RPM, upstream HTTP handling and the successful settlement-before-DONE boundary as configured. The branch requires no migration.

## Crash recovery and design choices

| Boundary | Durable result and recovery |
| --- | --- |
| Before reserve commit | Neither a usable reservation nor a provider call exists. |
| After reserve commit, before dispatch commit | The durable state is `reserved`. Expiry releases the estimate when no live attempt advanced the state. |
| After dispatch commit, before provider call | The state is `dispatched`. A live caller can release a provably unsent attempt. Recovery after process loss has only the durable state and conservatively holds the estimate as `unconfirmed`. |
| Connection failure | The existing adapter's provably nonbillable classification can release a hold. Uncertain transport failure retains it. |
| After a provider might have received the request | Recovery or cancellation retains uncertain exposure. Reported usage can confirm the actual charge. Missing usage stays explicit. |
| Duplicate or stale dispatch | A conditional transition allows only one winner before the lease expires. A stale or already-dispatched reservation authorizes no send. |
| Retry or fallback | Each outbound attempt keeps a separate reservation, durable dispatch and settlement. The optimized SQL adds no outbound retry. |
| Settlement or reconciliation replay | The reservation lock and single ledger row gate the balance deltas. A duplicate confirmed settlement or matching reconciliation returns existing evidence. |
| Worker restart | Expiry locks and checks the current reservation before releasing `reserved` or recording `unconfirmed` for `dispatched`. An operator can reconcile that hold against provider evidence. |

A combined transaction that inserts a reservation already marked dispatched would treat crashes immediately after admission commit as uncertain even if the provider had never been contacted. In exchange it would remove one commit, one checkout and one team/advisory lock pass. Making it safe would require a dependable dispatch winner, expiry fencing and agreement on that earlier conservative boundary. The prior prototype established the performance mechanism and did not establish production recovery correctness. This branch preserves the separate transactions.

Increasing the pool ceiling did not reliably improve the earlier burst workload. A weaker team lock allowed same-team trace foreign-key inserts to proceed in a controlled experiment but did not improve gateway p95. Those changes are outside this branch. Settlement remains in the critical path because downstream DONE acknowledges durable financial completion.

## Evaluator accounting

The existing advisory lock still covers evaluator writes and the lifetime spend check. It continues to include confirmed, reserved, unconfirmed and unpriced exposure from all evaluator teams and windows. The preceding investigation measured 2.13 sampled advisory waiters with ten evaluator teams, and 660 ms p95 summed advisory wait per request on that diagnostic. An isolated aggregate query measured 0.193 ms at ten evaluator windows and 96.9 ms on 120,000 additional synthetic windows. Neither the query nor the evaluator budget model changed in this branch.

A new candidate diagnostic used ten evaluator teams, a shared synthetic INR cap and two strict waves of 50. All 100 measured streams completed with peak overlap of 50 and 2,884 ms DONE p95. Including warm-up, 130 requests reconciled with traces and confirmed ledger attempts. Across 217 snapshots there were 1.77 advisory and 1.00 team-lock waiters per snapshot. Three advisory acquisitions per attempt summed to 666 ms p95 client wall time. The aggregate spend SQL itself measured 15.7 ms p95 client wall time across 100 executions. This preserves the earlier diagnosis of contention at the shared advisory boundary.

A follow-up could maintain a PostgreSQL cohort row and use a conditional atomic update at reservation. It would need exact deltas from settlement, release, expiry and administrative reconciliation, including unpriced exposure and actual overrun. The row still serializes writers, but removes the lifetime scan under the shared accounting boundary. An Alembic migration would need a consistent backfill and reconciliation against historical windows, compatible writer rollout, a rollback plan and a concurrent exact-cap test. Redis remains outside financial authority.

## Verification methodology

The candidate runtime was built from the accounting change in `092c5218435faf2cf488dc10e3c1d86328fffe6a`. The baseline and candidate input hashes matched for the uv lock, Compose benchmark, driver, mock and clock code. Both runs used the permanent benchmark without changes, the same uniquely named internal Compose project, fresh volumes per build, synthetic credentials, and the same 60 ms first-token and 2 s sustained inter-chunk mock delays. The driver warmed each invocation. Each workload scheduled 200 requests per trial. Closed loop used 50 concurrent requests with replacement at EOF. Staggered used independent 120 ms arrivals. Gateway-added time used the existing correlated ASGI and mock spans, validated against the Linux boot ID and equal monotonic offset. Peak open counts use first meaningful SSE through DONE. The mean includes ramp-up and drain.

The machine ran Windows with Docker Desktop Engine 29.1.2 on WSL2, Intel i5-1035G1 with four physical cores and eight logical CPUs, and 9.60 GiB RAM allotted to Docker. The mock stack used Python 3.13.15, PostgreSQL 17.10 with pgvector 0.8.2, and Redis 7.4.12 with AOF. One Uvicorn process used 5 persistent PostgreSQL connections and 10 overflow slots with pre-ping. The pre-existing development stack stayed running. Candidate and paired baseline acceptance trials ran sequentially after the suite. An initial baseline overlapped targeted verification and is retained as diagnostic context.

A separate instrumented strict-wave pass timed each accounting method, SQL statements, commits, pool queues and team-lock queries. PostgreSQL lock waits were sampled during that pass. These measurements include scheduler and SQL-driver effects. They explain the mechanism and are separate from the stock workload timings.

The complete locked non-live run passed **372 tests**, with five live tests deselected, against an initially empty pgvector test database and a separate Redis. The migration round trip and drift checks run in the test fixture. Ruff lint and format checks passed. Four new cases cover racing dispatch and settlement, failure on each side of the dispatch commit and restart recovery, and committed ledger evidence before the final SSE write. The existing tests exercise team/key/evaluator concurrency and budget limits, pricing, retries and fallback, provider usage and cancellation, unavailable usage, reconciliation, embedding and structured repair. The initial full test run surfaced a missing model field in the new SSE test fixture. The corrected full rerun passed.

## Measured results

Latency is p50 / p95 / p99 in milliseconds. Client EOF includes provider generation. Open SSE is peak / mean.

### 50-request closed loop

| Build | Trial | Success | Failure | Open SSE | Req/s | Added TTFT | Added DONE | Client EOF |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Baseline | 1 | 200 | 0 | 50 / 38.30 | 6.03 | 1,394.0 / 2,004.4 / 2,492.8 | 1,692.3 / 3,045.8 / 3,190.0 | 7,770.5 / 9,286.5 / 9,668.8 |
| Baseline | 2 | 200 | 0 | 50 / 38.05 | 5.9 | 1,471.6 / 2,166.1 / 2,441.5 | 2,057.8 / 3,009.1 / 3,166.1 | 8,255.8 / 9,311.7 / 9,639.1 |
| Baseline | 3 | 200 | 0 | 50 / 38.99 | 6.24 | 944.0 / 2,223.2 / 2,271.6 | 1,247.8 / 2,888.7 / 3,023.6 | 7,321.6 / 9,168.7 / 9,484.0 |
| Candidate | 1 | 200 | 0 | 50 / 38.04 | 6.08 | 1,085.0 / 2,246.4 / 2,285.8 | 1,273.1 / 2,768.3 / 2,896.8 | 7,406.9 / 9,533.4 / 9,647.0 |
| Candidate | 2 | 200 | 0 | 50 / 39.13 | 6.27 | 791.7 / 1,837.3 / 1,882.7 | 1,080.3 / 2,583.3 / 2,847.4 | 7,181.3 / 8,852.9 / 9,177.4 |
| Candidate | 3 | 200 | 0 | 50 / 39.37 | 6.21 | 1,139.0 / 1,639.1 / 1,778.2 | 1,418.1 / 2,323.7 / 2,543.3 | 7,515.7 / 8,526.3 / 8,632.1 |

Median trial DONE p95 was 3,009.1 ms at baseline and 2,583.3 ms on the candidate (14.2% lower).
For each build, 650 gateway streams including warm-up matched 650 confirmed attempts and 650 traces, with 37,700 confirmed tokens and ₹19.751875 in mock charges. No residual checkout, financial hold or timing issue was reported on this normal path.

### Fixed 120 ms arrivals

| Build | Trial | Success | Failure | Open SSE | Req/s | Added TTFT | Added DONE | Client EOF |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Baseline | 1 | 200 | 0 | 56 / 40.38 | 6.66 | 67.6 / 371.0 / 618.6 | 109.3 / 491.9 / 718.3 | 6,181.7 / 6,574.3 / 6,795.0 |
| Baseline | 2 | 200 | 0 | 53 / 40.27 | 6.66 | 66.1 / 160.6 / 270.6 | 112.2 / 209.8 / 294.7 | 6,184.9 / 6,283.5 / 6,367.4 |
| Baseline | 3 | 200 | 0 | 53 / 40.24 | 6.66 | 66.1 / 169.9 / 224.0 | 106.9 / 206.8 / 250.6 | 6,178.4 / 6,285.9 / 6,325.4 |
| Candidate | 1 | 200 | 0 | 57 / 40.17 | 6.65 | 71.3 / 546.6 / 728.1 | 110.8 / 570.2 / 757.4 | 6,184.8 / 6,706.5 / 6,908.4 |
| Candidate | 2 | 200 | 0 | 53 / 40.18 | 6.64 | 63.2 / 211.9 / 344.8 | 109.7 / 275.2 / 370.7 | 6,181.4 / 6,364.9 / 6,455.2 |
| Candidate | 3 | 200 | 0 | 55 / 40.20 | 6.65 | 58.4 / 198.6 / 351.5 | 98.0 / 238.7 / 460.9 | 6,172.2 / 6,318.4 / 6,536.1 |

Median trial DONE p95 was 209.8 ms at baseline and 275.2 ms on the candidate (31.2% higher).
For each build, 650 gateway streams including warm-up matched 650 confirmed attempts and 650 traces, with 37,700 confirmed tokens and ₹19.751875 in mock charges. No residual checkout, financial hold or timing issue was reported on this normal path.

### Separate instrumented strict waves

| Stage | Base SQL per request | Base stage p95 | Base pool queue p95 | Base commit p95 | Base team-lock SQL p95 | Candidate SQL per request | Candidate stage p95 | Candidate pool queue p95 | Candidate commit p95 | Candidate team-lock SQL p95 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Authentication | 1 | 428.9 | 422.777 | — | — | 1 | 596.7 | 553.918 | — | — |
| Reserve | 6 | 1,140.6 | 797.880 | 11.5 | 452.8 | 4 | 1,356.9 | 1,001.372 | 15.1 | 588.9 |
| Dispatch | 5 | 1,781.0 | 1,073.141 | 13.8 | 674.6 | 3 | 1,438.2 | 1,058.180 | 13.2 | 479.7 |
| Settle | 9 | 405.1 | 0.021 | 11.6 | 319.7 | 6 | 641.4 | 244.173 | 15.6 | 462.7 |

For each build, all 150 profiled streams completed and matched the ledger and traces. The ordinary path dropped from **20 to 13 accounting SQL statements** per attempt, or **21 to 14** including authentication. Each accounting phase recorded 150 commits for both builds. The SQL count excludes pool pre-ping and transaction control. Dispatch transaction and team-lock query p95 both fell in this profile. Reservation and settlement tails and most pool queue tails increased. Sampled PostgreSQL team-lock waiters averaged 3.59 per snapshot for baseline and 3.70 for the candidate, over 335 and 331 snapshots respectively. The team-wide bottleneck is still present. The instrumented DONE p95 was 3,205 ms baseline and 3,371 ms candidate, so this diagnostic did not reproduce the stock closed-loop latency gain.

The stock closed-loop driver passed fallback, committed interruption and cancellation audits on both builds. The success traces had the expected single charged attempt. Resilience scenarios reconciled the expected combination of confirmed and unconfirmed attempts. No provider calls left the isolated mock network.

### Resource observations

Gateway process CPU in the separate strict-wave profile was 89.1 ms per request at baseline and 95.1 ms on the candidate. Sparse load-window Docker samples showed gateway CPU median / peak of 28.6% / 97.3% at baseline and 50.8% / 156.9% on the candidate, expressed as percentages of a logical CPU. These container samples include auxiliary threads and readiness probes. Gateway working memory ranged from 75–102 MiB at baseline and 73–103 MiB on the candidate. PostgreSQL CPU median / peak was 7.2% / 31.6% at baseline and 14.1% / 84.3% on the candidate, with working memory about 53–110 MiB and 46–116 MiB. Host CPU sample peaks were 82% and 100%, respectively. Cold starts, workload phases and host/VM contention contribute to these sparse observations. There is no measured CPU or memory saving claim.

### Staggered candidate repeat

| Trial | Success | Failure | Open SSE peak / mean | Req/s | Added TTFT | Added DONE | Client EOF |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | 200 | 0 | 52 / 40.17 | 6.65 | 61.4 / 151.9 / 240.7 | 94.3 / 188.1 / 258.8 | 6168.6 / 6266.0 / 6344.6 |
| 2 | 200 | 0 | 52 / 40.24 | 6.66 | 63.3 / 167.5 / 223.1 | 103.5 / 207.9 / 258.6 | 6175.5 / 6284.6 / 6335.8 |
| 3 | 200 | 0 | 52 / 40.2 | 6.66 | 58.5 / 109.8 / 158.2 | 90.5 / 152.0 / 189.9 | 6162.3 / 6224.6 / 6270.1 |

The repeat median trial DONE p95 was **188.144 ms**, compared with 275.2 ms on the first candidate pass and 209.8 ms on the baseline. The repeat audited 650 ledger attempts and 650 traces. Integrity errors were {}. The repeat fell below baseline after the first candidate pass finished above it. The staggered p95 effect was inconclusive.

## Release position

The closed-loop benchmark improved and the under-50 ms gate remains unmet. Repeat both schedules on the target GCP VM before making a production claim. Prioritize the remaining same-team and evaluator lock sections. No paid requests, production changes or GCP deployments were performed.
