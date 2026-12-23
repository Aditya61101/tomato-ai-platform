# Phase 4 Turn 1 implementation report

Turn 1 adds immutable prompt versions, atomic promotion and rollback, registered prompt invocation, and immutable evaluation dataset snapshots. The gateway and control plane still use their existing PostgreSQL and Redis services. Evaluation execution, scoring and two-model comparison belong to Turn 2.

## Implementation

- `tomato/contracts/registry.py` defines typed prompt and dataset contracts. `tomato/templates.py` validates the restricted syntax and substitutes bounded scalar variables once in user messages. System messages are fixed. Preview is local and authenticated. The gateway applies guardrails to the complete rendered request before provider or cache work.
- `tomato/db/phase4.py` and `tomato/registry.py` persist team-owned resources. Database uniqueness and parent-row locks allocate versions. A composite foreign key keeps the production pointer within its prompt. Promotion records the previous and new version atomically, and an optional expected-current value rejects conflicting writes. Rollback uses the same operation.
- `tomato/control/registry.py` adds admin routes with bounded lists. `tomato/gateway/app.py` adds team-key prompt invocation and shares the chat execution function. One bounded PostgreSQL read resolves an immutable version before provider work. Later promotions do not switch an in-flight request. Explicit versions can pin reproducible inputs.
- `tomato/gateway/flow.py` passes the resolved IDs into the existing cache compatibility mechanism. Eligibility, tenant isolation and the 0.80 default remain the Phase 3 rules. The publisher and worker use the existing async trace pipeline and persist only prompt/version IDs, version number and resolution mode. Historical traces remain readable.
- `fixtures/refund_classification.json` and `scripts/seed_refund_fixtures.py` provide two versions and a 16-case snapshot. Seed deliberately through the control plane. Repeat the command serially for the same team to reuse existing matching versions and snapshots. The command leaves promotion to the operator. [ADR](../adr/0006-immutable-prompt-inputs.md) · [API contracts](../API_CONTRACTS.md)

## Mock refund policy

Apply these rules in order. Labels describe a synthetic example policy.

1. Escalate conflicting evidence, including disagreements involving a recorded prior refund.
2. Reject a duplicate paid refund or a previously resolved complaint.
3. Escalate an unclear issue or unverified evidence.
4. Reject a verified delay on an otherwise complete order.
5. Escalate a confirmed missing item at INR 5,000 or above. Approve a confirmed missing item below INR 5,000.

Version 1 states the policy concisely. Version 2 specifies precedence, which input fields represent facts and the inclusive review cutoff. Both use the same variable contract and ask for one uppercase label. The fixture contains only synthetic complaints and facts. No provider accuracy claim is made.

## Migration and verification

Alembic head `0005_prompts_datasets` follows `0004_guardrails_cache`. Upgrade adds six tables and does not modify existing team, key, ledger, reservation, cache or trace tables. Downgrade to `0004_guardrails_cache` removes Phase 4 registry and dataset contents. Export those records before an intentional downgrade. Further downgrade remains subject to the embedding accounting constraint.

| Check | Observed result |
| --- | --- |
| Full non-live suite | **238 passed, 5 live cases deselected, zero skips or failures**, in 171.16 seconds on Windows with Python 3.13.15. The suite used real PostgreSQL/pgvector, isolated Redis and mocked providers. |
| Phase 4 regressions | All 16 cases in [`tests/test_phase4.py`](../../tests/test_phase4.py) passed. Coverage includes concurrent version allocation and promotion, in-flight version pinning, cache isolation, fallback and RPM, budget denial, SSE cancellation, stored trace metadata, dataset bounds, and repeated fixture seeding. |
| Populated migration round trip | A separate Compose database preserved seeded team, key, usage window, generation and embedding reservation and ledger, trace, attempt and cache rows across `0004 → 0005 → 0004 → 0005`. The Phase 4 rows were removed at downgrade and the Phase 4 tables recreated. pgvector was available and `alembic check` reported no drift. The suite also checked the Alembic head and table set. |
| Required local checks | `uv sync --locked`, `uv lock --check`, `uv run --locked ruff check .`, `uv run --locked ruff format --check .`, `docker compose config --quiet` and `git diff --check` passed. All seven PowerShell blocks parsed. |

