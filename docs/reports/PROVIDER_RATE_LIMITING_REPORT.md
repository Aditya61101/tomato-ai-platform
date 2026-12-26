# Distributed provider rate limiting

## Request flow

Before this change, the gateway authenticated the team key, applied per-key RPM, prepared the redacted request and checked eligible caches. The router ranked compatible aliases by policy and explicit model preference, then acquired a deployment-scoped breaker permit. PostgreSQL reserved the attempt and committed dispatch before the adapter could invoke the provider. Provider results updated health and settled usage. Payable attempts and their outcomes could be reconciled independently of asynchronous traces. Retry and pre-commit fallback ran in this same routing loop. Structured repair re-entered it with the original candidate. Azure embeddings used a separate one-attempt accounting path.

Evaluation pacing uses a Redis `SET NX PX` slot per provider to smooth background dispatch across workers. It applies before the durable evaluation dispatch fence. It cannot account for provider retries, repairs, or requests that enter through chat, registered prompts, the refund agent or Platform Copilot. Those paths now share the gateway's provider quota. The evaluation worker continues to acquire only its pacing slot and persists correlated gateway quota errors as definitive cell failures.

```mermaid
sequenceDiagram
    participant C as Client or evaluation worker
    participant G as Gateway
    participant R as Redis
    participant P as PostgreSQL
    participant U as Provider adapter
    C->>G: Authenticated request
    G->>R: Per-key RPM
    G->>P: Optional exact cache lookup
    opt Eligible semantic lookup
        G->>R: Azure embedding quota
        opt Admitted
            G->>P: Reserve and dispatch embedding
            G->>U: Embed
            G->>P: Settle embedding and look up candidates
        end
    end
    loop Compatible candidate, retry or pinned repair
        G->>R: Breaker permit, then provider quota
        alt Quota denied
            G->>R: Release half-open probe neutrally when held
        else Admitted
            G->>P: Reserve and commit dispatch
            alt No provider invocation
                G->>R: Best-effort release of unused quota
            else Provider invoked
                G->>U: JSON or SSE operation
                G->>P: Settle confirmed usage or preserve recovery state
            end
        end
    end
    G-->>C: JSON or SSE with DONE after successful settlement
    G--)R: Publish request trace asynchronously
```

## Configuration and scope

| Gateway setting | Default and validation |
| --- | --- |
| `PROVIDER_RATE_LIMITS` | Empty JSON object. Keys are `azure_openai`, `gemini`, and `openai`. Each entry requires an integer `rpm` from 1 to 10,000. Omit `tpm` for RPM-only or supply an integer from 1 to 1,000,000,000. Unknown fields and noninteger limits are rejected. |
| `token_mode` | Defaults to `input_and_max_output`. Use `input_only` after verifying how the provider meters the upstream quota. |
| `PROVIDER_QUOTA_REDIS_TIMEOUT_SECONDS` | 0.25 seconds. Must be greater than zero and at most 2 seconds. Redis admission uses the earlier of this operation timeout and the remaining provider and gateway deadlines. |

Use the following values as examples for a mock or staging environment.

```dotenv
PROVIDER_RATE_LIMITS='{"gemini":{"rpm":12,"tpm":200000,"token_mode":"input_only"},"azure_openai":{"rpm":60,"tpm":100000},"openai":{"rpm":30}}'
PROVIDER_QUOTA_REDIS_TIMEOUT_SECONDS=0.25
```

Every replica sharing a deployment Redis database must use the same settings. Each configured provider has one aggregate quota across teams, API keys, aliases and operations. For Azure, generation and embeddings draw from the same allowance. Upstream quotas can be scoped by organization, subscription, project, region, deployment or model. The gateway setting is an operator-supplied safety ceiling for this deployment. Traffic sent directly to a provider or by another Redis namespace uses upstream capacity independently.

These controls measure different events. Evaluation pacing limits background cell dispatches. Provider RPM counts admissions for actual upstream operations, including retries and repair, with bounded cleanup for unused permits. Provider TPM tracks estimated capacity. The existing per-key RPM tracks logical gateway requests. PostgreSQL budgets enforce monthly team token and INR limits and the evaluator aggregate cap.

## Redis admission and token estimates

One Lua operation uses Redis server time. The sorted set records the admission time in milliseconds under the attempt UUID. A hash stores the same UUIDs' weights and a running total. The keys are `tomato:provider:quota:v1:{provider}:attempts` and `tomato:provider:quota:v1:{provider}:weights`. Both expire 60 seconds after the latest fresh admission. The script removes admissions at or before `now - 60,000 ms` and checks the remaining count and weight together. A full window at a wall-clock minute boundary stays full until entries age out.

