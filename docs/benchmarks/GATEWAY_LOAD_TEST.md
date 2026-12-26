# Gateway streaming load test

## Workload and isolation

```mermaid
flowchart LR
    Driver[Closed-loop SSE client] -->|Warm-up and load| Gateway[Production gateway and ASGI timer]
    Driver -->|Direct baseline| Mock[HTTPS OpenAI-compatible mock]
    Driver -->|Create one team and key| Control[Control API]
    Gateway -->|Azure and Gemini HTTP adapters| Mock
    Gateway -->|Key, budgets, ledger| DB[(PostgreSQL with pgvector)]
    Gateway -->|RPM, circuit state, trace stream| Redis[(Redis)]
    Redis -->|Async trace delivery| Worker[Trace worker]
    Worker --> DB
    Driver -->|Read-only verification| DB
```

The benchmark uses its own internal Compose network, database, Redis, TLS certificate and synthetic credentials. The
gateway uses its normal authentication, routing, guardrails, Redis RPM, reservations, durable settlement, SSE code
and asynchronous tracing. It receives a synthetic email and the mock rejects any raw email that reaches it. All
streaming requests explicitly bypass caching. The primary workload keeps one team and one 30,000-RPM key with a
10-million-token budget and ₹10,000 budget to avoid unrelated throttles while retaining same-team accounting
contention. The representative fixture prices are Azure USD 2.50/15.00 and Gemini USD 0.25/1.50 per million
input/output tokens at ₹85/USD. These are synthetic prices for this benchmark.

The mock implements authenticated HTTPS for both real HTTP adapters. It sends three response fragments including
a unique request marker, a stop choice, a usage event with 41 prompt and 17 completion tokens, and exactly one
`[DONE]` marker. Defaults are a 60 ms initial sleep and a 110 ms sleep after each content fragment. Both are
configurable through `BENCHMARK_TTFT_SECONDS` and `BENCHMARK_CHUNK_SECONDS`. The sustained run uses
`BENCHMARK_SUSTAINED_CHUNK_SECONDS`, which defaults to two seconds. Longer streams let the benchmark
measure open SSE overlap even during serialized admission. The failure scenario returns a
429 with `Retry-After: 3` from the Azure path before commitment, truncates a separate stream after content, and
cancels another stream after the client sees content. It runs after the successful-path ledger and trace audit.

Each invocation warms 50 direct and 50 gateway requests at concurrency 10 and excludes those samples. Each
default trial then measures 100 direct requests at 50, 25 gateway requests at 1, 25 at 10, 50 at 25, 100 at 50,
and 200 in a separate sustained run at 50. Each worker immediately starts a replacement request when its client
finishes. Peak open SSE counts overlap from the first content event through `[DONE]`. The separate peak in-flight
count includes requests still waiting for first content. Throughput is successful requests per elapsed closed-loop
second. Normal-path trace and ledger verification includes gateway warm-up requests.

The opt-in `--arrival-pattern staggered --arrival-interval-ms 120` replaces only the sustained stage with independent fixed arrivals. Warm-up, direct mock baseline and optional short-stream sweep remain closed-loop. At the default six-second mock duration, 120 ms targets approximately 50 open streams; actual peak and mean overlap are measured, not guaranteed. There is no driver worker semaphore for staggered arrivals, although the HTTP client limits its connection pool to 60 and each stream retains its timeout. The report records scheduled rate, actual schedule lateness, achieved throughput, peak in-flight and peak open streams. Elapsed throughput includes ramp-up and draining, so it is not the scheduled arrival rate.

## Measurement boundaries

Benchmark-only ASGI instrumentation records monotonic nanoseconds at request entry and immediately before sending
each meaningful content event and `[DONE]`. The client correlates gateway spans by gateway request ID and mock spans
by the synthetic request marker and deployment. The driver checks that both server processes share a Linux boot ID
and `CLOCK_MONOTONIC` offset, not necessarily the same time namespace identifier. Different Linux time namespaces with equal offsets share comparable monotonic timestamps. The driver checks identity before warm-up and after each measured gateway scenario, records the evidence in JSON and fails closed on missing identity, different boot IDs or different offsets.

