# Architecture

## Gateway and control plane

- **Gateway** authenticates against PostgreSQL using the shared key module. Each request releases the database session before any generation I/O. The gateway can continue serving active credentials while the control-plane HTTP service is offline.
- **Control plane** exposes separately authenticated administration for teams, keys, budgets and routing policy configuration. PostgreSQL commits team and key writes. The evaluator endpoint creates its team and single key in one transaction.
- **Shared packages** contain Pydantic HTTP contracts, SQLAlchemy models, key operations and runtime infrastructure. Each FastAPI service owns an async SQLAlchemy pool and Redis client for its lifespan. Authentication reads team policy with the credential lookup, so a control-plane update affects the next request without a configuration cache.
- **Routing** filters candidates by request capabilities, validates tool continuation affinity, and ranks compatible deployments by the team's policy. A compatible requested alias gets first preference. The planner uses bounded attempts and jittered backoff within a shared logical deadline. Redis guards admission and stores latency observations across gateway replicas. [Routing and provider compatibility](adr/0001-provider-compatibility.md), [Distributed breaker](adr/0003-distributed-circuit-breaker.md)
- **Provider registry** owns a pooled HTTPX async client per enabled provider. Azure OpenAI v1 uses deployment names, direct OpenAI uses model IDs, and Gemini uses its OpenAI-compatible endpoint. Typed provider failures carry sanitized category, upstream status and retry delay. Transient failures can fall back. An upstream authentication or configuration failure can try an alternative provider once its own candidates have been excluded.
- **Streaming** buffers role and filter-annotation events until it sees content, a refusal, a tool-call delta or a terminal choice. It discards the prefix on eligible pre-commit failure. After commitment the selected provider owns the entire stream. Success requires a terminal upstream choice and upstream `[DONE]`. Client disconnect closes upstream resources and leaves breaker failure counts unchanged. [Stream commitment](adr/0002-stream-commitment.md)
- **Evidence and privacy** use generated request IDs, sanitized candidate scores and attempt outcomes. Each request holds attempt counts, latency and actual upstream usage in memory, including usage observed on a failed attempt. Raw customer payloads, auth headers and upstream error bodies stay out of logs. Phase 3 extends baseline message redaction to nested payloads and downstream data sinks.

## Planned services and flows

| Service | Responsibility |
| --- | --- |
| Trace worker | Consume Redis Streams consumer groups, deduplicate request and attempt events, persist redacted telemetry and acknowledge after commit. Keep trace writes off the gateway response path. |
| Evaluation worker | Schedule and record background prompt/model comparisons, call the gateway, score accuracy from fixtures and collect latency and settled cost. |
| Refund agent | Use a mock orders store and application-owned tools for lookup and refund resolution. Call the gateway for all LLM requests. |
| Admin frontend | React, TypeScript, Tailwind and Shadcn on Firebase Hosting. Read the control plane for teams, keys, policies, traces, budgets and evaluations. |

The future gateway will resolve tenant and prompt context, apply guardrails, check rate and budget eligibility, and check a cache keyed by tenant and request semantics. Requests requiring generation enter the routing engine with a bounded time and retry budget. Once a stream has emitted response content, fallback cannot append a second provider's completion. Actual usage is settled against a durable reservation independent of trace delivery. Phase 3 will introduce Azure OpenAI embeddings for tenant-isolated semantic caching.

Docker Compose supports local services and a future Compute Engine deployment. Production deployment will require private data networks, TLS, credentials from a secret store and infrastructure protection before opening any public gateway surface.
