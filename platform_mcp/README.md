# Tomato Operations MCP

Use a trusted server-side MCP client supporting Streamable HTTP and custom
Bearer headers. Connect to `https://PUBLIC_IP/mcp` with
`Authorization: Bearer <MCP_TOKEN>`. No browser origin is accepted.
This is a platform-wide operator credential. Keep it out of frontend builds,
public test logins, screenshots and source control. No OAuth discovery or
separate chat UI is included. The client supplies any natural-language model.

| Tool | Data |
| --- | --- |
| rank_teams_by_spend | Highest positive confirmed INR by team, yesterday by default, limit 1–50 |
| get_platform_metrics | Requests, latency percentiles, errors, cache, fallback and accounting |
| get_provider_metrics | Accounting attempts and costs, including embedding and generation breakdown |
| get_team_spend | Team UUID, current UTC billing month, tokens, spend, holds and remaining budget |
| get_request_trace | Lowercase 32-hex request ID, route, status and up to 32 attempts |

Ask “Which team spent the most yesterday?” or call
`rank_teams_by_spend({"period":"yesterday","limit":1})`.
Calendar days use Asia/Kolkata, midnight inclusive through next midnight
exclusive. Other periods are today, last_24h and last_7d. Empty results mean
no positive confirmed charges. Inspect unconfirmed and unpriced counts before
drawing conclusions. Totals exclude unresolved costs. Ties use team ID.
Ranking follows up to ten 100-team pages and fails on overflow. Time bounds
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
have incurred usage. No automatic browser retry occurs.

Each turn discovers read-only tools using the internal MCP client. A gateway
completion selects one of five allowed tools. The backend checks its arguments
against the discovered schema and calls MCP for fresh data. Recognized missing-reference, write and credential requests are declined before
model planning. Other turns validate the planned tool, team and period before
execution. Common spend, budget, rate and provider answers are formatted directly
from the fresh tool result. Other supported questions use a second gateway
completion for summarization. Gateway calls bypass response caching and retain
normal budget enforcement and tracing. A turn can therefore have zero, one or
two gateway request IDs. The UI shows when no gateway request was used.
get_platform_metrics and get_provider_metrics accept an optional team_id.
Questions can send up to 100 directory entries and selected operational facts
through the gateway to the configured providers. Only use with authorized data.

Redis holds the last six successful selections, typed arguments, team IDs and
display names, supported period labels and provider identities for 30 minutes
of inactivity. A single top-ranked team or a team-scoped result establishes
the next referent. Platform-wide and multi-team results clear the singular
referent. Monthly budget reads preserve the previous analytics period for the
same team. Related rolling-period queries recalculate their actual bounds at
execution time. They are not frozen historical snapshots. The v2 key prefix
invalidates earlier conversation state and old keys expire naturally. A 90-second per-conversation
lease serializes turns. Keys use an HMAC of the conversation UUID under the
admin credential. The console has one shared admin identity. Random conversation
IDs separate tabs, and administrators sharing a credential have the same
privileges. The visible transcript stays in component memory (20 turns).
Reloading or leaving the tab starts a new conversation. Clear chat deletes
the current context immediately. Redis holds no raw chat text or old spend totals.

### Acceptance walkthrough

Ask which team spent the most yesterday, then ask which providers that team used
yesterday. Inspect the second tool's team_id, compare its results with Explorer,
and look up both gateway request IDs in Traces. Clear chat and confirm the next
question has no inherited references. Require positive spend in the test window.
Calendar days use IST and monthly team budgets use UTC. Answers are model
summaries and can be wrong. The expanded tool result is authoritative.
Multi-tool joins in one turn, transcript restoration and arbitrary date ranges
are outside this implementation.


### Conversational refinement verification

The operator observed a fresh conversation incorrectly resolving "that team"
by ranking yesterday's spend. The revised code refuses this request without
a gateway completion or MCP data call. The planner is still useful for
natural language, but cannot replace an explicit reference with a different
team or a different metric on recognized request patterns.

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
name or ID, with no tool or gateway request. Check write/credential refusals
and compare a monthly budget with holds to the Explorer result.

The intent checks are conservative English patterns, not a universal intent
classifier. Unrecognized paraphrases may need clarification and model-planned
answers remain fallible. There is no new persistent chat transcript or model
call. One-tool turns, supported period labels and read-only boundaries remain.
