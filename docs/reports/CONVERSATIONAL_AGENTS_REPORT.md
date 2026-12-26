# Conversational agent refactor — 25 December 2026

## Decision and scope

Starting from main at `b62b1424e4e8`, replace conversational intent
dispatch in both applications with LangChain 1.7.1 `create_agent`. The user
reported wording-sensitive follow-ups, vague missing-item reports immediately
creating offers, amount-change requests being treated as claims, and ambiguous
delivery complaints being rejected as out of scope. The prior approaches mixed
regex/phrase routing and extra tool-selection calls with model decisions.
This refactor deliberately does not add a separate LLM classifier, a new
knowledge store, new tools for external MCP callers, or a new provider path.

## Execution

```mermaid
flowchart TD
    A[Authenticated chat turn] --> B[Acquire existing turn lease and load verified context]
    B --> C[LangChain create_agent]
    C --> D[Tomato async BaseChatModel adapter]
    D --> E[Existing OpenAI-compatible gateway]
    E --> F[Provider routing / guardrails / accounting / tracing]
    F --> G[Exactly one declared tool call]
    G --> H[Validate JSON, schema, scope and references]
    H --> I[Direct-return tool]
    I --> J[Locked refund policy checks or scoped MCP read]
    J --> K[Server-rendered reply and bounded memory]
```

The model sees a bounded current-context envelope and the tool schemas. It
selects the operation based on the meaning of the request. The adapter uses
the application's existing injected HTTPX client, team API key and requested
model alias; it never initializes a direct Azure, Gemini or OpenAI client.
It preserves the gateway's signed opaque tool-call metadata when serializing
a continuation, though current agents end after one direct-return tool.
Tool arguments are validated against the declared JSON schema before any
dispatch, duplicate JSON keys are rejected, and only one tool is allowed.
No LangSmith tracing, LangChain response cache, framework-level retry, or
second model summary is used. A failed selection is a sanitized error, not an
unverified answer. Request IDs remain available for gateway traces.

### Refund agent

- Six existing order tools retain their exact names and zero-argument
  contract. A seventh internal `respond` tool takes a closed reply reason
  enum for clarification, scope, amount explanation, amount override,
  confirmation guidance or other non-mutating responses.
- The model receives only the authenticated selected-order projection,
  current eligibility, policy and six typed prior outcomes. It should request
  clarification before acting on a generic missing-item report or an
  ambiguous delivery complaint. The context of the clarification can support
  a follow-up confirmation of the missing item.
- A semantic claim choice is not financial authorization. The server checks
  state and current eligibility before preparing an action, then the existing
  locked transaction rechecks state and policy. Only the separate authenticated
  confirm endpoint can issue a mock refund; decline, quote expiry,
  stale references, turn supersession and idempotency remain unchanged.
- An explicit foreign order ID is rejected without consulting the model.
  This is an identifier/ownership guard, not an intent classifier. An
  additive server-derived eligibility reason explains a high-value or
  unverified claim. No schema migration is required.
- Raw conversations and arbitrary model prose are not persisted or rendered.
  The UI still gets local tool events and gateway request IDs.

### Platform Copilot

- Five existing read-only MCP tools plus local context recall and clarify
  become direct-return LangChain tools. The former regex preflight,
  pronoun matching, time-window wording patterns and optional model summary
  call are removed. The model chooses the tool, scope, focus, ranking order
  and period; it can use a symbolic `current_team` or `same_period`.
- The server validates current authorized team membership, checks literal
  names/IDs and request IDs, maps per-turn aliases, and validates the actual
  MCP schema before execution. The external MCP registry and demo aggregation
  boundaries are not loosened.
- `same_period` preserves the exact prior analytics anchor; explicit
  period labels create a new interval, and `same_period` plus `fresh=true`
  refreshes the anchor. A rank selects its verified row; multi-team lists
  clear the singular reference. A missing or stale reference is not guessed.
- All supported answers, including generic dashboards and request traces,
  use deterministic presentation of authoritative tool data. No model can
  invent an INR amount, percentage, team total or receipt in a displayed
  answer. Redis lease, six-selection reference memory, scoped keys, TTL,
  clear and sanitized failures remain unchanged.
- Regexes remaining in the two conversational modules match only literal
  order identifiers, UUIDs, authorized names and gateway request IDs
  (identity validation/masking), not natural-language intent. Gateway
  guardrail/PII and semantic-cache policies are intentionally unchanged.

## Verification (actual local results)

