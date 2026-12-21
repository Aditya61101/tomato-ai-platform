# ADR 0002 — Commit SSE after a substantive event

**Status** Accepted in Phase 1.

Before writing headers, buffer recognized provider annotations and role-only events until an attempt produces content, a refusal, a tool-call delta or a terminal choice. Cap the pre-commit stage by elapsed time, event count, and serialized bytes. Bound individual upstream SSE frames separately. A transient pre-commit failure discards the attempt's prefix before an eligible retry or fallback. Safety or content-filter evidence prevents fallback intended to bypass the outcome.

After commitment, forward only the selected provider's events. A provider error or truncated stream yields a sanitized SSE error followed by EOF. A normal terminal choice followed by upstream `[DONE]` permits a public `[DONE]`. Client disconnect cancels the reader and releases upstream resources. Partial usage stays unavailable unless the provider reported it. When the provider supports streaming usage, request it internally and only publish counts when the client requests them.

Committing after any valid event would make a metadata-only failure visible as a partial provider response. Buffering the full completion would increase latency and memory use. The first meaningful event is the boundary between transparent fallback and a single-provider response.
