# API contracts

## Gateway

`POST /v1/chat/completions` requires `Authorization: Bearer <team_api_key>`. Tokens are checked for existence, active status, expiry and active team membership. The response carries a generated `X-Request-ID`. Client-supplied correlation IDs are ignored.

- Input supports `model`, `messages`, `stream`, `temperature`, either `max_tokens` or `max_completion_tokens`, function `tools`, `tool_choice`, `stream_options.include_usage`, and `response_format`. Model capabilities control which fields are available. Unknown fields, multimodal parts and invalid parameter combinations return HTTP 400.
- Text messages support system, developer, user, assistant and tool roles. Gemini uses its documented system role and `max_tokens`. The gateway forwards function definitions, assistant tool calls and tool messages. Clients execute tools.
- An enabled configured alias selects its upstream model or deployment. A configured disabled alias returns HTTP 503. Unknown aliases, including `auto`, select the enabled route with the smallest numeric priority and then the lexicographically smallest alias. Phase 0 uses one route per request.
- Non-streaming responses preserve upstream completion IDs, timestamps, model labels, choices, tool calls, finish reasons and usage. Unavailable usage is represented as null. Counts remain as reported, including any upstream inconsistencies.
- Successful SSE uses `text/event-stream`, JSON `data: ...\n\n` events and a final `data: [DONE]\n\n`. Before the first event, a failure gets an HTTP error. After headers, failure gets a sanitized JSON error event and EOF.
- Azure prompt and completion filter annotations are forwarded as compatible chunks. Their metadata and any `content_filter` finish reason are preserved. [Azure streaming annotations](https://learn.microsoft.com/en-us/azure/foundry/openai/concepts/content-streaming)
- Errors use `{"error":{"message":"...","type":"...","param":null,"code":"..."}}`. The gateway returns 401 for invalid credentials, 400 for request validation or upstream rejection, 429 for upstream throttling, 502 for upstream server/auth/transport/protocol failures, 503 for unavailable configuration or storage, and 504 for upstream timeouts.

Baseline redaction covers common Indian phone formats, email addresses, Aadhaar-like numbers and PAN-like strings in message text, text parts and refusals. It has no checksum or contextual detection. Remaining surfaces include nested function arguments and metadata, tool definitions and schemas, message names and identifiers, nonstandard identifier formats and upstream generated content. Blocked topics and schema output validation are planned. Use synthetic inputs for Phase 0 evaluation.

## Mandatory evaluator contracts

These routes register only if `ENABLE_EVAL_HOOKS=true`. Keep them limited to trusted local or isolated evaluator networks until abuse safeguards are implemented.

| Method and path | Request | Success |
| --- | --- | --- |
| `POST /api/eval/team` | Optional JSON object with optional `rpm`, `budget_inr`, `blocked_topics`. The entire body may be omitted. | HTTP 200 and exactly `{"api_key":"<generated-key>"}`. Creates one team and one key atomically. Defaults to 60 RPM, no INR budget and an empty blocked-topic list. |
| `GET /api/eval/providers` | None | HTTP 200 and exactly `{"providers":["<provider-name>", ...]}`. Lists distinct enabled generation provider IDs in sorted order. IDs are `azure_openai`, `openai`, and `gemini`. |

Phase 1 will recognize `X-Tomato-Chaos: fail-provider=<name>` on evaluator traffic. Its effect is request-scoped, independent of global provider health, and disabled when evaluator hooks are disabled.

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
