# Judge access

## Walkthrough

Open the console at the HTTPS site root and select **Explore live demo**. Anyone with
the link can start this viewer session when enabled. No shared password is published.
This is public demo access and does not verify a judge's identity.

- Overview and Traces cover the last 30 days across all active published teams by default. Inspect a
  request for provider attempts and charges. Empty windows show real empty data.
- Open Prompts or Datasets, choose View and expand a version. Under Evaluations,
  select Compare and inspect individual traces. New runs and changes require an operator.
- MCP Explorer runs the five read-only tools. By default rankings include only visible teams with positive confirmed spend. Choose ascending or descending order and all_active to include every active visible team (including zero recorded priced spend).
  Copilot can compare providers or answer follow-ups within that scope. Try “Which team spent the most in the last seven days?”, then “Which team spent the second most?” and “How much budget does that team have remaining?” Its own
  gateway calls are billed to a separate team. Tool periods are independent of the dashboard.
- Refund agent opens a separate customer session at /refund. Synthetic orders and
  their traces belong to the refund team. Those traces are visible only if the refund team is published.
- Sign out to revoke the viewer token. Reload drops the in-memory credential.
  An abandoned session expires after 30 minutes. In-flight work can still finish.

## Multi-team configuration

Use actual team UUIDs from the target database. The following example uses placeholders.

~~~dotenv
ADMIN_DEMO_TEAM_IDS='["<evaluation-team-uuid>","<support-team-uuid>","<refund-team-uuid>"]'
~~~

The plural setting accepts a JSON array of up to 50 UUIDs. Duplicates collapse.
An explicit empty array disables the demo even with a legacy ID. An absent or blank
plural value falls back to ADMIN_DEMO_TEAM_ID. Invalid configuration stops sidecar startup.
Changing the set invalidates the current session scope. Inactive teams are excluded.
Do not publish evaluator-created teams or operator test data.

Choose **All demo teams** or a single team on Overview and Traces. Select one team for
prompts, datasets or evaluations. Explorer and Copilot use the entire approved directory
independently of the dashboard filter. Choose a team in the tool or name it in chat.

Rebuild the control service before the sidecar. The private admin metrics and trace
routes accept repeated team_ids UUID parameters. SQL filters both traffic and billing
before aggregation, percentile calculation and pagination. The bridge checks the
applied_team_ids receipt and refuses unscoped responses from an old control service.
Browser-supplied team_ids is rejected. A missing scope receipt or upstream service failure returns a sanitized 503; unknown or disallowed resources remain 404 for direct reads (invalid MCP calls remain 422). No database migration is needed.

For local development, from the repository root with the core stack already running:

~~~powershell
docker compose up -d --build --no-deps control
docker compose --profile mcp up -d --build --wait platform-mcp
docker compose --profile mcp exec -T -e VERIFY_DEMO_REDIS=1 -e COPILOT_REDIS_URL=redis://redis:6379/14 platform-mcp python -m tomato.platform_mcp.verify_demo
~~~

Use an isolated test Redis database for verification. Reload Vite and start a new session.
Compare the sum of individual team confirmed charges to the combined total in a quiet
window. Verify a private team ID and a private trace ID both fail.

## Conversation and copy controls

Copilot stores the verified analytics as_of timestamp alongside the period and team reference.
Related provider/error/ranking questions reuse it, including a second-place query after a
monthly-budget follow-up. Explicit time-period changes or requests for fresh data start a
new window. Monthly budgets remain current UTC-month figures. This fixes moving window
boundaries, but late trace arrival or settlement can still revise historical aggregates.
The model cannot choose the anchor: the server inserts it from verified context.
The typed intent planner selects an analytics tool, an explicit clarification,
or a local team/period recall. It can reference the current team and period
symbolically; the server resolves these from verified state and checks the
current authorized directory and original MCP schema. Ordinary follow-ups,
including a question recalling the team name, now use one gateway planning
call. Recall returns a current verified label without fetching metrics.
Model-facing aliases are scoped to the current authorized directory; MCP
evidence retains real IDs. Ambiguous or invalid plans fail closed without a
retry. The complete dialogue and paraphrased recall/analytics cases pass
the scoped HTTP/MCP regression with synthetic planner responses.
Live model interpretation is still a separate acceptance check. Failed turns display a sanitized failure code, support reference and
any gateway request IDs with copy buttons. These IDs correlate to sidecar logs
or gateway traces, without storing the chat text in logs. Ranking footnotes
describe all visible teams, and the documented Copilot team names are labeled as
internal services without excluding their spend.

Copy JSON is available through the shared viewer for request traces, prompt versions,
dataset cases and evaluation details, and in MCP and Copilot tool evidence. Copy buttons
also cover editable JSON, request IDs, answers, one-time API keys, external MCP URL and refund references. Clipboard
writes require a supported secure browser context (HTTPS or localhost) and explicit clicks.
The UI reports success or offers manual selection if clipboard access fails.

## Operator setup

Only publish dedicated synthetic teams whose entire prompt history, dataset cases, evaluation
metadata and trace summaries are approved for public viewing. Future entries are also
published. Never select a real customer team. A synthetic evaluation team with existing
comparisons provides the most complete walkthrough. No production data is seeded automatically.

