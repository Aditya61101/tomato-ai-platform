# Gateway integration

## Source and scope

| Source | Commit |
| --- | --- |
| Common main baseline | `3022999c53d980231378e33c9adcf551d4702e4f` |
| Accounting optimization | `035b8ad4a5e9100fc5291a8a3abf071ed604f126` |
| Connection reuse | `10b000bfdb320cffbf12627ec8f0c309c0a77134` |

Integrate both branch histories in `perf/gateway-integration`. The only
textual merge conflicts were in architecture, acceptance criteria and the AI
usage log; the concurrent changes to the Phase 2 tests merged without textual
conflicts. Both implementations and their branch-specific reports are retained.
No new dependencies or migration are introduced by the integration.

- Accounting reduces the ordinary attempt's measured SQL statements from 20
  to 13 (excluding authentication, pre-ping and transaction control). It still
  commits reserve, dispatch and settle separately, preserves lock order and
  retains recoverable, idempotent financial evidence.
- Connection reuse uses explicit per-provider pool limits (100 total, 60 idle,
  initially 30 s idle expiry, now 4 s) and bounded best-effort HTTP tail draining after valid
  upstream SSE completion (default 50 ms and 64 KiB, checked per read). The
  transport opt-out remains available; caller cancellation propagates.
- Valid upstream usage is settled durably before a successful downstream
  `[DONE]`. Unusable HTTP tails do not trigger an extra provider dispatch.
  Financial failure semantics, fallback, retries, tenant isolation, guardrails,
  cache/embedding accounting and asynchronous trace publication remain in
  place. No asynchronous settlement or provider quota redesign is included.

## Verification

Both source heads had successful GitHub CI at integration time. The integrated
non-live selection ran on Python 3.13.5 with the saved locked-package
environment: **300 passed, 105 skipped, five live cases deselected**, with one
existing MCP/Pydantic warning. Ruff lint and formatting checks passed.

Three additional variants of the real-store terminal-write regression use the
actual compatible provider over HTTPX mock transport: stalled, failed and
oversized HTTP tails after a valid SSE terminal. They check one upstream
dispatch, released holds, exact confirmed provider usage visible from another
session before downstream DONE, and bounded cleanup. Existing local
mock-accounting counterparts and loopback TLS tests passed. The three new
variants require PostgreSQL and Redis and were among the skipped tests.
The workspace has no Docker, PostgreSQL or Redis executables; the combined
pinned-image CI run is the full-store verification gate. Do not interpret the
local skip count as a full integration pass.

## Performance evidence and release gate

The accounting branch's separate laptop benchmark observed closed-loop median
trial gateway-added DONE p95 decrease from 3,009.1 to 2,583.3 ms (14.2%).
Staggered p95 was inconclusive: baseline 209.8 ms, candidate 275.2 ms in the
first pass and 188.144 ms on the repeat. Connection reuse demonstrated 100
local TLS streams over 50 connections using a 250 ms test drain allowance;
the gateway default remains 50 ms. These are separate experiments, not
measurements of the integrated runtime. Do not add their gains or infer
under-50 ms compliance.

Before deployment, compare the common baseline and this candidate in separate
fresh mock-provider Compose projects on the same GCP VM. Repeat the original
50-request closed-loop and the independently scheduled 120 ms staggered
workloads, using identical gateway workers, host resources, mock delays and
request counts. Record gateway-added TTFT and DONE tails, client EOF,
successful streams, peak/mean concurrency, provider peer connections (where
supported), ledger/trace reconciliation and resource usage. Compare all
trial results, not the best run. Do not substitute staggered performance for
the original burst target. Keep the production database and Redis untouched.

The initial integration did not measure combined target-host latency. The
subsequent operator-provided GCP comparison and diagnostic are recorded below.
The final matched comparison of the corrected defaults is recorded in the last
section; the under-50 ms p95 objective remains unmet. No paid provider calls,
production configuration changes or deployment were performed during integration.

## GCP matched-input comparison and keepalive diagnostic (26 December 2026)

