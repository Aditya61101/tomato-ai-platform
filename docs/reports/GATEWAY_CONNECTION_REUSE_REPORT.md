# Gateway connection reuse

## Scope and decision

The local latency investigation found three durable accounting transactions per
provider attempt and serial team locks to be the primary bottlenecks. It also
observed frequent TLS connections because the compatible adapter returned on a
valid SSE `[DONE]` while HTTP end-of-body could remain unread. Its temporary
drain and idle-pool experiments reduced connection churn but did not consistently
improve gateway p95. The accounting optimization is an independent branch.

The provider client still lives for the gateway process lifetime, with one
separate pool per configured provider. The HTTPX limits are now explicit and
configurable. TLS verification, credentials, proxy rejection, route selection,
provider error mapping before logical completion, and the independent embedding
client are unchanged.

For native SSE, the adapter continues validating chunks and requires both a
terminal choice and upstream `[DONE]`. It then consumes the remaining data from
the same HTTPX byte iterator without parsing or forwarding it. The drain is
best effort, limited to 50 ms and 64 KiB of additional received bytes by default.
The byte bound is checked per read, so a final transport chunk can overshoot it.
No list or buffer of trailing content is retained. Unexpected content encodings
skip this optimization. Bytes already read into the parser are discarded as
before. HTTPX decides whether a socket is reusable at HTTP EOF.

The router supplies its existing absolute attempt deadline to the streaming
adapter, including a shorter gateway or half-open probe deadline. If the
optional drain and a 10 ms cleanup margin do not fit, the adapter skips draining.
A slow, malformed or oversized HTTP tail forfeits reuse. A transport close
error after a valid logical terminal does not create another generation attempt.
External cancellation continues to propagate through the existing settlement and
trace path. No detached task or extra generation request is created. The
optional drain occurs before returning the upstream iterator, so it can add
latency before durable settlement. The overall request deadline remains in
force. The downstream terminal frame still follows successful settlement.
Malformed, interrupted or unfinished SSE before a valid terminal still follows
the existing error and fallback rules.

## Configuration

| Setting | Candidate default | Valid range |
| --- | ---: | --- |
| PROVIDER_MAX_CONNECTIONS | 100 | 1–512 per provider |
| PROVIDER_MAX_KEEPALIVE_CONNECTIONS | 60 | 0–512, no greater than maximum connections |
| PROVIDER_KEEPALIVE_EXPIRY_SECONDS | 4 | Greater than zero, at most 120 |
| PROVIDER_STREAM_DRAIN_SECONDS | 0.05 | 0–0.25; zero disables drain |

These limits apply per provider, per gateway process. More gateway replicas
multiply the possible connections. Existing production environments without
explicit settings receive the Compose defaults. The initial 30-second setting
was shortened after the GCP candidate produced unexpected pre-commit fallbacks
under closed-loop load. Four seconds is below the benchmark server's five-second
idle allowance; the [integration report](GATEWAY_INTEGRATION_REPORT.md) records
the operator's successful diagnostic. This reduces stale-idle-socket race risk
but does not guarantee that a remote provider cannot close a connection. It
does not limit active streams. Existing explicit overrides remain authoritative.
To restore the previous
transport behavior for an isolated trial, use 100 total, 20 idle, 5 seconds
expiry, and zero drain. No database migration or credential rotation is needed.
Do not reduce provider or gateway deadlines as a workaround.

## Verification

A real HTTP/1.1 loopback server used a temporary trusted TLS certificate,
chunked encoding, a separately delayed HTTP end-of-body, and a trailer. The
tests counted accepted TLS connections and validated actual parsed usage.

| Scenario | Result |
| --- | --- |
| Azure and Gemini, two sequential streams each, drain disabled | Two TLS connections per provider |
| Azure and Gemini, same streams with bounded drain | One TLS connection per provider |
| Gemini, two waves of 50 concurrent streams with drain enabled | 100 completed streams over 50 TLS connections |
| Missing HTTP EOF or abruptly closed tail | Both logical completions succeeded; two distinct connections |
| Stalled, failed, exact-cap and oversized trailing body, and close failure | Valid terminal usage preserved; cleanup bounded |
| Near attempt deadline | Optional drain skipped |
| External cancellation during drain | Cancellation propagated and response closed |
| Gateway tests with slow, failed and oversized tail | One generation attempt; settlement invoked once with actual usage; success terminal follows settlement |
| Injected accounting failure after each of those tails | Sanitized accounting error and no downstream DONE |
| Benchmark peer metrics | Distinct connections measured without changing timing or success accounting |

The transport tests use a 250 ms drain cap in the ordinary real TLS connection
reuse and 50-stream tests to avoid treating test-runner scheduling jitter as a
failure of connection pooling. Missing-EOF tests use the actual 50 ms default;
settings, bounds, and zero opt-out are covered separately. These socket tests
are not an end-to-end gateway latency benchmark.

The non-live selection in this workspace ran on Python 3.13.5 with the saved
locked-package environment. **300 passed, 98 skipped, and five paid cases
deselected**. The skipped cases require PostgreSQL/pgvector or real Redis.
Ruff lint and format checks passed. The existing MCP protocol test reported an
incomplete-field-definition warning from pydantic-settings. Docker, PostgreSQL
and Redis executables are unavailable in this workspace, so exact Python
3.13.15 locked CI, real-store integration tests, Compose validation, and paired
GCP benchmarks remain the release gates. No paid requests or production changes
were made.

## Matched GCP benchmark

The benchmark gateway now uses the same HTTPX pool settings as the application,
with its own verified local certificate trust context. Its JSON records the
effective pool settings and distinct upstream HTTP peer connections per
successful scenario. The peer count estimates connection reuse. It cannot count
TLS handshakes that fail before HTTP, and a peer may be reused from an earlier
stage. Use the real TLS tests for direct socket-count evidence.

Run the existing closed-loop and staggered commands using a fresh isolated
benchmark project for each comparison. For the reference set
`PROVIDER_MAX_CONNECTIONS=100`, `PROVIDER_MAX_KEEPALIVE_CONNECTIONS=20`,
`PROVIDER_KEEPALIVE_EXPIRY_SECONDS=5`, and `PROVIDER_STREAM_DRAIN_SECONDS=0`
before starting Compose. For the corrected candidate use 100, 60, 4, and 0.05.
Retain the same trial count, mock delays, teams, worker count, host resource
allocation and benchmark settings. Compare both the gateway-added DONE and
client EOF percentiles, successful streams, connection observations,
and accounting/trace integrity. This compares the settings of the new transport
implementation. The archived stock GCP measurements remain historical evidence.

[Benchmark workload and commands](../benchmarks/GATEWAY_LOAD_TEST.md).
No latency improvement or under-50 ms compliance is claimed from the local
socket checks. Merge and deploy only after the full integration and matched
target-host verification results support the change.
