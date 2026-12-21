# Tomato AI Platform

Read the specifications in [docs](docs/) before changing service contracts. Verify new behavior at the service boundary and update acceptance status with the evidence. Phase 0 uses Python 3.13.15 and the checked-in uv lockfile.

- Keep all external network I/O on the gateway path asynchronous. Never block the event loop with synchronous provider clients.
- Use bounded timeouts and explicit cancellation handling.
- Separate HTTP contracts from provider-specific internals.
- Keep provider credentials and upstream integrations inside the gateway. The refund agent calls the gateway exclusively.
- Do not execute application-defined tools inside the gateway.
- Enforce team isolation at storage and application boundaries.
- Redact sensitive content before provider calls, embeddings, caches and telemetry.
- Avoid logging raw customer content or secrets.
- Financial accounting must not depend on best-effort telemetry.
- Preserve actual provider-reported token counts and represent unavailable usage explicitly.
- Make future budget reservation and settlement concurrency-safe and idempotent.
- Future provider fallback must never concatenate incompatible partially streamed responses.
- Trace delivery must not block request completion.
- Semantic similarity alone must never authorize an unsafe cache hit.
- Introduce abstractions only when they have a concrete responsibility.
- Report only measured benchmark results and verified capabilities.
- Mark requirements complete only after corresponding verification.
- Apply schema changes with Alembic.