The operator ran fresh, isolated benchmark projects on the existing GCP VM,
with production still running separately. The comparison used the common
baseline above and integration commit
`de9ea52443c2fa0bef0d4ddf55afa5d685e12777`; its pinned-image CI passed
([run 51920843896](https://github.com/Aditya61101/tomato-ai-platform/actions/runs/51920843896)).
The supplied archives were `tomato-gateway-comparison.tar.gz` and
`tomato-keepalive-4s.tar(1).gz`. The latter records the exact integration
commit and effective pool settings of 100 total, 60 idle, four-second idle
expiry and 0.05 s drain. All reports used Python 3.13.15, PostgreSQL 17.10,
pgvector 0.8.2, one team, a 60 ms mock TTFT delay, 110 ms ordinary chunk
delay and two-second sustained chunk delay; monotonic clock validation passed.

Each sustained trial schedules 200 requests. Closed loop maintains 50
in-flight clients; staggered uses independent 120 ms arrivals. Values below
are gateway-added DONE p95 in milliseconds, not total user-visible latency.
The median is a median of trial percentiles, not a pooled-request percentile.

| Build / schedule | Trial 1 | Trial 2 | Trial 3 | Trial 4 | Trial 5 | Median trial p95 | Validated streams |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Baseline / closed loop | 2,125.122 | 2,594.714 | 2,760.965 | — | — | 2,594.714 | 600/600 |
| Integration, 30 s / closed loop | 2,353.822 | 2,322.074 | 2,569.366 | — | — | 2,353.822 | 597/600 |
| Baseline / staggered | 220.423 | 1,176.481 | 272.474 | — | — | 272.474 | 600/600 |
| Integration, 30 s / staggered | 1,229.201 | 181.044 | 1,460.204 | — | — | 1,229.201 | 600/600 |
| Integration, 4 s / closed loop | 2,435.526 | 2,729.180 | 2,885.306 | 2,255.056 | 2,011.349 | 2,435.526 | 1,000/1,000 |

The 30-second closed-loop comparison returned HTTP 200 for all requests, but
one request per trial returned the unexpected secondary model. The 650
normal requests including warm-up matched 650 traces and 653 attempts.
There were three unexpected fallbacks and three financial hold anomalies;
confirmed tokens remained 37,700, and confirmed mock charges were
₹19.66982875 instead of the all-primary ₹19.751875. The benchmark therefore
failed its normal-path integrity check. Both baseline invocations and the
30-second staggered invocation passed their normal-path integrity checks.
The separately scheduled intentional resilience scenarios passed in both
closed-loop builds. The unexpected fallbacks are not evidence of a duplicate
confirmed charge; the exact historical failure category was not retained.

An independent Claude investigation reported reproducing transport failures
with a 30-second client idle expiry and a five-second mock server idle
allowance (4/450 requests with simulated CPU load, versus 0/450 at four
seconds). This is operator-provided evidence, not an independently rerun
experiment in this workspace. A stale connection selected while the server
closes it is a plausible cause, not a proven classification of the three
historical attempts. The conservative fix changes only idle expiry from
30 to 4 seconds across Python settings, development and benchmark Compose
defaults, and the environment template. Production inherits the base
Compose value; explicit operator overrides still take precedence. No
retry, timeout, financial settlement, or active stream behavior is changed.

The subsequent four-second diagnostic passed all five closed-loop trials,
with **1,050 normal requests including warm-up, 1,050 traces, 1,050 confirmed
attempts, 60,900 confirmed tokens and ₹31.906875 in simulated charges**.
There were zero unexpected fallbacks, normal-path integrity errors,
outstanding financial holds, invalid timing samples, or post-run pool
checkouts/in-flight requests. The failed-attempt query returned zero rows
and the driver exited zero. Each sustained trial observed 200 valid
upstream calls over 50 distinct peer connections and reached 50 open
streams. The shortened idle expiry preserved reuse during sustained load;
it can retire idle connections more frequently during sparse traffic.
No intentional resilience cases were rerun in this diagnostic.

| Closed-loop metric (median trial percentiles unless noted) | Baseline | 30 s candidate | 4 s diagnostic |
| --- | ---: | ---: | ---: |
| Gateway-added DONE p50 (ms) | 1,241.109 | 1,417.922 | 1,103.978 |
| Gateway-added DONE p95 (ms) | 2,594.714 | 2,353.822 | 2,435.526 |
| Gateway-added DONE p99 (ms) | 2,858.115 | 2,816.252 | 2,510.136 |
| Client EOF p95 (ms) | 8,888.204 | 8,840.899 | 9,058.395 |
| Mean successful req/s across trials | 6.283 | 6.073 | 6.306 |

The four-second diagnostic's median trial DONE p95 was 6.1% lower than
baseline and 3.5% higher than the 30-second candidate. These are different
invocations with unequal trial counts and host contention; no isolated
latency effect of the expiry change is claimed. The 30-second staggered
comparison had highly variable tails, and the four-second staggered
workload has not yet been measured. All 17 sustained trials missed 50 ms.
The candidate's 30-second timing population excludes its three failed
validation samples.

The four-second diagnostic recorded 199 one-second `vmstat` samples
(excluding the initial since-boot summary): mean user+system CPU 53.9%,
p95 approximately 97%, mean steal 0.38%, mean I/O wait 0.65%, maximum
run queue 17, 60 samples with more than two runnable processes, no swap
traffic and minimum reported free memory approximately 4.55 GiB.
This indicates short CPU contention bursts, not continuous saturation.
The host-level samples do not isolate gateway CPU or PostgreSQL lock wait
contributions. Direct-to-mock timings also varied between trials.

For the permanent default change, the local non-live selection passed
**301 tests**, with 105 PostgreSQL/Redis integration tests skipped, five live
tests deselected and one existing MCP/Pydantic warning. Ruff lint and format
passed. A new real TLS regression verifies immediate reuse and replacement
after the four-second idle expiry while the server still holds the old
connection open; the existing TLS, gateway settlement, opt-out and explicit
environment override regressions also passed. The new commit's full
pinned-image CI is a separate gate; this workspace cannot execute the
real-store or Compose integration checks.

The next release gate is an alternating baseline versus corrected-candidate
comparison on the same VM, five trials per build and schedule where time
permits, with fresh stores, identical workloads, source and effective
configuration recorded, and failed-attempt evidence captured before cleanup.
Both the original closed-loop and staggered workloads must be reported.
No benchmark requests used a paid provider, and production state was not
modified by these mock tests.

## Final paired GCP comparison (26 December 2026)

The operator supplied `tomato-final-gateway-comparison.tar.gz` (SHA-256
`aec1970d533fc58bd38f880432b76d65ee270eaca8ee5e4a1deefcdc461f3023`).
The final comparison uses the common baseline
`3022999c53d980231378e33c9adcf551d4702e4f` and corrected candidate
`a37097004d9aba21b13ad53fe5c68a833f791635` (successful
[CI run 51939856020](https://github.com/Aditya61101/tomato-ai-platform/actions/runs/51939856020)).
All 20 individual trial directories contain the exact commit, JSON report,
driver exit status, logs and host observations. The results were inspected
from the operator-supplied archive, not rerun by the documenting agent.

### Workload and integrity

Five trials per build and schedule, each in a fresh disposable Compose project
on the shared 2-vCPU GCP VM with production running separately. Each invocation
uses one team, 50 gateway warm-up requests, 50 direct warm-up requests, a
100-request direct-to-mock stage and 200 sustained gateway requests. The
closed-loop stage maintains 50 in-flight clients; the staggered stage
schedules independent arrivals every 120 ms. Python 3.13.15, PostgreSQL 17.10,
pgvector 0.8.2, TLS mock delays (60 ms TTFT, 110 ms ordinary and 2 s sustained
chunk delay) and the monotonic clock checks match across the reports.
The candidate reports 100 total / 60 idle provider connections,
4 s idle expiry and 50 ms bounded drain; the baseline does not report
the new pool or peer telemetry.

| Normal-path verification | Baseline | Corrected candidate | Total |
| --- | ---: | ---: | ---: |
| Trial invocations with exit code 0 | 10/10 | 10/10 | 20/20 |
| Sustained streams completed | 2,000/2,000 | 2,000/2,000 | 4,000/4,000 |
| Gateway requests including warm-up | 2,500 | 2,500 | 5,000 |
| Correlated traces | 2,500 | 2,500 | 5,000 |
| Confirmed ledger attempts | 2,500 | 2,500 | 5,000 |
| Confirmed tokens | 145,000 | 145,000 | 290,000 |
| Simulated confirmed INR | 75.96875 | 75.96875 | 151.9375 |
| Unexpected fallback / integrity errors | 0 | 0 | 0 |
| Invalid timing samples | 0 | 0 | 0 |
| Post-audit pool checkouts / in-flight requests | 0 | 0 | 0 |

All measured normal streams returned the expected model and HTTP 200. The
normal ledger/trace reconciliation precedes intentional fault injection.
The fifth closed-loop trial of each build separately passed three resilience
cases: pre-commit fallback (unconfirmed primary, confirmed secondary),
committed truncation (unconfirmed) and cancellation (unconfirmed). Each
reported three correlated traces, zero resilience errors and four attempt
records across those three scenarios. Those expected holds are not normal-path
accounting anomalies. The other 18 invocations returned zero failed-attempt
rows. No provider charges were incurred; the INR above is synthetic ledger
accounting. Production was not reconfigured or deployed for this comparison.

### Gateway-added latency

All values are in milliseconds. The summary uses the median of the five
trial-level percentiles (not a percentile pooled across requests). The primary
metric subtracts the matched mock span from gateway entry-through-DONE;
it excludes client-side scheduling/networking. See the
[measurement boundaries](../benchmarks/GATEWAY_LOAD_TEST.md#measurement-boundaries).

| Schedule / build | Trial 1 p95 | Trial 2 p95 | Trial 3 p95 | Trial 4 p95 | Trial 5 p95 | Median p95 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Closed loop / baseline | 3227.175 | 2674.672 | 2686.393 | 3019.496 | 2359.142 | 2686.393 |
| Closed loop / candidate | 2549.192 | 2194.779 | 2460.881 | 2514.846 | 2586.952 | 2514.846 |
| Staggered / baseline | 308.600 | 302.193 | 332.195 | 150.643 | 271.163 | 302.193 |
| Staggered / candidate | 122.244 | 176.781 | 136.233 | 119.969 | 98.211 | 122.244 |

| Median trial metric | Closed baseline | Closed candidate | Staggered baseline | Staggered candidate |
| --- | ---: | ---: | ---: | ---: |
| Gateway-added DONE p50 | 1626.665 | 1418.951 | 76.423 | 59.734 |
| Gateway-added DONE p95 | 2686.393 | 2514.846 | 302.193 | 122.244 |
| Gateway-added DONE p99 | 2901.530 | 2657.766 | 404.231 | 160.361 |
| Gateway-added TTFT p95 | 1967.956 | 1866.717 | 253.621 | 92.028 |
| Pre-provider p95 | 1964.920 | 1856.262 | 248.520 | 90.333 |
| Post-provider p95 | 961.131 | 833.226 | 111.994 | 51.419 |
| Client EOF p95 | 9303.924 | 8778.249 | 6387.720 | 6199.793 |
| Direct-to-mock client EOF p95 | 961.774 | 938.171 | 1072.959 | 1254.360 |

Candidate median DONE p95 decreases **6.4% under closed-loop traffic** (four
of five matched trial indices improve) and **59.5% under staggered traffic**
(all five improve). Closed-loop trial five regresses. The separate pre/post
percentiles are not additive. Both builds reached peak 50 open streams in
every closed-loop trial. Staggered peaks were 54/55/54/52/55 for baseline and
52/53/52/53/52 for candidate. The candidate observed 200 valid upstream calls
per sustained trial over 51/50/50/50/50 distinct closed-loop peers and
53/54/52/53/52 staggered peers. This demonstrates retained reuse, not a
direct count of TLS handshakes or a measured baseline connection reduction.

### Remaining target gap and limitations

| Schedule | Candidate median p95 | Excess over 50 ms | Multiple of 50 ms | Further reduction to 50 ms |
| --- | ---: | ---: | ---: | ---: |
| Closed loop | 2514.846 ms | 2464.846 ms | 50.30x | 98.0% |
| Staggered | 122.244 ms | 72.244 ms | 2.44x | 59.1% |
| Best staggered trial (not median) | 98.211 ms | 48.211 ms | 1.96x | 49.1% |

**The original under-50 ms p95 objective is unmet in every trial.**
The percentage reductions are to exactly 50 ms; a strict under-50 ms target
requires marginally more improvement. Staggered evidence does not replace
the original closed-loop burst workload.

The one-second host vmstat samples (excluding initial since-boot samples)
showed mean user+system CPU of approximately 60%/58% (closed baseline/candidate)
and 59%/57% (staggered). Maximum runnable queues were 18/17 and 14/11,
respectively, above the two available vCPUs. Mean steal was below 0.2%
and mean I/O wait below 1%. Even direct mock client EOF varied across
builds. These observations support intermittent host contention but do
not isolate CPU scheduling, PostgreSQL commit/lock latency, or the separate
causal impact of either optimization. The results are synthetic,
single-team, private-network measurements with co-located dependencies;
they are not a public HTTPS, live-provider, multi-tenant or production SLO
measurement.

### Release decision

The matched corrected-candidate correctness and comparison gate is now
complete: all normal streams and both resilience sets passed without the
earlier unexpected fallback/hold regression. The integrated optimizations
show improvement without a changed durable DONE contract. Recommend merging
after documentation CI succeeds, with the latency target explicitly open.
Do not defer settlement, weaken accounting, or claim 50 ms compliance to
force a release. Future latency work should isolate CPU/DB contention and
repeat both workloads on appropriate hardware. No runtime code or production
configuration was changed by this documentation follow-up.

## References

- [Accounting optimization](ACCOUNTING_OPTIMIZATION_REPORT.md)
- [Connection reuse](GATEWAY_CONNECTION_REUSE_REPORT.md)
- [Gateway benchmark instructions](../benchmarks/GATEWAY_LOAD_TEST.md)
