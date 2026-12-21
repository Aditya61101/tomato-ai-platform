# Architecture

## Phase 0

- **Gateway** authenticates against PostgreSQL using the shared key module. Each request releases the database session before any generation I/O. The gateway can continue serving active credentials while the control-plane HTTP service is offline.
- **Control plane** exposes separately authenticated administration for teams, keys, budgets and routing policy configuration. PostgreSQL commits team and key writes. The evaluator endpoint creates its team and single key in one transaction.
- **Shared packages** contain Pydantic HTTP contracts, SQLAlchemy models, key operations and runtime infrastructure. Uvicorn serves each FastAPI application with a lifespan-managed async SQLAlchemy pool and Redis client. Redis readiness is checked now, and Redis Streams are planned for worker delivery.
- **Provider registry** owns one pooled HTTPX async client per enabled provider. Azure OpenAI v1 uses deployment names, direct OpenAI uses model IDs, and Gemini uses its OpenAI-compatible endpoint. Each attempt has connection and read timeouts and an absolute upstream deadline. Retries are explicitly deferred to routing work.
- **Streaming** prefetches one validated chunk before sending HTTP 200. Later failures emit a sanitized SSE error and close the stream. Success requires a terminal upstream choice and upstream `[DONE]`. Client disconnect cancels the stream reader and closes upstream resources.
- **Privacy** uses generated request IDs and fixed error messages. Raw customer payloads, auth headers and upstream error bodies are omitted from application logs. Baseline text redaction runs before provider transport. Phase 3 extends coverage to nested payloads and downstream data sinks.

## Planned services and flows

| Service | Responsibility |
| --- | --- |
| Trace worker | Consume Redis Streams consumer groups, deduplicate request and attempt events, persist redacted telemetry and acknowledge after commit. Keep trace writes off the gateway response path. |
| Evaluation worker | Schedule and record background prompt/model comparisons, call the gateway, score accuracy from fixtures and collect latency and settled cost. |
| Refund agent | Use a mock orders store and application-owned tools for lookup and refund resolution. Call the gateway for all LLM requests. |
| Admin frontend | React, TypeScript, Tailwind and Shadcn on Firebase Hosting. Read the control plane for teams, keys, policies, traces, budgets and evaluations. |

The future gateway will resolve tenant and prompt context, apply guardrails, check rate and budget eligibility, and check a cache keyed by tenant and request semantics. Requests requiring generation enter the routing engine with a bounded time and retry budget. Once a stream has emitted response content, fallback cannot append a second provider's completion. Actual usage is settled against a durable reservation independent of trace delivery. Phase 3 will introduce Azure OpenAI embeddings for tenant-isolated semantic caching.

Docker Compose supports local services and a future Compute Engine deployment. Production deployment will require private data networks, TLS, credentials from a secret store and infrastructure protection before opening any public gateway surface.