Each reservation UUID also identifies the provider admission. A duplicate with the original weight returns the original admission while it is live. A new successful call adds one entry, and a rejection adds none. The ordinary path reads maintained counts and subtracts only expired weights. On a TPM denial, the script walks at most 10,000 entries to find when enough weight expires. RPM uses the sorted-set rank that will free a slot. When both limits block a candidate, the later timestamp governs. API delays round up to whole seconds.

The gateway uses its existing Redis connection pool. A configured candidate normally needs one Lua call, and a successful provider operation needs no quota-settlement call. The empty map and unconfigured providers add zero quota network calls.

Generation uses the existing accounting estimate on the prepared redacted candidate, including rendered messages, capability adaptations, and the effective output limit. The conservative mode adds the effective maximum output to the input estimate. The input-only mode uses the byte-based input estimate alone. The candidate shares that estimate with pricing and reservation to avoid repeated serialization. RPM-only quota adds no token estimation work. Azure embeddings reuse the embedding accounting quote and count input only. The estimates govern short-lived capacity. Durable settlement continues to use provider-reported usage and records unavailable usage as such.

## Routing, errors and recovery

The gateway skips quota-denied candidates for the current routing pass and considers existing compatible alternatives. A second alias can still qualify for TPM if its prepared request is smaller. Explicit chat aliases retain their existing preference semantics. Evaluation, tool affinity and structured repair retain their existing route constraints. Local denials do not spend retry counters, release a half-open probe neutrally and leave health and latency observations to real provider operations.

| HTTP | Code | Meaning |
| --- | --- | --- |
| 429 | `provider_quota_exceeded` | Eligible candidates are blocked by temporary local capacity. `Retry-After` uses the earliest feasible candidate. |
| 400 | `provider_quota_request_too_large` | Eligible candidates cannot fit the estimated token weight. |
| 503 | `provider_quota_unavailable` | Configured quota state could not be obtained reliably. |
| 429 | `provider_rate_limit` | A real upstream HTTP 429 under the established retry and accounting policy. |

The gateway keeps the normal error envelope. When a request cannot succeed, existing routing errors take precedence over local quota decisions. This includes the existing budget-over-upstream precedence and a breaker denial when there is no budget or upstream error. Among local decisions, store unavailability takes priority, followed by temporary exhaustion and then permanent oversize. Per-key RPM runs first, and provider quota precedes that candidate's financial admission. The existing overall deadline still returns `request_deadline` when it expires. A pre-commit SSE denial is returned as ordinary JSON. Once SSE has committed, the gateway finishes that stream according to its existing failure contract.

Quota denial produces no financial reservation, hold, charge, tokens or attempt record. If the gateway knows the adapter did not start, it tries to release that exact UUID and weight within the remaining deadline. The operation is idempotent. PostgreSQL handles its existing pre-dispatch financial cleanup and recovery. If Redis admission is ambiguous, the gateway does not retry that command or dispatch the provider. An unused admission may remain until expiry. Once an adapter invocation starts, its quota remains until expiry through upstream errors, timeouts and cancellation. This is independent of whether PostgreSQL releases, confirms or retains the financial hold.

An exact cache hit consumes no provider quota. A semantic hit can consume one Azure embedding admission. A semantic miss can consume both an embedding and a generation admission. Embedding quota denial bypasses semantic lookup under a sanitized `embedding_quota_*` reason and incurs no embedding charge. A quota-denied repair preserves the charge from the original generation, marks repair as unavailable and returns the applicable quota error.

Traces retain up to 16 request-level decisions with provider, route, operation, rejection category and retry delay. The existing trace request ID correlates these with the selected route, fallback indicator and actual attempts. Trace metadata contains no prompts, provider responses, credentials or vectors. Defaulted fields allow the new trace worker to read older events.

## Operational limits

The window measures gateway admission time. Upstream short-burst quotas, tokenization, network delay and other traffic can still produce provider 429s. Daily limits and dynamic discovery are outside this implementation. Historical operator observations for Gemini were 15 RPM, 250,000 input TPM and 500 RPD. Use the current account and model limits for any rollout.

