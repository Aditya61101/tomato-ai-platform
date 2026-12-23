# Phase 3 implementation report

Phase 3 adds nested request guardrails, bounded JSON Schema validation and repair, and an Azure-backed PostgreSQL semantic cache. The feature branch was created from main at 3f3eb5d. The operator's separate [Phase 2 live streaming results](PHASE_2_REPORT.md#operator-post-fix-streaming-check) are recorded there.

## Lifecycle

The gateway authenticates, admits RPM once, validates the original tool-history signatures and applies current team topic policy and PII redaction. Schema and route validation precede cache access. An exact hit returns immediately. A semantic lookup can dispatch an optional, durably reserved Azure embedding. On a miss, the existing router supplies generation and accounting. Structured results are validated before content is sent. Complete eligible cache entries are stored, and one metadata-only trace is enqueued after each authenticated request.

| Eligibility | Behavior |
| --- | --- |
| One user turn matching a definition, explanation, mechanism or stable factual frame | Try an exact match, then verify up to five cosine candidates against the ordered intent anchors. |
| Tool traffic, multi-turn or fixed instruction context, structured output, recognized PII, explicit opt-out, evaluator chaos, temperature above 0.2 | Bypass cache. |
| Orders, account data, actions, ambiguous or time-sensitive requests, unrestricted text | Outside the supported informational grammar. |
| Refusal, filtering, detected output PII, failed or partial generation, missing confirmed usage | Skip storage. |
| Explicit alias served by a fallback | Return the actual fallback response and omit a cache write for the named alias. |

Policy version 2 accepts previously unseen subjects in a bounded grammar for definitions, explanations, mechanisms and stable factual frames such as authorship, capitals, symbols and historical years. Exact text, ordered intent anchors and compatibility are separately keyed fingerprints. Compatibility includes tenant, requested alias or automatic routing, policies, fixed context, route configs and deployment identity, effective generation parameters, TTL, cache version, embedding endpoint/deployment/dimensions and an optional prompt version. SQL materializes rows scoped by tenant, compatibility, actual routes, deployment, width and expiry, then uses cosine distance to return at most five candidates above threshold. A candidate can only be reused when its intent and retained wording match. The retained wording includes subject, numeric values, currencies, units, negation, comparisons, direction, qualifiers and named-entity casing. [Semantic cache ADR](../adr/0004-semantic-cache-safety.md)

The defaults are a cosine threshold of **0.80**, TTL of **3600 seconds**, entry content of at most **8192 bytes**, embedding input of at most **1024 bytes**, and **512 entries per team**. The threshold comes from the operator's Azure OpenAI text-embedding-3-large calibration at 1536 dimensions. Explicit `CACHE_SIMILARITY_THRESHOLD` settings take precedence. Team-scoped reads use the existing tenant and compatibility index prefix. A short write transaction serializes the team limit and prevents duplicate fingerprints. Concurrent misses may bill separately. The worker removes up to 100 expired entries per pass. [Operator calibration results](#operator-live-verification-and-azure-calibration-results)

## Guardrails and structured output

Phone, email, Aadhaar-like and PAN-like patterns are checked in message text, text parts, refusals, serialized nested tool data, and provider-visible schema annotations. The gateway redacts permitted content on a copy. Recognizable PII in structural fields, numeric JSON identifiers or signed opaque metadata is rejected. Original tool signatures are checked before sanitizing their replay. Topic checks case-fold, normalize Unicode, whitespace and punctuation, and match complete words and phrases before redaction can conceal a match. Admin changes affect subsequent requests. These checks can miss unsupported formats, encodings, synonyms and contextual violations. Regex matches do not validate Aadhaar or PAN.

JSON Schema output uses a bounded Draft 2020-12 subset with root definitions, direct non-recursive local references and up to four alternatives per `anyOf`. Remote refs, cycles, schema regexes and other unsupported constructs fail before dispatch. Expansion and output validation have explicit work limits. The final answer must be finite JSON with unique keys and must validate against the original schema. Invalid output can dispatch one repair on the same route within existing attempt limits, deadline and budgets. The fixed repair instruction uses only the safe original input. Refusals are preserved. Tool-only continuations pass through, with signed tool metadata intact. Mixed tool calls and structured answer content fail before commitment. [Supported subset and limits](../adr/0005-structured-output-commitment.md)

Native text and tool streams remain incremental. Structured streaming uses the bounded provider non-streaming transport before validation and SSE synthesis. This delays first content until full validation and any repair complete. SSE still includes the terminal choice, requested usage when available, and [DONE]. Public usage describes the returned generation. The durable ledger records all billed attempts. [Structured output ADR](../adr/0005-structured-output-commitment.md)

## Embeddings and accounting

Azure's v1 endpoint takes the deployment name from AZURE_OPENAI_EMBEDDING_DEPLOYMENT_NAME. The adapter explicitly sends AZURE_OPENAI_EMBEDDING_DIMENSIONS, default **1536**, and rejects responses with another dimension, a malformed vector, non-finite elements or zero norm. The underlying text-embedding-3-large name does not need to match the deployment name. [Azure embeddings API](https://learn.microsoft.com/en-us/rest/api/microsoft-foundry/azureopenai/embeddings)

Each paid embedding reserves input tokens and INR, records dispatch and settles provider-reported counts with zero completion tokens. Missing usage creates an unconfirmed hold. Pricing uses the recorded input price and FX snapshot. An unaffordable lookup skips embedding. A transient embedding or cache storage failure can bypass the cache and proceed through normal generation admission. A financial settlement failure stops further paid work. Exact hits are free of upstream work. Semantic hits charge only the new embedding, while cached chat usage reports zero new generation tokens. Cached provider provenance is separate from actual attempts. Traffic metrics come from traces and spend comes from the ledger.

## Semantic cache review evaluation

The [labelled fixture](../../tests/fixtures/semantic_cache_v2.json) contains 25 equivalent pairs, 25 misleading near neighbors, 10 unsuitable requests and 10 isolation cases. Twenty cases were assigned to calibration before the other fifty were evaluated. Synthetic scores and deterministic anchors selected the strictest threshold with at least 80% valid acceptance and zero false accepts in calibration. At thresholds 0.90, 0.93, 0.95, 0.97 and 0.99, valid acceptance was 10/10, 9/10, 8/10, 5/10 and 2/10 respectively. Every threshold rejected all ten calibration near neighbors. This historical synthetic evaluation used 0.95.

| Metric | All 70 labelled queries | Held-out 50 queries |
| --- | --- | --- |
| Valid paraphrase acceptance | 20/25 (80%) | 12/15 (80%) |
| Cache-hit precision | 20/20 (100%) | 12/12 (100%) |
| Wrong hits and false acceptance rate | 0/45 (0%) | 0/35 (0%) |
| Bypasses | 11 | 11 |
| Generation calls avoided | 20 | 12 |
| Embedding calls | 59 | 39 |
| Ledger embedding cost at the mock price | INR 0.00013275 | INR 0.00008775 |
| Exact / semantic hits | 0 / 20 | 0 / 12 |

All 25 near-neighbor queries reached the verifier with cosine similarity 0.9999 and were rejected. The five below-threshold equivalent queries missed. Another 25 exact control replays incurred zero upstream work. Including the cold seeds and exact controls, the measured test ledger held 129 embedding calls costing INR 0.00029025 at the synthetic unit price. These are deterministic service-boundary results with real PostgreSQL/pgvector and Redis. The scores do not estimate Azure performance.


## Refinement and verification evidence

