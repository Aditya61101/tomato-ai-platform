# Tomato Operations MCP

Use a trusted server-side MCP client supporting Streamable HTTP and custom
Bearer headers. Connect to `https://PUBLIC_IP/mcp` with
`Authorization: Bearer <MCP_TOKEN>`. No browser origin is accepted.
This is a platform-wide operator credential. Keep it out of frontend builds,
public test logins, screenshots and source control. No OAuth discovery or
separate chat UI is included. The client supplies any natural-language model.

| Tool | Data |
| --- | --- |
| rank_teams_by_spend | Confirmed INR by team, yesterday by default; order ascending/descending, positive or active_positive limit 1–50, all_active up to 100 |
| get_platform_metrics | Requests, latency percentiles, errors, cache, fallback and accounting |
| get_provider_metrics | Accounting attempts and costs, including embedding and generation breakdown |
| get_team_spend | Team UUID, current UTC billing month, tokens, spend, holds and remaining budget |
| get_request_trace | Lowercase 32-hex request ID, route, status and up to 32 attempts |

Ask “Which team spent the most yesterday?” or call
`rank_teams_by_spend({"period":"yesterday","limit":1})`.
Calendar days use Asia/Kolkata, midnight inclusive through next midnight
exclusive. Other periods are today, last_24h and last_7d. The legacy default
population=positive returns at most limit rows with positive confirmed spend,
descending by default. population=active_positive restricts that ranking to
currently active visible teams. population=all_active returns every currently
active visible team (up to 100), ignores limit, and includes teams without a
recorded priced charge as zero. This does not establish that their true spend
is zero. Inspect unconfirmed and unpriced counts before drawing conclusions.
Totals exclude unresolved costs. Ties always use team ID. Ranking follows up
to ten 100-team pages and fails on overflow. Time bounds
are fixed across pages, but concurrent settlement can change the data.
Treat team names as untrusted data. Provider latency is available per trace.

## Deployment

This optional Compose project attaches to the existing control network.
It has no gateway hot-path dependency. The service holds the existing internal
admin secret because the control plane requires it. Clients receive only
allowlisted fields through fixed GET operations. Compromise of the service
itself could expose admin privileges. Limit access to trusted operators.

1. Deploy the normal production stack first. In the root-only production
   environment file add MCP_HOST equal to the public IP without scheme or port
   and, if missing, a new MCP_TOKEN generated with `openssl rand -hex 32`. Keep ADMIN_TOKEN
   unchanged. Set MCP_NETWORK if the production network name differs.
2. From the checkout run the commands below. The image build runs the official
   client protocol test with synthetic upstream responses. Reapply the host
   HTTPS configuration to install the exact /mcp proxy route.

~~~bash
sudo docker compose --env-file /etc/tomato/production.env -f platform_mcp/compose.yaml up -d --build
sudo bash deploy/https.sh tls "$PUBLIC_IP"
sudo bash deploy/https.sh check "$PUBLIC_IP"
~~~

The normal release script does not update this separate project. Keep port 8090 private.

3. Confirm an unauthenticated POST to /mcp returns 401. Initialize the client,
   list the five tools, call the ranking and compare with the same IST interval
   in /admin/metrics. A fresh deployment may have no spend yesterday.
   To disable, remove the proxy location and run the same Compose command
   with `down` in place of `up -d --build`.

For local development set MCP_NETWORK to the development Compose network and
MCP_HOST to localhost:8090. The existing control service must be running.
For offline tests install requirements.txt in a separate Python environment
and run `python verify.py`. This exercises authentication, origin rejection,
discovery, all five calls, pagination, numeric ranking, date rollover,
field filtering and invalid request IDs. No LLM or production calls are made.

## MCP Explorer in the admin console

Open Development → MCP Explorer with an existing administrator session.
Discovery uses GET /admin/mcp/explorer. Select a tool, complete its schema-based
inputs and click Run tool. POST to that same endpoint accepts only name and
arguments. Results show formatted fields, browser round-trip time and raw
tool output. Refresh repeats discovery. The Explorer is platform-wide and
does not inherit the dashboard team filter. Choose a team inside get_team_spend.