The gateway, control plane and trace-worker images built in an isolated Compose project. The initial all-service startup timed out on the trace worker's four-second Docker health probe. The direct worker probe passed. On a fresh run started with the worker first, all five services reported healthy, the direct worker probe passed again, and both APIs returned HTTP 200 for `/healthz` and `/readyz`. The Compose health settings stayed in place.

A redacted Gitleaks run reported zero findings in reachable local refs, the index and tracked or non-ignored working files. `.env` remains ignored. The scan used local refs and files. No paid provider calls were made.

Templates restrict syntax and substitution, while natural-language prompt injection remains possible. Keep customer data out of stored datasets. The PII inspector recognizes patterns and can miss unsupported formats. Use the gateway for a guardrail and accounting check. Preview only renders. The shared admin credential gives promotion history a version and time, and supplies no individual operator identity.

## PowerShell verification

Run from the repository root with PowerShell 7. Use an existing ignored `.env` and the configured local database. The setup and admin checks are free. The optional invocation block can bill generation and any eligible upstream operations.

### Start the local stack and apply the migration

```powershell
uv sync --locked
docker compose up -d --wait db redis
uv run --locked alembic upgrade head
uv run --locked alembic current
docker compose build trace-worker
docker compose up -d --wait --no-build trace-worker
docker compose exec -T trace-worker python -m tomato.observability.worker --check
```

Expect the current head `0006_evaluation_runs`. Start the two APIs in separate terminals. If Compose API containers already occupy ports 8000 and 8001, stop those containers before starting local Uvicorn.

```powershell
uv run --locked uvicorn tomato.gateway.app:create_app --factory --host 127.0.0.1 --port 8000 --no-access-log
```

```powershell
uv run --locked uvicorn tomato.control.app:create_app --factory --host 127.0.0.1 --port 8001 --no-access-log
```

### Create a team, key, prompt versions and dataset

Use a third terminal. Store the admin and team credentials in shell variables.

```powershell
$ErrorActionPreference = 'Stop'
$control = 'http://127.0.0.1:8001'
$gateway = 'http://127.0.0.1:8000'
foreach ($base in @($control, $gateway)) {
    if ((Invoke-RestMethod -Uri "$base/readyz" -TimeoutSec 5).status -ne 'ready') {
        throw "Service is unready at $base"
    }
}
$token = uv run --locked python -c "from tomato.control.app import ControlSettings; print(ControlSettings().admin_token.get_secret_value())"
$admin = @{ Authorization = "Bearer $token" }
function Invoke-RegistryAdmin([string]$Path, [string]$Method = 'Get', $Body = $null) {
    $parameters = @{ Uri = "$control$Path"; Method = $Method; Headers = $admin; TimeoutSec = 10 }
    if ($null -ne $Body) {
        $parameters.ContentType = 'application/json'
        $parameters.Body = $Body | ConvertTo-Json -Depth 20 -Compress
    }
    Invoke-RestMethod @parameters
}

$team = Invoke-RegistryAdmin '/admin/teams' Post @{ name = "Phase 4 verification $([guid]::NewGuid())" }
$prefix = "/admin/teams/$($team.id)"
$key = Invoke-RegistryAdmin "$prefix/keys" Post @{ name = 'Phase 4 verification'; rpm = 15 }
$headers = @{ Authorization = "Bearer $($key.api_key)" }
$fixture = Get-Content -LiteralPath 'fixtures/refund_classification.json' -Raw | ConvertFrom-Json -AsHashtable

$prompt = Invoke-RegistryAdmin "$prefix/prompts" Post $fixture.prompt
$promptPath = "$prefix/prompts/$($prompt.id)"
$versions = @($fixture.versions | ForEach-Object { Invoke-RegistryAdmin "$promptPath/versions" Post $_ })
$v1 = $versions[0].version
$v2 = $versions[1].version
$variables = $fixture.snapshot.cases[0].variables
$preview = Invoke-RegistryAdmin "$promptPath/preview" Post @{ version = $v1; variables = $variables }
$preview | ConvertTo-Json -Depth 10
$null = Invoke-RegistryAdmin "$promptPath/promote" Post @{ version = $v1; expected_current_version = $null }
if ((Invoke-RegistryAdmin "$promptPath/production").version -ne $v1) { throw 'Expected v1.' }

$dataset = Invoke-RegistryAdmin "$prefix/datasets" Post $fixture.dataset
$datasetPath = "$prefix/datasets/$($dataset.id)"
$snapshot = Invoke-RegistryAdmin "$datasetPath/snapshots" Post $fixture.snapshot
$cases = Invoke-RegistryAdmin "$datasetPath/snapshots/$($snapshot.version)/cases?limit=5"
$dataset
$snapshot
$cases.items | Select-Object identifier,expected,evaluator_type
Invoke-RegistryAdmin "$datasetPath/snapshots/$($snapshot.version)/cases/missing-item"
```