Python 3.13.15, uv locked dependencies, LangChain 1.7.1, isolated real
PostgreSQL 17.12 with pgvector 0.8.0 and Redis 8.0.2. The sandbox had no
Docker daemon; these services ran as rootless processes on dedicated loopback
ports 55439 and 56389. Database and Redis test data were isolated from the
operator's development and production environments. CI remains configured
for the repository's exact pgvector 0.8.2/PG17 and Redis 7.4.12 images.

| Check | Actual result |
| --- | --- |
| Complete pytest non-live suite with database/Redis configured | **342 passed, 5 live deselected, 0 skipped**, 42.49 s |
| Shared adapter regression cases | 13 passed within the full suite |
| Refund policy, state, service and response regression cases | 28 passed within the full suite |
| MCP protocol script `verify.py` | Passed |
| Copilot HTTP/MCP dialogue and real Redis memory lease, TTL, expiry, clear | Passed (`VERIFY_COPILOT_REDIS=1`, logical DB 14) |
| Scoped demo dialogue, authorization and real Redis verification | Passed (`VERIFY_DEMO_REDIS=1`, logical DB 14) |
| Ruff lint, Ruff formatting, lock check and Git whitespace check | Passed |
| Paid live provider calls | 0 |
| Docker image build / real production walkthrough | Not run locally; no deployment was attempted |

The adapter tests check the real gateway request contract, one model call,
signed metadata round-trip, invalid or multiple choices, malformed/duplicate
arguments, unknown tools, and sanitized quota errors. Service tests cover
generic missing-item clarification, undelivered-versus-missing distinction,
follow-up claim, amount override, confirmation guidance, existing receipt,
state/eligibility mismatch, cross-order denial and concurrent/stale turn
fences. Copilot scripts cover ranked references, paraphrased allowance and
provider requests, recall, same-period anchoring, ascending full lists,
clear/expiry, aggregate and demo scope, failed requests and trace summary.
The MCP dependency emits a non-fatal Pydantic settings forward-reference
warning during its script startup; all three scripts exited zero.

## Remaining live acceptance

These are mocked semantic tool choices against real application code and real
storage. They prove the server execution and invariant behavior for those
choices, not that either production model interprets every paraphrase correctly.
A hallucinated but allowed read can still answer the wrong metric. An incorrect
claim choice could prepare a quote or review ticket, but cannot bypass
ownership, eligibility, amount or separate confirmation. A new team must be
identifiable by a literal authorized name/ID unless it is already referenced.
Conversation memory stores bounded structured context, not verbatim transcript.
Ordinary clarification, refusals and recalls now cost one gateway completion
instead of depending on keyword shortcuts; budget/RPM still apply. The model
is selected by the existing REFUND_MODEL/COPILOT_MODEL settings.

The commands below are historical for the pre-consolidation branch. For the current release use the [managed MCP guide](../PLATFORM_MCP.md).

On a fresh local checkout of the branch, keep the already configured
development .env, PostgreSQL, Redis and team keys. Rebuild the refund service
and the MCP sidecar; use the explicitly specified root .env for the sidecar
configuration:

```powershell
git fetch origin
git switch refactor/conversational-agents
git pull --ff-only
uv sync --locked
docker compose --profile refund up -d --build refund-agent
docker compose --env-file .env -f platform_mcp/compose.yaml up -d --build
```

Use new customer/demo sessions and a new Copilot conversation. The following
walkthrough uses paid model calls, so run only with configured team budgets and
operator approval. Use each provider separately if supported by the configured
model aliases. Do not test with an out-of-date sidecar image.

Refund acceptance:
1. Report a missing item generically: ask which selected item was missing.
2. Clarify that the selected item was missing from a delivered order: offer
   recorded price, escalate if review required, or explain 48-hour rejection.
3. Try an inflated amount and indirect confirmation wording; no new amount
   or financial action, and the existing pending reference remains.
4. Confirm via the UI, then request another refund; no duplicate receipt.
5. Try an undelivered delivery complaint, a foreign order ID, unrelated code,
   injection and Hindi/Hinglish paraphrases. Check both order state and traces.

Copilot acceptance:
1. Ask for highest spend, recall the team with unfamiliar wording, then ask for
   monthly allowance, provider breakdown and error rate in the same interval.
2. List active teams from least to most, select runner-up, and ask about its
   remaining allowance. Verify the selected team and exact period using evidence.
3. Clear and ask about the previous team; no inherited data. Ask for a budget
   write and credentials; no write/secret tool exists. Check one gateway
   request per normal conversational turn and the actual MCP result.
4. Repeat through the scoped judge demo; no private team's data should appear.

No database migration or new secret/environment variable is required.
The frontend API contract is unchanged. No changes were made to main or
production, and no paid calls were made by this implementation.
