# Tomato AI Platform

Tomato gives product teams one OpenAI-compatible chat endpoint and a separate API for managing teams, keys and policies. Phase 2 enforces per-key RPM and team token and INR budgets, records usage in PostgreSQL and publishes metadata-only traces asynchronously.

See the [Phase 2 report](docs/reports/PHASE_2_REPORT.md), [Phase 1 report](docs/reports/PHASE_1_REPORT.md), [Phase 0 report](docs/reports/PHASE_0_REPORT.md), [architecture](docs/ARCHITECTURE.md), [API contracts](docs/API_CONTRACTS.md), [data model](docs/DATA_MODEL.md), and [acceptance criteria](docs/ACCEPTANCE_CRITERIA.md).

## Local setup

Install Docker with the Compose plugin and uv 0.12.5. From the repository root, run these commands in either PowerShell or Bash.

```sh
uv python install 3.13.15
uv sync --locked
```

Copy the environment template with `Copy-Item .env.example .env` in PowerShell or `cp .env.example .env` in Bash. Generate three independent secrets and put the output in the corresponding fields in the ignored local `.env`. The host `DATABASE_URL` in the template references `POSTGRES_PASSWORD`.

```sh
uv run --locked python -c "import secrets; [print(name + '=' + secrets.token_urlsafe(48)) for name in ('POSTGRES_PASSWORD', 'API_KEY_PEPPER', 'ADMIN_TOKEN')]"
```

### Configure generation

#### Azure OpenAI

Set `AZURE_OPENAI_CHAT_API_KEY` and the `AZURE_OPENAI_CHAT_BASE_URL` ending in `/openai/v1/`. Existing `AZURE_OPENAI_API_KEY` and `AZURE_OPENAI_ENDPOINT` values work as aliases when the canonical fields are empty. The gateway derives the v1 path from the resource endpoint and gives the canonical fields precedence. Put the Azure deployment name in `upstream_model`. Use a single `PROVIDER_ROUTES` array to configure both Azure and Gemini.

```dotenv
AZURE_OPENAI_CHAT_API_KEY=
AZURE_OPENAI_CHAT_BASE_URL=https://YOUR-RESOURCE.openai.azure.com/openai/v1/
PROVIDER_ROUTES='[{"provider":"azure_openai","alias":"primary","upstream_model":"REPLACE_WITH_AZURE_DEPLOYMENT_NAME","priority":10,"token_limit_parameter":"max_completion_tokens"}]'
```

The v1 endpoint handles API versioning. Put the deployed model's contracted input and output prices per million tokens in `input_per_million` and `output_per_million`. Choose `price_currency` as USD or INR and set `USD_TO_INR` to the exchange rate you use for USD pricing. Routes with missing pricing or two zero placeholders can serve unlimited INR teams. An INR-budgeted team needs a priced route. [Azure OpenAI v1 endpoint documentation](https://learn.microsoft.com/en-us/azure/foundry/openai/api-version-lifecycle)

#### Direct OpenAI and Gemini

For OpenAI and Gemini, set `OPENAI_CHAT_API_KEY` and `GEMINI_CHAT_API_KEY`. Set `PROVIDER_ROUTES` to a single-line JSON array. The template omits prices until you have the actual account values.

```dotenv
PROVIDER_ROUTES='[{"provider":"openai","alias":"primary","upstream_model":"REPLACE_WITH_OPENAI_MODEL","priority":10,"token_limit_parameter":"max_completion_tokens","response_formats":["text","json_object","json_schema"]},{"provider":"gemini","alias":"gemini","upstream_model":"REPLACE_WITH_GEMINI_MODEL","priority":20,"token_limit_parameter":"max_tokens","response_formats":["text","json_schema"]}]'
```