| Metric | Boundary |
| --- | --- |
| Client end-to-end | Before sending the request to HTTP EOF. This includes client scheduling and the local network. |
| Client TTFT / DONE | Before sending to the first meaningful content / terminal SSE marker parsed by the client. |
| Mock TTFT / DONE | Mock ASGI request entry to its first content / terminal ASGI send. |
| Gateway pre-provider | Gateway ASGI entry to mock ASGI entry. Includes authentication, routing, budget admission and the outbound hop. |
| Gateway-added TTFT | Gateway entry to first content send, minus the matched mock entry-to-first-content duration. |
| Gateway-added DONE | Gateway entry to terminal send, minus the matched mock entry-to-terminal duration. Equivalently pre-provider plus post-provider on the same request. This is the primary metric. |
| Gateway post-provider | Mock terminal ASGI send to gateway terminal ASGI send. Includes read completion, durable settlement and breaker update. |
| Chunk forwarding | Each mock content send to the corresponding gateway send. Includes local transport and adapter processing. |

The full-response metric excludes the entire measured mock span, including gateway work that overlaps upstream
streaming. Chunk forwarding measures that delay separately. The outer metric includes the outbound leg and
final upstream-to-gateway delivery. It excludes client queueing and client-side networking. Both measurements
stop at the ASGI send boundary. Percentiles use linear interpolation at sorted index `(n−1)p`. Missing and negative
spans are counted as measurement failures. Every successful stream is expected in the latency population.

## Results

The host was Windows build 26300 on an Intel Core i5-1035G1, running Docker Desktop Engine 29.1.2
and Compose 2.40.3. The WSL2 Linux VM reported eight logical CPUs and 9.60 GiB available to Docker.
PostgreSQL 17.10 used the pgvector 0.8.2 image. Redis was 7.4.12 with AOF enabled. Gateway, control,
mock and driver ran on Python 3.13.15. PostgreSQL allowed 100 connections. The gateway kept its
normal pool and timeout settings. Developer containers shared the host. Requests reached the gateway
directly over the private Compose network. The benchmark did not exercise Nginx or GCP ingress.

### Baseline concurrency sweep

Both baseline trials had 100% stream completion and zero HTTP errors, timeouts, malformed or truncated
streams, or invalid timing samples. Each value pair below gives trial 1 and trial 2.

| Scenario | Requests per trial | Peak open SSE | Successful req/s | Client TTFT p95 ms | Client EOF p95 ms | Mock DONE p95 ms | Gateway-added DONE p95 ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Direct at 50 | 100 | 36 / 28 | 31.55 / 20.13 | 1,688.6 / 3,376.6 | 1,999.6 / 3,738.6 | 477.4 / 532.4 | — |
| Gateway at 1 | 25 | 1 / 1 | 1.93 / 2.06 | 236.6 / 167.4 | 671.5 / 548.3 | 408.1 / 400.1 | 237.1 / 139.6 |
| Gateway at 10 | 25 | 10 / 10 | 10.09 / 8.80 | 550.5 / 674.7 | 1,040.9 / 1,220.3 | 400.5 / 403.3 | 590.8 / 816.8 |
| Gateway at 25 | 50 | 23 / 23 | 9.97 / 8.34 | 1,802.5 / 2,148.8 | 3,215.3 / 3,517.0 | 411.7 / 421.9 | 2,594.4 / 2,957.6 |
| Gateway at 50, short streams | 100 | 43 / 44 | 13.21 / 13.98 | 2,897.4 / 2,810.7 | 4,562.4 / 3,622.8 | 410.6 / 405.4 | 4,158.5 / 3,137.4 |
| Gateway at 50, sustained | 200 | 50 / 50 | 5.70 / 5.76 | 3,106.5 / 2,725.3 | 10,190.3 / 9,411.1 | 6,077.7 / 6,079.9 | 3,072.1 / 2,707.3 |

### Sustained comparison

The final configuration used the original accounting path and the new readiness probes. It ran fresh stores,
one team and the same fixture delays. In both trials the client and mock each reached 50 simultaneous
open SSE streams, with 50 client requests in flight at peak. All 400 measured gateway streams completed.
The gateway-added p95 target of **under 50 ms remains unmet**.

| Build and trial | Completed | Peak / mean open SSE | Successful req/s |
| --- | ---: | ---: | ---: |
| Baseline 1 | 200/200 | 50 / 36.98 | 5.70 |
| Baseline 2 | 200/200 | 50 / 37.24 | 5.76 |
| Final 1 | 200/200 | 50 / 36.09 | 5.39 |
| Final 2 | 200/200 | 50 / 35.51 | 5.31 |

Each latency entry is p50 / p95 / p99 in milliseconds.

