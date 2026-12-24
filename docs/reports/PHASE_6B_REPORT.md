# Phase 6B.1 production preparation

The `release/phase-6b` worktree adds evaluator provisioning safeguards and prepares the existing Compose stack for a single Ubuntu 24.04 GCE VM. The [deployment runbook](../DEPLOYMENT.md) covers the private bootstrap, IP-address TLS, subsequent releases, restore and rollback.

## Local evidence

| Check | Evidence |
| --- | --- |
| Locked Python suite | 272 non-live tests passed in 323.77 seconds on Python 3.13.15 with dedicated PostgreSQL 17.10, pgvector 0.8.2 and Redis 7.4.12. Five paid cases were deselected. |
| Evaluator behavior | Service-boundary tests cover the independent switch, oversized chunked bodies, atomic IP and global admission, concurrent durable team capacity, and the aggregate reservation, hold, settlement and reconciliation path. Existing tests cover zero budgets, requested RPM, blocked topics, routing, chaos and streaming. |
| Refund behavior | The locked suite covers temporary session isolation, explicit confirmation and decline, idempotency, escalation, turn leases and gateway-only generation. |
| Frontend | Locked npm install, type checking and production build passed. Six Playwright cases passed in 26.2 seconds against mocked APIs on an alternate local port. |
| Static and release configuration | Ruff lint and format, uv lock consistency and Git whitespace checks passed. Compose 2.40.3 validated the release merge. Bash syntax and ShellCheck 0.11.0 passed for four operator scripts. |
| Nginx | Three configurations passed `nginx -t`: the edge and both rendered host templates. TLS used a pre-existing public test fixture. |
| Isolated release | All eight long-running services became healthy after private refund bootstrap. Only the loopback edge was published. Alembic reported no drift at `0010_evaluator_scope`. The final migration marked a renamed legacy evaluator and excluded an ordinary team in a separate database. A custom-format PostgreSQL archive restored into another disposable database. |
| Two-proxy request path | Two distinct Docker client IPs each received their own allowance. A second request from either IP stayed limited after changing all supplied forwarding headers. An internal peer could not forge an address by reaching the edge directly. The same local test exercised HTTP redirect and ACME, 413 responses, separate customer order ownership, the admin bearer boundary, unknown aliases, request-local chaos, zero budget and API key RPM. A mocked stream arrived incrementally through both proxies and ended with `[DONE]`. The matching trace and 11 provider-reported tokens were present in PostgreSQL. |
| Secret bootstrap | Two runs of `init-env` in a disposable container preserved the same generated values and root-only file permissions. |

The first local smoke inherited a development override for the evaluation gateway URL. The rerun supplied a sterile environment. The smoke also identified a Docker allocator collision between the edge's fixed address and dynamic backend addresses. The release bridge now assigns dynamic addresses from a separate range. The evaluation worker became healthy after the smoke's initial 100-second wait expired. The production script allows 240 seconds for the full application to become ready.

## Files changed

| Area | Files |
| --- | --- |
| Gateway and accounting | `tomato/gateway/app.py`, `tomato/gateway/evaluator.py`, `tomato/gateway/providers/config.py`, `tomato/gateway/resilience/rate_limit.py`, `tomato/accounting/service.py`, `tomato/db/models.py`, `tomato/db/keys.py`, `tomato/runtime.py`, `migrations/versions/0010_evaluator_scope.py` |
| Release and secrets | `compose.yaml`, `.dockerignore`, `.gitignore`, `.gitattributes`, `.env.example`, `deploy/.env.production.example`, `deploy/compose.release.yaml`, `deploy/nginx.conf`, `deploy/nginx-host-http.conf.template`, `deploy/nginx-host-tls.conf.template` |
| Operations | `deploy/bootstrap-ubuntu.sh`, `deploy/release.sh`, `deploy/provision-refund.py`, `deploy/https.sh`, `deploy/certbot-reload-nginx.sh` |
| Regression | `tests/test_evaluator_protection.py`, `tests/test_database.py`, `tests/test_settings.py` |
| Documentation | `README.md`, `ARCHITECTURE.md`, `docs/DEPLOYMENT.md`, `docs/API_CONTRACTS.md`, `docs/DATA_MODEL.md`, `docs/REQUIREMENTS.md`, `docs/IMPLEMENTATION_PLAN.md`, `docs/ACCEPTANCE_CRITERIA.md`, `docs/AI_USAGE_LOG.md`, `docs/adr/0008-public-evaluator-accounting.md`, this report |

## Decisions and remaining verification

