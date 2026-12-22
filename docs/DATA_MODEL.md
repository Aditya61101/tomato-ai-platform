# Data model

Alembic revision `0001_foundation` enables the `vector` extension and creates `teams` and `api_keys`. Downgrade drops the tables and preserves the vector extension because it may also support other schemas.

| Table | Fields and constraints |
| --- | --- |
| `teams` | UUID primary key, nonempty name, active flag, policy constrained to `cheapest`, `fastest` or `best_quality`, nullable exact `NUMERIC(18,6)` INR budget, nullable nonnegative `BIGINT` token budget, bounded array of blocked topics, timezone-aware creation and update timestamps. |
| `api_keys` | UUID primary key, indexed team FK with cascade, name, unique HMAC-SHA256 digest, display prefix, active flag, positive integer RPM, timezone-aware creation and optional expiry timestamps. |

The key includes an independent random display prefix and a 256-bit URL-safe secret. The server stores only the prefix and digest computed with a deployment-specific pepper. Keep the pepper stable across gateway and control-plane replicas. Changing it invalidates existing keys. Auth uses the unique digest index and the database clock to enforce expiry and team status. Administrative key operations are scoped by team ID.

Each configured route specifies a provider, alias, upstream model or deployment, capabilities, priority, optional exact-decimal prices per million tokens, cold-start latency baselines and an initial quality score. `USD_TO_INR` controls conversion for comparative estimates. Phase 1 leaves the PostgreSQL schema unchanged. Redis persists expiring breaker generations and latency averages under deployment-scoped keys. [Redis state design](adr/0003-distributed-circuit-breaker.md)

## Phase 2 persistence

Alembic revision `0002_accounting_observability` adds five tables. UTC calendar months use PostgreSQL server time. Settlement keeps the reservation's original month.

| Table | Purpose |
| --- | --- |
| `team_usage_windows` | One row per team and month. Confirmed, reserved and unconfirmed token and INR counters plus an unpriced attempt count. |
| `usage_reservations` | One row per request and attempt number, with team, key, deployment, estimates, effective output cap, lease, status and pricing snapshot. |
| `usage_ledger` | One row per reservation once finalized or quarantined. Holds the reported prompt, completion and total counts, known INR charge, outcome and reconciliation evidence reference. Price and FX snapshot come from the referenced reservation. Revision `0003_usage_charge_evidence` adds nullable evidence and timestamp fields for a later charge reconciliation when usage already has its own evidence. |
| `traces` | Unique request ID, authenticated identity, routing metadata, time, status, application error code, latency and logical usage summary. |
| `trace_attempts` | One row per trace and attempt number. Holds validated metadata, timing and usage evidence. |

The team row lock serializes admissions, settlements, recovery, reconciliation and budget updates. The lock lives only within a PostgreSQL transaction. Records can move from reserved to dispatched, then to confirmed, released or unconfirmed. Recovery releases expired reserved rows and moves expired dispatched rows to unconfirmed. An authorized reconciliation can settle an unconfirmed row using authoritative evidence. A confirmed row with a null charge can also receive the missing charge. That update adds INR and removes one unpriced attempt in the reservation's original window while preserving confirmed tokens, original settlement time and earlier usage evidence. Retrying the same reconciliation returns the same result. Ledger charges use exact-decimal storage with 20 fractional digits. Token accounting uses the provider-reported total even if it differs from the component sum.

## Phase 3 persistence

Alembic revision `0004_guardrails_cache` adds `semantic_cache_entries`. The cache's unique key combines team, compatibility and exact-request fingerprints. The scope index covers team, compatibility, intent and expiry. A separate expiry index supports bounded cleanup. The pgvector column has variable width, with a constraint requiring the recorded dimensions to match the vector. Plaintext prompts are excluded. Stored responses contain the vetted answer and configured route provenance.

Existing reservations default to `operation_kind=generation`. An embedding reservation has a zero output limit, uses the same monthly budget window, and settles actual input usage or retains an unconfirmed hold. Existing traces default to empty Phase 3 details. The migration preserves usage, keys and trace records. Downgrade to Phase 2 is blocked once embedding accounting exists because Phase 2 cannot represent those records.

## Planned persistence

| Table | Purpose and integrity constraints |
| --- | --- |
| `prompts`, `prompt_versions` | Team-owned prompt identity, environment promotion pointer and immutable versioned template with variable definitions. |
| `evaluation_datasets`, `evaluation_examples` | Team-owned versioned test fixtures and scoring expectations. No raw production traffic by default. |
| `evaluation_runs`, `evaluation_results` | Version and model combinations, status, per-example outputs and aggregate accuracy, latency and cost. |