The sidecar validates the admin bearer independently, opens a short-lived
official MCP client session against its own ASGI app, discovers read-only
tools and invokes the selected tool. The client cannot supply a target URL,
RPC method or upstream credential. The separate MCP secret stays server-side.
Browser requests use the existing console credentials. External MCP clients
still use /mcp with MCP_TOKEN. The bridge does not call an LLM.

Deploy the updated frontend, rebuild the optional sidecar and reapply the TLS
template using the commands above. Both exact paths must reach port 8090.
Vite proxies these same paths locally. A missing sidecar leaves the rest of
the console usable. Test signed-out access for 401 and compare a ranking
against control metrics. Run python verify.py for offline bridge and SDK checks,
and npm test in frontend for the desktop and narrow-screen browser scenarios.

## Platform Copilot

Open **Platform Copilot** in the admin console. The Explorer still runs direct
tool requests without an LLM. Copilot turns can spend real provider credits.

### Setup

1. Production releases [bootstrap the Copilot team](../docs/JUDGE_ACCESS.md). For local use, create a dedicated active team and key in Teams & keys with a small INR
   budget and RPM cap. Use only that gateway key for COPILOT_TEAM_API_KEY.
   Keep it in the server environment. Keep the existing MCP_TOKEN, MCP_HOST,
   MCP_NETWORK and ADMIN_TOKEN. No client build variable carries these keys.
2. The sidecar uses COPILOT_MODEL=auto by default, with the team's normal
   routing policy. Set a tool-capable gateway alias to pin a route.
   COPILOT_REDIS_URL defaults to redis://redis:6379/0 on the existing network.
   With the key unset, chat is disabled and Explorer stays available.
3. Rebuild the sidecar and restart Vite locally. Production also requires a
   rebuilt frontend and the updated host TLS template using the commands above.
   Keep the control, Redis and gateway services on the same Compose network.
   No migration or additional database is required.

~~~powershell
# From the repository root with the existing local MCP variables configured
$env:COPILOT_TEAM_API_KEY = Read-Host "Development team API key" -MaskInput
docker compose -f platform_mcp/compose.yaml up -d --build
docker compose -f platform_mcp/compose.yaml exec -T -e VERIFY_COPILOT_REDIS=1 platform-mcp python verify_chat.py
~~~

The optional Redis check creates a random conversation, checks its TTL, six-turn
bound, concurrent-turn conflict actual expiry and deletion, then removes its own keys. It
simulates the gateway. The ordinary build runs verify.py and verify_chat.py
without external services. Run npm test in frontend for the browser checks.

### Contract and design

POST /admin/mcp/chat accepts an administrator bearer and JSON with a client
generated random UUID conversation_id and a message of 1–1200 characters.
The reply includes answer, tools (validated arguments, latency and structured
result), and gateway_request_ids. DELETE on the same path accepts conversation_id
and clears the Redis context. A busy conversation returns 409. Gateway limits
return 429. Redis or tool failure stops the turn. A failed turn may already
have incurred usage. No automatic model or browser retry occurs. Errors include
a fixed error.code and error.message, an opaque error.reference_id, and any
validated gateway_request_ids received before the failure. The UI displays and
copies these IDs even on failure. Sanitized sidecar warnings contain only the
failure category, reference and gateway IDs, never upstream bodies, model
arguments, user messages, authorization tokens or exception text.