1. In the root-only /etc/tomato/production.env set ADMIN_DEMO_TEAM_IDS as explained below. Set MCP_HOST to the public IP without
   scheme or port. Fresh init-env files include MCP_TOKEN. On older installations
   generate an independent 32-byte hex secret if missing. Preserve the existing ADMIN_TOKEN.
2. Follow the [normal release procedure](DEPLOYMENT.md) with a fresh immutable image tag.
   The deploy action automatically provisions Production Platform Copilot through the
   private control listener if COPILOT_TEAM_API_KEY is absent or blank. The monthly
   limits are ₹20 and 100,000 tokens with 30 RPM on the service key. No LLM call is
   required. The release lock serializes changes and a mode-0600 atomic replacement
   saves the one-time key. Existing nonempty correctly formatted credentials are kept.
   They are not checked against the live database. Verify key validity and budget
   separately if restoring from backup. A missing key on retry revokes the prior
   active same-name service key before issuing its replacement. Duplicate team names,
   inactive teams and mismatched bootstrap budgets stop provisioning.
3. The normal release manages the MCP service. On the first cutover it stops the retained legacy sidecar before binding 8090. Reload the host proxy from the same checkout.
   Keep 8090 on loopback. The host overwrites X-Tomato-Client-IP with the socket peer.

~~~bash
cd /opt/tomato
sudo bash deploy/https.sh tls "$PUBLIC_IP"
sudo bash deploy/https.sh check "$PUBLIC_IP"
sudo bash deploy/release.sh verify
~~~

For local Vite use the [local sidecar setup](PLATFORM_MCP.md) with the same
team setting and a separate local Copilot team key. Recreate the sidecar after changes.
To close public access set ADMIN_DEMO_TEAM_IDS to [] and recreate the sidecar. Allow 30 minutes
before re-enabling the same team if older sessions must expire. The release rollback now includes the managed MCP service. Retain the old sidecar for rollback across the packaging boundary.

## Access boundaries

POST /admin/mcp/demo/session creates an opaque bearer. DELETE on the same path revokes
it. Redis holds only a digest in the session key. Admission allows six creations per IP
and 30 total per 60-second counter window. Each session allows 600 authenticated operations
including up to 20 chat submissions. GET /admin/mcp/demo/session returns chat_limit and remaining for the authenticated viewer. The UI refreshes this after each submission. Invalid turns count. Clearing a conversation does not restore the quota. At exhaustion the UI disables sending and the backend returns 429 with demo_chat_limit; start a new session. New sessions reset only their per-session quota, not the shared monthly Copilot budget or RPM limit.
The shared Copilot team budget and RPM limit bound paid usage across visitors. Public
traffic can exhaust that shared budget. Redis errors fail closed.

The demo prefix accepts fixed GET resources plus Explorer discovery and invocation,
chat submission and chat clearing. Server-side team filters and field selection apply
to both direct views and an isolated in-process MCP server. Chat memory is bound to
the viewer session and conversation ID. Expiring chat records can outlive logout until
their own idle TTL. No admin, raw MCP, or gateway key is returned. The trusted sidecar
holds the control credential. Never expose its environment or Docker socket.

The automated /api/eval/team and /api/eval/providers hooks, chaos header and
/v1/chat/completions authentication remain independent. The viewer token cannot be
used as a team key. Configure evaluator provisioning and refund demo flags separately.

## Verification

The shared locked pytest suite runs the protocol, Copilot and demo verifications with synthetic
upstreams. The last script checks cross-team attempts, session expiry, revocation,
rate limits, Redis failure and conversation isolation. To exercise real session Lua
and TTL behavior, run the following in a local test environment with isolated Redis.

~~~bash
docker compose --profile mcp exec -T -e VERIFY_DEMO_REDIS=1 -e COPILOT_REDIS_URL=redis://redis:6379/14 platform-mcp python -m tomato.platform_mcp.verify_demo
cd frontend
npm run build
npm test -- demo.spec.ts
~~~

The mobile and desktop Playwright cases use mocked HTTP. Targeted tests cover session quota updates and copying the exact JSON. The offline protocol, Copilot and demo regression scripts passed with mocked stores; real Redis checks require the operator environment; the six targeted Playwright cases could not launch here because Chromium's binary is missing. For deployment acceptance
repeat the walkthrough in incognito, confirm unauthenticated /admin/teams returns
401, confirm each published team's comparison matches the operator view and verify
the chat charge appears only under the Copilot team. A live chat may incur charges.


### Final ranking walkthrough

In a fresh Copilot conversation, ask for the highest spender over the last
seven days, then list every team from least to most spend. Check that the
second answer uses the same interval, includes the full active demo directory,
and has ascending confirmed INR (including zero recorded priced amounts).
A question about "that team" after the list must clarify rather than guess.
Select the second-highest spender, then ask about its remaining monthly budget
and the providers used during the same interval in your own words. Compare
the selected team and dates to the tool evidence. Clear and verify unresolved
references are refused. Ordinary chat still uses the gateway; the Explorer
does not. If a turn receives a gateway 429, the safe failure code and trace ID
distinguish recognized RPM/INR/token limits; do not bypass them.
The tests for this refinement use simulated planner choices. Live intent
classification remains an operator acceptance check.
