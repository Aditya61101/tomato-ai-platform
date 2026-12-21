# Phase 0 implementation report

The Phase 0 foundation is implemented and verified locally on Python 3.13.15. The latest deterministic run passed 56 tests. Azure OpenAI completions and streaming were verified through the gateway. Live verification for direct OpenAI and Gemini remains open.

## What shipped

| Area | Implementation |
| --- | --- |
| Gateway | Async FastAPI service with OpenAI-compatible `POST /v1/chat/completions`, team bearer authentication, correlation IDs, non-streaming responses, and SSE. Configured aliases select upstream models or deployments. Unknown aliases and `auto` use the enabled route with the lowest priority value, then alias order. |
| Provider transport | Shared async HTTPX transport for Azure OpenAI v1, direct OpenAI, and Gemini. Provider clients are pooled by provider and closed on shutdown. Errors are normalized and usage is preserved as reported. The official OpenAI SDK exercises the public gateway contract in tests and the smoke script. |
| Streaming and privacy | The first valid upstream chunk is obtained before committing HTTP 200. Upstream failure during streaming produces a sanitized error event and closes the stream. A successful stream ends with `[DONE]`. Common email, Indian phone, Aadhaar-like and PAN-like patterns are masked in message text and refusals. |
| Control plane | Separate administrator-authenticated FastAPI service that creates, lists and updates teams and keys. It stores routing, budget, topic and RPM configuration. The gateway reads PostgreSQL directly for authentication, so the control API is outside the chat request path. |
| Evaluator | Optional `POST /api/eval/team` creates one team and one key atomically and returns only `api_key`. `GET /api/eval/providers` returns enabled provider identifiers. Both routes are disabled by default. |
| Infrastructure | Locked uv dependencies, a shared non-root service image, loopback-only Compose bindings, PostgreSQL and Redis volumes, explicit Alembic migrations, service health checks, and a GitHub Actions workflow for credential-free verification. |

The gateway uses HTTPX for upstream calls so it can check HTTP status before starting SSE, enforce an upstream deadline, and distinguish a completed stream from a truncated one. Azure configuration takes a deployment name. Direct OpenAI remains available as an alternative for the same provider family. The interpreter patch version is pinned across the project, Docker, and CI setup as requested.

## Schema and code map

Alembic revision [`0001_foundation`](../../migrations/versions/0001_foundation.py) enables pgvector and creates `teams` and `api_keys`. Teams store status, routing policy, exact-decimal INR and integer token budget fields, and blocked topics. Keys have an indexed team foreign key, a unique HMAC-SHA256 digest, a display prefix, status, RPM and optional expiry. Key secrets are generated at issuance and the API returns plaintext once. Alembic tracks the applied revision in `alembic_version`.

| Files | Responsibility |
| --- | --- |
| [`tomato/gateway/`](../../tomato/gateway/) | Chat and evaluator routes, provider capability checks, transport, SSE and text redaction. |
| [`tomato/control/app.py`](../../tomato/control/app.py) | Administrative team and key operations. |
| [`tomato/contracts/`](../../tomato/contracts/), [`tomato/db/`](../../tomato/db/), [`tomato/runtime.py`](../../tomato/runtime.py) | Request and response types, models, key generation and authentication, shared resource lifecycle and health endpoints. |
| [`pyproject.toml`](../../pyproject.toml), [`uv.lock`](../../uv.lock), [`Dockerfile`](../../Dockerfile), [`compose.yaml`](../../compose.yaml), [`.env.example`](../../.env.example) | Interpreter, dependency, image and local configuration. |
| [`tests/`](../../tests/), [`scripts/smoke.py`](../../scripts/smoke.py), [`ci.yml`](../../.github/workflows/ci.yml) | Deterministic tests, opt-in live coverage, gateway smoke script and CI. |
| [`AGENTS.md`](../../AGENTS.md), [engineering specifications](../REQUIREMENTS.md), [`README.md`](../../README.md) | Engineering constraints, requirements, service boundaries, data model, API contracts, acceptance evidence and local setup. |

## Verification record

