# Single-VM production deployment

Provider quotas default to an empty map. Set approved `PROVIDER_RATE_LIMITS` values in the protected production environment and apply gateway-only changes through `sudo bash deploy/release.sh refresh-gateway` after deploying the matching trace worker. A change to `EVALUATION_PROVIDER_RPM` also requires the evaluation worker to read the new environment. Follow the staged validation and rollback steps in the [provider quota runbook](reports/PROVIDER_RATE_LIMITING_REPORT.md#production-rollout-and-rollback).

Phase 6B.1 prepares one Google Compute Engine VM with Ubuntu 24.04 LTS, an `e2-standard-2` machine, a 50 GB balanced persistent disk and a reserved static public IPv4 address. The VM runs Docker Engine, Compose v2 and host Nginx. Operators must provision the VM, reserve the address and open TCP 80 and 443. Restrict SSH to operator access such as IAP or an allowlisted source. Use a dedicated VM. Keep `172.30.88.0/24` clear of host, VPC, VPN and other Docker routes. [Docker installation for Ubuntu](https://docs.docker.com/engine/install/ubuntu/)

```mermaid
flowchart LR
    Internet[Internet clients] -->|80 ACME or redirect| Host[Host Nginx]
    Internet -->|443 TLS| Host
    subgraph VM[Ubuntu VM]
      Host -->|127.0.0.1:8088| Edge[Container Nginx and frontend]
      Host -->|127.0.0.1:8090| MCP[MCP and Copilot]
      MCP --> Control
      MCP --> Gateway
      MCP --> Redis
      Edge --> Gateway[Gateway]
      Edge -->|Admin bearer| Control[Control plane]
      Edge -->|Customer bearer| Refund[Refund service]
      Refund -->|Dedicated team key| Gateway
      Eval[Evaluation worker] --> Gateway
      Control --> PG[(PostgreSQL and pgvector)]
      Gateway --> PG
      Refund --> PG
      Gateway --> Redis[(Redis)]
      Trace[Trace worker] --> PG
      Trace --> Redis
      Eval --> Redis
      Eval --> PG
    end
    Gateway --> Providers[Configured generation and embedding providers]
```

Only host Nginx accepts public requests. The Docker edge binds loopback. PostgreSQL, Redis, the services and worker interfaces use the private Compose bridge. The console is served on the public origin and its administrative API requires an independent bearer. The host overwrites forwarding headers with its socket peer IP. The edge accepts the client-IP header only from `172.30.88.1`, the bridge gateway for the local proxy connection. Uvicorn trusts forwarded addresses only from the edge at `172.30.88.2`. Dynamic service addresses are assigned from `172.30.88.128/25`. Changing this topology requires changing both trust settings and rerunning the client-IP verification. This design assumes a rootful Linux Docker bridge and a trusted host. [Nginx real IP module](https://nginx.org/en/docs/http/ngx_http_realip_module.html)

## Fresh VM and first release

Put the desired source revision and its lockfiles in a root-owned checkout at `/opt/tomato`. Use a new immutable release tag for each source revision. Run these commands on the VM after assigning the firewall and static IP. The VM must have outbound access to package and image repositories, the ACME service and configured providers.

```bash
cd /opt/tomato
PUBLIC_IP='<reserved public IPv4>'
ACME_EMAIL='<operator email>'
TAG='phase6b.1-<revision>'
sudo bash deploy/bootstrap-ubuntu.sh
sudo bash deploy/https.sh http "$PUBLIC_IP"
sudo bash deploy/release.sh init-env
sudoedit /etc/tomato/production.env
sudo bash deploy/release.sh deploy "$TAG" 25 100000 12
sudo bash deploy/release.sh status
sudo bash deploy/release.sh verify
```

Use the Docker APT repository and Compose plugin installed by the bootstrap. Keep `/etc/tomato` root-owned with mode 0700 and `production.env` root-owned with mode 0600. Keep a protected backup of the environment. The bootstrap generates six independent application and storage secrets. Preserve the database password across release operations and preserve the key pepper across releases and restores. Changing the pepper invalidates issued team keys. Treat Docker access as root access. Keep the environment outside the checkout and use a password manager to store administrator and customer credentials. Use `docker compose config --quiet` when checking configuration.

Configure `PROVIDER_ROUTES` and the credentials for each enabled route. Use the existing route examples and actual per-million prices. Azure OpenAI generation can use `AZURE_OPENAI_CHAT_API_KEY` with `AZURE_OPENAI_ENDPOINT` or `AZURE_OPENAI_CHAT_BASE_URL`. Gemini uses `GEMINI_CHAT_API_KEY`. Optional semantic caching uses the configured Azure text-embedding-3-large deployment at 1536 dimensions and its verified input price. The existing embedding timeout and similarity settings continue to apply. [Provider examples and environment settings](../README.md)

The release script uses the fixed project name `tomato-production`. It builds shared Python and separate edge images, starts the state stores, takes a pre-migration PostgreSQL archive and upgrades Alembic. It starts the control plane privately. The first deployment creates a dedicated refund team with ₹25 and 100,000 monthly tokens, issues a key with 12 RPM, and writes it directly to the root-only environment file. The team and key UUIDs are generated through the authenticated control API. After bootstrapping the key and before starting the edge, the script creates and fully reads a second archive named `tomato-post-bootstrap-*.dump`. Use this second archive as the initialized recovery point. An interrupted first bootstrap can rerun against the same team and replace a bootstrap key whose one-time response was lost. A successful rerun reuses the saved key. The three numeric arguments set the initial INR budget, token budget and key RPM. Change existing limits through the authenticated console and revoke and rotate keys there as needed.

## HTTPS issuance and renewal

The HTTP bootstrap serves only ACME files under `/var/www/tomato-acme/.well-known/acme-challenge/`. Verify port 80 from a separate network with a temporary challenge file and remove the file after the check.

```bash
printf 'tomato-acme-ok\n' | sudo tee /var/www/tomato-acme/.well-known/acme-challenge/readiness >/dev/null
# Run this from a separate network.
curl --fail "http://$PUBLIC_IP/.well-known/acme-challenge/readiness"
sudo rm /var/www/tomato-acme/.well-known/acme-challenge/readiness
sudo /snap/bin/certbot --version
sudo bash deploy/https.sh issue "$PUBLIC_IP" "$ACME_EMAIL"
sudo bash deploy/https.sh check "$PUBLIC_IP"
```

Use Certbot **5.4.0 or newer** for IP-address issuance with the webroot plugin. The bootstrap installs the recommended classic snap, whose refresh is independent of Ubuntu's default Certbot package. The script requests the `shortlived` profile with `--ip-address` and installs the resulting IP SAN certificate in Nginx. Let's Encrypt issues these certificates for 160 hours. The script validates the certificate and configuration, restores the previous configuration on failed reload, and keeps port 80 open for ACME renewals after enabling the redirect. Custom deployments can use `https.sh tls PUBLIC_IP FULLCHAIN PRIVATE_KEY` and pass the same fullchain to `https.sh check PUBLIC_IP FULLCHAIN`. [Let's Encrypt IP certificates in Certbot](https://letsencrypt.org/2026/03/11/shorter-certs-certbot/) · [Certificate lifetime](https://letsencrypt.org/2026/01/15/6day-and-ip-general-availability/) · [Certbot snap installation](https://certbot.eff.org/instructions?os=snap&ws=webproduct)

```bash
sudo systemctl list-timers snap.certbot.renew.timer
sudo /snap/bin/certbot renew --cert-name tomato-ip --dry-run --run-deploy-hooks
sudo bash deploy/https.sh check "$PUBLIC_IP"
# Check externally as well.
curl --fail "https://$PUBLIC_IP/healthz"
```

The snap timer renews the existing lineage. The deploy hook runs `nginx -t` before reloading. The health command checks trust, IP SAN, edge reachability, the served certificate fingerprint and at least 24 hours of remaining lifetime. It then runs the private application readiness check. Monitor the command and the timer daily or more frequently. A dry run uses staging and exercises the installed hook with the current certificate. [Certbot renewal and hooks](https://eff-certbot.readthedocs.io/en/stable/using.html#renewing-certificates)

If issuance fails, leave the HTTP bootstrap active and check the static address, port 80, the challenge path, Certbot version and ACME logs in `/var/log/letsencrypt/`. On renewal failure, keep the existing HTTPS listener while diagnosing and run the dry run again after correcting the issue. If renewal succeeded but the running certificate is stale, check the configured paths, run `sudo nginx -t` and reload Nginx. If the certificate expired, verify HTTP validation first and recover the same lineage with the issuance command. Use a distinct certificate name for any manual staging issuance. Avoid repeated forced renewals.

## Evaluator and refund budgets

Once TLS and the private bootstrap are verified, edit `/etc/tomato/production.env` and apply it with `sudo bash deploy/release.sh deploy "$TAG"`. A settings-only deployment can reuse the existing immutable build tag. For a gateway-only change such as the provisioning pause or aggregate cap, run `sudo bash deploy/release.sh refresh-gateway`. This recreates the single gateway when the configuration changes and waits for readiness.

| Setting | Competition starting point | Effect |
| --- | --- | --- |
| `ENABLE_EVAL_HOOKS` | `true` for the evaluator window | Registers team provisioning and provider discovery and enables request-local chaos. |
| `EVAL_PROVISIONING_ENABLED` | `true` during provisioning | Set false to pause new key issuance. Already-issued keys remain usable. |
| `EVAL_PROVISIONING_IP_RPM` | `12` | Rolling-minute admissions per client. Keep it positive while public provisioning is enabled. Allow headroom when runners share a NAT. |
| `EVAL_PROVISIONING_GLOBAL_RPM` | `60` | Rolling-minute admissions across all clients. Keep it positive while public provisioning is enabled. |
| `EVAL_PROVISIONING_MAX_TEAMS` | `250` | Lifetime provisioned team count in PostgreSQL. Keep it positive while public provisioning is enabled. |
| `EVAL_AGGREGATE_BUDGET_INR` | `100`, then tune to the competition budget | Lifetime INR exposure across evaluator teams, including reservations, confirmed charges and unresolved holds. Production requires an explicit finite value. Zero blocks further paid admissions. |
| `REFUND_DEMO_ENABLED` | `true` during the public demo | Enables temporary isolated customer sessions. The dedicated team's monthly budgets and key RPM bound gateway usage. |

An explicit evaluator `budget_inr` or `rpm` keeps its existing value and semantics. Deploy, gateway refresh and rollback validate the effective gateway configuration before stopping a running application. The finite aggregate cap remains required when provisioning is paused or the public hooks are disabled, because issued keys can still make requests. Limit exhaustion returns 429. Provisioning rate rejections include `Retry-After`. Temporarily stop new evaluator spend with a zero aggregate cap and recreate the gateway, or deactivate issued keys through the control plane. Requests already sent to providers can still settle. Provider usage may exceed an estimate, so keep a separate provider-side allowance where available. An unpriced prior evaluator attempt blocks capped reservations until authoritative reconciliation. If restoring legacy data from a manual import, audit historical evaluator team classification before opening public ingress. [Accounting and trust decisions](adr/0008-public-evaluator-accounting.md)

## Releases, backups and rollback

Stage the new root-owned source and publish an unused tag. Run `sudo bash deploy/release.sh deploy "$TAG"`. The script builds images first, stops application writers, archives PostgreSQL, applies migrations and waits for the full stack's health checks and private readiness probes. Expect a maintenance window. The last successful tag in `/etc/tomato/current-release` advances after the candidate passes these checks.

If a failure occurs after application shutdown starts but before migrations, the script checks that the previous images are present locally, the existing database matches their Alembic head, and current gateway protections are valid before restarting the previous release. Once migrations start, recovery also checks for detectable schema drift against the previous image's models. A failed upgrade can leave schema changes even if the recorded revision still matches. The original command returns its failure status in either case. If there is no previous release, compatibility is unknown, or recovery fails, the script attempts to stop the application and leaves PostgreSQL and Redis running. Run `sudo bash deploy/release.sh status "$TAG"` with the attempted tag and check the reported failing stage. A failed first deployment can be retried with its existing volumes and root-only environment after fixing the cause. Sudden host or process loss requires operator recovery.

Use `sudo bash deploy/release.sh rollback "$PREVIOUS_TAG"` from the hardened checkout to start retained images. The script checks schema compatibility and production gateway settings before stopping services. Automatic recovery and rollback use the current protected environment. If its configuration prevents recovery, correct it or supply the matching protected copy before retrying. If the current schema is incompatible, use a forward fix or deliberately restore a matching archive after approving loss of later writes. Retain the last working backend and edge images.

Use `sudo bash deploy/release.sh backup` to take an online database archive. Archive files under `/var/backups/tomato/` are root-only. After first bootstrap and after any credential rotation, take the matching `/etc/tomato/production.env` into the same encrypted, access-controlled off-VM backup set as the database archive. Preserve the full file, especially `API_KEY_PEPPER`, `POSTGRES_PASSWORD` and `REFUND_TEAM_API_KEY`. Keep every local copy outside the checkout, root-owned and mode 0600. Record the release tag and timestamp alongside the pair. Manage retention for backups and release images within the disk budget. Docker log rotation bounds individual container logs.

Rehearse database restores in a disposable project first. On the deployment VM use the stable project and environment. Stop application services, leave the database running, and restore into a new database. Review the archive path, database names and maintenance window before running this sequence.

```bash
sudo -i
cd /opt/tomato
dc=(docker compose -p tomato-production --env-file /etc/tomato/production.env \
    -f compose.yaml -f deploy/compose.release.yaml)
archive='/var/backups/tomato/<selected-archive>.dump'
"${dc[@]}" stop -t 110 edge refund-agent eval-worker trace-worker gateway control
"${dc[@]}" exec -T db createdb -U tomato tomato_restore
"${dc[@]}" exec -T db pg_restore --exit-on-error -U tomato -d tomato_restore < "$archive"
"${dc[@]}" exec -T db psql -v ON_ERROR_STOP=1 -U tomato -d tomato_restore \
    -c 'TABLE alembic_version' -c "SELECT extversion FROM pg_extension WHERE extname = 'vector'"
# After validation and with no application connections, retain the previous database.
"${dc[@]}" exec -T db psql -v ON_ERROR_STOP=1 -U tomato -d postgres \
    -c 'ALTER DATABASE tomato RENAME TO tomato_before_restore' \
    -c 'ALTER DATABASE tomato_restore RENAME TO tomato'
```

Use unused restore and retained database names. If the second rename fails, rename the original back before restarting services. Review the lost accounting window against provider evidence before reopening evaluator or refund access. Use the release matching the archive's schema, then check the app privately. A new Redis store loses recent RPM, circuit state and undelivered traces. If PostgreSQL is rolled back on the same disk, also recover Redis from the matching quiesced disk snapshot or start with a fresh Redis store under operator control to prevent replay of post-backup stream entries. Preserve old volumes for investigation. An operator can stop the full stack and snapshot the persistent disk to capture the PostgreSQL and Redis volumes together, then recover that snapshot on a replacement VM with the same project name. Named volumes persist through normal container recreation.

## Deployment checks and troubleshooting

- Run `sudo bash deploy/release.sh verify` on the VM. The public `/healthz` checks the edge only. The verifier also probes gateway, control plane and refund readiness inside their containers. These probes are private and the public origin has no application readiness route.
- Confirm external HTTP redirects to the fixed HTTPS origin and ACME is reachable on port 80. Check the public certificate, its expiry and scheduled renewal from the VM and a second network.
- Confirm only public 80/443 and the approved SSH path are reachable. Check that Compose publishes only `127.0.0.1:8088`. Confirm the host and edge Nginx configurations validate.
- Open `/refund` and `/admin` in an external private browser window. Check separate sessions retain independent order state and an Asha session cannot act on Kabir's order. Check the admin API returns 401 without a bearer.
- Verify the exact evaluator endpoints, a Bearer completion, unknown-model routing, request-local chaos and incremental SSE ending in `[DONE]`. Use approved provider accounts and a known test budget for the deployed positive-path checks.
- On a quiet instance temporarily set the provisioning IP limit to one. Confirm the second request from one source IP returns 429 even if it supplies forged `Forwarded`, `X-Forwarded-For` and `X-Tomato-Client-IP` headers. A second source on an independent network should still get one admission. Restore the competition setting afterward.
- For 502 or 504 responses, check `release.sh status`, the loopback edge and internal health probes. Check port 8088 and the expected Docker network if all clients unexpectedly share one rate bucket. For cap rejections inspect evaluator pricing and the team's durable usage through the admin console. Keep secret values and request content out of diagnostic logs.
- Monitor disk capacity, database backups, certificate health and provider quotas. The VM, disk, ingress, Redis and PostgreSQL have one active instance each. Host maintenance, disk failure or a full disk can take every service offline. Disk recovery and external certificate access are part of the operator rehearsal.

## Managed MCP cutover

The consolidated backend image contains `tomato.platform_mcp`. The Compose
`mcp` profile is optional in development. The production release activates it
when the root-only production environment has MCP_HOST and a separate
32-byte hex MCP_TOKEN. Keep the existing Copilot team key, Redis URL and demo
allowlist. An empty MCP_HOST leaves MCP disabled; remove the demo allowlist
(or set it to []) before intentionally disabling it. Preserve the existing host
TLS routes to loopback port 8090.

For the first consolidated release, **retain the old tomato-operations
container and image**. The release script discovers it by its Compose labels,
stops it during the cutover, and starts the managed service on the same port.
It does not delete the legacy container or its settings. If rolling back to
a retained backend image lacking the new module, the release uses the
retained legacy container; it checks the old unauthenticated MCP response
(401) instead of the new internal health route. Do not remove that container
until the pre-consolidation releases are retired. Rolling back to a newer
consolidated release uses the same image tag for MCP and the other services.
The normal release verifies the core readiness endpoints and MCP health
before updating the release marker. No new schema migration is required.

~~~bash
sudo bash deploy/release.sh deploy "$TAG"
sudo bash deploy/release.sh status
sudo bash deploy/release.sh verify
sudo bash deploy/https.sh check "$PUBLIC_IP"
~~~

The existing production admin and gateway credentials are not printed.
After deployment, verify judge login, all five Explorer tools and a bounded
Copilot conversation. For a fresh setup, use [judge access](JUDGE_ACCESS.md).
For development, stop the old tomato-operations-platform-mcp-1 container
if present, then run `docker compose --profile mcp up -d --build --wait platform-mcp`.
Never remove database or Redis volumes during this cutover.

## Optional generation transport tuning

The gateway's Compose environment accepts
`PROVIDER_MAX_CONNECTIONS` (100), `PROVIDER_MAX_KEEPALIVE_CONNECTIONS` (60),
`PROVIDER_KEEPALIVE_EXPIRY_SECONDS` (4), and `PROVIDER_STREAM_DRAIN_SECONDS`
(0.05). These settings are per provider, per process. The four-second idle
expiry is a conservative default, not an active-stream deadline. If an existing
private production environment explicitly overrides the former 30-second
value, update it to 4 or remove the override before release; do not change
credentials or active-stream timeouts. If rolling back only
the reuse settings, set 100, 20, 5, and 0 respectively in the private
production environment and recreate the gateway through the normal release
procedure. Never modify database volumes for this rollback. Complete the
matched isolated benchmark and regression gates before enabling the candidate
on the public VM.