Redis restart, state loss, eviction of both keys or asynchronous failover can forget recent admissions. If only one key survives, admission fails closed until the remaining state expires or is restored. Use the deployment's existing Redis durability and avoid eviction of quota keys. Keep configurations uniform during rollout. Lower caps apply to retained entries immediately. Weights already recorded under a different token mode, or under RPM-only configuration, retain their old values for up to 60 seconds. For a strict TPM transition, pause traffic to affected providers and let the previous window drain before enabling the new settings.

## Production rollout and rollback

1. Match configured routes to the billed resources. In Azure, open the Microsoft Foundry portal, select the relevant subscription and inspect **Quota** and the allocations on the model deployments, including embeddings. [Azure quota management](https://learn.microsoft.com/en-us/azure/foundry/openai/how-to/quota)
2. In Google AI Studio, select the billed project and inspect its active rate limits for each Gemini model. In the OpenAI API organization settings, inspect organization limits and the gateway project's **Limits** and model-specific settings. [Gemini API rate limits](https://ai.google.dev/gemini-api/docs/rate-limits) [OpenAI project limits](https://help.openai.com/en/articles/9186755-managing-projects-in-the-api-platform)
3. Choose a ceiling with headroom below the relevant upstream limits, taking shared deployments and external traffic into account. Start with RPM-only if TPM metering is unclear. Set `EVALUATION_PROVIDER_RPM` below the provider ceiling to leave room for interactive traffic, retries and repair.
4. Use the existing [release workflow](../DEPLOYMENT.md) to deploy the reviewed image with `PROVIDER_RATE_LIMITS={}` so the updated gateway and trace worker are both in place. Use `sudoedit /etc/tomato/production.env` to add approved limits. For changes to evaluation pacing, use the full settings release workflow so its worker reads the values. For gateway-only changes, use `sudo bash deploy/release.sh refresh-gateway`. The script validates settings with sanitized output before recreating the gateway, then waits for readiness.
5. Inspect only the quota fields in the running gateway from the release checkout.

   ```bash
   sudo docker ps --filter label=com.docker.compose.project=tomato-production \
     --filter label=com.docker.compose.service=gateway --format '{{.ID}}' |
   while IFS= read -r gateway; do
     sudo docker exec "$gateway" python -c 'import json; from tomato.gateway.providers.config import GatewaySettings; print(json.dumps(GatewaySettings().model_dump(include={"provider_rate_limits","provider_quota_redis_timeout_seconds"})))'
   done
   ```

6. With operator approval, send one bounded test prompt from a test team. Use the same public origin and credentials as a normal gateway client. This command prints the status, correlation ID and retry header.

   ```bash
   read -r -p 'Gateway base URL: ' tomato_url
   read -r -s -p 'Test team gateway key: ' tomato_key
   printf '\n'
   printf 'header = "Authorization: Bearer %s"\n' "$tomato_key" |
     curl --config - --silent --show-error --max-time 20 --output /dev/null \
       --dump-header - --header 'Content-Type: application/json' \
       --header 'X-Tomato-Cache: bypass' \
       --data '{"model":"auto","max_completion_tokens":16,"messages":[{"role":"user","content":"Reply OK."}]}' \
       "${tomato_url%/}/v1/chat/completions" |
     awk 'tolower($0) ~ /^(http\/|x-request-id:|retry-after:)/'
   unset tomato_key
   ```

7. In the admin console, look up the request ID under the test team. Check status, chosen route, quota decisions, actual attempt count and ledger evidence. A local 429 should have `Retry-After` and zero reservations for denied candidates. Test deliberate exhaustion and fallback in staging or with an explicitly approved production sequence within the account's limits.
8. To disable, set `PROVIDER_RATE_LIMITS={}` and run `sudo bash deploy/release.sh refresh-gateway`. This restores unlimited provider admission in Tomato while retaining the other safeguards. Let quota keys expire naturally. Before rolling back to an older worker, allow any queued quota-bearing traces to be processed by the current worker. Use `sudo bash deploy/release.sh rollback "$PREVIOUS_TAG"` if reverting the release image is necessary.

## Verification

The 54 focused quota checks passed with dedicated PostgreSQL 17 and pgvector 0.8.2, Redis 7.4.12, and mocked upstreams. They cover concurrent cross-instance RPM and TPM enforcement, attempt ID replay, expiration and release, bounded failure, two-replica routing and settlement, half-open probe release, streaming and cache behavior, and pinned evaluation traffic. The 16 shared conversational gateway adapter tests passed, including the three provider quota error codes and correlation IDs.

The Windows full run with OpenSSL selected 463 tests, with 462 passed, zero skipped, one failed and five live tests deselected. The cache metrics failure showed one of two embedding charges despite both charges being present in the ledger. PostgreSQL's clock was measured about 374 ms ahead of Windows, consistent with the default query end excluding a recent charge. The targeted cache test and all 28 connection-reuse cases passed with OpenSSL configured. The Linux suite used colocated application and database clocks.

The final locked Linux suite selected 464 tests. All 464 passed, zero failed, zero skipped, and five live tests were deselected. The existing MCP protocol test emitted a Pydantic settings warning about the `lifespan` annotation. The lockfile check, Ruff lint and Ruff format check passed.

Development, production-overlay and benchmark Compose rendered both quota settings into the gateway. The shared backend image built successfully. The production preflight accepted a valid rate map and rejected invalid limits with a sanitized message. All 18 release lifecycle checks and the MCP protocol verification passed.

### Local mock benchmark

One staggered 50-request trial per setting used the same backend image, fixed 120 ms arrivals, independent internal Compose projects, and fresh PostgreSQL and Redis volumes. The enabled run configured 10,000 RPM and 10,000,000 TPM for each mock provider. Configuration was checked in the running gateway. Both trials completed 50/50 streams and reached 50 open SSE streams. Including 50 gateway warm-up requests, each trial reconciled 100 requests, 100 traces and 100 confirmed ledger attempts with no integrity errors, for 5,800 confirmed tokens and ₹3.03875 in synthetic charges.

The driver ran with `--trials 1 --sustained 50 --sustained-only --arrival-pattern staggered --arrival-interval-ms 120` in each project. [Benchmark tooling](../benchmarks/GATEWAY_LOAD_TEST.md)

| Gateway-added measurement | Quota disabled | High RPM and TPM | Enabled minus disabled |
| --- | ---: | ---: | ---: |
| Before provider p50 | 31.089 ms | 32.979 ms | +1.890 ms |
| Before provider p95 | 41.122 ms | 51.010 ms | +9.888 ms |
| Time to first token p95 | 42.252 ms | 52.342 ms | +10.090 ms |
| DONE p95 | 202.903 ms | 69.155 ms | −133.748 ms |

The single pair ran on a workstation also used for regression testing. It shows an increase before provider invocation and a larger reduction after the provider completed. It cannot isolate quota overhead from run-to-run variation. The under-50 ms gateway-added p95 objective remains unmet. No paid provider requests were made.

## Review paths

| Area | Files |
| --- | --- |
| Admission and dispatch | `tomato/gateway/resilience/provider_rate_limit.py`, `tomato/gateway/providers/config.py`, `tomato/gateway/app.py`, `tomato/gateway/flow.py`, `tomato/gateway/routing/engine.py` |
| Shared token estimates | `tomato/gateway/routing/candidates.py`, `tomato/gateway/routing/policies.py`, `tomato/accounting/service.py` |
| Traces and agent errors | `tomato/observability/events.py`, `tomato/observability/publisher.py`, `tomato/platform_mcp/gateway_model.py`, `tomato/platform_mcp/copilot.py`, `tomato/refund/app.py` |
| Settings and release preflight | `.env.example`, `deploy/.env.production.example`, `compose.yaml`, `compose.benchmark.yaml`, `deploy/check_gateway_settings.py` |
| Regression coverage | `tests/test_provider_rate_limit.py`, `tests/test_gateway_provider_quota.py`, `tests/test_phase2.py`, `tests/test_evaluations.py`, `tests/test_conversational_gateway_model.py`, `tests/test_production_gateway_settings.py` |
| Documentation | `README.md`, `ARCHITECTURE.md`, `docs/API_CONTRACTS.md`, `docs/ACCEPTANCE_CRITERIA.md`, `docs/DEPLOYMENT.md`, `docs/AI_USAGE_LOG.md`, this report |

## Production follow-up · 26 December 2026

The operator deployed the quota-enabled revision, temporarily limited Azure and Gemini to one RPM and ran the 16-assertion production sequence. Azure succeeded, the next request skipped Azure and fell back to Gemini, and the third received `provider_quota_exceeded` and Retry-After 58 without any reservation. All 16 assertions passed with two confirmed attempts, 24 tokens, ₹0.008041 confirmed and no outstanding holds. The restrictive configuration was restored, temporary credentials revoked, and conservative production ceilings activated after separate Azure header probes. The distinct public evaluator smoke also passed 6/6 response checks. [Detailed production evidence and explicit remaining verification](FINAL_PRODUCTION_VERIFICATION.md).
