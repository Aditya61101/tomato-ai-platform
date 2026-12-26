# API contracts

## Gateway

`POST /v1/chat/completions` requires `Authorization: Bearer <team_api_key>`. Tokens are checked for existence, active status, expiry and active team membership. The response carries a generated `X-Request-ID`. Client-supplied correlation IDs are ignored.

- Input supports `model`, `messages`, `stream`, `temperature`, either `max_tokens` or `max_completion_tokens`, function `tools`, `tool_choice`, `stream_options.include_usage`, and `response_format`. Model capabilities control which fields are available. Unknown fields, multimodal parts and invalid parameter combinations return HTTP 400.
- Text messages support system, developer, user, assistant and tool roles. Gemini candidates require compatible roles and use `max_tokens`. The gateway translates output-limit aliases only when the route declares interchangeable semantics. Routes with distinct reasoning-token semantics can require their native field.
- An enabled known model is preferred when compatible and healthy. A disabled alias returns HTTP 503. An unknown alias or `auto` uses the authenticated team's current `cheapest`, `fastest` or `best_quality` policy across enabled, compatible routes. Priority and alias order break ties.
- Clients execute tools and replay the assistant tool-call message followed by one result for each call ID. Preserve tool-call `extra_content`, including the gateway's `tomato_route` field, when the provider emits opaque metadata. The gateway verifies that metadata and replays it only to the originating deployment. Incomplete, mismatched and invalidly signed histories return HTTP 400.
- Non-streaming responses preserve upstream completion IDs, timestamps, model labels, choices, tool calls, finish reasons and usage. Unavailable usage is represented as null. Counts remain as reported, including any upstream inconsistencies.
- Successful SSE uses `text/event-stream`, JSON `data: ...\n\n` events and a final `data: [DONE]\n\n`. A bounded pre-commit buffer accepts compatible metadata and role deltas. Eligible failures there can retry or fall back. Once content, refusal, tool arguments or a terminal choice commits the response, a failure gets a sanitized JSON error event and EOF. Usage-only chunks are included when the client requests them and the provider reports usage.
- Azure prompt and completion filter annotations are forwarded as compatible chunks. Their metadata and any `content_filter` finish reason are preserved. [Azure streaming annotations](https://learn.microsoft.com/en-us/azure/foundry/openai/concepts/content-streaming)
- Errors use `{"error":{"message":"...","type":"...","param":null,"code":"..."}}`. Rate admission returns HTTP 429 with `rate_limit_exceeded` and `Retry-After`. Budget admission returns 429 with `token_budget_exceeded`, `inr_budget_exceeded` or `budget_pricing_unavailable`. After SSE commitment, a settlement failure returns an SSE error with `accounting_unavailable` and ends without `[DONE]`. Before commitment it returns HTTP 503. The provider's shaped 429 remains distinguishable from gateway admission.
- Optional aggregate provider quota uses the same error envelope. Temporary local capacity returns HTTP 429 with `provider_quota_exceeded` and a whole-second `Retry-After`. A request too large for the eligible quota returns 400 with `provider_quota_request_too_large`. Unavailable quota state returns 503 with `provider_quota_unavailable`. A pre-commit SSE rejection returns the ordinary JSON error response. A quota-denied schema repair returns the applicable quota error and preserves the original generation's settled usage.
- Provider quota skips the denied candidate before financial admission. Existing budget, upstream, and breaker errors take precedence when those paths independently prevent execution. Among local denials, store unavailability takes precedence over temporary exhaustion, then permanent oversize. If eligible candidates are temporarily exhausted, the earliest viable candidate determines `Retry-After`. Real upstream HTTP 429 retains `provider_rate_limit`. Trace `details.provider_quota_rejections` is optional and contains sanitized provider, route, operation, reason and retry delay.
- RPM applies once per logical chat request using a 60-second rolling window. A budget rejection can consume that request's RPM admission. Monthly token and INR limits share the team's UTC calendar window across all keys. Each upstream attempt has its own reservation. The gateway applies `DEFAULT_OUTPUT_TOKENS` when the client omits a limit.

Once an upstream SSE response has reported a terminal choice and `[DONE]`,
the transport may consume a bounded HTTP tail to reuse its socket. No post-terminal
data is returned to the client. This cleanup does not trigger retry or fallback and
does not defer durable accounting past downstream DONE. The gateway and provider
deadlines still apply.

The gateway checks the current team's blocked phrases before any generation, embedding or cache access. A match returns HTTP 400 with `blocked_topic`. Recognized Indian phone, email, Aadhaar-like and PAN-like strings are redacted in message text, nested tool data and provider-visible schema annotations. PII in a structural or verified opaque field returns HTTP 400 with `sensitive_structure`. Evaluator-provisioned topics use the same policy as admin-provisioned topics. These are pattern and phrase checks.

JSON Schema format requests use the supported Draft 2020-12 subset. It covers nested objects and arrays, root `$defs` with non-recursive `#/$defs/Name` references, and bounded `anyOf`, including nullable fields. Remote refs, cycles, regexes and unsupported features return HTTP 400 with `invalid_json_schema` before dispatch. Gateway acceptance does not guarantee model support. A provider can return a sanitized `provider_rejected_request`, and the gateway preserves the original constraints. Final JSON is validated before returning it or starting SSE. An invalid result can dispatch at most one separately accounted repair to the same deployment. Safety refusals and tool-only continuations remain valid outcomes. Usage describes the returned generation. The ledger includes every dispatched attempt. Native text and tool streams remain incremental. [Supported subset and limits](adr/0005-structured-output-commitment.md)

Use `X-Tomato-Cache: bypass` to skip exact and semantic lookup and storage. Eligible cache hits emit fresh completion IDs and report zero new generation tokens. SSE includes usage only on request. An embedding operation on a semantic hit appears in the ledger and trace separately from the cached generation. The [cache safety ADR](adr/0004-semantic-cache-safety.md) defines which requests qualify.

## Mandatory evaluator contracts

These routes register only if `ENABLE_EVAL_HOOKS=true`. The production environment uses independent provisioning limits and a shared INR cap. See the [deployment runbook](DEPLOYMENT.md#evaluator-and-refund-budgets).

| Method and path | Request | Success |
| --- | --- | --- |
| `POST /api/eval/team` | Optional JSON object with optional `rpm`, `budget_inr`, `blocked_topics`. The entire body may be omitted. | HTTP 200 and exactly `{"api_key":"<generated-key>"}`. Creates one team and one key atomically. Defaults to 60 RPM, no INR budget and an empty blocked-topic list. |
| `GET /api/eval/providers` | None | HTTP 200 and exactly `{"providers":["<provider-name>", ...]}`. Lists distinct enabled generation provider IDs in sorted order. IDs are `azure_openai`, `openai`, and `gemini`. |

With evaluator hooks enabled, `X-Tomato-Chaos: fail-provider=<name>` excludes every alias for that provider from the current request before any attempt. A malformed, duplicate or unknown provider header returns HTTP 400. With hooks disabled, the gateway ignores the header. Simulated failures leave the breaker and latency samples untouched. Successful evaluator-mode chat responses include `X-Tomato-Provider` and `X-Tomato-Model-Alias` for verification.

The team endpoint accepts up to 192 KiB. Configured rolling IP and global provisioning limits return HTTP 429 with `Retry-After` and `evaluator_provisioning_rate_exceeded`. The durable team ceiling returns 429 with `evaluator_provisioning_capacity_exceeded`. The provisioning switch returns 503 with `evaluator_provisioning_disabled`. Already issued keys and the provider list remain available while provisioning is paused. Paid requests from evaluator teams can receive 429 with `evaluator_budget_exceeded` or `budget_pricing_unavailable`. Per-team budgets and per-key RPM still apply.

## Control plane

All `/admin` endpoints require `Authorization: Bearer <ADMIN_TOKEN>`.

| Method and path | Purpose |
| --- | --- |
| `POST /admin/teams` | Create a team with `name` and optional `default_routing_policy`, `budget_inr`, `budget_tokens`, and `blocked_topics`. |
| `GET /admin/teams` | List teams in creation order. |
| `PATCH /admin/teams/{team_id}` | Update name, active status, policy, budgets or topics. Null clears a budget. |
| `POST /admin/teams/{team_id}/keys` | Issue a key with name, optional RPM and optional future timezone-aware expiry. Returns plaintext in `api_key` once and sets `Cache-Control: no-store`. |
| `GET /admin/teams/{team_id}/keys` | List display prefixes and key metadata for the team. |
| `PATCH /admin/teams/{team_id}/keys/{key_id}` | Update RPM or active status. Rotation means issuing a new key and disabling the previous key. |
| `GET /admin/teams/{team_id}/usage` | Current budget configuration, budget balances and paginated attempt accounting. Optional `window_start` chooses a UTC month. Historical usage uses the original month. Budget configuration reflects current team settings. |
| `POST /admin/teams/{team_id}/usage/{reservation_id}/reconcile` | Resolve an unconfirmed hold or record the missing INR charge on a confirmed attempt. Requires an `evidence_ref`. |
| `GET /admin/traces` | Metadata-only traces by optional `team_id`, `start` and `end`. |
| `GET /admin/traces/{request_id}` | A single request and its attempts. Optional `team_id` scopes the lookup and returns 404 for a mismatch. |
| `GET /admin/metrics` | Traffic, p50/p95 latency, errors, fallback, cache hits and ledger-derived spend. Optional `team_id`, `start` and `end` filter counts and breakdowns. |

List endpoints use `limit` up to 100 and `offset` up to 10,000, with `next_offset` when another supported page exists. Trace and metrics ranges default to the last 24 hours and allow a maximum of 31 days. Bounds are inclusive at `start` and exclusive at `end`. Traffic rates divide matching traced requests with the outcome by all matching traced requests. An SSE application error counts even when HTTP status is 200. Empty traffic yields null rates and percentiles. Spend uses ledger entries from attempts created within the range. Monetary values are decimal strings and missing actuals are null.

For a confirmed attempt whose ledger charge is null, send `{"outcome":"confirmed","charge_inr":"0.125","evidence_ref":"invoice:42"}`. Use the authoritative charge for that attempt, including explicit `"0"` if supported by the evidence. Reconciliation preserves the recorded token counts, settlement timestamp and provider outcome. If supplied, `usage` must match all three recorded counts. The charge updates the original UTC budget window. The usage endpoint exposes `evidence_ref` and `reconciled_at`, plus `charge_evidence_ref` and `charge_reconciled_at` when earlier usage reconciliation already has its own evidence.

For an unconfirmed hold, send `outcome: "confirmed"` with authoritative `usage`. Also provide `charge_inr` when the reservation lacks pricing. To release an unconfirmed hold based on evidence of non-billability, use `outcome: "nonbillable"`. Repeating the same reconciliation is idempotent. A legacy usage-only replay returns its original result. Use the usage endpoint to see the current charge. Conflicting resolutions return HTTP 409, while a reservation outside the supplied team returns 404.

An SSE trace records `client_cancelled` when the gateway observes an early disconnect or a failed write. Normal ASGI cleanup after a completed terminal write leaves the request outcome intact. A committed provider error retains its sanitized code. The provider attempt's outcome and accounting can differ from the downstream request outcome.

Trace details carry cache outcome, lookup time, semantic similarity, cached route provenance, redaction counts, guardrail outcome and schema repair status. Attempt and ledger payloads distinguish generation and embeddings by `operation_kind`. Metrics include exact and semantic hits, misses, bypasses, guardrail rejections and repairs. Cache hit rate uses all matching traces. Eligible hit rate uses exact hits, semantic hits and completed misses. Repair success rate uses started repairs as the denominator. Embedding and generation spend derive from the usage ledger.

An embedding connection timeout uses the sanitized `connect_timeout` failure code. Other connection-establishment errors use `transport`. Both release the embedding reservation and mark the cache lookup `embedding_unavailable`. The trace retains the existing attempt fields, and earlier records keep their recorded failure codes.

Both services expose `GET /healthz` for liveness and `GET /readyz` for connectivity and table readiness. Readiness verifies PostgreSQL and Redis without calling paid providers.

## Registered prompt invocation

`POST /v1/prompts/{prompt_identifier}/run` uses the same team bearer key, generated `X-Request-ID`, completion response, SSE and errors as chat completions. Team ownership comes from authentication. The request takes the existing chat options alongside `version` and `variables`. `model` defaults to `"auto"` and `version` defaults to `"production"`. Supply a positive JSON integer to pin a version. The request rejects caller-provided `messages`, team IDs and extra fields. Applications can supply compatible tool definitions. Any tool execution remains the application's responsibility.

```json
{"model":"auto","version":"production","variables":{"complaint":"One item was missing."},"stream":false}
```

A valid request consumes one RPM admission even when version resolution or rendering fails. The gateway resolves the selected version once through a team-scoped PostgreSQL read. Promotions affect subsequent reads. Missing or foreign prompts and missing explicit versions return HTTP 404. A known prompt with no production version returns HTTP 409 with `production_version_missing`. Invalid arguments return HTTP 400. The gateway applies the same guardrails, generation budgets, routing, fallback and cancellation handling after rendering. Cache eligibility is unchanged. For eligible single-user prompts the compatibility key includes both the prompt and resolved version UUIDs.

Persisted trace details for a resolved invocation include `prompt.prompt_id`, `prompt.version_id`, `prompt.version` and `prompt.resolution` (`production` or `explicit`). The trace omits the identifier string, template, rendered messages and variable values.

## Prompt and dataset administration

All routes below use the existing admin bearer token and start with `/admin/teams/{team_id}`. Registry identifiers must start with a lowercase ASCII letter and contain at most 64 lowercase letters, digits, underscores or hyphens. The identifier is unique within the owning team's resource collection. Foreign object IDs return HTTP 404. List responses have `items` and `next_offset` and accept `limit` (1–100, default 25) and `offset` (0–10,000).

| Method and suffix | Request or result |
| --- | --- |
| `POST /prompts`, `GET /prompts` | Create with `identifier`, `name` and optional `description` or list the team's prompts. Creation returns HTTP 201. |
| `GET /prompts/{prompt_id}` | Metadata and nullable `production_version`. |
| `POST /prompts/{prompt_id}/versions` | Create immutable version with `messages`, `variables` and optional `description`. Returns HTTP 201. |
| `GET /prompts/{prompt_id}/versions`, `GET /prompts/{prompt_id}/versions/{version}` | List versions or read a numbered version. |
| `GET /prompts/{prompt_id}/production` | Return the promoted version or HTTP 409 if missing. |
| `POST /prompts/{prompt_id}/preview` | Render `version` and `variables` locally. Returns ordered messages. Preview skips provider calls and gateway guardrails. |
| `POST /prompts/{prompt_id}/promote` | Set `version` as production. Use `expected_current_version` for a compare-and-set, including explicit null for an unset pointer. A stale expectation returns HTTP 409 with `promotion_conflict`. Omit it for an unconditional promotion. Promoting the active version again is a no-op after the expectation is checked. Rollback promotes an older version through the same endpoint. |
| `GET /prompts/{prompt_id}/promotions` | History with previous version, new version and time. The shared admin credential supplies no individual actor identity. |
| `POST /datasets`, `GET /datasets`, `GET /datasets/{dataset_id}` | Create with `identifier`, `name` and optional `description` or read dataset metadata. Creation returns HTTP 201. |
| `POST /datasets/{dataset_id}/snapshots` | Append a numbered immutable snapshot with an ordered `cases` array. Returns HTTP 201. |
| `GET /datasets/{dataset_id}/snapshots`, `GET /datasets/{dataset_id}/snapshots/{version}` | List snapshots or read metadata for a version. |
| `GET /datasets/{dataset_id}/snapshots/{version}/cases`, `GET /datasets/{dataset_id}/snapshots/{version}/cases/{case_identifier}` | List the snapshot's cases or read one case. |

Templates contain one to eight ordered `system` or `user` messages with at least one `user` message. System messages are fixed. User messages accept `{{variable}}` and optional spaces or tabs inside the braces. Variable names are ASCII identifiers up to 32 characters. Define up to 32 variables with `name` and `type` (`string`, `integer`, `number` or `boolean`). Variables are required by default. An optional variable uses `"required":false` and a typed scalar `default`. Strings are capped at 4 KiB, integers at signed 64 bits, and numbers must be finite. Each template or rendered message is capped at 8 KiB and each full message list at 24 KiB of UTF-8 content. Substitution runs once, and placeholders in supplied values remain literal. Template safety does not prevent natural-language prompt injection.

An evaluation case has `identifier`, scalar `variables`, `expected`, `evaluator_type` and optional `evaluator_config`. `exact_match` and `normalized_exact_match` take a string expected value and omit configuration. `json_field_equals` takes a JSON expected value and `{"path":["result","items",0,"decision"]}`. Each field path contains at most eight safe key or array-index segments. A snapshot accepts one to 200 distinct case IDs. Case documents are bounded to depth eight, 512 nodes and 16 KiB each, with a combined case payload limit of 256 KiB. Dataset metadata and cases reject recognizable PII before storage. Scoring belongs to Turn 2.

## Background evaluations

Evaluation APIs use the platform administrator bearer and team scope, independently of the existing public evaluator hooks.

| Method and path | Behavior |
| --- | --- |
| `GET /admin/evaluations/ready` | Check the gateway catalogue and worker heartbeat. Returns enabled aliases with provider and deployment labels. |
| `POST /admin/teams/{team_id}/evaluations` | Submit a matrix. Requires `Idempotency-Key` (1–80 ASCII letters, digits, hyphens or underscores). Returns HTTP 202. |
| `GET /admin/teams/{team_id}/evaluations` | List runs with the existing bounded `limit` and `offset` convention. |
| `GET /admin/teams/{team_id}/evaluations/{run_id}` | Run configuration, frozen identities, lifecycle and counts by cell status. |
| `GET /admin/teams/{team_id}/evaluations/{run_id}/results` | Paginated result cells with current ledger rollups. |
| `GET /admin/teams/{team_id}/evaluations/{run_id}/results/{cell_id}` | One cell and its current ledger rollup. |
| `GET /admin/teams/{team_id}/evaluations/{run_id}/comparison` | Summary per explicit prompt version and requested alias. |
| `POST /admin/teams/{team_id}/evaluations/{run_id}/cancel` | Cancel queued and pre-dispatch cells and let accepted gateway work settle. |

```json
{"key_id":"<active team key UUID>","prompt_id":"<prompt UUID>","versions":[1,2],"snapshot_id":"<immutable snapshot UUID>","models":["primary","gemini"],"case_ids":["missing-item","delayed-order"],"max_output_tokens":128}
```

Omit `case_ids` to use the entire snapshot. Select two to four distinct versions and two to four distinct enabled aliases. Input order does not change identity. An equivalent submission with the original team and idempotency key returns the original run, and a different submission returns HTTP 409. Missing and foreign inputs return 404. The key UUID selects existing RPM admission and never reveals or requires its plaintext. The worker does not receive a team key or provider credential. It authenticates to the gateway with a separate service token, supplies an expiring cell lease, and cannot supply messages, tools, an arbitrary model or a team override.

The gateway resolves the immutable version and case, checks the frozen deployment identity and admits the existing team key. Evaluation requests bypass caching and embeddings. The gateway permits its bounded same-alias retry policy and prevents cross-model fallback. Evaluation metadata in `details.evaluation` carries only run ID, cell ID, case identifier, selected alias and execution kind. The registered prompt trace metadata also records the explicit version. The cell's stable request ID joins with traces and accounting.

Runs move from `queued` to `running` and end `completed` when all cells are terminal, including partial failures. Cancellation moves through `cancelling` to `cancelled`. Cells move through `queued`, `claimed` and `dispatched` to `scored`, `failed`, `indeterminate` or `cancelled`. `scored` includes both correct and incorrect responses. Expired pre-dispatch claims can return to queued. Expired or interrupted dispatched cells become indeterminate. Use the existing usage and reconciliation API with the recorded request ID and reservation IDs before assessing costs. Reconciliation updates monetary evidence, while a missing output remains unscored.

End-to-end accuracy is correct ÷ expected. Successful-response accuracy is correct ÷ scored and is null with no scored responses. Execution success is scored ÷ expected. Latency is worker-to-gateway elapsed milliseconds for responses or transport failures measured by a surviving worker. Percentiles use linear interpolation at index `(n−1)p` in the sorted measurements. Empty latency sets are null. Tokens and confirmed cost include all related attempts, including failed logical requests. Average confirmed cost divides the known confirmed sum by requests with a priced confirmed attempt. Exposed counts distinguish unconfirmed, outstanding and unpriced-confirmed attempts. A release-only set has zero confirmed cost. Unavailable cost is null. A partial confirmed total can coexist with unresolved holds.

Exact scoring compares the entire text. Normalized exact scoring collapses Unicode whitespace to single spaces, trims and case-folds, preserving punctuation. JSON field scoring parses one finite JSON value with unique keys and compares the stored field path with type-sensitive recursive equality. Empty, malformed, over-limit, refused, truncated or mismatching output cannot score as correct. Scoring never changes production promotion.

### Evaluation diagnostics and worker rollout

Apply `uv run --locked alembic upgrade head` before starting the updated services. Rebuild gateway, control and both workers together with `docker compose --profile evaluation up -d --build` for an all-container deployment. Stop host processes occupying the same ports first.

Results and the verifier's exported result rows now include nullable `score_reason`. Historical rows and unscored failures stay null. A match is `matched`. Other outcomes include value_mismatch, missing_field, type_mismatch, invalid_json, output_truncated, incomplete_output, provider_refusal, output_too_large and empty_output. Reasons describe the observed response only. They contain no response text and do not change scoring denominators.

## Refund service (port 8002, optional refund profile)

Use a customer bearer on each /refund request. No administrator or gateway key belongs in a customer client. Unknown orders and orders belonging to another customer both return 404.

- GET /refund/orders lists synthetic orders for the authenticated identity.
- POST /refund/chat takes `{"order_id":"T-101","message":"My item is missing. Can I get a refund?"}`. Returns message, order, ordered tool names and request_ids. Gateway limits surface as 429. A failed or invalid tool turn returns a sanitized error. Re-read the order on timeout.
- POST /refund/confirm takes order_id and reference (the pending UUID). Require a separate explicit UI action displaying amount_paise divided by 100. A repeated successful confirmation returns the existing receipt. Stale, invalid or expired references return 409.
- GET /readyz probes database access. It does not validate provider credentials.

Orders include order_id, item, amount_paise, reported_at, delivered_at, state, reference, expires_at, eligibility and additive eligibility_reason (a server-derived policy reason, not a model judgment). Only pending orders can be confirmed. Escalated references identify simulated support tickets. Chat tools are get_order, get_refund_policy, check_refund_eligibility, get_refund_status, issue_refund and escalate_to_human. The six order tools accept no arguments. The internal LangChain respond tool accepts only a closed reason enum for non-mutating replies; no model tool accepts an identity, price, reference or approval flag.

### Refund conversations and decisions (migration 0009)

POST /refund/chat accepts an optional conversation_id UUID. Omit it to resume the current conversation for this authenticated order or start one if none is active. Pass the returned ID on follow-ups. A mismatched customer, order or conversation returns 404. An explicitly expired conversation returns 410. Omit its ID on the next turn to restart. Concurrent or superseded turns return 409. Re-read the order before retrying. The default idle lifetime is 1,800 seconds (REFUND_CONVERSATION_TTL_SECONDS, range 120–86,400).

Success retains message, order, tools and request_ids. Additional fields include conversation_id, gateway_request_ids (same ordered IDs), resolution (status, amount_paise, reference, expires_at) and tool_events. Each event contains name, status and latency_ms. Read latency measures local projection from the loaded order. Action latency includes the final database transaction. Neither includes model latency. Use gateway traces for model timings. A failed turn may include partial tool_events and request IDs. Each normal chat turn selects one validated tool through the existing gateway; explicit foreign-order identifiers are rejected before the model. Generic missing-item complaints and ambiguous delivery status should prompt clarification. No textual reply can confirm or decline a quote.

POST /refund/decline accepts the same authenticated order_id and reference as /refund/confirm. Display separate Confirm and Decline controls only on pending offers. Chat text alone never commits either decision. Both endpoints return the order directly. Repeating the same decision on the current reference is idempotent. The opposite decision, an expired offer or a superseded reference returns 409. A new claim after decline or expiry can produce a different offer. A chat session expiring does not cancel or extend a quote.

Order states are open, pending, declined, expired, rejected, escalated and refunded. Expired and rejected are computed when reading the record. A reference is not a credential. Always authenticate independently.

## Phase 5B · Customer demo

After Phase 5A migrations, set `REFUND_DEMO_ENABLED=true` and recreate the refund container. Keep the existing team key and legacy customer secrets configured server-side. No additional migration is needed.

When enabled, unauthenticated `POST /refund/demo/session` accepts exactly `{"persona":"asha"}` or `{"persona":"kabir"}` and returns a no-store JSON response containing `token` and UTC `expires_at`. The endpoint is absent by default. Use the temporary bearer only on the refund service. Each selection creates a fresh synthetic customer scope with the same display order numbers. The service checks expiry on admission. Switching customers discards the client credential. The previous token remains valid for up to 30 minutes from creation.

The service stores a 32-character digest of a random 256-bit token in the existing owner field. Demo orders use an internal key prefix and the existing five-character order number. All reads and locked mutations require the full owner. The two original named customers retain their original rows. The demo reserves 32-character owners and uses the immutable sample report timestamp as creation time. Revisit both conventions before adding real customers. Issuance is serialized with a PostgreSQL transaction advisory lock. New sessions remove demo rows older than 32 minutes, leaving time for in-flight turns. Without further issuance expired rows remain inaccessible until cleanup. Capacity is bounded at 4,000 demo rows with a conservative four-row admission check (429).

This endpoint grants access to a shared paid gateway team. Set restrictive team budgets and key RPM, rate-limit issuance at public ingress and keep /admin protected. Session isolation covers orders, conversations and decisions. Shared team spend and capacity can affect other visitors.

Verification used isolated PostgreSQL 16.2 with the refund table created from ORM metadata. Eight refund tests passed including concurrent same-persona creation, foreign conversation and confirmation rejection, legacy order preservation, expiry, cleanup and disabled issuance. A Chromium smoke test through Vite and Uvicorn verified a refund followed by a fresh open order at 390 and 1440 pixels with a simulated gateway. The full platform suite and paid providers were outside this run.


### Conversational agent execution

The customer and Copilot chat HTTP routes and the external MCP tool names
are unchanged. The MCP package is now part of `tomato.platform_mcp` and exposes
a loopback-only service GET /healthz (200, status ok); the host TLS proxy does
not forward that check to the public MCP service. Both services run a one-completion LangChain direct-return
agent using the authenticated gateway. Model-selected response reasons and
scope are not authorization. Gemini opaque tool-call metadata remains
supported by the shared adapter. Model outputs are schema-validated before
dispatch; missing/multiple tools, duplicate keys and extra arguments fail
closed, with sanitized errors and the gateway request ID where available.
Local replies, including refusals and recall, normally consume one gateway
request. No model summary, additional intent classifier or auto-retry is used.
The existing tenant/customer isolation, budgets, RPM, trace publication,
confirmation/decline and scoped demo limit remain in effect.
