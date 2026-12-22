# Architecture

## Gateway and control plane

- **Gateway** authenticates against PostgreSQL using the shared key module. Each request releases the database session before any generation I/O. The gateway can continue serving active credentials while the control-plane HTTP service is offline.
- **Control plane** exposes separately authenticated administration for teams, keys, budgets and routing policy configuration. PostgreSQL commits team and key writes. The evaluator endpoint creates its team and single key in one transaction.
- **Shared packages** contain Pydantic HTTP contracts, SQLAlchemy models, key operations and runtime infrastructure. Each FastAPI service owns an async SQLAlchemy pool and Redis client for its lifespan. Authentication reads team policy with the credential lookup, so a control-plane update affects the next request without a configuration cache.
- **Routing** filters candidates by request capabilities, validates tool continuation affinity, and ranks compatible deployments by the team's policy. A compatible requested alias gets first preference. The planner uses bounded attempts and jittered backoff within a shared logical deadline. Redis guards admission and stores latency observations across gateway replicas. [Routing and provider compatibility](adr/0001-provider-compatibility.md), [Distributed breaker](adr/0003-distributed-circuit-breaker.md)
- **Provider registry** owns a pooled HTTPX async client per enabled provider. Azure OpenAI v1 uses deployment names, direct OpenAI uses model IDs, and Gemini uses its OpenAI-compatible endpoint. Typed provider failures carry sanitized category, upstream status and retry delay. Transient failures can fall back. An upstream authentication or configuration failure can try an alternative provider once its own candidates have been excluded.
- **Streaming** buffers role and filter-annotation events until it sees content, a refusal, a tool-call delta or a terminal choice. It discards the prefix on eligible pre-commit failure. After commitment the selected provider owns the entire stream. Success requires a terminal upstream choice and upstream `[DONE]`. Client disconnect closes upstream resources and leaves breaker failure counts unchanged. [Stream commitment](adr/0002-stream-commitment.md)
- **Admission and settlement** run on the request path. Authenticate the key, read its RPM, and admit the logical request through a Redis rolling window. After breaker admission, PostgreSQL commits a per-attempt reservation against the team's current UTC monthly window. It records dispatch before upstream I/O and settles before another paid attempt or a terminal success. Budget rejections can consume one RPM admission. The accounting path does not depend on trace persistence.
- **Telemetry** captures bounded request and attempt metadata. The gateway enqueues without waiting for Redis. A background publisher writes to a Redis Stream. A separate trace worker validates and persists events, then acknowledges them. Pending deliveries can be reclaimed. The worker also runs an independent periodic job to recover expired reservations.
- **Privacy** uses generated request IDs and configured aliases. Trace records omit messages, completions, tool arguments, opaque provider metadata, credentials, and upstream bodies. Financial metrics read the durable ledger. Trace-based traffic and latency metrics reflect the traces that reach PostgreSQL.

## Planned services and flows

| Service | Responsibility |
| --- | --- |
| Evaluation worker | Schedule and record background prompt/model comparisons, call the gateway, score accuracy from fixtures and collect latency and settled cost. |
| Refund agent | Use a mock orders store and application-owned tools for lookup and refund resolution. Call the gateway for all LLM requests. |
| Admin frontend | React, TypeScript, Tailwind and Shadcn on Firebase Hosting. Read the control plane for teams, keys, policies, traces, budgets and evaluations. |

Phase 3 adds guardrails and a cache keyed by tenant and request semantics. Cache hits, repair attempts and embeddings can use the existing admission and settlement boundaries with their own cost semantics.

Docker Compose supports local services and a future Compute Engine deployment. Production deployment will require private data networks, TLS, credentials from a secret store and infrastructure protection before opening any public gateway surface.
