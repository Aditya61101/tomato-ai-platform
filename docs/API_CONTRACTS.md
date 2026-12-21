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
- Errors use `{"error":{"message":"...","type":"...","param":null,"code":"..."}}`. The gateway returns 401 for invalid credentials, 400 for request validation or upstream rejection, 429 for upstream throttling, 502 for upstream server/auth/transport/protocol failures, 503 for unavailable configuration or storage, and 504 for upstream timeouts.

Baseline redaction covers common Indian phone formats, email addresses, Aadhaar-like numbers and PAN-like strings in message text, text parts and refusals. It has no checksum or contextual detection. Remaining surfaces include nested function arguments and metadata, tool definitions and schemas, message names and identifiers, nonstandard identifier formats and upstream generated content. Blocked topics and schema output validation are planned. Use synthetic inputs for Phase 0 evaluation.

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

Both services expose `GET /healthz` for liveness and `GET /readyz` for connectivity and table readiness. Readiness verifies PostgreSQL and Redis without calling paid providers.
