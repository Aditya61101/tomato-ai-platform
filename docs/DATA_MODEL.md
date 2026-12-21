# Data model

Alembic revision `0001_foundation` enables the `vector` extension and creates `teams` and `api_keys`. Downgrade drops the tables and preserves the vector extension because it may also support other schemas.

| Table | Fields and constraints |
| --- | --- |
| `teams` | UUID primary key, nonempty name, active flag, policy constrained to `cheapest`, `fastest` or `best_quality`, nullable exact `NUMERIC(18,6)` INR budget, nullable nonnegative `BIGINT` token budget, bounded array of blocked topics, timezone-aware creation and update timestamps. |
| `api_keys` | UUID primary key, indexed team FK with cascade, name, unique HMAC-SHA256 digest, display prefix, active flag, positive integer RPM, timezone-aware creation and optional expiry timestamps. |

The key includes an independent random display prefix and a 256-bit URL-safe secret. The server stores only the prefix and digest computed with a deployment-specific pepper. Keep the pepper stable across gateway and control-plane replicas. Changing it invalidates existing keys. Auth uses the unique digest index and the database clock to enforce expiry and team status. Administrative key operations are scoped by team ID.

Each configured route specifies a provider, alias, upstream model or deployment, enabled flag, capabilities, priority and exact-decimal input/output prices per million tokens in USD or INR. `USD_TO_INR` records the deployment's stated conversion assumption. Phase 0 makes no charges from these fields.

## Planned persistence

| Table | Purpose and integrity constraints |
| --- | --- |
| `usage_reservations` | Team, key, request ID, budget window, maximum reserved INR and tokens, expiry and state. Unique request reservation and transactional check against available balance. |
| `usage_ledger` | Team, key, request and billable attempt IDs, actual token counts, settled INR, price/FX snapshot, and settlement timestamps. Idempotent settlement keys and durable reconciliation. |
| `traces`, `trace_attempts` | Team and request IDs, redacted routing and timing metadata, provider outcomes and attempt sequence. Deduplicate stream redelivery and index team/time queries. |
| `prompts`, `prompt_versions` | Team-owned prompt identity, environment promotion pointer and immutable versioned template with variable definitions. |
| `evaluation_datasets`, `evaluation_examples` | Team-owned versioned test fixtures and scoring expectations. No raw production traffic by default. |
| `evaluation_runs`, `evaluation_results` | Version and model combinations, status, per-example outputs and aggregate accuracy, latency and cost. |
| `semantic_cache_entries` | Tenant, effective prompt/model/policy fingerprint, sanitized embedding, response, safety context, TTL and hit metrics. Filter tenant and cache eligibility before evaluating similarity. |