Use model capability flags where deployment support differs. [Gemini OpenAI compatibility](https://ai.google.dev/gemini-api/docs/openai)

For `fastest`, the gateway uses shared latency observations, with optional `baseline_latency_ms` and `baseline_first_token_ms` for cold starts. `best_quality` ranks optional `quality_score` values from 0 to 100. These scores are operator assumptions. Use `interchangeable_token_limits: false` for deployments whose native limit counts reasoning tokens differently. Change a team's policy through the control plane and send `model: "auto"` to use it.

Keep `PROVIDER_ROUTES=[]` for infrastructure-only bring-up. Health endpoints and admin and evaluator provisioning work without generation credentials. A route requires its provider's credential at startup when enabled. With an empty route list chat returns HTTP 503 after authentication.

### Start the stack

```sh
docker compose up -d --wait db redis
docker compose run --build --rm migrate
docker compose up -d --wait --build gateway control trace-worker
curl.exe http://127.0.0.1:8000/readyz
curl.exe http://127.0.0.1:8001/readyz
```

Use `curl` in place of `curl.exe` on Linux. The gateway on port 8000 handles chat requests. The control plane on port 8001 manages teams and keys and exposes usage, traces and metrics. PostgreSQL and Redis are published on loopback ports 55432 and 56379. The trace worker has no published port. It persists traces and recovers expired accounting reservations. Keep evaluator hooks on an isolated network.

After editing provider settings for the Docker gateway, apply them with `docker compose up -d --wait gateway`.

### Run the Python services with hot reload

Run the database and Redis with Compose and apply `uv run --locked alembic upgrade head` from the repo root. If the app containers are already running, use `docker compose stop gateway control` to release ports 8000 and 8001. Start one Python service per terminal.

```sh
uv run --locked uvicorn tomato.gateway.app:create_app --factory --port 8000 --reload --no-access-log
uv run --locked uvicorn tomato.control.app:create_app --factory --port 8001 --reload --no-access-log
```

Run `uv run --locked python -m tomato.observability.worker` in another terminal when developing the worker directly. Otherwise, keep the Compose worker running.

### Create a team and test chat

The control plane's Swagger UI is at [localhost:8001/docs](http://127.0.0.1:8001/docs). With both services running, issue a team key from PowerShell in the repo root.

```powershell
$adminToken = uv run --locked python -c "from dotenv import dotenv_values; print(dotenv_values('.env')['ADMIN_TOKEN'])"
$admin = @{ Authorization = "Bearer $adminToken" }
$team = Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8001/admin/teams -Headers $admin -ContentType application/json -Body '{"name":"Local smoke"}'
$key = Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8001/admin/teams/$($team.id)/keys" -Headers $admin -ContentType application/json -Body '{"name":"Smoke key"}'
$env:TOMATO_TEAM_API_KEY = $key.api_key
```

In Bash, export `ADMIN_TOKEN` from your `.env` and run the same two calls.

```sh
team=$(curl -fsS -X POST http://127.0.0.1:8001/admin/teams -H "Authorization: Bearer $ADMIN_TOKEN" -H 'Content-Type: application/json' -d '{"name":"Local smoke"}' | uv run --locked python -c 'import json,sys; print(json.load(sys.stdin)["id"])')
export TOMATO_TEAM_API_KEY=$(curl -fsS -X POST "http://127.0.0.1:8001/admin/teams/$team/keys" -H "Authorization: Bearer $ADMIN_TOKEN" -H 'Content-Type: application/json' -d '{"name":"Smoke key"}' | uv run --locked python -c 'import json,sys; print(json.load(sys.stdin)["api_key"])')
```

The control plane stores the team and key digest in PostgreSQL. The shell variable holds the full key for reuse in that session. Run the Azure smoke checks in the same terminal. Each command sends one logical request with a synthetic prompt and a 64-token output limit. A failure can produce additional upstream attempts within the configured limits.

```sh
uv run --locked python -m scripts.smoke --model primary --token-parameter max_completion_tokens
uv run --locked python -m scripts.smoke --model primary --stream --token-parameter max_completion_tokens
```

For the Gemini example route, use `--model gemini` and the default token-limit parameter.

For isolated evaluator testing, set `ENABLE_EVAL_HOOKS=true` in `.env` and recreate the gateway with `docker compose up -d --wait gateway`. `POST /api/eval/team` accepts no body and returns exactly `{"api_key":"..."}`. Use `--create-team` with the smoke script to create and use an evaluator key in one command. Every invocation with that flag creates a team.

With evaluator hooks enabled and both providers configured, test request-local Azure failure in PowerShell. The requested `primary` alias should be your Azure route. The successful response's `X-Tomato-Provider` header should be `gemini`.

```powershell
$headers = @{ Authorization = "Bearer $env:TOMATO_TEAM_API_KEY"; "X-Tomato-Chaos" = "fail-provider=azure_openai" }
$body = @{ model = "primary"; messages = @(@{ role = "user"; content = "Reply with OK." }); max_completion_tokens = 64 } | ConvertTo-Json -Depth 4
$response = Invoke-WebRequest -Method Post -Uri http://127.0.0.1:8000/v1/chat/completions -Headers $headers -ContentType "application/json" -Body $body
$response.Headers["X-Tomato-Provider"]
```

### Verify

See the [Phase 2 report](docs/reports/PHASE_2_REPORT.md#verification) for accounting, real Redis and PostgreSQL, and provider verification results.

```sh
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked python -m pytest -ra
docker compose config --quiet
```

For migration and database API tests, create a dedicated test database once. If it already exists, reuse it when empty. The test suite exercises upgrade, downgrade, re-upgrade and metadata drift checks and tears down the test tables afterward.

```sh
docker compose exec -T db createdb -U tomato tomato_test
```

```powershell
$env:TOMATO_TEST_DATABASE_URL = "postgresql+asyncpg://tomato:REPLACE_WITH_LOCAL_PASSWORD@127.0.0.1:55432/tomato_test"
$env:TOMATO_TEST_REDIS_URL = "redis://127.0.0.1:56379/0"
uv run --locked python -m pytest -ra -m "not live"
```

```sh
export TOMATO_TEST_DATABASE_URL=postgresql+asyncpg://tomato:REPLACE_WITH_LOCAL_PASSWORD@127.0.0.1:55432/tomato_test
export TOMATO_TEST_REDIS_URL=redis://127.0.0.1:56379/0
uv run --locked python -m pytest -ra -m 'not live'
```

Replace `REPLACE_WITH_LOCAL_PASSWORD` with your local `POSTGRES_PASSWORD`. When changing that password for an existing volume, use a URL-safe value and update the PostgreSQL role through the password prompt with `docker compose exec db psql -U tomato -d tomato -c '\password tomato'`. Update `.env` and any host or test database URLs, then restart the app services with the updated settings. The database tests skip when no dedicated URL is set. CI supplies PostgreSQL with pgvector and Redis and skips paid calls.

For paid live verification, configure Azure and Gemini and enable evaluator hooks on an isolated loopback gateway. Set `MAX_PROVIDER_ATTEMPTS=1` and `MAX_TOTAL_ATTEMPTS=1` before starting that gateway to keep one billable attempt per logical request. The suite checks text, SSE usage, tool calls, continuation, streamed tool arguments, automatic routing, and both directions of chaos fallback. It uses synthetic prompts and a 128-token output limit. Set `TOMATO_TEAM_API_KEY` to reuse a key or let the suite provision evaluator teams.

```powershell
$env:TOMATO_RUN_LIVE = "1"
uv run --locked python -m pytest -ra -m live
Remove-Item Env:TOMATO_RUN_LIVE
```

```sh
TOMATO_RUN_LIVE=1 uv run --locked python -m pytest -ra -m live
```

After running with the team key issued in the PowerShell example, inspect the ledger summary:

```powershell
$usage = Invoke-RestMethod -Headers $admin -Uri "http://127.0.0.1:8001/admin/teams/$($team.id)/usage"
$usage.attempts | Select-Object provider,state,prompt_tokens,completion_tokens,total_tokens,charge_inr
```

Confirmed token usage uses provider counts. Unconfirmed attempts keep a separate hold until reconciled. Missing actual values appear as null. See the [accounting API contracts](docs/API_CONTRACTS.md#control-plane) for balance, reconciliation, trace and metrics endpoints.

Stop the containers with `docker compose down`. The local Compose volumes retain data.
