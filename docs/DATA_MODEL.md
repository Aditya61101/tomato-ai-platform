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

## Phase 4 Turn 1 persistence

Revision `0005_prompts_datasets` adds six tables. It leaves Phase 0–3 tables in place.

| Table | Ownership and integrity |
| --- | --- |
| `prompts` | Team UUID FK and unique team/identifier. A nullable composite production FK points to a numbered version of the same prompt. |
| `prompt_versions` | Immutable version UUID, prompt FK, unique positive version number per prompt, and JSONB messages and variable definitions. |
| `prompt_promotions` | UUID, prompt, current and previous version, and timestamp. Composite FKs constrain both version references to the same prompt. |
| `evaluation_datasets` | Team UUID FK and unique team/identifier. |
| `dataset_snapshots` | Immutable snapshot UUID, dataset FK, unique positive version number per dataset, and bounded case count. |
| `dataset_cases` | Composite snapshot/identifier key, unique bounded position within the snapshot, and JSONB case data. |

A short row lock on the parent serializes number allocation in each collection. Prompt promotion uses the same parent lock as append, and it writes its history in the pointer update transaction. The API only appends versions and snapshots. A future run can pin the immutable prompt version and dataset snapshot UUIDs. Trace details store resolved prompt metadata in the existing JSONB column.

Downgrade to `0004_guardrails_cache` drops the six Phase 4 tables and their contents. Lower downgrades remain subject to the Phase 3 embedding accounting restriction.

## Phase 4 Turn 2 persistence

| Table | Purpose and integrity constraints |
| --- | --- |
| `evaluation_runs` | Team, key, prompt and immutable snapshot references, frozen model fingerprints and parameters, scoring strategy, lifecycle timestamps and durable publication time. The team/idempotency key is unique. |
| `evaluation_cells` | Unique run/version/alias/case combination, immutable version and case references, lease, execution identity, stable gateway request ID and bounded score/failure metadata. Composite foreign keys keep the case within the run's snapshot. Revision `0007_score_reason` adds a nullable, bounded diagnostic code. Historical cells can have no diagnostic. |

Revision `0006_evaluation_runs` introduces durable runs and cells. The usage ledger retains financial evidence and the trace pipeline retains attempt metadata. Both correlate on the existing request ID. Reconciliation appears in subsequent reads. Downgrade to `0005_prompts_datasets` drops runs and cells while preserving the registry, snapshots, usage and traces.

## Phase 5 refund persistence

Revision `0008_refund_orders` adds `refund_orders`. Each synthetic order has an owner, item, delivery and report times, evidence flag, amount in paise, state, and optional offer or resolution reference, expiry and timestamps. Demo sessions use a derived owner identifier and isolated copies of a persona's orders. Session expiry is tied to their report time. Session issuance prunes old copies and bounds total temporary orders.

Revision `0009_refund_memory` adds explicit declines and a unique nullable conversation UUID, expiry, bounded JSONB summaries and a short-lived turn lease. Row locks serialize state transitions. A final confirmation or decline fences out a late model turn. Conversation history contains bounded intent, action and outcome summaries.

## Phase 6B.1 evaluator persistence

Revision `0010_evaluator_scope` adds a server-owned `teams.is_evaluator` flag and a partial index for marked teams. The backfill recognizes the evaluator key name with either the hook's original UUID-form team name or matching team and key creation timestamps from the original transaction. Public provisioning sets the flag atomically with key issuance. Team inactivity preserves its contribution to the aggregate.

The aggregate cap sums confirmed INR, reserved INR, unconfirmed INR and unpriced-attempt counters across evaluator teams and all their usage windows. Evaluator admission takes a PostgreSQL advisory transaction lock after the team row lock. Settlement, expiry recovery and reconciliation take the same locks. The aggregate therefore uses the same durable counters as team accounting, including reservations for embeddings, retries and structured repairs. [Evaluator accounting ADR](adr/0008-public-evaluator-accounting.md)