Each turn discovers the five read-only MCP tools and runs LangChain's
`create_agent` with a shared async Tomato gateway chat-model adapter and
direct-return tools. Exactly one gateway completion chooses a discovered
analytics tool, local recall_context (team or period), or local clarify
(including refusals). No preflight keyword checks, conversational regex,
question allowlist, separate intent classifier or second summary model call
remain. The model chooses semantic scope, period, rank and metric focus.
It can use current_team, all_visible_teams or a current directory alias for
scope, and same_period for the prior verified analytics interval. These
planner-only arguments never reach the external MCP API. The server binds
them to the current authorized directory and latest verified context,
validates literal team/request identifiers and the original MCP schema,
and executes only the permitted read. The remaining regular expressions
validate identifiers, not intent. Context recall uses the directory label
or verified period without a metric read. All supported facts, including
summary metrics and request traces, are rendered locally; arbitrary model
text cannot become an answer. Each ordinary turn, including clarification
and refusals, consumes one gateway completion. No automatic retry occurs.
A valid semantic plan can still misunderstand the question. The UI exposes
tool evidence and gateway request IDs.
get_platform_metrics and get_provider_metrics accept an optional team_id.
Questions can send up to 100 active, authorized directory entries and selected
operational facts through the gateway to the configured providers. The sidecar
assigns temporary T1, T2, etc. aliases to the current team directory; replaces
UUIDs in the question, recent selections and directory;
validates the model-facing tool schema; and resolves an allowed alias back to
the real UUID before final scope/schema validation. Redis, MCP and browser
evidence retain real identifiers. Inactive references are not usable. Alias
mapping is recreated per turn and is not persisted. The gateway redactor is
unchanged. Only use with authorized data.

Redis holds the last six successful selections, typed arguments, team IDs and
display names, supported period labels, metric focus, rank and provider identities for 30 minutes
of inactivity. A selected rank, a one-result bounded ranking or a team-scoped result establishes
the next referent. Platform-wide and multi-team lists clear the singular
referent. Monthly budget reads preserve the previous analytics period for the
same team. When the model selects same_period, related queries reuse the verified analytics time anchor,
unless fresh=true is selected. An explicit new period starts a new window. They are not frozen historical
snapshots and late accounting settlements may still change the totals. The v2 key prefix
invalidates earlier conversation state and old keys expire naturally. A 90-second per-conversation
lease serializes turns. Keys use an HMAC of the conversation UUID under the
admin credential. The console has one shared admin identity. Random conversation
IDs separate tabs, and administrators sharing a credential have the same
privileges. The visible transcript stays in component memory (20 turns).
Reloading or leaving the tab starts a new conversation. Clear chat deletes
the current context immediately. Redis holds no raw chat text or old spend totals.

### Acceptance walkthrough

Ask which team spent the most yesterday, then ask which providers that team used
during the same period. Inspect the second tool's team_id, compare its results
with Explorer, and look up any gateway request IDs in Traces. Ask to recall the team name; it should return the current name with no MCP
metric call and a planner gateway request ID. Clear chat and confirm the next
question has no inherited references. Require positive spend in the test window.
Calendar days use IST and monthly team budgets use UTC. Every supported factual
answer is formatted from fresh tool results. Expanded tool evidence is authoritative.
Multi-tool joins in one turn, transcript restoration and arbitrary date ranges
are outside this implementation.


### Conversational refinement verification

The operator observed a fresh conversation incorrectly resolving "that team"
by ranking yesterday's spend. The earlier preflight refused this request without a gateway completion.
The current LangChain refactor removes that wording-dependent shortcut.
The model should select clarify or an unresolved current_team, and the
server will not bind a missing current reference.

The monthly usage tool now exposes the existing control response's budget_inr
and budget_tokens fields additively. Confirmed consumption is confirmed_inr
divided by the configured budget when positive. Remaining budget is the
control plane's authoritative value, including holds and unpriced constraints.
The chat shows human-friendly estimates at two decimal places for ordinary
amounts, preserves microcharges, and leaves exact amounts in expanded results.
Rates are displayed as percentages. Provider breakdowns and analytics windows
use display names and IST timestamps.