The initial phase added guardrails, embedding accounting, the pgvector cache and structured repair. Turn 1 replaced the subject allowlist with the bounded informational grammar, introduced cache policy version 2 and tested deterministic candidate verification. Version 1 entries cannot be served under version 2 and expire normally. Turn 2 added local schema references and bounded composition. Service-boundary tests use nested Pydantic-generated schemas through mocked Azure OpenAI and Gemini. The original constraints reach the provider intact. Refusals, native incremental streams, billing for distinct repair attempts and rejection before dispatch are covered.

Schema limits are 16 KiB and 2,048 raw nodes, depth 20, expanded schema weight 256 and up to four alternatives at any single `anyOf`. Output is limited to 256 KiB and at most 8,192 nodes, with a product limit of 262,144 for node count times schema weight. Safe metadata such as titles, descriptions, defaults and examples is accepted. Remote and dynamic refs, reference cycles, `allOf`, `oneOf`, schema regexes, and features outside the supported subset are rejected. The upstream model's own schema acceptance can be narrower. [Schema ADR](../adr/0005-structured-output-commitment.md)

The full non-live suite passed **198 tests**, with **five live cases deselected** and no infrastructure skips, in 151.61 seconds after adopting the Azure-calibrated default. It ran on Windows with Python 3.13.15 using the documented disposable PostgreSQL/pgvector database and separate Redis container. The setup and cleanup commands ran successfully. `uv sync --locked`, `uv lock --check`, Ruff lint and formatting, and `docker compose config --quiet` passed. The Python settings regression and a rendered Compose configuration check both verified a 0.80 fallback and precedence for an explicit 0.95. Paid calibration was not rerun. The PowerShell examples parsed, and the embedded Decimal verifier accepted an exact synthetic charge and rejected an INR difference of 0.00000000000000000001. CI uses fixture credentials, PostgreSQL/pgvector and Redis, checks the lockfile and explicitly excludes the live marker. Independent review and CI on the submitted branch are pending.

Turn 3 made no paid provider calls. The original three-pair diagnostic completed six mocked embedding operations and reported two semantic hits and one near-neighbor miss against real PostgreSQL and Redis. The CLI rejected a missing paid opt-in and the active development Redis port. The operator's later Azure results are recorded below.

Turn 3 source changes are in [gateway response handling](../../tomato/gateway/app.py), [cache flow](../../tomato/gateway/flow.py), the [Azure diagnostic](../../scripts/verify_semantic_cache_azure.py) and its [mock generation harness](../../tests/test_semantic_cache_evaluation.py). The regression changes cover the [Phase 3 loopback response](../../tests/test_phase3.py), [Phase 2 metrics and RPM](../../tests/test_phase2.py) and [distributed breaker](../../tests/test_redis_breaker.py). The [CI workflow](../../.github/workflows/ci.yml) now makes its lock and paid-test exclusions explicit.

Turn 3 documentation includes the [README](../../README.md), [root architecture](../../ARCHITECTURE.md), [AI usage log](../AI_USAGE_LOG.md), [acceptance and submission checklist](../ACCEPTANCE_CRITERIA.md) and this runbook.

The Phase 3 review checked RPM before cache and dispatch, tenant scope and fingerprint changes, signed tool replay, denied topic changes, input redaction, schema commitment, independent settlement and trace error handling. A loopback test reproduced a cache hit after an unsuccessful JSON response write. The gateway previously inserted the answer before writing the body. JSON and SSE now insert only after ASGI accepts the terminal write. The failed JSON write still preserves both confirmed accounting rows. A following successful request misses and primes the cache, and a subsequent replay hits.

