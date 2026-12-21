# Tomato AI Platform

Tomato gives product teams one OpenAI-compatible chat endpoint and a separate API for managing teams, keys and policies. Phase 0 provides PostgreSQL-backed authentication, deterministic model selection, OpenAI/Azure OpenAI and Gemini adapters, basic SSE, and opt-in evaluator provisioning.

See the [Phase 0 implementation report](docs/reports/PHASE_0_REPORT.md), [requirements](docs/REQUIREMENTS.md), [architecture](docs/ARCHITECTURE.md), [API contracts](docs/API_CONTRACTS.md), [data model](docs/DATA_MODEL.md), [implementation plan](docs/IMPLEMENTATION_PLAN.md), and [acceptance criteria](docs/ACCEPTANCE_CRITERIA.md).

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

If your `.env` already defines `AZURE_OPENAI_API_KEY`, add the gateway key alias below that entry. Set the chat base URL to your `AZURE_OPENAI_ENDPOINT` with `/openai/v1/` appended. Use the value of `AZURE_OPENAI_DEPLOYMENT_NAME` as `upstream_model`. Keep one `PROVIDER_ROUTES` assignment and add other routes to the same JSON array if needed.

```dotenv
AZURE_OPENAI_CHAT_API_KEY=${AZURE_OPENAI_API_KEY}
AZURE_OPENAI_CHAT_BASE_URL=https://YOUR-RESOURCE.openai.azure.com/openai/v1/
PROVIDER_ROUTES='[{"provider":"azure_openai","alias":"primary","upstream_model":"REPLACE_WITH_AZURE_DEPLOYMENT_NAME","priority":10,"price_currency":"USD","input_per_million":"0","output_per_million":"0"}]'
```

The v1 endpoint handles API versioning. The embedding deployment is reserved for the later semantic-cache phase. The zero prices above are placeholders for route metadata. [Azure OpenAI v1 endpoint documentation](https://learn.microsoft.com/en-us/azure/foundry/openai/api-version-lifecycle)

#### Direct OpenAI and Gemini

For OpenAI and Gemini, set `OPENAI_CHAT_API_KEY` and `GEMINI_CHAT_API_KEY`. Set `PROVIDER_ROUTES` to a single-line JSON array. Replace the model names and example prices with your actual account values. Pricing and exchange rates are metadata in Phase 0.

```dotenv
PROVIDER_ROUTES='[{"provider":"openai","alias":"primary","upstream_model":"REPLACE_WITH_OPENAI_MODEL","priority":10,"price_currency":"USD","input_per_million":"0.10","output_per_million":"0.40","token_limit_parameter":"max_completion_tokens","response_formats":["text","json_object","json_schema"]},{"provider":"gemini","alias":"gemini","upstream_model":"REPLACE_WITH_GEMINI_MODEL","priority":20,"price_currency":"USD","input_per_million":"0.10","output_per_million":"0.40","token_limit_parameter":"max_tokens","response_formats":["text","json_schema"]}]'
```

Use model capability flags where deployment support differs. [Gemini OpenAI compatibility](https://ai.google.dev/gemini-api/docs/openai)

Keep `PROVIDER_ROUTES=[]` for infrastructure-only bring-up. Health endpoints and admin and evaluator provisioning work without generation credentials. A route requires its provider's credential at startup when enabled. With an empty route list chat returns HTTP 503 after authentication.

### Start the stack

```sh
docker compose up -d --wait db redis
docker compose run --build --rm migrate
docker compose up -d --wait --build gateway control
curl.exe http://127.0.0.1:8000/readyz
curl.exe http://127.0.0.1:8001/readyz
```

Use `curl` in place of `curl.exe` on Linux. The gateway on port 8000 handles chat requests. The control plane on port 8001 manages teams and keys. PostgreSQL and Redis are published on loopback ports 55432 and 56379. Docker Compose runs both Python services and its own Redis container. Keep evaluator hooks and all Phase 0 services off the public internet until enforcement and abuse safeguards are in place.

After editing provider settings for the Docker gateway, apply them with `docker compose up -d --wait gateway`.

### Run the Python services with hot reload

Run the database and Redis with Compose and apply `uv run --locked alembic upgrade head` from the repo root. If the app containers are already running, use `docker compose stop gateway control` to release ports 8000 and 8001. Start one Python service per terminal.

```sh
uv run --locked uvicorn tomato.gateway.app:create_app --factory --port 8000 --reload --no-access-log
uv run --locked uvicorn tomato.control.app:create_app --factory --port 8001 --reload --no-access-log
```

### Use Redis from WSL2

For Gateway and Control running directly from Windows, start Redis in your WSL2 distro when needed and set `REDIS_URL=redis://127.0.0.1:6379/0` in `.env` if WSL forwards your Redis port to Windows localhost. Adjust the URL if your Redis uses a different port or requires credentials. Start only the Compose database and follow the hot-reload commands above.

```powershell
docker compose up -d --wait db
uv run --locked alembic upgrade head
```

If both app containers can reach your WSL Redis through Docker Desktop's host bridge, set `TOMATO_CONTAINER_REDIS_URL` in `.env` to the reachable address, for example `redis://host.docker.internal:6379/0`. Start the database and apply migrations first, then start the apps with `docker compose up -d --wait --build --no-deps gateway control`. Ready checks will stay unavailable until the configured Redis responds.

### Inspect PostgreSQL in DataGrip

Create a PostgreSQL data source for `127.0.0.1:55432` with database `tomato`, user `tomato`, and the value of `POSTGRES_PASSWORD` from `.env`. Test the connection and expand the `public` schema to see `teams`, `api_keys`, and `alembic_version`.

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

The control plane stores the team and the key digest in PostgreSQL. The shell variable holds the full key for reuse in that PowerShell session. Run the Azure smoke checks in the same terminal. Each command makes one billable gateway request with a synthetic prompt and a 64-token output limit.

```sh
uv run --locked python -m scripts.smoke --model primary --token-parameter max_completion_tokens
uv run --locked python -m scripts.smoke --model primary --stream --token-parameter max_completion_tokens
```

For the Gemini example route, use `--model gemini` and the default token-limit parameter.

For isolated evaluator testing, set `ENABLE_EVAL_HOOKS=true` in `.env` and recreate the gateway with `docker compose up -d --wait gateway`. `POST /api/eval/team` accepts no body and returns exactly `{"api_key":"..."}`. Use `--create-team` with the smoke script to create and use an evaluator key in one command. Every invocation with that flag creates a team.

### Verify

The latest local run passed **56 deterministic tests**. Live Azure OpenAI checks verified non-streaming completions and SSE through the gateway, including `finish_reason: stop` and the final `[DONE]` event. Direct OpenAI and Gemini still need live checks.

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

To opt in to paid live verification, configure actual provider credentials and start the gateway with the same routes as your local `.env`. Supply `TOMATO_TEAM_API_KEY` or enable local evaluator hooks. The tests submit a small non-streaming request and, when supported, a small streaming request to one configured alias per provider. Disabled providers are reported as skipped.

```powershell
$env:TOMATO_RUN_LIVE = "1"
uv run --locked python -m pytest -ra -m live
Remove-Item Env:TOMATO_RUN_LIVE
```

```sh
TOMATO_RUN_LIVE=1 uv run --locked python -m pytest -ra -m live
```

Stop the containers with `docker compose down`. The local Compose volumes retain data.
