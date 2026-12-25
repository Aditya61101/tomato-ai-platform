# Judge access

## Walkthrough

Open the console at the HTTPS site root and select **Explore live demo**. Anyone with
the link can start this viewer session when enabled. No shared password is published.
This is public demo access and does not verify a judge's identity.

- Overview and Traces cover the last 30 days of the one published team. Inspect a
  request for provider attempts and charges. Empty windows show real empty data.
- Open Prompts or Datasets, choose View and expand a version. Under Evaluations,
  select Compare and inspect individual traces. New runs and changes require an operator.
- MCP Explorer runs the five read-only tools. Rankings contain at most one team.
  Copilot can compare providers or answer follow-ups within that scope. Its own
  gateway calls are billed to a separate team. Tool periods are independent of the dashboard.
- Refund agent opens a separate customer session at /refund. Synthetic orders and
  their traces belong to the refund team. A viewer of a different team cannot see those traces.
- Sign out to revoke the viewer token. Reload drops the in-memory credential.
  An abandoned session expires after 30 minutes. In-flight work can still finish.

## Operator setup

Only publish a dedicated team whose entire prompt history, dataset cases, evaluation
metadata and trace summaries are approved for public viewing. Future entries are also
published. Never select a real customer team. A synthetic evaluation team with existing
comparisons provides the most complete walkthrough. No production data is seeded automatically.

1. In the root-only /etc/tomato/production.env set ADMIN_DEMO_TEAM_ID to that active
   team's UUID. Leave it empty to disable access. Set MCP_HOST to the public IP without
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
3. Rebuild the separate operations sidecar and reload the host proxy from the same checkout.
   Keep 8090 on loopback. The host overwrites X-Tomato-Client-IP with the socket peer.

~~~bash
cd /opt/tomato
sudo docker compose --env-file /etc/tomato/production.env -f platform_mcp/compose.yaml up -d --build
sudo bash deploy/https.sh tls "$PUBLIC_IP"
sudo bash deploy/https.sh check "$PUBLIC_IP"
sudo bash deploy/release.sh verify
~~~

For local Vite use the [local sidecar setup](../platform_mcp/README.md) with the same
team setting and a separate local Copilot team key. Recreate the sidecar after changes.
To close public access clear ADMIN_DEMO_TEAM_ID and recreate the sidecar. Allow 30 minutes
before re-enabling the same team if older sessions must expire. Rolling back the core
stack does not roll back the sidecar.

## Access boundaries

POST /admin/mcp/demo/session creates an opaque bearer. DELETE on the same path revokes
it. Redis holds only a digest in the session key. Admission allows six creations per IP
and 30 total per 60-second counter window. Each session allows 600 authenticated operations
including up to 10 chat submissions. Invalid turns count. New sessions reset those limits.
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

The sidecar build runs verify.py, verify_chat.py and verify_demo.py with synthetic
upstreams. The last script checks cross-team attempts, session expiry, revocation,
rate limits, Redis failure and conversation isolation. To exercise real session Lua
and TTL behavior, run the following in a local test environment with isolated Redis.

~~~bash
docker compose -f platform_mcp/compose.yaml exec -T -e VERIFY_DEMO_REDIS=1 platform-mcp python verify_demo.py
cd frontend
npm run build
npm test -- demo.spec.ts
~~~

The mobile and desktop Playwright cases use mocked HTTP. For deployment acceptance
repeat the walkthrough in incognito, confirm unauthenticated /admin/teams returns
401, confirm the published team's comparison matches the operator view and verify
the chat charge appears only under the Copilot team. A live chat may incur charges.