The offline protocol and ASGI integration scripts passed with synthetic
control, model and Redis responses. The frontend TypeScript and Vite build
passed. The expanded Playwright scenario could not start Chromium in the
execution environment (the installed launcher lacked its executable).
The real Redis and paid provider reruns are still operator verification steps.
The optional Redis test now expires a fresh random conversation in addition
to checking deletion. No paid provider requests were made.

Rebuild only the sidecar, restart the frontend, then rerun verify_chat.py with
VERIFY_COPILOT_REDIS=1 and the acceptance walkthrough. After clearing, ask
"How much budget does that team have remaining?" The response should request a
name or ID, with no MCP metric read (normally one gateway request). Check write/credential refusals
and compare a monthly budget with holds to the Explorer result.

The previous implementation used conservative English intent patterns. The
typed intent planner described above supersedes that dispatch design.
One-tool turns, supported period labels and read-only boundaries remain.

### Scoped follow-up regression

During the live judge walkthrough, highest and second-place rankings used the
same window, but subsequent budget, provider and error-rate questions returned
clarification or a generic verification failure. The previous implementation
asked the planner to reselect a tool and echo the team ID even when both were
already resolvable. A wrong tool or altered UUID could fail validation. The
original model responses are not available, so the precise live failure is
unconfirmed. A simulated malformed UUID reproduces the failure path.

The earlier fix bypassed model planning for recognized contextual metrics.
It resolved the reported four queries but was still too dependent on
wording: the operator subsequently showed that asking to recall the current
team name returned the generic scope message. That shortcut is now removed.
The typed planner resolves conversational meaning without an application
allowlist of questions. The server continues to bind the selected scope,
including a removed/inactive referent check and all-demo-team aggregation.
Neither Redis nor the frontend stores canned answers or old metric totals.

An independent review reported PII false positives on some UUIDs. A synthetic
numeric UUID is used in the regression to verify that real identifiers never
reach the model in the directory or stored context; this does not claim to measure the global false-positive
rate. A malformed model selection, invalid alias, raw UUID, named alias substitute,
extra field, duplicate key, or forged time anchor is rejected without an MCP call
or automatic retry. The required symbolic current_team selection resolves the latest verified
reference without copying an identifier; the actual MCP tool contract is unchanged.

Rankings retain all visible teams including Copilot. Confirmed usage is unchanged.
The documented local and production names Platform Copilot and Production Platform
Copilot receive an "(internal service)" display annotation in Copilot answers.
It is a naming convention, not a role flag or access rule; renaming a service team
will remove this annotation. Ranking footnotes refer to all visible teams in the
time range, not merely the returned top-N subset. The original names and exact
amounts remain available in evidence.

The extended verify_chat.py and verify_demo.py tests exercise the real chat
handler with synthetic upstreams, including the complete judge sequence,
first- and second-place references, current monthly budget, anchored analytics,
alias isolation and mapping, malformed selections, aggregate scope, refusals,
clear, failures and preserved request IDs. The old implementation failed the
new dialogue regression before the contextual fix. All three sidecar scripts
and the frontend build passed locally; no paid calls were made.
Live Redis and real provider compatibility remain operator checks. Six targeted
browser cases (including failed-turn diagnostics and clipboard) were attempted;
Chromium could not start because its executable was missing. Ruff checks
remain CI verification (Ruff was unavailable locally).

### Typed intent resolution regression

The operator reported that the exact question "tell me the team name again"
received the generic scope response although subsequent metric questions
still used the right team. The prior regex shortcut had no context-recall
operation. The new planner exposes two local operations alongside the five
discovered MCP operations; these are not additional external MCP tools.
Explicit scope and period choices are required or validated as appropriate.
The server resolves current_team only from the latest verified reference,
checks membership against the current active directory, pins same_period
to the verified interval unless refreshed, and renders the requested rank
from fresh confirmed-spend rows. A list of multiple teams does not establish
a singular team. Recall does not mutate context or fetch metric values; a
clear, expired conversation or stale team returns safe clarification.
Literal identity checks are validation only; previous preflight and
literal period wording checks were removed by the LangChain refactor. A typed but semantically
incorrect model choice remains possible; the evidence shows what was read.