The supported seeder is an alternative to the manual create calls. Use a fresh team or run it again to verify reuse of identical fixture content. It returns the resources and version IDs and leaves promotion explicit.

```powershell
uv run --locked python -m scripts.seed_refund_fixtures --team-id $team.id
```

### Verify promotion and rollback without provider calls

```powershell
$null = Invoke-RegistryAdmin "$promptPath/promote" Post @{ version = $v2; expected_current_version = $v1 }
if ((Invoke-RegistryAdmin "$promptPath/production").version -ne $v2) { throw 'Expected v2.' }
$null = Invoke-RegistryAdmin "$promptPath/promote" Post @{ version = $v1; expected_current_version = $v2 }
if ((Invoke-RegistryAdmin "$promptPath/production").version -ne $v1) { throw 'Expected rollback to v1.' }
(Invoke-RegistryAdmin "$promptPath/promotions").items | Select-Object previous_version,version,created_at
```

### Optional paid invocation and trace verification

This block can incur charges from three logical requests. Run it only when you intend to call a configured provider. Choose a configured alias and use its native token-limit parameter. The output labels are observations. This exercise verifies version routing through traces.

```powershell
$model = 'primary'
$tokenLimitParameter = 'max_completion_tokens'
$runPath = "$gateway/v1/prompts/$($prompt.identifier)/run"
function Invoke-ProductionPrompt([int]$ExpectedVersion) {
    $body = @{ model = $model; version = 'production'; variables = $variables }
    $body[$tokenLimitParameter] = 128
    $result = Invoke-WebRequest -Method Post -Uri $runPath -Headers $headers -ContentType 'application/json' -Body ($body | ConvertTo-Json -Depth 10 -Compress) -TimeoutSec 95
    if ($result.StatusCode -ne 200) { throw "Unexpected completion status $($result.StatusCode)" }
    $id = @($result.Headers['X-Request-ID'])[0]
    $clock = [Diagnostics.Stopwatch]::StartNew()
    do {
        $observed = Invoke-WebRequest -Uri "$control/admin/traces/${id}?team_id=$($team.id)" -Headers $admin -SkipHttpErrorCheck -TimeoutSec 4
        if ($observed.StatusCode -eq 200) {
            $trace = $observed.Content | ConvertFrom-Json
            if ($trace.details.prompt.version -ne $ExpectedVersion -or $trace.details.prompt.resolution -ne 'production') {
                throw "Unexpected prompt resolution for request $id"
            }
            return $trace.details.prompt
        }
        if ($observed.StatusCode -ne 404) { throw "Unexpected trace status $($observed.StatusCode)" }
        Start-Sleep -Milliseconds 200
    } while ($clock.Elapsed.TotalSeconds -lt 30)
    throw "Timed out waiting for trace $id"
}
Invoke-ProductionPrompt $v1
$null = Invoke-RegistryAdmin "$promptPath/promote" Post @{ version = $v2; expected_current_version = $v1 }
Invoke-ProductionPrompt $v2
$null = Invoke-RegistryAdmin "$promptPath/promote" Post @{ version = $v1; expected_current_version = $v2 }
Invoke-ProductionPrompt $v1
```