| Check | Observed result |
| --- | --- |
| Deterministic Pytest suite | **56 passed, 0 failed** in the latest run, including tests backed by PostgreSQL and Redis and three Azure SSE annotation cases. The initial sandboxed run could not connect to the loopback database. The approved loopback rerun passed. |
| Database and migrations | Fresh upgrade, downgrade and re-upgrade succeeded on the dedicated test database. Alembic found no schema drift. Local PostgreSQL reported revision `0001_foundation` and pgvector 0.8.2. |
| Compose startup | PostgreSQL, Redis, gateway and control plane reached healthy status. Redis returned `PONG`. Both app readiness endpoints returned HTTP 200 with `{"status":"ready"}`. |
| Authentication and contracts | Tests covered invalid, expired and disabled keys, inactive teams, one-time key return, exact evaluator response shapes, and concurrent evaluator provisioning. A loopback smoke check verified that the control plane read the evaluator team created by the gateway. |
| Chat and SSE | The OpenAI SDK passed non-streaming and streaming tests with a deterministic test provider. Mocked HTTP covered the three upstream adapters and incomplete-stream behavior. |
| Lint, formatting and config | Ruff lint, Ruff format check, uv lock check, Docker image build and Compose configuration validation passed. |
| Live generation | **3 opt-in cases skipped** in the default Pytest run. Outside that run, the Azure SDK smoke completion finished with `stop` and reported 17 total tokens. After normalizing Azure's filter annotations, one approved live stream returned HTTP 200, four SSE JSON frames, `finish_reason: stop` and `[DONE]`. |

Main verification commands run locally included the following. The PostgreSQL tests used a dedicated test database and a Redis endpoint configured through `TOMATO_TEST_DATABASE_URL` and `TOMATO_TEST_REDIS_URL`.

```powershell
uv sync --locked --cache-dir .uv-cache
uv lock --check --offline --cache-dir .uv-cache
uv run --locked --offline --cache-dir .uv-cache python -m pytest -q -ra
uv run --locked --offline --cache-dir .uv-cache ruff check .
uv run --locked --offline --cache-dir .uv-cache ruff format --check .
docker compose config --quiet
docker compose up -d --wait db redis
docker compose run --build --rm migrate
docker compose up -d --wait --build gateway control
docker compose ps
docker compose exec -T redis redis-cli ping
```

## Reproduce locally

Create `.env` from `.env.example` if needed and set `POSTGRES_PASSWORD`, `API_KEY_PEPPER` and `ADMIN_TOKEN` to independent generated secrets. Follow the [local setup and verification guide](../../README.md#local-setup) for provider routes, evaluator activation, test database setup, and the PowerShell and Bash live opt-in commands.

```powershell
uv python install 3.13.15
uv sync --locked
docker compose up -d --wait db redis
docker compose run --build --rm migrate
docker compose up -d --wait --build gateway control
Invoke-RestMethod http://127.0.0.1:8000/readyz
Invoke-RestMethod http://127.0.0.1:8001/readyz
uv run --locked python -m pytest -ra
```

Once a provider route and team key are configured, the smoke script sends one synthetic request through the gateway. Set `TOMATO_TEAM_API_KEY` and choose the token-limit parameter supported by the route.

```powershell
uv run --locked python -m scripts.smoke --model primary --token-parameter max_completion_tokens
uv run --locked python -m scripts.smoke --model gemini --stream
```

## Limitations and Phase 1 readiness

- Phase 0 chooses a single route. Three-policy ranking, retries, fallback, circuit breaking and request-scoped chaos are Phase 1 work. Basic function tool payloads are supported. Full tool-call continuation across providers still needs live tests.
- RPM, token budgets, INR budgets and blocked topics are stored. Their request-time enforcement remains pending. Baseline redaction covers text, and nested tool payloads and schemas require additional coverage.
- Semantic caching, the prompt and evaluation runtime, trace processing, the refund agent, and public deployment are deferred. No load-test result has been claimed.

The local foundation is ready for Phase 1 implementation. Close the live provider verification gap as part of validating Phase 1 routing and tool behavior. Keep the Phase 0 stack and evaluator hooks on a trusted local or isolated network until the planned enforcement and abuse safeguards are in place.