| Sustained trial | Gateway-added TTFT | Gateway-added DONE | Client TTFT | Client DONE | Mock DONE |
| --- | ---: | ---: | ---: | ---: | ---: |
| Baseline 1 | 1,408.5 / 2,310.8 / 2,490.3 | 1,997.9 / 3,072.1 / 3,374.9 | 1,584.9 / 3,106.5 / 3,261.3 | 8,231.0 / 10,188.4 / 10,575.7 | 6,068.9 / 6,077.7 / 6,089.1 |
| Baseline 2 | 1,342.9 / 1,887.6 / 2,145.5 | 1,807.5 / 2,707.3 / 2,844.6 | 1,483.8 / 2,725.3 / 2,852.4 | 7,972.0 / 9,410.1 / 9,690.2 | 6,068.7 / 6,079.9 / 6,103.0 |
| Final 1 | 1,810.2 / 2,754.0 / 2,986.0 | 2,632.1 / 3,640.6 / 4,150.8 | 2,002.4 / 2,825.0 / 3,057.1 | 8,761.7 / 10,079.2 / 10,661.2 | 6,069.2 / 6,078.3 / 6,084.6 |
| Final 2 | 1,701.2 / 2,865.3 / 3,276.9 | 2,527.2 / 4,014.4 / 4,470.9 | 1,825.1 / 3,220.5 / 3,393.2 | 8,619.4 / 10,560.8 / 11,002.5 | 6,070.5 / 6,088.0 / 6,138.4 |

Final client EOF p95 was 10,080.7/10,562.4 ms. Pre-provider p95 was 2,751.0/2,859.4 ms,
post-provider p95 was 1,700.2/1,530.5 ms, and individual chunk-forwarding p95 was 9.1/12.0 ms.
The pre-provider and post-provider quantiles describe separate distributions. The primary quantile uses
the sum on each request before calculating p95. Final direct-to-mock runs completed 100/100 each,
peaked at 50/46 open SSE streams, and measured 443.7/409.0 ms mock DONE p95 and 1,999.2/1,043.4 ms
client EOF p95 for the short fixture.

### Accounting lock experiment

The experiment removed the team-row lock from the dispatch-only transition and combined the reservation-to-team
lookup with the existing team lock for ledger writers. It used the same probe configuration as the baseline.
Sustained p95 changed from 3,072/2,707 ms to 2,154/3,771 ms. A third sustained run measured 4,025 ms.
All three sustained runs reached 50 open streams and completed 200/200. The experimental short-stream
50-request-concurrency stages completed 100/100 and 68/100, with gateway-added p95 of 4,582/7,489 ms.
The second short stage had five HTTP 503s and 27 committed SSE accounting errors without DONE. Across that
experimental invocation, the financial audit conservatively counted 23 attempts with no confirmed usage
and found 850 request traces. The code change was reverted.

An additional ten-team diagnostic of the experimental image reached 50 open streams, with a mean of 31.44
open and 196/200 completions. It measured 6,481 ms p95 gateway-added overhead and reduced average team-lock
waiters to 0.52 per observed PostgreSQL snapshot. The single-team repeat averaged 4.14. The diagnostic
separates team contention from remaining host and database pressure. It did not demonstrate a latency gain
from distributing traffic across ten teams.

A 60-second resource sample taken during the experimental invocation included short and sustained stages.
The gateway used 71.84% mean and 176.56% peak CPU with 92.3 MiB mean RAM. Comparable figures were 19.90%,
64.71%, and 86.6 MiB for PostgreSQL, 5.56%, 24.02%, and 4.8 MiB for Redis, and 58.05%, 167.88%, and
82.8 MiB for the trace worker, whose experimental probes still used the standalone check. CPU is percent
of one logical CPU. Sampled resource use includes startup of probe processes and varies with host load.

### Integrity and resilience

Baseline accounting reconciled 850 gateway requests including warm-up, 850 traces and 850 confirmed
reservations and ledger attempts. The ledger held 49,300 confirmed tokens and exactly ₹25.829375.
There were no unconfirmed holds, outstanding reservations, successful-stream client-cancelled traces,
duplicate request IDs or fallback in the baseline. The successful stream markers, terminal choices,
usage frames and DONE events all matched the synthetic fixture.