For a free end-to-end alternative, follow the [disposable test setup](PHASE_3_REPORT.md#isolated-integration-setup-and-cleanup) and run `uv run --locked python -m pytest -ra -m "not live" tests/test_phase4.py`. The tests use mocked providers and real local infrastructure.

## Turn 2 background evaluations

The operator verified Turn 1 against Azure OpenAI before Turn 2. All **14 checks passed**, production went **v1 → v2 → v1**, and three live invocations matched their expected outputs with confirmed accounting. Total confirmed charge was **INR 0.1094375**.

### Implementation and trade-offs

- `tomato/db/evaluation.py` and migration `0006_evaluation_runs` add durable run and cell records. A run freezes the prompt versions, dataset snapshot, case subset, route catalogue, output limit and `deterministic_v1` scoring contract. The six Turn 1 tables and older financial data remain in place. Downgrade to `0005_prompts_datasets` drops the evaluation history, so export any required results first.
- `tomato/control/evaluation.py` validates references and obtains the enabled alias identities from the authenticated gateway catalogue. It commits the bounded matrix and returns 202 without contacting Redis or executing a case. The team and idempotency key prevent duplicate submission. The same key with different inputs returns 409.
- `tomato/evaluations.py` and `tomato/evaluation_worker.py` use PostgreSQL for durable dispatch recovery and a separate Redis Stream and consumer group for wakeups. The next-dispatch time is advanced before publication. Publication failure leaves queued rows eligible for a later sweep. Workers reclaim pending stream entries and acknowledge after work is durably accounted for by cell state and leases. Duplicate deliveries and stream trimming do not remove the underlying work.
- The internal gateway path requires a separate service bearer and an active lease. The gateway loads the immutable messages and variables itself. It commits a dispatch fence, uses the existing team key's RPM and budgets, applies guardrails, pins one route and bypasses embedding and response caching. A deployment fingerprint change rejects dispatch even if the alias stayed the same. Gateway retries are confined to that deployment. The worker has no provider credential configuration.
- `tomato/evaluation_scoring.py` scores in memory, then `tomato/evaluation_reports.py` joins cell request IDs to the existing ledger for exact confirmed cost and usage. The worker stores correctness and sanitized failures. The async trace includes run and cell identifiers and explicit prompt version metadata. Historical Phase 0–4 Turn 1 records retain their shape. [Durable evaluations ADR](../adr/0007-durable-evaluations.md) · [API contract](../API_CONTRACTS.md#background-evaluations)

The final review checked the team-scoped idempotency constraint, immutable inputs and scoring, authenticated dispatch and pin validation, unconditional evaluation cache bypass, ledger projection, lease fencing, and cancellation before and after gateway acceptance. Existing service-boundary tests exercise these paths. The review found no additional evaluation execution defects. The finalization code change adds trace rejection diagnostics and verifies them through the existing Redis worker integration test.

A crash before the gateway accepts the lease permits recovery to queued. A crash after gateway acceptance can leave an indeterminate cell. If saving one result fails, the cell remains leased for recovery while the other cells in the batch can persist. The worker never retries a potentially paid call to recover a lost answer. Query the existing team usage API with the result's request ID, then reconcile unresolved reservations through the established admin endpoint. Confirmed or reconciled charges appear in later report reads. An unavailable response remains unscored. Cancellation stops new gateway claims and preserves the accounting of accepted requests. Promotion remains an explicit administrator action.

Comparison accuracy uses expected cases as the end-to-end denominator, with a separate successful-response rate. Only scored responses enter successful-response accuracy. Percentiles use linear interpolation over measured worker-to-gateway elapsed times, including failed requests with observed duration. Ledger totals include all attempts for selected cells, including failed cases. Unknown and partial amounts remain distinguishable from zero. See the API contract for denominators and normalization rules.

### Turn 2 live evaluation

The initial operator smoke run scored all eight cells correctly and confirmed INR 0.16473 in charges. Its verifier reported `trace_poll_timeout`. The running Docker trace worker predated the evaluation metadata and rejected each event as `invalid_event`. Its dead-letter records contain only the source stream ID and reason. The original payloads were deleted from the source stream, so those eight historical traces cannot be recovered. The evaluation results and financial ledger remain available.

After rebuilding and recreating the worker and checking its schema and health, the operator reran smoke. All eight cells scored correctly, eight traces passed, and charges reconciled at INR 0.16473. The subsequent 64-cell run also had an empty findings list. The control plane returned all 64 traces. Each matched the run, case, prompt version and pinned provider, showed cache bypass and one generation attempt, and matched the durable ledger. The ledger contained 64 confirmed attempts, zero outstanding, unconfirmed or unpriced attempts, and exactly **9,757 tokens (9,314 prompt and 443 completion) and INR 1.399865**.

| Prompt | Model | Correct | Accuracy | Mean / p50 / p95 latency (ms) | Tokens | Confirmed INR |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| v1 | Azure OpenAI (`primary`) | 16/16 | 100% | 1,243 / 1,009 / 2,990 | 2,104 | 0.542725 |
| v2 | Azure OpenAI (`primary`) | 15/16 | 93.75% | 847 / 793 / 1,296 | 2,761 | 0.683400 |
| v1 | Gemini (`gemini`) | 13/16 | 81.25% | 1,027 / 975 / 1,344 | 2,001 | 0.0581315 |
| v2 | Gemini (`gemini`) | 11/16 | 68.75% | 1,064 / 939 / 1,672 | 2,891 | 0.1156085 |

Retain v1. On this fixed 16-case dataset, v2 fell from 29/32 (90.625%) to 26/32 (81.25%), a 9.375 percentage-point decrease across both models. Confirmed cost rose from INR 0.6008565 to INR 0.7990085. Azure mean latency improved by about 396 ms, while Gemini mean latency increased by about 37 ms. Latencies describe one run on these deployments. They are measured from the worker through the gateway and rounded to milliseconds. These results support retaining v1 for this fixture and configuration. Promotion remains an administrator decision.

### Turn 2 automated verification

- The complete non-live suite ran on Python 3.13.15 against a disposable PostgreSQL database with pgvector and a separate Redis container. It passed **253 tests** in 124.59 seconds. Five live tests were deselected and zero selected tests skipped. The 15 evaluation tests include the 64-cell matrix, an eight-cell verification run with mocked Azure OpenAI and Gemini, provider pinning, zero embeddings, independent ledger settlement, cancellation, Redis pending-message recovery, concurrent claims and recovery after a result write fails.
- An isolated Compose project passed readiness for PostgreSQL, Redis, the gateway, the control plane and the evaluation worker with an empty provider catalogue. The worker's catalogue and Redis heartbeat checks succeeded. No provider access was needed for this readiness check.
- A populated disposable database preserved existing registry and snapshot rows through `0005_prompts_datasets → 0006_evaluation_runs → 0005_prompts_datasets → 0006_evaluation_runs`. Alembic reported a single head and `alembic check` found no pending schema changes.
- `uv sync --locked`, `uv lock --check`, Ruff lint and formatting, Python byte compilation and evaluation-profile Compose configuration validation passed. The repository has no configured static type checker. PowerShell parsed all 12 report command blocks. The default verification command exited successfully without a submission and full mode without `--confirm-paid` exited with an argument error.
- After finalization, the complete non-live suite passed **253 tests in 160.38 seconds** with disposable PostgreSQL/pgvector and isolated Redis. Five live tests were deselected and no selected tests were skipped. The trace test verified schema and JSON rejection codes, the stream's rejection count, and omission of sensitive fields and values from the log. The migration fixture passed upgrade, downgrade, re-upgrade and `alembic check`. The lockfile, Ruff lint and formatting, Python byte compilation, Compose configuration and PowerShell syntax checks passed. Finalization made zero paid calls.

### Changed files for Turn 2

| Area | Files |
| --- | --- |
| Durable storage | `tomato/db/evaluation.py`, `migrations/env.py`, `migrations/versions/0006_evaluation_runs.py` |
| Administrative API, dispatch and reports | `tomato/contracts/evaluation.py`, `tomato/control/app.py`, `tomato/control/evaluation.py`, `tomato/evaluations.py`, `tomato/evaluation_worker.py`, `tomato/evaluation_reports.py`, `tomato/evaluation_scoring.py` |
| Gateway and trace integration | `tomato/gateway/app.py`, `tomato/gateway/routing/engine.py`, `tomato/runtime.py`, `tomato/observability/events.py`, `tomato/observability/publisher.py` |
| Settings, operator tools and regression tests | `tomato/config.py`, `.env.example`, `.gitignore`, `compose.yaml`, `scripts/verify_phase4_evals.py`, `tests/test_database.py`, `tests/test_evaluations.py` |
| Documentation | `README.md`, `ARCHITECTURE.md`, `docs/ACCEPTANCE_CRITERIA.md`, `docs/AI_USAGE_LOG.md`, `docs/API_CONTRACTS.md`, `docs/DATA_MODEL.md`, `docs/REQUIREMENTS.md`, `docs/adr/0007-durable-evaluations.md`, `docs/reports/PHASE_4_REPORT.md` |

### Turn 2 PowerShell startup and verification

Use an ignored `.env`. Assign a new random `EVALUATION_TOKEN` independent of `ADMIN_TOKEN` and `API_KEY_PEPPER`. The local default gateway origin is `EVALUATION_GATEWAY_URL=http://127.0.0.1:8000`. Compose defaults its internal origin to `http://gateway:8000`. It gives the worker the evaluation bearer and storage URLs. Keep the gateway's internal endpoints on a private network and use TLS when service calls leave that network.

The environment template documents concurrency, poll and recovery intervals, pending-message idle time, execution deadline and case, matrix and output caps. Defaults limit a worker to two concurrent calls, 50 cases per submission, 128 matrix cells and 256 generated tokens per call. The worker deadline defaults to 90 seconds per gateway call and leases include a 15-second recovery cushion. Configure the existing `primary` Azure OpenAI and `gemini` routes with actual deployment names, prices and native token limits. Provider secrets stay in gateway configuration.

For all services in Compose, stop local API processes if they already bind ports 8000 and 8001. From the repository root run:

```powershell
uv sync --locked
docker compose up -d --wait db redis
docker compose build gateway
docker compose run --rm migrate
docker compose up -d --wait --no-build trace-worker
docker compose up -d --wait --no-build gateway control
docker compose --profile evaluation up -d --wait --no-build eval-worker
docker compose --profile evaluation ps
```

For local Python processes, use the existing Docker database and Redis, run `uv run --locked alembic upgrade head`, and start each command in a separate terminal. The Docker worker is the option with an environment isolated from local provider credentials.

```powershell
uv run --locked uvicorn tomato.gateway.app:create_app --factory --host 127.0.0.1 --port 8000 --no-access-log
uv run --locked uvicorn tomato.control.app:create_app --factory --host 127.0.0.1 --port 8001 --no-access-log
uv run --locked python -m tomato.observability.worker
uv run --locked python -m tomato.evaluation_worker
```

Check readiness without calling a provider. The default verification script performs no submission.

```powershell
$token = uv run --locked python -c "from tomato.control.app import ControlSettings; print(ControlSettings().admin_token.get_secret_value())"
$admin = @{ Authorization = "Bearer $token" }
Invoke-RestMethod -Uri 'http://127.0.0.1:8001/admin/evaluations/ready' -Headers $admin -TimeoutSec 5
uv run --locked python -m scripts.verify_phase4_evals
```

**The following modes incur provider charges.** Run either command explicitly. The smoke matrix contains 8 logical requests and the full matrix contains 64. A logical request can make multiple billable same-deployment attempts within the gateway's retry limits. The CLI creates a fresh verification team, applies bounded token and INR budgets, and seeds the existing synthetic fixtures. It verifies matrix completeness, model pinning, ledger settlement, bypass and correlated traces, and writes a sanitized report. Choose the INR budget and token budget within the CLI limits based on your configured rates. A budget rejection is an observed failure. It does not trigger retries in the worker.

```powershell
$smokeReport = Join-Path ([IO.Path]::GetTempPath()) 'tomato-phase4-smoke.json'
uv run --locked python -m scripts.verify_phase4_evals --confirm-paid --mode smoke --report $smokeReport
```

Select full mode explicitly for the 64-cell run.

```powershell
$fullReport = Join-Path ([IO.Path]::GetTempPath()) 'tomato-phase4-full.json'
uv run --locked python -m scripts.verify_phase4_evals --confirm-paid --mode full --report $fullReport
```

For repeatable free verification, use the [isolated PostgreSQL and Redis setup](PHASE_3_REPORT.md#isolated-integration-setup-and-cleanup) and run `uv run --locked python -m pytest -ra -m "not live"`. Worker concurrency bounds are per process. An unclean stop can create indeterminate cells and retained accounting holds. The read APIs preserve that distinction, and held spend continues to enforce team budgets.

### Trace worker deployment and diagnostics

Build the shared image from the gateway's revision and recreate the trace consumer before rolling out an additive trace contract change. A change that breaks older producers also needs a coordinated rollout and a drained trace stream. Health checks cover dependencies. During deployment, verify a persisted trace from the new producer to check contract compatibility.

```powershell
docker compose build trace-worker
docker compose up -d --no-deps --no-build --wait trace-worker
docker compose exec -T trace-worker python -m tomato.observability.worker --check
docker compose up -d --no-build --wait gateway control
docker compose --profile evaluation up -d --no-build --wait eval-worker
```

For local PowerShell APIs and Docker workers, run the first three commands and restart the host gateway and control plane from the same revision. On Docker Desktop, set `TOMATO_CONTAINER_EVALUATION_GATEWAY_URL=http://host.docker.internal:8000` in the ignored `.env`. Start only the evaluation worker with `docker compose --profile evaluation up -d --no-deps --no-build --wait eval-worker`.

The trace worker logs a warning and records a fixed diagnostic code in the existing dead-letter stream for each discarded event. `unexpected_field` points to a possible producer/consumer schema mismatch. Other diagnostic codes distinguish malformed JSON, a missing or oversized payload, other schema errors and exhausted persistence retries. Dead letters contain the source stream ID, reason and diagnostic. Logs and dead letters omit raw payloads, field paths and exception details.

```powershell
docker compose logs --tail 100 trace-worker
docker compose exec -T redis redis-cli XINFO STREAM tomato:phase2:traces:dead
docker compose exec -T redis redis-cli XREVRANGE tomato:phase2:traces:dead + - COUNT 10
```

In `XINFO STREAM`, `entries-added` counts dead-letter writes for the lifetime of the stream, including entries subsequently trimmed. `length` counts retained samples. A missing stream means no retained counter exists. The count restarts if the stream is deleted or Redis data is reset. Existing dead letters created by older workers have only a reason.
