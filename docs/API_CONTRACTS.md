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
- RPM applies once per logical chat request using a 60-second rolling window. A budget rejection can consume that request's RPM admission. Monthly token and INR limits share the team's UTC calendar window across all keys. Each upstream attempt has its own reservation. The gateway applies `DEFAULT_OUTPUT_TOKENS` when the client omits a limit.

The gateway checks the current team's blocked phrases before any generation, embedding or cache access. A match returns HTTP 400 with `blocked_topic`. Recognized Indian phone, email, Aadhaar-like and PAN-like strings are redacted in message text, nested tool data and provider-visible schema annotations. PII in a structural or verified opaque field returns HTTP 400 with `sensitive_structure`. Evaluator-provisioned topics use the same policy as admin-provisioned topics. These are pattern and phrase checks.

JSON Schema format requests use the supported Draft 2020-12 subset. It covers nested objects and arrays, root `$defs` with non-recursive `#/$defs/Name` references, and bounded `anyOf`, including nullable fields. Remote refs, cycles, regexes and unsupported features return HTTP 400 with `invalid_json_schema` before dispatch. Gateway acceptance does not guarantee model support. A provider can return a sanitized `provider_rejected_request`, and the gateway preserves the original constraints. Final JSON is validated before returning it or starting SSE. An invalid result can dispatch at most one separately accounted repair to the same deployment. Safety refusals and tool-only continuations remain valid outcomes. Usage describes the returned generation. The ledger includes every dispatched attempt. Native text and tool streams remain incremental. [Supported subset and limits](adr/0005-structured-output-commitment.md)

Use `X-Tomato-Cache: bypass` to skip exact and semantic lookup and storage. Eligible cache hits emit fresh completion IDs and report zero new generation tokens. SSE includes usage only on request. An embedding operation on a semantic hit appears in the ledger and trace separately from the cached generation. The [cache safety ADR](adr/0004-semantic-cache-safety.md) defines which requests qualify.

## Mandatory evaluator contracts

These routes register only if `ENABLE_EVAL_HOOKS=true`. Keep them limited to trusted local or isolated evaluator networks until abuse safeguards are implemented.

| Method and path | Request | Success |
| --- | --- | --- |
| `POST /api/eval/team` | Optional JSON object with optional `rpm`, `budget_inr`, `blocked_topics`. The entire body may be omitted. | HTTP 200 and exactly `{"api_key":"<generated-key>"}`. Creates one team and one key atomically. Defaults to 60 RPM, no INR budget and an empty blocked-topic list. |
| `GET /api/eval/providers` | None | HTTP 200 and exactly `{"providers":["<provider-name>", ...]}`. Lists distinct enabled generation provider IDs in sorted order. IDs are `azure_openai`, `openai`, and `gemini`. |

With evaluator hooks enabled, `X-Tomato-Chaos: fail-provider=<name>` excludes every alias for that provider from the current request before any attempt. A malformed, duplicate or unknown provider header returns HTTP 400. With hooks disabled, the gateway ignores the header. Simulated failures leave the breaker and latency samples untouched. Successful evaluator-mode chat responses include `X-Tomato-Provider` and `X-Tomato-Model-Alias` for verification.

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