The final workload audited 450 requests including warm-up, with 450 traces and 450 confirmed ledger attempts.
The ledger recorded 26,100 tokens and exactly ₹13.674375, with zero financial holds on that path.
All final direct and sustained streams had zero HTTP errors, timeouts, malformed events, truncations or
invalid timing spans. Gateway pool checkouts, gateway/mock in-flight requests and Redis trace stream
length were all zero after completion.

The separate resilience scenario passed in both builds. A pre-commit 429 from the Azure route triggered a
successful Gemini fallback with deterministic usage. A mock disconnect after the first content
fragment produced a sanitized SSE error and EOF. A client cancellation produced a cancelled trace.
The committed interruption and cancellation had one attempt each, with no fallback. The mock rate
limit, interruption and cancellation each left an expected conservative unconfirmed reservation.
The confirmed fallback charge matched the Gemini fixture price.

## Reproduce in PowerShell

Run from the repository root. Use a fresh project name if the default benchmark project already exists.

```powershell
docker compose --env-file benchmarks/compose.env -p tomato-gateway-benchmark -f compose.benchmark.yaml config --quiet
docker compose --env-file benchmarks/compose.env -p tomato-gateway-benchmark -f compose.benchmark.yaml build gateway
docker compose --env-file benchmarks/compose.env -p tomato-gateway-benchmark -f compose.benchmark.yaml up -d --no-build --wait --wait-timeout 180
docker compose --env-file benchmarks/compose.env -p tomato-gateway-benchmark -f compose.benchmark.yaml run --no-deps --rm -T driver python /app/scripts/benchmark_gateway.py --resilience > gateway-load.json
```

The driver prints per-scenario summaries to stderr and writes JSON to stdout. It exits nonzero on stream,
measurement, accounting or trace validation failures. The 50 ms threshold is assessed from the JSON. Add
`--sustained-only --trials 1 --teams 10` for a separate team-contention diagnostic. The primary scenario uses
one team. Add `--sample-db` to count PostgreSQL wait observations during sustained load with a separate
read-only query loop. In a second terminal, capture load resources by passing the long-running services
to `python scripts/profile_idle.py --containers ... --duration 60 --interval 2 --output gateway-cpu.json`.
The same Compose commands run in Bash.

The original backend was built from revision `16e7e20`. To reproduce the baseline, build that checkout
and select its image with `BENCHMARK_BACKEND_IMAGE`. The baseline and lock experiment used five-second
HTTP probes with `python -S` and `urllib.request.urlopen`, and a 20-second interval with a 15-second timeout
for the trace worker's standalone `python -m tomato.observability.worker --check`. The final benchmark
uses the worker socket probe and the updated HTTP probe intervals.

Once finished, remove only the disposable benchmark project and its volumes.

```powershell
docker compose --env-file benchmarks/compose.env -p tomato-gateway-benchmark -f compose.benchmark.yaml down --volumes
```



## GCP baseline (25 December 2026)

Operator-provided consolidated JSON from deployed source `a9f6da959ea9427f6587858af51c444502cbde2d`,
release `agents-a9f6da959ea9`: Ubuntu GCP VM, 2 logical CPUs (Xeon 2.20 GHz),
7.7 GiB RAM, PostgreSQL 17.10, pgvector 0.8.2, Redis 7.4.12, Python 3.13.15.
Production remained running on the same VM; benchmark services, network, volumes and credentials
were isolated. No real provider calls or production accounting mutations were part of the workload.
The original clock guard rejected different time namespace IDs even though boot IDs and offsets
matched. The operator patched only the isolated instrumentation/driver and used a temporary
fixed-arrival wrapper for staggered trials. The native arrival flag and permanent validation
now reproduce that design; the numbers below are the earlier measured baseline, not new measurements.

| Workload / trial | Complete | Peak / mean open SSE | Gateway added TTFT p95 (ms) | Gateway added DONE p95 (ms) | Pre-provider p95 (ms) | Post-provider p95 (ms) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Closed-loop sustained 1 | 200/200 | 50 / 39.27 | 1765.361 | 2184.700 | 1762.386 | 830.616 |
| Closed-loop sustained 2 | 200/200 | 50 / 40.21 | 1465.828 | 2154.487 | 1463.578 | 763.847 |
| Closed-loop sustained 3 | 200/200 | 50 / 38.61 | 1650.079 | 2243.470 | 1647.347 | 838.477 |
| Staggered 1 | 200/200 | 52 / 40.18 | 103.903 | 131.214 | 100.641 | 64.254 |
| Staggered 2 | 200/200 | 54 / 40.39 | 485.752 | 752.618 | 472.966 | 326.465 |
| Staggered 3 | 200/200 | 53 / 40.06 | 141.149 | 173.073 | 139.261 | 69.355 |

