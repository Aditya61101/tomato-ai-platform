# ADR 0003 — Fence distributed breaker transitions in Redis

**Status** Accepted in Phase 1.

The breaker key is `tomato:phase1:breaker:<scope>`. Scope is an opaque digest of provider, endpoint, credential identity and upstream deployment. Aliases for the same deployment share a breaker. Distinct deployments can recover independently. A separate request-level attempt limit applies to the provider as a whole.

Atomic Lua operations use Redis server time. A CLOSED admission returns the current generation, with consecutive qualifying failures counted at completion. The threshold opens the breaker and changes the generation. OPEN skips attempts until cooldown. When an eligible request arrives, it atomically enters HALF_OPEN and obtains the sole leased probe. Probe success closes the breaker, and probe failure starts another cooldown. An expired probe can be replaced. Cancellation releases a probe without recording a failure. Every completion checks its generation, so stale replies cannot close a newer breaker or override a replacement probe. Idle keys expire.

If breaker admission or required latency reads fail, the gateway fails closed before the next paid attempt. State updates after an attempt are bounded best effort, with the probe lease as crash recovery. Qualifying failures are transport, timeout, throttling, 5xx and malformed upstream protocol. Upstream configuration failures, caller errors, safety outcomes, disconnects and injected chaos do not increment the breaker.

Latency samples use `tomato:phase1:latency:<metric>:<scope>`, an EWMA with a 24-hour idle TTL. Completion latency, streaming first meaningful event and total upstream stream time have separate metrics. The scheduler reads completion or first-event latency, and tracks total stream time for future observability. A process-local breaker or an unfenced Redis counter could admit multiple recovery probes and allow late successes to reset a newer OPEN state.
