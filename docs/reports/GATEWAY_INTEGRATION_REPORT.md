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
  30 s idle expiry) and bounded best-effort HTTP tail draining after valid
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

The target-host combined latency result is **unmeasured**. The under-50 ms
p95 gate remains open. No paid provider calls, production configuration
changes or deployment were performed during integration.

## References

- [Accounting optimization](ACCOUNTING_OPTIMIZATION_REPORT.md)
- [Connection reuse](GATEWAY_CONNECTION_REUSE_REPORT.md)
- [Gateway benchmark instructions](../benchmarks/GATEWAY_LOAD_TEST.md)