The evaluator cap spans all evaluator team windows. It includes priced reservations, confirmed usage and unconfirmed holds, and fails closed if exposure is unpriced. Settlement can exceed the reservation estimate when the provider reports higher usage. The same PostgreSQL transaction lock coordinates evaluator reservations and their settlement and recovery. Redis admits both rolling provisioning limits atomically. The public evaluator keeps the existing optional inputs and response contract. [Decision record](../adr/0008-public-evaluator-accounting.md)

Host Nginx overwrites forwarding headers and the container edge trusts the exact bridge gateway. Gateway Uvicorn trusts only the edge address. TLS and the loopback edge preserve SSE and disable upstream retries. The refund demo uses its own team budgets and key RPM alongside session and chat limits. The operator runbook uses independent generated secrets, a stable Compose project, pinned release tags and bounded logs.

Operator checks remain for the actual GCE firewall, source IPs from independent public networks, production certificate issuance and renewal, a browser visit over the public IP, and approved provider verification. Confirm restore and rollback on a disposable VM before relying on either in production. Single-VM downtime remains possible, and a database restore requires accounting review of usage after the restore point. Phase 6B.1 used zero paid provider requests.

## Deployment follow-up

| Check | Follow-up evidence |
| --- | --- |
| Locked backend suite | 286 non-live tests passed in 154.80 seconds using fresh dedicated PostgreSQL 17.10, pgvector 0.8.2 and Redis 7.4.12 containers. Five paid tests were deselected. The suite includes 14 production settings cases. |
| Deployment and HTTPS script regressions | 12 cases passed in 39.47 seconds in a network-disabled Linux container running the actual scripts with stubbed Docker and TLS commands. They verify the original exit status and release marker through pre-migration failure, compatible recovery, incompatible schema or schema drift, candidate readiness failure and failures on first deployment. They also cover the archive order, all three gateway update actions and private readiness during HTTPS verification. |
| Real Compose release | The latest release images built and all eight services became healthy. Compose accepted a zero aggregate budget with valid provisioning safeguards and rejected a zero global provisioning rate. Alembic confirmed `0010_evaluator_scope` and no detectable schema drift. A fully read post-bootstrap archive restored into a separate disposable database with the refund team and active key record. |
| Real readiness and Nginx | All three private readiness probes passed. With the control-plane container stopped, the edge stayed live, the private control probe failed, and the public origin returned 404 for `/readyz`. The edge and both rendered host configurations passed `nginx -t` using an existing public TLS test fixture. |
| Frontend and static checks | The production frontend build and all six Playwright cases passed. Ruff lint and format, uv lock consistency, Git whitespace, four Bash syntax checks, and ShellCheck passed. |

The previous successful tag survives a failed deployment. After shutdown begins, recovery starts retained app images only when a read-only Alembic head check and their production settings pass. Once migration starts, recovery also checks for detectable drift against the previous models. Recovery uses the current protected environment and leaves PostgreSQL and Redis in place. The first deployment verifies an initialized archive before publishing the application. The runbook pairs it with a protected backup of the production environment.

Local checks combined script failure injection with a real Docker release, PostgreSQL archive read and restore, and service outages. Automatic recovery still depends on the host, Docker and PostgreSQL being reachable and on retaining the previous images. A schema mismatch or host loss requires operator recovery. Public GCE connectivity, certificate issuance and renewal, and paid provider checks remain operator verification. The follow-up used zero paid provider requests.

Files changed in the follow-up include `deploy/release.sh`, `deploy/https.sh`, `deploy/check_gateway_settings.py`, `deploy/.env.production.example`, `tests/deployment_checks.py`, `tests/test_production_gateway_settings.py`, this report, and the runbook and acceptance criteria.

## Windows PowerShell verification

Run in a dedicated PowerShell session from the repository root with Docker Desktop using Linux containers. Use unused ports and fresh containers. The database fixture owns its migration round trip and cleanup and requires an empty database ending in `_test`. The release smoke also needs the release bridge subnet to be free.

