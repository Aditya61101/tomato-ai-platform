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
   and a new MCP_TOKEN generated with `openssl rand -hex 32`. Keep ADMIN_TOKEN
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