Closed-loop short-stream sweep gateway-added DONE p95 (ms):

| Concurrency | Trial 1 | Trial 2 | Trial 3 |
| ---: | ---: | ---: | ---: |
| 1 | 94.007 | 101.632 | 73.894 |
| 10 | 535.886 | 617.400 | 668.778 |
| 25 | 2045.950 | 1413.304 | 1948.360 |
| 50 | 3245.801 | 2773.937 | 3118.019 |

All 1,900 normal gateway requests including warm-ups (1,250 closed-loop and 650 staggered)
matched 1,900 traces and ledger entries; no reported HTTP/SSE problems, pool leaks, invalid timing
spans or integrity errors. Closed-loop resilience passed fallback, committed interruption and
cancellation. Both driver invocations exited 0. All six sustained trials missed 50 ms,
even though staggered arrivals reduced queueing. Pre- and post-provider percentiles must not
be added: they are independently calculated. Host co-location, synthetic upstream,
and single-team workload limit generalization. No public Nginx/WAN performance claim is made.
See [submission audit](../reports/SUBMISSION_COMPLIANCE_AUDIT.md).

### Native staggered reproducibility

Run from the repository root after the original closed-loop benchmark is complete and its
benchmark-only volumes removed. Use a separate project (a lowercase Compose project name)
and the same mock delay configuration, without production secrets or stores:

```bash
docker compose --env-file benchmarks/compose.env -p tomato-benchmark-staggered -f compose.benchmark.yaml build gateway
docker compose --env-file benchmarks/compose.env -p tomato-benchmark-staggered -f compose.benchmark.yaml up -d --no-build --wait --wait-timeout 180
docker compose --env-file benchmarks/compose.env -p tomato-benchmark-staggered -f compose.benchmark.yaml run --no-deps --rm -T driver python /app/scripts/benchmark_gateway.py --trials 3 --sustained 200 --sustained-only --arrival-pattern staggered --arrival-interval-ms 120 > gateway-staggered.json
docker compose --env-file benchmarks/compose.env -p tomato-benchmark-staggered -f compose.benchmark.yaml down --volumes
```

The unchanged default is closed-loop. Both workloads must be reported separately, including
unsuccessful trials. Changing the arrival interval or mock duration changes the workload.

### Optional transport comparison

The benchmark gateway uses the same pool configuration as the production
adapter and reports its effective configuration. To isolate the candidate
transport settings, compare fresh isolated benchmark projects with:

| Setting | Reference | Candidate |
| --- | ---: | ---: |
| PROVIDER_MAX_CONNECTIONS | 100 | 100 |
| PROVIDER_MAX_KEEPALIVE_CONNECTIONS | 20 | 60 |
| PROVIDER_KEEPALIVE_EXPIRY_SECONDS | 5 | 4 |
| PROVIDER_STREAM_DRAIN_SECONDS | 0 | 0.05 |

Export these values before Compose starts the gateway. The driver reports
`upstream_connection_observations` and `upstream_distinct_connections` for
successful upstream span matches. Distinct peer connections are a reuse
indicator, not a count of new TLS handshakes. Compare matched runs with both
arrival patterns and preserve the existing correctness checks and timing
definitions. The original 30-second candidate and the 4-second diagnostic
results are recorded in the [integration report](../reports/GATEWAY_INTEGRATION_REPORT.md).
Alternate fresh baseline and corrected-candidate runs, record the commit and
effective pool configuration, and capture `vmstat 1` plus any failed attempt
evidence before benchmark-only cleanup. See the [connection reuse report](../reports/GATEWAY_CONNECTION_REUSE_REPORT.md).

### Final paired GCP comparison

The corrected integrated candidate and common baseline were compared in
20 fresh isolated invocations on the same 2-vCPU GCP VM: five trials per
build and arrival pattern. All 4,000 sustained streams completed successfully;
5,000 normal requests including warm-up reconciled with confirmed attempts
and traces. Median trial gateway-added DONE p95 improved from 2,686.393 to
2,514.846 ms closed loop and 302.193 to 122.244 ms staggered. The target of
under 50 ms remains unmet. See the [full paired results, integrity evidence
and limitations](../reports/GATEWAY_INTEGRATION_REPORT.md#final-paired-gcp-comparison-26-december-2026).