```powershell
$suffix = [guid]::NewGuid().ToString('N').Substring(0, 8)
$pg = "tomato-6b1-pg-$suffix"
$redis = "tomato-6b1-redis-$suffix"
docker run -d --name $pg -e POSTGRES_USER=tomato -e POSTGRES_PASSWORD=phase6b1-test-db -e POSTGRES_DB=tomato_6b1_test -p 127.0.0.1:55438:5432 pgvector/pgvector:0.8.2-pg17
docker run -d --name $redis -p 127.0.0.1:56388:6379 redis:7.4.12-alpine
docker exec $pg pg_isready -U tomato -d tomato_6b1_test
docker exec $redis redis-cli ping
# Repeat the two readiness commands until PostgreSQL accepts connections and Redis returns PONG.
$env:TOMATO_TEST_DATABASE_URL = 'postgresql+asyncpg://tomato:phase6b1-test-db@127.0.0.1:55438/tomato_6b1_test'
$env:TOMATO_TEST_REDIS_URL = 'redis://127.0.0.1:56388/0'
uv sync --locked
uv lock --check
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked pytest -ra -m 'not live'
git -c core.fsmonitor=false diff --check
docker rm -fv $pg $redis
Remove-Item Env:TOMATO_TEST_DATABASE_URL, Env:TOMATO_TEST_REDIS_URL

Push-Location frontend
npm.cmd ci --no-audit --no-fund
npm.cmd run build
$env:CHROMIUM_PATH = 'C:/Program Files/Google/Chrome/Application/chrome.exe'
$env:PLAYWRIGHT_PORT = '18086'
npm.cmd test
Pop-Location

$bash = 'C:/Program Files/Git/bin/bash.exe'
Get-ChildItem deploy/*.sh | ForEach-Object {
    & $bash -n $_.FullName
    if ($LASTEXITCODE -ne 0) { throw "Bash syntax failed for $($_.Name)" }
}
docker run --rm --mount "type=bind,source=$($PWD.Path)/deploy,target=/mnt,readonly" koalaman/shellcheck:v0.11.0 /mnt/bootstrap-ubuntu.sh /mnt/certbot-reload-nginx.sh /mnt/https.sh /mnt/release.sh

$empty = New-TemporaryFile
$env:POSTGRES_PASSWORD = 'phase6b1-config-only'
$env:API_KEY_PEPPER = 'p' * 64
$env:ADMIN_TOKEN = 'a' * 64
$env:EVALUATION_TOKEN = 'e' * 64
$env:REFUND_ASHA_TOKEN = 'y' * 64
$env:REFUND_KABIR_TOKEN = 'z' * 64
$env:PROVIDER_ROUTES = '[]'
$env:ENABLE_EVAL_HOOKS = 'true'
$env:EVAL_PROVISIONING_ENABLED = 'true'
$env:EVAL_PROVISIONING_IP_RPM = '12'
$env:EVAL_PROVISIONING_GLOBAL_RPM = '60'
$env:EVAL_PROVISIONING_MAX_TEAMS = '250'
$env:EVAL_AGGREGATE_BUDGET_INR = '0'
$env:TOMATO_EDGE_PORT = '18088'
$env:TOMATO_BACKEND_IMAGE = 'tomato-platform:phase6b1-verify'
$env:TOMATO_EDGE_IMAGE = 'tomato-edge:phase6b1-verify'
$release = @('--env-file', $empty.FullName, '-p', "tomato-6b1-verify-$suffix", '-f', 'compose.yaml', '-f', 'deploy/compose.release.yaml')
docker compose @release config --quiet
docker compose @release build gateway edge
docker run --rm --network none --user 0 --mount "type=bind,source=$($PWD.Path),target=/repo,readonly" --entrypoint python $env:TOMATO_BACKEND_IMAGE /repo/tests/deployment_checks.py -v
Get-Content -Raw deploy/check_gateway_settings.py |
    docker compose @release run --rm --no-deps --pull never -T gateway python -
docker compose @release up -d --wait db redis
docker compose @release run --rm --no-deps -T migrate
docker compose @release up -d --wait control
$env:REFUND_TEAM_API_KEY = Get-Content -Raw deploy/provision-refund.py |
    docker compose @release exec -T control python - 25 100000 12
docker compose @release up -d --no-build --wait --wait-timeout 240
docker compose @release exec -T edge nginx -t
docker compose @release run --rm --no-deps -T migrate alembic check
curl.exe --fail http://127.0.0.1:18088/healthz
docker compose @release stop control
curl.exe --fail http://127.0.0.1:18088/healthz
# Expected failure while the edge remains live.
docker compose @release exec -T control python -c "from http.client import HTTPConnection; c = HTTPConnection('127.0.0.1', 8000, timeout=6); c.request('GET', '/readyz'); raise SystemExit(c.getresponse().status != 200)"
docker compose @release up -d --no-build --wait control
docker compose @release down
# These names refer only to the disposable project just created.
docker volume rm "tomato-6b1-verify-${suffix}_postgres-data" "tomato-6b1-verify-${suffix}_redis-data"
Remove-Item -LiteralPath $empty.FullName
```
