# Tomato AI Platform

[Platform Copilot setup](docs/PLATFORM_MCP.md#platform-copilot) · [Read-only MCP tools and deployment guide](docs/PLATFORM_MCP.md)

Tomato is an internal multi-provider LLM gateway designed for 40 product teams. It provides an OpenAI-compatible chat endpoint, a control plane and admin console, and a customer-facing refund demo that uses the gateway for every model call.

[Architecture](ARCHITECTURE.md) · [API contracts](docs/API_CONTRACTS.md) · [Data model](docs/DATA_MODEL.md) · [ADRs](docs/adr/) · [Implementation plan](docs/IMPLEMENTATION_PLAN.md) · [Acceptance criteria](docs/ACCEPTANCE_CRITERIA.md) · [AI usage log](docs/AI_USAGE_LOG.md)

Phase reports are available for [Phase 0](docs/reports/PHASE_0_REPORT.md), [Phase 1](docs/reports/PHASE_1_REPORT.md), [Phase 2](docs/reports/PHASE_2_REPORT.md), [Phase 3](docs/reports/PHASE_3_REPORT.md), [Phase 4](docs/reports/PHASE_4_REPORT.md), [Phase 5A](docs/reports/PHASE_5A_REPORT.md), [Phase 5B](docs/reports/PHASE_5B_REPORT.md) and [Phase 6A](docs/reports/PHASE_6A_REPORT.md).

**Live deployment:** [https://34.93.135.170/](https://34.93.135.170/) — use **Explore live demo** for restricted judge access. No admin credential is published.

## Submission quick start

- **Judge:** open [the live console](https://34.93.135.170/) in incognito and select **Explore live demo**. It is a read-only, 30-minute scoped session; no shared password or admin token is required. Select Refund Intelligence to inspect existing prompts, datasets and evaluations. Use MCP Explorer and Copilot for read-only analytics.
- **Customer:** open [the refund demo](https://34.93.135.170/refund), choose Asha or Kabir, select an order and chat. Confirm or decline explicitly; every payment is simulated and orders are isolated per demo session.
- **Automated evaluator:** use the public provider discovery and team provisioning endpoints below; the returned key authenticates gateway requests independently of the judge session.
- **Local developer:** follow [Local setup](#local-setup), using the checked-in [environment template](.env.example). An operator signs in with their locally generated admin token.

[Final production verification (26 Dec)](docs/reports/FINAL_PRODUCTION_VERIFICATION.md) · [Submission compliance audit](docs/reports/SUBMISSION_COMPLIANCE_AUDIT.md) · [Deployment/rollback runbook](docs/DEPLOYMENT.md) · [Judge access](docs/JUDGE_ACCESS.md)

## Feature status

| Feature | Implementation and evidence | Limitations / remaining verification |
| --- | --- | --- |
| M1 Gateway and provider interoperability | OpenAI-compatible JSON, SSE and tool replay; [live Azure OpenAI and Gemini](docs/reports/PHASE_1_REPORT.md#verification); final public evaluator generation and SSE passed. | Optional direct OpenAI adapter tested with mocks; not an enabled production provider. |
| M2 Routing, fallback and breaker | Three policies, bounded retry, pre-commit fallback, Redis breaker, request-local chaos; final public evaluator fallback passed. | No cross-provider fallback after stream commitment. |
| Provider rate limiting | Distributed RPM and estimated TPM shared across gateway replicas, route aliases and Azure embeddings; [16/16 live RPM/fallback/accounting checks](docs/reports/FINAL_PRODUCTION_VERIFICATION.md#1-distributed-provider-quota-1616). | TPM and cross-replica concurrency verified offline; upstream capacity can change. |
| M3 Budgets and rate limits | Key RPM, token and INR budgets, durable settlement and reconciliation; [Phase 2 evidence](docs/reports/PHASE_2_REPORT.md#verification), live quota-denied requests incurred zero reservations. | Final public evaluator trace/ledger inspection pending; unresolved historical usage requires authoritative reconciliation. |
| M4 Semantic cache | Tenant-scoped exact-first pgvector cache, TTL, calibrated 0.80 threshold, anchor checks, embedding costs and hit-rate metrics. [Production miss/semantic/exact evidence](docs/reports/PRODUCTION_VERIFICATION.md#cache-and-guardrails). | Conservative eligibility prioritizes correctness over recall. No multi-turn semantic caching. |
| M5 Guardrails | Nested PII redaction including supported Hindi formats, blocked topics, bounded schema validation and one repair. Final blocked-topic check passed. | Pattern coverage and schema subset are bounded; not general-purpose content safety or PII detection. |
| M6 Prompt registry and evaluations | Immutable team-scoped prompts/datasets, promotion, background evaluation, model/version comparisons; [Phase 4 live results](docs/reports/PHASE_4_REPORT.md#turn-2-live-evaluation). | Production 64-cell run has 46 scored cells; failures remain visible. |
| M7 Observability | Async request/attempt traces, latency, errors, cache and ledger-derived spend with team filters. Operator desktop walkthrough passed. | Traces are best effort; durable accounting is independent. |
| M8 Refund agent | LangChain direct-return tools, gateway-only model access, deterministic eligibility and amount, isolation and explicit confirm/decline. Operator verified final production walkthrough. | Mock payments and escalation; probabilistic model interpretation. |
| G1 Admin UI | React, TypeScript, Tailwind and shadcn/ui console supports team/key management, prompts, datasets, evaluations and restricted judge access. | **Known mobile drawer defect:** backdrop opens without sidebar; fix and final mobile recheck pending. |
| G2 Load test | GCP final paired comparison: 4,000/4,000 sustained streams across 20 trials; 50 closed-loop and 52–55 staggered peak open streams. [Results](#streaming-load-test) | **Under-50 ms p95 target remains unmet.** |
| G3 Shadow traffic | Not implemented. | Optional future work. |

Read-only MCP analytics, Platform Copilot and Hindi PII detection are implemented. A/B routing is not implemented. The public evaluator smoke passed **6/6** checks with both live providers and the one-field provisioning response contract. See [final production evidence and remaining gates](docs/reports/FINAL_PRODUCTION_VERIFICATION.md).

## Streaming load test

Two isolated Docker Desktop trials completed 400/400 mock-backed gateway requests and each peaked at
50 simultaneous open SSE streams. Correlated gateway and mock timing gave **3,641 ms and 4,014 ms p95
gateway-added latency** through DONE, with provider time excluded. The competition target of p95 under
50 ms remains unmet. On GCP (2 vCPU), closed-loop trials measured 2,185 / 2,154 / 2,243 ms, and staggered 120 ms arrivals measured 131 / 753 / 173 ms. Each trial reused one team and key and verified durable accounting and asynchronous
trace delivery. [Methodology and earlier results](docs/benchmarks/GATEWAY_LOAD_TEST.md)

The final matched GCP comparison of the baseline and integrated four-second
keepalive candidate completed **4,000/4,000 sustained streams**, plus 1,000
gateway warm-up requests. All normal requests reconciled with confirmed ledger
attempts and traces. Median trial gateway-added DONE p95 improved from
2,686.393 to 2,514.846 ms (closed loop, 6.4%) and 302.193 to 122.244 ms
(staggered, 59.5%). **The under-50 ms target remains unmet.** These are
isolated mock-provider measurements, not public/live latency measurements.
[Final paired results](docs/reports/GATEWAY_INTEGRATION_REPORT.md#final-paired-gcp-comparison-26-december-2026)

```powershell
docker compose --env-file benchmarks/compose.env -f compose.benchmark.yaml build gateway
docker compose --env-file benchmarks/compose.env -f compose.benchmark.yaml up -d --no-build --wait --wait-timeout 180
docker compose --env-file benchmarks/compose.env -f compose.benchmark.yaml run --no-deps --rm -T driver python /app/scripts/benchmark_gateway.py --trials 3 --sustained 200 --resilience > gateway-closed-loop.json
docker compose --env-file benchmarks/compose.env -f compose.benchmark.yaml down --volumes
docker compose --env-file benchmarks/compose.env -f compose.benchmark.yaml up -d --no-build --wait --wait-timeout 180
docker compose --env-file benchmarks/compose.env -f compose.benchmark.yaml run --no-deps --rm -T driver python /app/scripts/benchmark_gateway.py --trials 3 --sustained-only --arrival-pattern staggered --arrival-interval-ms 120 > gateway-staggered.json
docker compose --env-file benchmarks/compose.env -f compose.benchmark.yaml down --volumes
```

Use separate benchmark volumes and never load production credentials. The documented final GCP comparison used the isolated benchmark CLI and fixed 120 ms staggered arrivals; the final 20 trials are linked above. Do not treat these mock-provider figures as public production latency.

## Evaluator API and demo access

**Judge sign-in** — Open the deployed console in an incognito tab and choose **Explore live demo**.
No administrator credential is required. The operator must first [configure public demo teams](docs/JUDGE_ACCESS.md).
Inspect the last 30 days of traffic, prompt versions, datasets and evaluation comparisons.
MCP Explorer and Platform Copilot use only active allowlisted demo teams. Switch between combined and individual team views on the dashboard. Try “Compare provider costs over the last seven days.”
The separate refund demo opens from the sidebar. Automated tests use the endpoints below independently.

| Contract | Behavior |
| --- | --- |
| `POST /v1/chat/completions` | Send `Authorization: Bearer <key>` with a team API key. Unknown requested model names, including `auto`, use the team's routing policy. |
| `POST /api/eval/team` | The body is optional. Returns exactly `{"api_key":"<generated-key>"}`. |
| `GET /api/eval/providers` | Returns exactly `{"providers":[...]}` with sorted, enabled generation provider IDs. |
| `X-Tomato-Chaos: fail-provider=<name>` | Excludes that provider for one request when evaluator hooks are enabled. |

`ENABLE_EVAL_HOOKS=true` enables the unauthenticated evaluator hooks. Expose provisioning on the evaluator ingress. Production also requires `EVAL_PROVISIONING_ENABLED=true` for team creation. The operator enabled bounded provisioning and verified it on 26 December 2026. Verify the effective provisioning limits and aggregate budget before opening access on any other deployment. Keep the hooks disabled on a public demo gateway unless the deployment can bound evaluator access and aggregate paid usage. [Evaluator contracts](docs/API_CONTRACTS.md#mandatory-evaluator-contracts)

The local customer demo is at `/refund`. When `REFUND_DEMO_ENABLED=true`, select Asha or Kabir to create fresh synthetic orders and a temporary customer session. Review the amount and use the separate confirmation or decline control. Only the operator sign-in grants administrative access. [Customer demo verification](docs/reports/PHASE_5B_REPORT.md)

## Registered prompts

Registered prompts use `POST /v1/prompts/{prompt_identifier}/run` and the same team bearer key. The request selects `"production"` or an immutable integer version and supplies scalar variables. Use the control plane for preview, promotion, rollback and dataset snapshots. [Registered prompt contract](docs/API_CONTRACTS.md#registered-prompt-invocation) · [PowerShell walkthrough](docs/reports/PHASE_4_REPORT.md#powershell-verification)

### Live refund classification comparison

| Model | v1 correct | v2 correct | v1 → v2 mean latency | v1 → v2 confirmed INR |
| --- | ---: | ---: | ---: | ---: |
| Azure OpenAI (`primary`) | 16/16 | 15/16 | 1,243 → 847 ms | 0.542725 → 0.683400 |
| Gemini (`gemini`) | 13/16 | 11/16 | 1,027 → 1,064 ms | 0.0581315 → 0.1156085 |

In the earlier Phase 4 live fixture, all 64 requests completed with verified traces and INR 1.399865 in confirmed charges. The later production labelled run was distinct: 64 terminal cells, 46 scored, with failures retained in the comparison. Retain v1 for this dataset. v2 fell from 29/32 to 26/32 correct across the two models, a 9.375 percentage-point regression, and cost more on both. [Phase 4 live results](docs/reports/PHASE_4_REPORT.md#turn-2-live-evaluation)

## Local setup

The evaluation worker uses the existing PostgreSQL and Redis services and a separate private `EVALUATION_TOKEN`. It calls only the gateway. The default verification script is free, and both paid modes require explicit authorization. [Phase 4 evaluation startup and PowerShell commands](docs/reports/PHASE_4_REPORT.md#turn-2-powershell-startup-and-verification)

Install Docker with the Compose v2 plugin and uv 0.12.5. The project pins Python 3.13.15. Use PowerShell 7 for the Windows examples. From the repository root, run these commands in either PowerShell or Bash.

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

#### Azure embeddings and semantic cache

The cache is disabled by default. To enable it, configure the Azure v1 endpoint and API key, set `AZURE_OPENAI_EMBEDDING_DEPLOYMENT_NAME` to your existing deployment's name, and set `SEMANTIC_CACHE_ENABLED=true`. The gateway sends `AZURE_OPENAI_EMBEDDING_DIMENSIONS` explicitly, with a default of 1536, and checks the returned vector length. Configure the actual embedding input price with `EMBEDDING_INPUT_PER_MILLION` and `EMBEDDING_PRICE_CURRENCY`. USD pricing uses `USD_TO_INR`. [Azure embeddings API](https://learn.microsoft.com/en-us/rest/api/microsoft-foundry/azureopenai/embeddings)

Azure embedding defaults are 5 seconds for connection setup, 5 seconds for a read, and 8 seconds for the entire operation within the gateway deadline. Set `EMBEDDING_CONNECT_TIMEOUT_SECONDS`, `EMBEDDING_READ_TIMEOUT_SECONDS` and `EMBEDDING_DEADLINE_SECONDS` to override them. If your `.env` explicitly sets the earlier 1/2/3-second values, update or remove those entries and restart the gateway. An embedding failure bypasses the cache and lets normal generation admission proceed.

The default TTL is one hour. The default minimum cosine similarity is 0.80, calibrated for Azure OpenAI text-embedding-3-large at 1536 dimensions. Explicit `CACHE_SIMILARITY_THRESHOLD` settings take precedence. Recalibrate when changing the embedding deployment or dimensions. Supported single-turn definitions, explanations and stable factual questions can reuse answers across known phrase variations. A semantic hit requires matching intent and ordered content anchors. Use `X-Tomato-Cache: bypass` on a chat request to test cold generation. Schema-protected output, tool calls, detected PII and request-scoped chaos bypass caching. See the [Phase 3 report](docs/reports/PHASE_3_REPORT.md) for eligibility, accounting and PowerShell checks.

### Start the stack

```sh
docker compose up -d --wait db redis
docker compose build gateway
docker compose run --rm migrate
docker compose up -d --wait --no-build trace-worker
docker compose up -d --wait --no-build gateway control
curl.exe http://127.0.0.1:8000/readyz
curl.exe http://127.0.0.1:8001/readyz
```

Use `curl` in place of `curl.exe` on Linux. The gateway on port 8000 handles chat requests. The control plane on port 8001 manages teams and keys and exposes usage, traces and metrics. PostgreSQL and Redis are published on loopback ports 55432 and 56379. The trace worker has no published port. It persists traces and recovers expired accounting reservations. Keep evaluator hooks on an isolated network.

After editing provider settings for the Docker gateway, apply them with `docker compose up -d --wait gateway`.

For setup or deployment after a trace contract change, build the shared image from the same revision as the gateway and recreate the trace worker before starting or updating the producer. A healthy worker from an older image can reject the new events.

```sh
docker compose build trace-worker
docker compose up -d --no-deps --no-build --wait trace-worker
docker compose up -d --no-build --wait gateway control
```

For a gateway and control plane running in PowerShell, run only the first two Compose commands and restart the local Python services from the same revision. [Trace rejection diagnostics and hybrid worker setup](docs/reports/PHASE_4_REPORT.md#trace-worker-deployment-and-diagnostics)

### Run the Python services with hot reload

Run the database and Redis with Compose and apply `uv run --locked alembic upgrade head` from the repo root. If the app containers are already running, use `docker compose stop gateway control` to release ports 8000 and 8001. Start one Python service per terminal.

```sh
uv run --locked uvicorn tomato.gateway.app:create_app --factory --port 8000 --reload --no-access-log
uv run --locked uvicorn tomato.control.app:create_app --factory --port 8001 --reload --no-access-log
```

Run `uv run --locked python -m tomato.observability.worker` in another terminal when developing the worker directly. Otherwise, keep the Compose worker running.

### Run the applications behind one origin

For a GCE deployment, use the [production runbook](docs/DEPLOYMENT.md). It includes initial provisioning through the private control plane, IP-address HTTPS, evaluator and demo guardrails, backups and rollback. The production environment starts with public hooks and temporary sessions disabled.

For a local release preview with a provisioned refund key, configure the database, gateway and control credentials, a distinct `EVALUATION_TOKEN`, and the refund settings. The release override uses Compose `!reset` and was verified with Compose 2.40.3. When switching an existing local project to the release topology, run `docker compose -p tomato-release down` to remove its old network and keep the named volumes. Use the same project name for the release commands.

```sh
docker compose -p tomato-release -f compose.yaml -f deploy/compose.release.yaml build gateway edge
docker compose -p tomato-release -f compose.yaml -f deploy/compose.release.yaml run --rm migrate
docker compose -p tomato-release -f compose.yaml -f deploy/compose.release.yaml up -d --wait --no-build
```

Open the customer app at `http://127.0.0.1:8088/refund` or the operator console at `http://127.0.0.1:8088/admin`. The release override publishes only the loopback edge. It forwards browser API calls and streams gateway SSE on the same origin. [Phase 6B.1 verification and deployment status](docs/reports/PHASE_6B_REPORT.md)

For frontend development with a running backend, use Node 22.12+ or 24 and run `npm ci` and `npm run dev` under `frontend/`. Use `npm run build`, `npx playwright install chromium` and `npm test` for the browser suite. [Frontend setup](frontend/README.md)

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

The control plane stores the team and key digest in PostgreSQL. The shell variable holds the full key for reuse in that session. Run the Azure smoke checks in the same terminal. **These commands can incur charges.** Each sends one logical request with a synthetic prompt and a 64-token output limit. A failure can produce additional upstream attempts within the configured limits.

```sh
uv run --locked python -m scripts.smoke --model primary --token-parameter max_completion_tokens
uv run --locked python -m scripts.smoke --model primary --stream --token-parameter max_completion_tokens
```

For the Gemini example route, use `--model gemini` and the default token-limit parameter.

For isolated evaluator testing, set `ENABLE_EVAL_HOOKS=true` in `.env` and recreate the gateway with `docker compose up -d --wait gateway`. `POST /api/eval/team` accepts no body and returns exactly `{"api_key":"..."}`. Use `--create-team` with the smoke script to create and use an evaluator key in one command. Every invocation with that flag creates a team.

With evaluator hooks enabled and both providers configured, test request-local Azure failure in PowerShell. **The fallback generation can incur a charge.** The requested `primary` alias should be your Azure route. The successful response's `X-Tomato-Provider` header should be `gemini`.

```powershell
$headers = @{ Authorization = "Bearer $env:TOMATO_TEAM_API_KEY"; "X-Tomato-Chaos" = "fail-provider=azure_openai" }
$body = @{ model = "primary"; messages = @(@{ role = "user"; content = "Reply with OK." }); max_completion_tokens = 64 } | ConvertTo-Json -Depth 4
$response = Invoke-WebRequest -Method Post -Uri http://127.0.0.1:8000/v1/chat/completions -Headers $headers -ContentType "application/json" -Body $body
$response.Headers["X-Tomato-Provider"]
```

### Verify

Use the [Phase 3 PowerShell runbook](docs/reports/PHASE_3_REPORT.md#windows-powershell-runbook) for cache, guardrail, structured-output, accounting and trace checks. It includes setup and cleanup for a disposable PostgreSQL test database and separate Redis container. Set both test URLs using that setup to exercise the full integration suite.

```sh
uv lock --check
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked python -m pytest -ra -m "not live"
docker compose config --quiet
```

To change the password for an existing PostgreSQL volume, choose a URL-safe value and update the role through the password prompt with `docker compose exec db psql -U tomato -d tomato -c '\password tomato'`. Update the ignored `.env` and any test database URL, then restart the affected services.

The Phase 3 runbook also documents the optional Azure embedding check with mocked generation. The [Phase 2 report](docs/reports/PHASE_2_REPORT.md#verification) contains the prior live generation and accounting evidence.

Stop the containers with `docker compose down`. The local Compose volumes retain data.

See the [conversational agent refactor report](docs/reports/CONVERSATIONAL_AGENTS_REPORT.md) for the shared LangChain gateway adapter, regression evidence and verification steps.