The admin and public demo service-boundary tests use simulated planner choices,
including the exact reported recall, unseen paraphrases for allowance, failed
requests and runner-up, explicit scope/anchor, recall after aggregate/clear,
stale references, disallowed UUIDs, malformed arguments, free text in place of
a required plan, read-only and secret refusals, and failure trace IDs.
All three offline sidecar scripts passed with mocked upstreams and stores.
CI additionally runs these scripts using the sidecar's pinned dependencies
and dedicated Redis logical database 14 for the opt-in storage checks.
The mocks verify server behavior for valid and invalid semantic plans;
they do not measure live provider intent accuracy or tool-choice compatibility.
The local runner uses Python 3.12 and its installed MCP SDK. CI uses the
project Python version and sidecar requirements. No paid calls were made.
Before deployment, rebuild the sidecar and test a fresh chat using varied
wording on the configured providers. Each ordinary turn (including recall)
now consumes a gateway planning call, subject to existing quotas.

Suggested acceptance sequence in a new session:
- Who spent the most over the past seven days?
- How much money can it still spend?
- Remind me of that team's name.
- What percentage of its requests failed?
- Which services supplied its models over that interval?
- What about the runner-up?
- How much of the monthly allowance is left?
- Clear, then ask which team was under discussion; expect clarification.
Check the current team, anchored interval and exact amounts in the tool
evidence. A recall has no MCP evidence and normally one gateway trace ID.


### Complete ranking and selected-team follow-ups

The operator's live dialogue demonstrated working gateway-backed recall and
metric selection, but an ascending all-team request returned the default five
descending rows; related ranking windows drifted, and a follow-up after selecting
the runner-up sometimes asked for a team again. The original planner response
for that follow-up was not available, so the exact live cause is not confirmed.

The existing typed planner now selects order, bounded limit, single rank, or
include_all. No natural-language question matching was added. The server
translates include_all into all_active, and other Copilot rankings into
active_positive; the external MCP default remains positive. This aligns ranked
identities with the authorized active directory used for follow-ups. Results are
sorted numerically before slicing and ties use ascending team ID regardless of
order. All-active rankings join the authorized directory with metrics, include
zero recorded priced charges, and return the full set or fail if the active
directory exceeds 100. No cross-scope data is read in demo mode; existing
platform totals/holds remain scoped to all visible teams. The generic Explorer
discovers the new order and population enums without a frontend change.

Selecting a rank binds its verified row to the next turn, while an all-team or
multi-result list has no singular referent. For an unambiguous contextual
question the model may return the current_team symbol or the exact alias of the
verified selected team; other aliases still require an explicit authorized name
or ID. The server now preserves the prior anchor when the model selects same_period.
Explicit period labels start a new window; same_period with fresh=true refreshes
the previous window label. The planner can
still misunderstand a question; the server does not invent a team to compensate.
Ordinary turns still go through the gateway. Recognized 429 codes distinguish
rate, INR and token budget exhaustion; unknown codes use the existing generic
limit failure and retain the request ID. No quota or provider settings change.

Verification: Ruff lint and formatting checks passed. All three offline
sidecar scripts passed, including official MCP calls across paginated synthetic
metrics, both orders, active/inactive and zero-charge teams, all seven rows
rather than the default five, public scoped lists, an anchored runner-up after
a list, current symbol and equivalent alias, conflicting aliases, rejected
mixed ranking arguments and sanitized 429 classification. Gateway calls in the
tests are mocked, so this does not prove provider paraphrase accuracy. No paid
calls or production changes were made. Rebuild the sidecar and repeat the
dialogue with the actual configured model before submission.


### Current LangChain refactor

See the [refactor report](../docs/reports/CONVERSATIONAL_AGENTS_REPORT.md)
for the shared gateway adapter, real-store regression results and live
walkthrough. Historical test results in this document refer to those earlier
implementations, not live verification of this refactor.