A full run exposed a time-range assumption in the Phase 2 loopback metrics regression. The app records traces with host time while PostgreSQL timestamps reservations with its own clock. An explicit range covering both recorded clocks keeps the four-request, four-attempt and zero-error assertions intact. The Redis RPM test verifies its absolute expiry relative to the admitted scores. The breaker test exercises both open and lease expiry by advancing the stored deadlines on isolated keys. The trace redelivery test already polls for idle eligibility and checks acknowledgement following persistence. [Phase 2 investigation and operator provider evidence](PHASE_2_REPORT.md#verification)

### Migration and Docker

Alembic head is `0004_guardrails_cache`. The revision adds variable-width cache vectors, embedding operation kinds and trace details. It backfills generation and empty trace details for historical records. The Phase 2 upgrade, downgrade and re-upgrade apply to databases without embedding reservations. Phase 2 cannot represent embeddings. Once embedding reservations exist, the revision intentionally refuses downgrade and preserves the financial records.

The disposable Compose project built the gateway, control plane and worker images. PostgreSQL and Redis passed health checks, both APIs returned HTTP 200 for `/healthz` and `/readyz`, and the worker health check and direct `--check` probe passed. The Phase 2 → Phase 3 → Phase 2 → Phase 3 round trip preserved seeded teams, keys, usage windows, ledger entries, traces, trace attempts and pgvector. The cache indexes, vector/expiry checks and operation-kind constraint were inspected. Alembic drift reported no new upgrade operations. A separate downgrade attempt after inserting a synthetic confirmed embedding was refused and preserved the record and migration head.

### Secret audit

Gitleaks 8.30.0 scanned patches reachable from all local refs, the staged index snapshot and a snapshot of tracked and non-ignored working files with full redaction. All three scans returned zero findings. The ignored local `.env` was outside the scan. A path audit found only `.env.example` among the tracked environment and credential file patterns checked. Docker requires a local PostgreSQL password, and the CI password belongs to its ephemeral fixture.

A scan covers the available refs and files. Unreachable objects, GitHub caches and forks, and remote refs absent locally are outside this evidence. Before submission, repeat the scan from a fresh clone of the final branch with the complete refs available for review. Install the Windows binary from [Gitleaks releases](https://github.com/gitleaks/gitleaks/releases), put it on PATH and use the [documented Git mode](https://github.com/gitleaks/gitleaks#commands).

```powershell
gitleaks version
gitleaks git --redact=100 --log-opts="--all --full-history --diff-merges=first-parent" .
```

Scan the release tree from a fresh clone before adding a local `.env`. Keep scanner reports out of the repository. Investigate and rotate or revoke real findings before submission.

```powershell
gitleaks dir --redact=100 .
```

### Known limitations and pending work

The real Azure calibration covers the tested deployment, dimensions and labelled pairs. Recalibrate when changing the embedding deployment or vector dimensions. If the model behind a deployment changes while its identity stays constant, cached entries may remain until expiry. Schema acceptance depends on the generation deployment. Pattern-based PII and phrase matching have limited format and context coverage. PostgreSQL exact cosine work scales with the number of in-scope cache entries. Later phases implemented M6, the M7 dashboard and M8. See the current status of deployment and G2 benchmarking in the [submission checklist](../ACCEPTANCE_CRITERIA.md#final-submission-checklist).

## Windows PowerShell runbook

Run PowerShell 7 from the repository root. Steps 1–7 are local setup. Steps 8–11 and 15–16 can incur embedding or generation charges. Step 13 includes an optional billable test of a changed policy. Step 14 includes an optional billable PII request. Step 12 defaults to a free deterministic expiry test and also describes an optional paid manual alternative. Steps 17–19 use mock tests or read already recorded evidence. A live logical request can make more than one billed operation under the configured fallback or repair limits.

### 1. Sync the locked dependencies

```powershell
uv python install 3.13.15
uv sync --locked
uv lock --check
```

### 2. Confirm local environment settings

For a fresh checkout, copy [`.env.example`](../../.env.example) to `.env`. Keep existing credentials in the ignored file. Confirm `DATABASE_URL`, `REDIS_URL`, `POSTGRES_PASSWORD`, `API_KEY_PEPPER` and `ADMIN_TOKEN` match the local stack. The default host ports are 55432 and 56379. Keep the existing `PROVIDER_ROUTES` with Azure OpenAI and Gemini enabled, `GEMINI_CHAT_API_KEY`, and either the Azure `AZURE_OPENAI_CHAT_API_KEY`/`AZURE_OPENAI_CHAT_BASE_URL` pair or the existing `AZURE_OPENAI_API_KEY`/`AZURE_OPENAI_ENDPOINT` aliases. A direct OpenAI key is optional. Preserve route-specific `token_limit_parameter`, capabilities and prices. A structured route needs `json_schema` in its `response_formats`. Use actual generation prices and `USD_TO_INR` for the exact ledger checks.

Set `AZURE_OPENAI_EMBEDDING_DEPLOYMENT_NAME` to the Azure deployment backing text-embedding-3-large. The deployment name can differ from the model name. Use `AZURE_OPENAI_EMBEDDING_DIMENSIONS=1536` for the calibrated configuration. Set `EMBEDDING_INPUT_PER_MILLION` to the actual positive price and `EMBEDDING_PRICE_CURRENCY` to `USD` or `INR`. Enable `SEMANTIC_CACHE_ENABLED=true` and keep your normal `CACHE_TTL_SECONDS`, preferably `3600`. The default `CACHE_SIMILARITY_THRESHOLD` is `0.80`. If your `.env` explicitly sets `0.95` or another value, keep it to preserve that override, or remove it to use the project default on restart. Recalibrate when changing the embedding deployment or dimensions. Retain evaluator hooks only on trusted local networks.

### 3. Apply migrations and confirm the head

Ensure the dependencies are up before using the local URL. Upgrade the development database only as a normal forward migration. Regression downgrades belong to the disposable database below.

```powershell
docker compose up -d --wait db redis
uv run --locked alembic heads
uv run --locked alembic upgrade head
uv run --locked alembic current
```

Expect `0004_guardrails_cache (head)` in the graph and for the current database.

### 4. Rebuild and restart the trace worker

```powershell
docker compose up -d --wait db redis
docker compose build trace-worker
docker compose up -d --wait --no-build trace-worker
docker compose exec -T trace-worker python -m tomato.observability.worker --check
docker compose ps db redis trace-worker
```

### 5. Start the two local APIs

Stop previous local Uvicorn processes with Ctrl+C in their terminals. If the Compose API containers are active, release their ports with `docker compose stop gateway control`. In separate PowerShell terminals, run one command per terminal.

```powershell
uv run --locked uvicorn tomato.gateway.app:create_app --factory --host 127.0.0.1 --port 8000 --no-access-log
```

```powershell
uv run --locked uvicorn tomato.control.app:create_app --factory --host 127.0.0.1 --port 8001 --no-access-log
```

### 6. Verify readiness and non-secret configuration

In a third terminal, keep these variables and the helpers below for the remaining steps.

```powershell
$gateway = 'http://127.0.0.1:8000'
$control = 'http://127.0.0.1:8001'
foreach ($base in @($gateway, $control)) {
    if ((Invoke-RestMethod -Uri "$base/readyz" -TimeoutSec 5).status -ne 'ready') {
        throw "Service is unready on $base"
    }
}
uv run --locked python -c "from tomato.gateway.providers.config import GatewaySettings; s=GatewaySettings(); print({'cache_enabled': s.semantic_cache_enabled, 'deployment': s.azure_openai_embedding_deployment_name, 'dimensions': s.azure_openai_embedding_dimensions, 'threshold': s.cache_similarity_threshold, 'ttl_seconds': s.cache_ttl_seconds, 'priced': s.embedding_input_per_million is not None, 'embedding_connect_seconds': s.embedding_connect_timeout_seconds, 'embedding_read_seconds': s.embedding_read_timeout_seconds, 'embedding_deadline_seconds': s.embedding_deadline_seconds})"
```

### 7. Provision isolated verification teams and define request helpers

Run from the repository root. Change `$model` and `$structuredModel` to your configured aliases and set the token-limit fields to each alias's native parameter. The examples omit `temperature` for deployments that reject that field. The admin token and one-time team keys stay in shell variables. Each provisioned verification key expires in two hours.

```powershell
$PSNativeCommandUseErrorActionPreference = $true
$ErrorActionPreference = 'Stop'
$model = 'primary'
$structuredModel = 'primary'
$tokenLimitField = 'max_completion_tokens'
$structuredTokenLimitField = 'max_completion_tokens'
$adminToken = uv run --locked python -c "from tomato.control.app import ControlSettings; print(ControlSettings().admin_token.get_secret_value())"
$admin = @{ Authorization = "Bearer $adminToken" }
$runId = [guid]::NewGuid().ToString('N').Substring(0, 8)

function Assert-Status($Reply, [int]$Expected) {
    if ($Reply.StatusCode -ne $Expected) {
        $code = try { ($Reply.Content | ConvertFrom-Json).error.code } catch { 'unreadable' }
        throw "Expected HTTP $Expected, received $($Reply.StatusCode) ($code)"
    }
}
function Invoke-TomatoAdmin([string]$Path, [string]$Method = 'Get', $Body = $null) {
    $argsMap = @{
        Uri = "$control$Path"; Method = $Method; Headers = $admin
        TimeoutSec = 5; SkipHttpErrorCheck = $true
    }
    if ($null -ne $Body) {
        $argsMap.ContentType = 'application/json'
        $argsMap.Body = $Body | ConvertTo-Json -Depth 30 -Compress
    }
    Invoke-WebRequest @argsMap
}
function New-TomatoTeam([string]$Suffix) {
    $created = Invoke-TomatoAdmin '/admin/teams' Post @{ name = "Phase 3 $runId $Suffix" }
    Assert-Status $created 201
    $id = ($created.Content | ConvertFrom-Json).id
    $issued = Invoke-TomatoAdmin "/admin/teams/$id/keys" Post @{
        name = "Verification $Suffix"; rpm = 30
        expires_at = [DateTimeOffset]::UtcNow.AddHours(2).ToString('o')
    }
    Assert-Status $issued 201
    $key = ($issued.Content | ConvertFrom-Json).api_key
    if (-not $key) { throw 'The control plane did not issue a key.' }
    return @{ Id = $id; Headers = @{ Authorization = "Bearer $key" } }
}
function Invoke-TomatoChat($Team, [string]$Prompt, [hashtable]$Options = @{}, [switch]$Structured) {
    if (-not $ConfirmPhase3Paid) { throw 'Set $ConfirmPhase3Paid = $true to authorize live chat.' }
    $body = @{
        model = $model
        messages = @(@{ role = 'user'; content = $Prompt })
    }
    if ($Structured) {
        $body.model = $structuredModel
        $body[$structuredTokenLimitField] = 256
    } else {
        $body[$tokenLimitField] = 128
    }
    foreach ($field in $Options.Keys) { $body[$field] = $Options[$field] }
    Invoke-WebRequest -Method Post -Uri "$gateway/v1/chat/completions" -Headers $Team.Headers -ContentType 'application/json' -Body ($body | ConvertTo-Json -Depth 30 -Compress) -SkipHttpErrorCheck -TimeoutSec 100
}
function Wait-TomatoTrace($Team, $Reply) {
    $id = @($Reply.Headers['X-Request-ID'])[0]
    if (-not $id) { throw 'Missing X-Request-ID.' }
    $clock = [Diagnostics.Stopwatch]::StartNew()
    do {
        $trace = Invoke-TomatoAdmin "/admin/traces/${id}?team_id=$($Team.Id)"
        if ($trace.StatusCode -eq 200) { return ($trace.Content | ConvertFrom-Json) }
        Assert-Status $trace 404
        Start-Sleep -Milliseconds 200
    } while ($clock.Elapsed.TotalSeconds -lt 30)
    throw "Trace $id did not arrive within the 30-second polling window."
}
function Assert-TomatoCache($Trace, [string]$Expected) {
    if ($Trace.details.cache_status -ne $Expected) {
        throw "Expected cache state $Expected, got $($Trace.details.cache_status) ($($Trace.details.cache_reason))"
    }
}
function Read-TomatoText($Reply) {
    Assert-Status $Reply 200
    $content = ($Reply.Content | ConvertFrom-Json).choices[0].message.content
    if ([string]::IsNullOrWhiteSpace($content)) { throw 'The completion had no text.' }
    return $content
}

$ConfirmPhase3Paid = $false
$team = New-TomatoTeam 'cache and guards'
$other = New-TomatoTeam 'isolation'
```

### 8. Verify the cold miss and exact hit

**This block can incur charges.** Set the opt-in yourself. Start with a fresh team at the normal TTL.

```powershell
$ConfirmPhase3Paid = $true
$seed = 'What is an eclipse?'
$cold = Invoke-TomatoChat $team $seed
$coldText = Read-TomatoText $cold
$tCold = Wait-TomatoTrace $team $cold
Assert-TomatoCache $tCold miss
$exact = Invoke-TomatoChat $team $seed
$exactText = Read-TomatoText $exact
$tExact = Wait-TomatoTrace $team $exact
Assert-TomatoCache $tExact exact
if ($exactText -cne $coldText -or @($tExact.attempts).Count -ne 0) {
    throw 'The exact hit must replay the stored answer and make zero attempts.'
}
```

A cold miss should show an embedding and generation. An exact hit should have zero newly reported generation tokens. If the cold request bypasses the cache, inspect the trace reason, embedding availability, provider usage and route provenance before proceeding.

### Azure embedding connection failure and fix

The operator reproduced Step 8 twice through the gateway, including after a direct HTTPX embedding succeeded with the same Azure v1 endpoint, key, deployment and requested width. The direct request returned HTTP 200, a 1536-element vector and five prompt and total tokens. Both gateway requests fell back to generation and returned HTTP 200. The embedding attempts took 1071.5 ms and 1082.9 ms, recorded `transport` and released their reservations. The separate Azure generation attempts succeeded and confirmed usage.

The adapter resolves the relative `embeddings` path against the normalized Azure v1 base URL. It sends `api-key`, the configured deployment as `model`, the input and dimensions, plus `encoding_format: float`. It requests identity encoding, streams the bounded response and validates the vector and usage. The earlier adapter recorded HTTPX `ConnectError` and `ConnectTimeout` as `transport` with a released reservation. That places the historical failures in connection setup. The exact exception and substage were unavailable in those traces.

The operator reproduced the failure with the real adapter's connection-only probe and the original 1-second connect, 2-second read and 3-second total settings. Probe 1 recorded `connection.connect_tcp.failed` at 1041.2 ms with `ConnectTimeout → TimeoutError → CancelledError`. Probes 2 and 3 completed TCP and TLS at 705 ms and 695 ms. With the 5/5/8-second settings, all five operator probes completed. Probe 5 needed 1272 ms for TCP setup alone. These probes establish that a one-second connect allowance was too short for some connections in the operator's environment. They did not send embedding requests.

The Python settings, Compose fallbacks and environment template now agree on these defaults. Existing explicit environment overrides take precedence.

| Environment setting | Default | Accepted seconds |
| --- | ---: | --- |
| `EMBEDDING_CONNECT_TIMEOUT_SECONDS` | 5 | Greater than 0 and at most 30 |
| `EMBEDDING_READ_TIMEOUT_SECONDS` | 5 | Greater than 0 and at most 60 |
| `EMBEDDING_DEADLINE_SECONDS` | 8 | Greater than 0 and at most 90 |

The whole-operation deadline can expire before any individual phase allowance, and the original gateway deadline also applies. An eligible lookup can dispatch one embedding. Connection timeouts now record `connect_timeout`. Other connection errors still record `transport`. Both release the reservation and preserve normal generation admission. When the provider may have received the request and usage is unavailable, the existing unconfirmed hold behavior still applies. Existing trace fields and historical records retain their original format.

The embedding and generation clients use separate pools with `trust_env=False`. The operator's reproduced TCP timeout establishes the connection-budget defect without changing proxy, TLS or authentication settings. [HTTPX timeouts](https://www.python-httpx.org/advanced/timeouts/) · [HTTPX environment settings](https://www.python-httpx.org/environment_variables/)

The earlier adapter tests injected `httpx.MockTransport`. They checked URL, headers, payload and parsing without opening a socket. The new loopback tests stall the TLS handshake with the real HTTPX transport and cover both the connection timeout and the outer deadline. Gateway regressions inject both kinds of connection failure through the real adapter and verify one embedding attempt, release of the PostgreSQL reservation, a successful generation and the sanitized persisted trace. All of these tests passed in the 197-test non-live run. The effective Compose defaults and a fresh local settings load both returned 5/5/8. This follow-up made zero paid provider calls.

#### Operator diagnostic

Run in PowerShell 7 from the repo root with the same `.env` and terminal settings as the gateway. If `.env` contains the earlier timeout values, set the three variables to `5`, `5` and `8` or remove the overrides. Restart the gateway to pick up the settings. The connection-only command attaches an HTTPX trace hook to the real adapter and stops before any HTTP headers are sent. It prints only transport phase names, elapsed milliseconds, exception class names and numeric OS or certificate codes. It never prints URLs, keys, prompts or Azure response bodies. [HTTPX trace extension](https://www.python-httpx.org/advanced/extensions/#trace)

```powershell
$embeddingDiagnostic = @'
import asyncio
import json
import logging
import sys
import time

import uvicorn

from tomato.gateway.app import create_app
from tomato.gateway.providers.config import GatewaySettings
from tomato.gateway.providers.embedding import AzureEmbedding
from tomato.gateway.resilience.errors import ProviderError


class StopBeforeHttp(Exception):
    pass


def error_types(error):
    chain = []
    while error is not None and len(chain) < 8:
        numeric = {
            key: value
            for key in ("errno", "winerror", "verify_code")
            if isinstance(value := getattr(error, key, None), int)
        }
        chain.append({"type": type(error).__name__, **numeric})
        error = error.__cause__ or error.__context__
    return chain


def measured_adapter(settings, *, stop_before_http):
    adapter = AzureEmbedding(settings)

    async def attach(request):
        started = time.perf_counter()

        async def trace(event, info):
            if stop_before_http and event.endswith("send_request_headers.started"):
                raise StopBeforeHttp
            if event.startswith(("connection.connect_tcp.", "connection.start_tls.")) or (
                event.endswith(".failed") and event.startswith("http11.")
            ):
                print(json.dumps({
                    "phase": event,
                    "ms": round((time.perf_counter() - started) * 1000, 1),
                    "causes": error_types(info.get("exception")),
                }), flush=True)
            if stop_before_http and event.endswith("start_tls.complete"):
                raise StopBeforeHttp

        request.extensions["trace"] = trace

    adapter.client.event_hooks["request"].append(attach)
    return adapter


async def probe(settings):
    adapter = measured_adapter(settings, stop_before_http=True)
    try:
        await adapter.embed("Define osmosis.")
    except StopBeforeHttp:
        print("Stopped before HTTP request headers.")
    except ProviderError as error:
        print(json.dumps({"category": error.category, "nonbillable": error.nonbillable}))
    finally:
        await adapter.aclose()


logging.getLogger("httpx").setLevel(logging.WARNING)
settings = GatewaySettings()
print(json.dumps({
    "connect_seconds": settings.embedding_connect_timeout_seconds,
    "read_seconds": settings.embedding_read_timeout_seconds,
    "deadline_seconds": settings.embedding_deadline_seconds,
}), flush=True)
if "--gateway" in sys.argv:
    app = create_app(settings, embedding_factory=lambda s: measured_adapter(s, stop_before_http=False))
    uvicorn.run(app, host="127.0.0.1", port=8000, access_log=False)
else:
    asyncio.run(probe(settings))
'@

uv run --locked python -c $embeddingDiagnostic
```

If the connection-only command reports `connection.connect_tcp.failed` or `connection.start_tls.failed`, retain the printed phase and exception types. A `ConnectTimeout` identifies which connect stage exhausted its allowance. A `ConnectError` with a certificate or OS cause points to a different failure path. A successful probe means the connection worked at the time of the check.

If the connection-only command succeeds and you choose to make a billable diagnostic, stop the existing gateway with Ctrl+C. In the diagnostic terminal, run the instrumented gateway. It uses production dispatch, settlement and cache handling with an extra local trace hook. Keep the control plane and worker up.

```powershell
uv run --locked python -c $embeddingDiagnostic --gateway
```

Wait for the gateway at `http://127.0.0.1:8000/readyz`. In the runbook request shell, provision a fresh team and issue only the first cold request. **This request may incur embedding and generation charges.** Save the sanitized console phase and cause output along with the matching admin trace.

```powershell
$ConfirmPhase3Paid = $true
$diagnosticTeam = New-TomatoTeam 'embedding diagnosis'
$diagnosticReply = Invoke-TomatoChat $diagnosticTeam 'What is an eclipse?'
Assert-Status $diagnosticReply 200
$diagnosticTrace = Wait-TomatoTrace $diagnosticTeam $diagnosticReply
$diagnosticTrace.details | Select-Object cache_status,cache_reason
$diagnosticTrace.attempts | Select-Object operation_kind,provider,failure,latency_ms,usage_state
$ConfirmPhase3Paid = $false
```

A successful cold trace should show `miss` with a confirmed embedding and successful generation. An embedding connection failure should still return the successful generation response, with `embedding_unavailable` and a released embedding reservation. End after the cold request if it reproduces the failure. Stop the instrumented gateway and use the regular Step 5 startup command afterward.


### 9. Verify semantic lookup with different wording

**This block can incur charges.** A genuine hit uses an Azure embedding and compatible anchors. A below-threshold miss is a valid live result. Keep the threshold and prompt selection fixed and record the observed outcome. The optional isolated diagnostic reports measured pair cosine even for below-threshold misses.

```powershell
$semantic = Invoke-TomatoChat $team 'Define eclipse.'
$semanticText = Read-TomatoText $semantic
$tSemantic = Wait-TomatoTrace $team $semantic
$kinds = @($tSemantic.attempts | ForEach-Object { $_.operation_kind })
if ('embedding' -notin $kinds) { throw 'The semantic probe did not dispatch an embedding.' }
switch ($tSemantic.details.cache_status) {
    'semantic' {
        if ($semanticText -cne $coldText -or $kinds.Count -ne 1) {
            throw 'A semantic hit must replay the answer with one embedding and no generation.'
        }
    }
    'miss' {
        if ('generation' -notin $kinds) { throw 'The miss did not generate an answer.' }
    }
    default { throw "Unexpected semantic probe outcome $($tSemantic.details.cache_status)." }
}
$tSemantic.details | Select-Object cache_status,cache_reason,similarity
```

### 10. Verify team isolation

**This block can incur charges.** The second team receives a cold miss for the first team's exact wording. The control-plane trace lookup also rejects the wrong team.

```powershell
$foreign = Invoke-TomatoChat $other $seed
$null = Read-TomatoText $foreign
Assert-TomatoCache (Wait-TomatoTrace $other $foreign) miss
Assert-Status (Invoke-TomatoAdmin "/admin/traces/$($tCold.request_id)?team_id=$($other.Id)") 404
```

### 11. Verify rejection of an incompatible neighbor

**This block can incur charges.** Seed the sea-level question and ask the altitude version. Both should miss. `candidate_rejected` shows that a candidate actually crossed the threshold and was rejected by the verifier. An ordinary miss with no reason can occur when Azure does not put the candidate over threshold. The deterministic evaluation separately forces high-similarity incompatible candidates.

```powershell
$neighborSeed = Invoke-TomatoChat $team 'Explain why water boils at 100 °C at sea level.'
$null = Read-TomatoText $neighborSeed
Assert-TomatoCache (Wait-TomatoTrace $team $neighborSeed) miss
$neighbor = Invoke-TomatoChat $team 'Explain why water boils at 100 °C at high altitude.'
$null = Read-TomatoText $neighbor
$tNeighbor = Wait-TomatoTrace $team $neighbor
Assert-TomatoCache $tNeighbor miss
$tNeighbor.details | Select-Object cache_status,cache_reason
```


### 12. Verify TTL expiration separately

Prefer the deterministic integration test. It primes an entry, verifies the configured TTL, moves the entry past expiry inside the disposable database, checks that lookup misses and verifies cleanup. This uses no paid calls. Open a separate terminal and use the [isolated integration setup](#isolated-integration-setup-and-cleanup), then run:

```powershell
uv run --locked python -m pytest -q -m "not live" tests/test_phase3.py::test_expiration_concurrent_insert_and_bypass
```

**Optional manual expiry test, which can incur charges.** In the gateway terminal, stop the process with Ctrl+C, override the TTL for that terminal and restart the gateway. Wait for `/readyz` in the request terminal.

```powershell
$normalTtlOverride = $env:CACHE_TTL_SECONDS
$env:CACHE_TTL_SECONDS = '60'
uv run --locked uvicorn tomato.gateway.app:create_app --factory --host 127.0.0.1 --port 8000 --no-access-log
```

Use a fresh team. Once the seed trace appears, the cache write has finished. Replay immediately while the entry remains live. The age timer covers the 60-second lifetime starting at the seed response. Wait past it, then request the identical prompt again.

```powershell
$ttlTeam = New-TomatoTeam 'TTL only'
$ttlPrompt = 'What is thermal inertia?'
$ttlSeed = Invoke-TomatoChat $ttlTeam $ttlPrompt
$ttlAge = [Diagnostics.Stopwatch]::StartNew()
Assert-Status $ttlSeed 200
Assert-TomatoCache (Wait-TomatoTrace $ttlTeam $ttlSeed) miss
$ttlBefore = Invoke-TomatoChat $ttlTeam $ttlPrompt
Assert-Status $ttlBefore 200
Assert-TomatoCache (Wait-TomatoTrace $ttlTeam $ttlBefore) exact
$ttlRemaining = 61 - $ttlAge.Elapsed.TotalSeconds
if ($ttlRemaining -gt 0) { Start-Sleep -Seconds $ttlRemaining }
$ttlAfter = Invoke-TomatoChat $ttlTeam $ttlPrompt
Assert-Status $ttlAfter 200
Assert-TomatoCache (Wait-TomatoTrace $ttlTeam $ttlAfter) miss
```

Restore the gateway terminal even if a check failed. Stop the short-TTL process, restore the previous environment value, restart and repeat Step 6 to confirm the normal TTL.

```powershell
if ($null -eq $normalTtlOverride) {
    Remove-Item Env:CACHE_TTL_SECONDS -ErrorAction SilentlyContinue
} else {
    $env:CACHE_TTL_SECONDS = $normalTtlOverride
}
uv run --locked uvicorn tomato.gateway.app:create_app --factory --host 127.0.0.1 --port 8000 --no-access-log
```

### 13. Verify blocked topics and cache policy changes

Change the first team's policy to block the seeded topic. The request should return `blocked_topic` with no upstream attempts. Change to another policy and replay the same wording to verify a cache miss across policy versions. **That last replay can incur charges.**

```powershell
Assert-Status (Invoke-TomatoAdmin "/admin/teams/$($team.Id)" Patch @{ blocked_topics = @('eclipse') }) 200
$blocked = Invoke-TomatoChat $team $seed
Assert-Status $blocked 400
$tBlocked = Wait-TomatoTrace $team $blocked
if ($tBlocked.error_code -ne 'blocked_topic' -or @($tBlocked.attempts).Count -ne 0) {
    throw 'The blocked prompt must fail before cache access and paid dispatch.'
}
Assert-Status (Invoke-TomatoAdmin "/admin/teams/$($team.Id)" Patch @{ blocked_topics = @('fictional blocked phrase') }) 200
$allowed = Invoke-TomatoChat $team $seed
$null = Read-TomatoText $allowed
Assert-TomatoCache (Wait-TomatoTrace $team $allowed) miss
```

### 14. Verify synthetic PII redaction

The deterministic provider-boundary test proves which strings reach the provider. Run it on isolated services with no provider charges.

```powershell
uv run --locked python -m pytest -q -m "not live" tests/test_guardrails.py tests/test_phase3.py -k "redact or exposure"
```

**Optional live request, which can incur generation charges.** Use synthetic email, phone, Aadhaar-like and PAN-like data. Check the trace redaction count, absence of the originals from the returned text and absence of embedding attempts. The live trace records the guardrail outcome. The mock test supplies direct provider-input evidence.

```powershell
$syntheticValues = @('sample@example.invalid', '+91 90000 00000', '2222 3333 4444', 'ZZZPZ0000Z')
$pii = Invoke-TomatoChat $team ("Reply with OK. Synthetic fixtures: " + ($syntheticValues -join ', '))
$piiText = Read-TomatoText $pii
$tPii = Wait-TomatoTrace $team $pii
Assert-TomatoCache $tPii bypass
if ($tPii.details.redaction_count -lt 4 -or 'embedding' -in $tPii.attempts.operation_kind) {
    throw 'Expected four recognized values and no embedding.'
}
foreach ($value in $syntheticValues) {
    if ($piiText.Contains($value) -or ($tPii | ConvertTo-Json -Depth 20).Contains($value)) {
        throw 'A synthetic value reappeared in response content or trace.'
    }
}
```

### 15. Verify a bounded nested JSON Schema response

**This step can incur generation and repair charges.** Choose a deployment configured for `json_schema`. This strict object uses a local definition and a required nullable field. If the deployment rejects the schema, record the sanitized error and verify provider support. The deterministic tests exercise the same gateway features independently of live acceptance.

```powershell
$format = @{
    type = 'json_schema'
    json_schema = @{
        name = 'distance_measurement'; strict = $true
        schema = @{
            type = 'object'; required = @('measurement'); additionalProperties = $false
            properties = @{ measurement = @{ '$ref' = '#/$defs/Measurement' } }
            '$defs' = @{
                Measurement = @{
                    type = 'object'; required = @('value', 'unit'); additionalProperties = $false
                    properties = @{
                        value = @{ type = 'integer' }
                        unit = @{ anyOf = @(@{ type = 'string' }, @{ type = 'null' }) }
                    }
                }
            }
        }
    }
}
$schemaPrompt = 'Return a measurement with value 12 and unit null.'
function Assert-Measurement([string]$Text) {
    $value = $Text | ConvertFrom-Json -AsHashtable
    if (-not $value.Contains('measurement') -or $value.Count -ne 1 -or
        -not $value.measurement.Contains('unit') -or $value.measurement.Count -ne 2 -or
        $value.measurement.value -ne 12 -or $null -ne $value.measurement.unit) {
        throw 'The structured response did not contain the requested measurement.'
    }
}
$structuredReply = Invoke-TomatoChat $team $schemaPrompt @{ response_format = $format } -Structured
Assert-Measurement (Read-TomatoText $structuredReply)
$tStructured = Wait-TomatoTrace $team $structuredReply
if ($tStructured.details.schema_status -ne 'valid') { throw 'Expected valid schema status.' }
```

### 16. Verify structured SSE and terminal delivery

**This step can incur generation and repair charges.** Verify the last data event is `[DONE]`, an earlier frame terminates the choice, and the concatenated content validates. This checks the terminal contract. The mocked repair case verifies that an invalid initial answer never commits.

```powershell
$sse = Invoke-TomatoChat $team $schemaPrompt @{
    response_format = $format; stream = $true; stream_options = @{ include_usage = $true }
} -Structured
Assert-Status $sse 200
if (@($sse.Headers['Content-Type'])[0] -notlike 'text/event-stream*') {
    throw 'Expected an SSE response.'
}
$data = @($sse.Content -split '\r?\n' | Where-Object { $_.StartsWith('data: ') } |
    ForEach-Object { $_.Substring(6) })
if ($data.Count -lt 3 -or $data[-1] -cne '[DONE]' -or
    @($data | Where-Object { $_ -ceq '[DONE]' }).Count -ne 1) {
    throw 'Missing or repeated terminal SSE event.'
}
$frames = @($data[0..($data.Count - 2)] | ForEach-Object { $_ | ConvertFrom-Json })
$choices = @($frames | ForEach-Object { $_.choices })
if ('stop' -notin $choices.finish_reason -or @($frames | Where-Object error).Count) {
    throw 'The stream did not end with a successful terminal choice.'
}
Assert-Measurement (($choices | ForEach-Object { $_.delta.content }) -join '')
$tSse = Wait-TomatoTrace $team $sse
if ($tSse.error_code -or $tSse.details.schema_status -ne 'valid') {
    throw 'A completed structured stream should have a valid, error-free trace.'
}
```

### 17. Verify repair deterministically

Use the isolated setup. The mock tests exercise invalid generations, successful repair, a second invalid generation with no third attempt, and independently settled usage before SSE. A live model may produce valid JSON on its first attempt.

```powershell
uv run --locked python -m pytest -ra -m "not live" tests/test_structured_schema.py tests/test_phase3.py -k "schema or repair or structured"
```

### 18. Verify usage and exact INR charges

Use the verification team during the same UTC billing month and one short run with fewer than 100 attempts. If the checks cross a month boundary, request each month with `window_start=YYYY-MM-01` and reconcile separately. The command reads raw JSON directly into Python Decimal, verifies each priced confirmed row with the original recorded unit rates and FX, and compares window totals. It also checks that each selected request's durable IDs and provider-reported counts match its trace. The cold request should have generation and embedding rows. The exact hit should have none. A semantic hit should have one embedding row. A live repair, if it happened, should have independent generations in the same request trace. The deterministic repair tests verify that case without paid requests.

```powershell
$usage = Invoke-TomatoAdmin "/admin/teams/$($team.Id)/usage?limit=100"
Assert-Status $usage 200
$verify = @'
import json
import sys
from decimal import Decimal, ROUND_HALF_UP, localcontext

packet = json.load(sys.stdin)
balance = json.loads(packet["raw_usage"], parse_float=Decimal)
rows = balance["attempts"]
assert balance["next_offset"] is None, "Fetch all pages before comparing totals."
confirmed = [row for row in rows if row["state"] == "confirmed"]
with localcontext() as ctx:
    ctx.prec = 64
    for row in confirmed:
        price = row["pricing"]
        assert None not in (row["charge_inr"], price["input_per_million"], price["output_per_million"]), "Configure both route prices to verify the charge."
        raw = (
            row["prompt_tokens"] * Decimal(price["input_per_million"])
            + row["completion_tokens"] * Decimal(price["output_per_million"])
        ) * Decimal(price["fx_to_inr"]) / 1_000_000
        assert Decimal(row["charge_inr"]) == raw.quantize(Decimal("1e-20"), rounding=ROUND_HALF_UP), row["reservation_id"]
        if row["operation_kind"] == "embedding":
            assert row["completion_tokens"] == 0
    assert Decimal(balance["confirmed_inr"]) == sum(Decimal(row["charge_inr"]) for row in confirmed)
    assert balance["confirmed_tokens"] == sum(row["total_tokens"] for row in confirmed)
counts = ("prompt_tokens", "completion_tokens", "total_tokens")
for trace in packet["traces"]:
    recorded = {row["reservation_id"]: row for row in rows if row["request_id"] == trace["request_id"]}
    attempts = {item["reservation_id"]: item for item in trace["attempts"]}
    assert recorded.keys() == attempts.keys(), trace["request_id"]
    for reservation, item in attempts.items():
        row = recorded[reservation]
        assert row["operation_kind"] == item["operation_kind"]
        assert row["state"] == item["usage_state"]
        if row["state"] == "confirmed":
            assert tuple(row[field] for field in counts) == (
                item["actual_prompt_tokens"], item["actual_completion_tokens"], item["actual_tokens"]
            )
        elif row["state"] == "unconfirmed":
            assert all(row[field] is None for field in counts)
    state = trace["details"]["cache_status"]
    if state == "exact":
        assert not recorded
    if state == "semantic":
        assert [row["operation_kind"] for row in recorded.values()] == ["embedding"]
    print(trace["request_id"], state, [row["operation_kind"] for row in recorded.values()])
print("Verified INR", balance["confirmed_inr"], "confirmed tokens", balance["confirmed_tokens"])
'@
@{
    raw_usage = $usage.Content
    traces = @($tCold, $tExact, $tSemantic, $tStructured, $tSse)
} | ConvertTo-Json -Depth 35 -Compress | uv run --locked python -c $verify
```

Describe missing usage as unknown or unconfirmed. Keep configured unit-rate settlement distinct from provider invoice totals. For public JSON and SSE usage checks, see the [Phase 2 operator verification](PHASE_2_REPORT.md#verification).

### 19. Verify trace and metrics rollups

Each chat check polls for a persisted trace with a bounded deadline. The isolated team should have at least one exact hit and one guardrail rejection after Steps 8 and 13. The intentional blocked request counts as an error. The successful SSE request has no trace error. Spend comes from the ledger.

```powershell
$end = [uri]::EscapeDataString([DateTimeOffset]::UtcNow.AddMinutes(1).ToString('o'))
$reply = Invoke-TomatoAdmin "/admin/metrics?team_id=$($team.Id)&end=$end"
Assert-Status $reply 200
$stats = $reply.Content | ConvertFrom-Json
if ($stats.cache_exact_hits -lt 1 -or $stats.guardrail_rejections -lt 1) {
    throw 'Expected the exact hit and guardrail rejection in persisted metrics.'
}
$stats | Select-Object requests,errors,error_rate,p50_ms,p95_ms,cache_exact_hits,cache_semantic_hits,cache_misses,cache_bypasses,cache_hit_rate,eligible_cache_hit_rate,schema_repairs,embedding_inr,generation_inr
$ConfirmPhase3Paid = $false
```

Cache hit rate divides hits by all matching traces. Eligible hit rate divides hits by hits plus completed misses. Repair success rate divides successful repairs by started repairs. Optionally deactivate the verification teams with `PATCH /admin/teams/{team_id}` and `active=false` to leave their accounting and trace evidence available.

## Isolated integration setup and cleanup

Use a separate PowerShell terminal for these commands. The PostgreSQL fixture requires an empty database with a name ending in `_test`. Create a fresh database on the Compose PostgreSQL instance. Use a disposable Redis container with an automatically assigned loopback port. It has its own server and cannot share development RPM keys, breaker state, streams or consumer groups. The Redis fixture accepts any real test endpoint supplied through `TOMATO_TEST_REDIS_URL`. CI uses its own service container.

### Setup

```powershell
$PSNativeCommandUseErrorActionPreference = $true
$ErrorActionPreference = 'Stop'
docker compose up -d --wait db redis
$suffix = [guid]::NewGuid().ToString('N').Substring(0, 10)
$testDb = "tomato_p3_${suffix}_test"
$testRedis = "tomato-p3-test-$suffix"
docker compose exec -T db createdb -U tomato $testDb
$env:TOMATO_TEST_DATABASE_URL = uv run --locked python -c "import sys; from sqlalchemy.engine import make_url; from tomato.config import DatabaseSettings; u=make_url(DatabaseSettings().database_url.get_secret_value()); print(u.set(database=sys.argv[1]).render_as_string(hide_password=False))" $testDb
docker run -d --rm --name $testRedis -p '127.0.0.1::6379' --health-cmd 'redis-cli ping' --health-interval 1s --health-timeout 1s redis:7.4.12-alpine | Out-Null

$clock = [Diagnostics.Stopwatch]::StartNew()
do {
    $health = docker inspect --format '{{.State.Health.Status}}' $testRedis
    if ($health -eq 'healthy') { break }
    Start-Sleep -Milliseconds 200
} while ($clock.Elapsed.TotalSeconds -lt 15)
if ($health -ne 'healthy') { throw 'The isolated Redis container is unready.' }
$binding = docker port $testRedis '6379/tcp'
if ($binding -notmatch '^127\.0\.0\.1:(\d+)$') { throw "Unexpected Redis binding $binding" }
$testPort = [int]$Matches[1]
$devBinding = docker compose port redis 6379
if ($testPort -eq [int]($devBinding -split ':' | Select-Object -Last 1)) {
    throw 'The test and development Redis ports must differ.'
}
$isolatedId = docker exec $testRedis redis-cli --raw INFO server | Select-String '^run_id:'
$developmentId = docker compose exec -T redis redis-cli --raw INFO server | Select-String '^run_id:'
if (-not $isolatedId -or -not $developmentId -or $isolatedId.Line -eq $developmentId.Line) {
    throw 'Could not confirm separate Redis server identities.'
}
$env:TOMATO_TEST_REDIS_URL = "redis://127.0.0.1:$testPort/0"
"Disposable test targets $testDb and $($env:TOMATO_TEST_REDIS_URL)"
```

The setup verifies that the container has a separate host port and a different Redis server ID. If you configured external Redis for local services, also compare against their effective `REDIS_URL` and `TOMATO_CONTAINER_REDIS_URL` and keep those settings pointed at their development endpoints. Keep both test URLs scoped to this terminal. The trace redelivery test also uses a unique test stream and dead-letter key. Avoid running other suites against the same test targets concurrently.

### Full non-live suite

```powershell
uv sync --locked
uv lock --check
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked python -m pytest -ra -m "not live"
docker compose config --quiet
```

Confirm the report has database and Redis tests with no infrastructure skips. The suite exercises a real upgrade, downgrade, re-upgrade and drift check. Only its isolated fixture cleans synthetic records.

### Operator live verification and Azure calibration results

After the embedding timeout fix, the operator reported that the complete live Phase 3 verification passed. In the original diagnostic at threshold 0.95, Azure embedded all three pairs successfully. The measured cosines were **0.7866127457** for `equivalent-11`, **0.8870727888** for `equivalent-16` and **0.8869038735** for `neighbor-16`. All three missed. These samples motivated calibration and do not establish an acceptance rate.

The operator ran the expanded calibration with Azure OpenAI text-embedding-3-large at 1536 dimensions. The calibration partition selected **0.80**, which was then evaluated on the held-out partition.

| Partition | Equivalent pairs accepted | Wrong hits on misleading pairs |
| --- | ---: | ---: |
| Calibration | 10/10 | 0/10 |
| Held-out | 12/15 | 0/15 |
| Overall | 22/25 (88%) | 0/25 |

Observed precision was 100% and the false acceptance rate was 0% on these pairs. The deterministic verifier rejected 16 above-threshold misleading pairs, including `neighbor-14` with cosine similarity **0.9613294005394051**. All **99** real embedding operations settled as confirmed, for an exact ledger charge of **INR 0.00890630**. The operator demonstrated a semantic hit with real Azure vectors and PostgreSQL/pgvector, using mocked generation. The hit's only billed operation was the embedding.

The operator then repeated the complete live verification with the gateway configured at **0.80**. All **12 checks** passed. The near-neighbor request missed with `candidate_rejected`, confirming that the actual Azure vector crossed the threshold and the deterministic verifier rejected it. The tested live paraphrase still missed, which is a valid outcome and is not reported as a live-generation semantic hit. The exact hit made no upstream attempts. Both verification teams had **15 confirmed operations**, **1,088 confirmed tokens** and **zero unconfirmed attempts** in total, with a combined configured-rate ledger charge of **INR 1.12550880**. The earlier real-vector diagnostic provides the separate embedding-only hit evidence.

An independent review reproduced implicit freshness queries being admitted by the earlier classifier without explicit markers such as "current" or "today". The follow-up narrows ambiguous bare requests for changing observations (such as clock time, dates, environmental readings and monetary valuations), while preserving explicit concept definitions and other supported stable questions. It adds classifier tests and a repeated-request service regression that verifies bypass, generation-only accounting, different provider responses and no cache rows. The narrower eligibility gate runs before exact and semantic lookup; previously stored entries for these now-ineligible requests cannot be served. This is a conservative lexical heuristic, not a universal freshness classifier. No Azure recalibration is required for the existing fixture because its intent classifications are unchanged.

These operator-provided results are separate from the historical synthetic evaluation. The 0.80 default reflects the tested deployment and dimensions. Recalibrate when either changes.

### Optional paid Azure threshold calibration

The expanded diagnostic uses all **25 equivalent pairs** and **25 misleading near neighbors** in the existing labelled fixture. It keeps the original split of ten pairs per label for calibration and fifteen per label for held-out evaluation. The twenty bypass and isolation cases remain in the existing regression evaluation.

1. Seed one eligible answer per distinct left-side prompt through the test gateway, with mocked generation. The one shared seed in the current fixture is embedded once and reused within the disposable test team. The harness removes each probe's cache write before replaying the pair or reusing its seed. Each comparison sees only its own seed. The fixture has **99 distinct embedding inputs**. The harness checks the planned inputs before dispatch and guards against duplicate calls and calls beyond the hard cap of **100** at runtime.
2. Run calibration queries with real Azure embeddings at the lowest sweep threshold, 0.70. Reuse each resulting vector across thresholds **0.70, 0.75, 0.80, 0.85, 0.90, 0.93 and 0.95** using the real tenant-scoped pgvector search and deterministic candidate verifier. Each raw cosine comes from PostgreSQL. A replay makes zero additional provider requests and creates zero accounting rows.
3. Among thresholds with zero calibration wrong hits and at least one valid hit, select the one that accepts the most valid pairs. Break ties in favor of the highest threshold. Freeze it before dispatching any held-out query. If no threshold qualifies, report no candidate and use 0.95 as the held-out baseline.
4. Run held-out requests through the real gateway cache path at the frozen threshold. Report any wrong hits and valid misses without retuning. The candidate passes this fixture's held-out check only if there is at least one valid held-out hit and zero held-out wrong hits. A recorded hit includes its live threshold and request ID. The harness checks that the request's only ledger row is a confirmed embedding. A held-out hit is preferred as evidence. A calibration hit, if reported, identifies the threshold at which it was served. If no valid request hits, the report shows no hit evidence.

The command prints JSON records for pair scores and outcomes, per-label minimum/median/maximum scores, valid-paraphrase acceptance, wrong hits, precision, false acceptance rate and verifier rejections. Precision is null when no result is served from the cache. False acceptance divides wrong hits by the number of misleading pairs. A candidate rejection is counted only when pgvector selected a candidate and the existing verifier rejected it. The embedding cost summary uses the confirmed durable ledger charges and counts by settlement state. Charges use actual reported usage and the configured price and FX snapshot. Mocked generation entries are excluded from the reported cost.

**This command can incur up to 100 Azure embedding charges. The current fixture plans 99.** Run the isolated setup above in PowerShell with an empty `_test` database and disposable Redis. Configure the Azure v1 endpoint/key, embedding deployment, dimensions, positive input price, currency and FX as in Step 2. The diagnostic uses the listed sweep thresholds and the frozen candidate, while the running gateway's configured threshold remains in place. Test generation is mocked. Local gateway and control plane processes are unnecessary.

```powershell
$calibrationLog = Join-Path ([IO.Path]::GetTempPath()) 'tomato-azure-cache-calibration.txt'
uv run --locked python -m scripts.verify_semantic_cache_azure --confirm-paid |
    Tee-Object -FilePath $calibrationLog
```

After the command finishes, save the results and use the cleanup block. The paired fixture measures one seed per lookup. Production hit rates, multi-candidate behavior, answer quality and safety outside the labelled examples require separate evaluation.

The non-live calibration regression ran all 50 pairs through PostgreSQL/pgvector and Redis with synthetic vectors. It dispatched exactly 99 mocked embeddings, verified a held-out hit with one confirmed embedding reservation and checked the exact embedding cost total. This run exercised the methodology and accounting. It provides no Azure score or acceptance evidence. No paid provider calls were made during the calibration implementation.

### Cleanup

Run in the terminal that created the test resources after the last test finishes. The cleanup targets the generated names only. If setup or a suite aborted, clean those same disposable names before preparing new ones.

```powershell
if ($testRedis -notmatch '^tomato-p3-test-[a-f0-9]{10}$' -or
    $testDb -notmatch '^tomato_p3_[a-f0-9]{10}_test$') {
    throw 'Disposable test names are missing.'
}
docker stop $testRedis | Out-Null
docker compose exec -T db dropdb -U tomato --if-exists $testDb
Remove-Item Env:TOMATO_TEST_DATABASE_URL,Env:TOMATO_TEST_REDIS_URL
```

