# Final production verification · 26 December 2026

The operator deployed `main` at `f32a5de5109f8c25abb069f33fd553b486deff24` to the existing Mumbai GCE VM, verified readiness and HTTPS, and tested the public deployment at <https://34.93.135.170/>. This report records operator-supplied results, not a new AI-run live test. No credentials, raw prompts, model outputs or customer session tokens are published. Costs below are gateway-ledger INR based on configured pricing, not a provider invoice.

Latest [CI on this revision](https://github.com/Aditya61101/tomato-ai-platform/actions/runs/51951413473) succeeded. The provider quota report records 464 passing locked non-live tests, five live cases deselected, and 18 release lifecycle checks. The live evidence is complementary to, not a substitute for, those tests.

## 1. Distributed provider quota: 16/16

The operator temporarily set both Azure OpenAI and Gemini to **1 RPM** during a quiet window, disabled cache for each request with `X-Tomato-Cache: bypass`, and used a fresh synthetic team with a ₹2 cap and 10,000 monthly tokens. Three sequential requests preferred `primary`; all completed within 2.719 seconds. The original configuration was restored after testing. The new team's key was revoked and the team deactivated; ledger evidence was retained.

| Request | HTTP | Served route | Local quota decision | Actual generation attempts | Confirmed tokens | Confirmed INR |
| --- | ---: | --- | --- | ---: | ---: | ---: |
| `b71fdd0eb8b94453b006f11b1c69df1c` | 200 | Azure OpenAI / primary | Admitted | 1 | 16 | 0.007650 |
| `1ab25d53045e4e04972b88ce9e19cddb` | 200 | Gemini / gemini | Azure denied (RPM, retry 59 s); fallback admitted | 1 | 8 | 0.000391 |
| `3ada135d485c4b569fdacebfc09f80e4` | 429 | None | Both denied; Azure retry 58 s, Gemini retry 60 s | 0 | 0 | 0 |
| **Total** | | | | **2** | **24** | **0.008041** |

The third request returned `provider_quota_exceeded` with `Retry-After: 58`, the earliest feasible candidate. The second and third traces record sanitized quota rejections. Both actual attempts have confirmed PostgreSQL reservations/ledger entries. The denied request has no reservation. The test team has zero reserved or unconfirmed tokens and INR, zero unpriced attempts, 9,976 remaining tokens and ₹1.991959 remaining. Redis attempts keys returned cardinality 0 and TTL -2 when inspected after expiration; this was natural expiry, not a direct observation of a populated counter. No Redis flush was performed.

| Verification assertion | Result |
| --- | --- |
| Same 60-second window | Pass |
| First request succeeds | Pass |
| Second request succeeds | Pass |
| Two distinct providers used | Pass |
| Second request records the quota skip | Pass |
| Third request returns 429 | Pass |
| Correct error code | Pass |
| Retry-After present | Pass |
| Denied request has no attempts | Pass |
| Denied request has no reservation | Pass |
| Exactly two financial attempts | Pass |
| Both attempts confirmed | Pass |
| Zero reserved tokens | Pass |
| Zero unconfirmed tokens | Pass |
| Zero reserved INR | Pass |
| Zero unconfirmed INR | Pass |

This specifically verifies live RPM admission, compatible fallback, earliest retry, persisted rejection evidence and accounting isolation. TPM estimates, cross-replica concurrent enforcement, embedding-denied bypass and quota-store failure are covered by real-store/mocked-provider regressions, not by deliberately exhausting them in production. See [quota implementation and regression evidence](PROVIDER_RATE_LIMITING_REPORT.md).

### Production limits

Two separately authorized direct Azure inference requests returned HTTP 200. Chat deployment `aicloud-gpt-5.4` reported 2,500 RPM and 250,000 TPM over 60 seconds. `aicloud-text-embedding-3-large` reported a 250,000 TPM limit, but did not return a request-limit header. These are observed effective limits, not proof of future upstream capacity. The most recent operator Gemini dashboard observation was 15 RPM, 250,000 input TPM and 500 RPD; daily quota is not enforced by the local limiter.

Operator-selected active configuration (confirmed through settings verification):

| Provider | Gateway RPM | Gateway TPM | Estimate mode | Evaluation pacing RPM |
| --- | ---: | ---: | --- | ---: |
| Azure OpenAI (chat and embeddings shared) | 60 | 200,000 | input and maximum output | 30 |
| Gemini | 12 | 200,000 | input only | 8 |

Evaluation concurrency is two; Redis quota admission timeout is 0.25 seconds. Azure's 60 RPM is a conservative operator ceiling, **not** a measured embedding RPM. Pacing leaves nominal headroom, not reserved capacity for interactive users. The direct provider probes bypassed Tomato accounting and are not included in the ledger total above. Provider limits can change or be shared with traffic outside Tomato.

## 2. Public evaluator: 6/6

After the operator enabled the bounded evaluator surface, the public `GET /api/eval/providers` returned the two enabled provider IDs, and `POST /api/eval/team` returned exactly the one-field key response. The PowerShell report dated 26 December 2026, 19:27:07 IST confirms all six requested checks:

| Check | HTTP | Provider | Request ID | Result |
| --- | ---: | --- | --- | --- |
| Azure generation | 200 | azure_openai | `f566e77bbb3c4760acf2d9015662a51b` | Pass |
| Gemini generation | 200 | gemini | `84bc7637c1f6426e89800175af6735b8` | Pass |
| Automatic routing | 200 | gemini | `75fe48face4d41adab7d49b68ee2d619` | Pass |
| Request-local Azure chaos fallback | 200 | gemini | `d6cd6cbd7d464819a43b8d66ff7b27db` | Pass |
| Azure SSE | 200 | azure_openai | `6fc1249a7deb4b04b51e09484c73739e` | Pass, `[DONE]` observed |
| Blocked topic | 400 | None | `590bf36a8a1749a8ac23f866c2f3ef74` | Pass, `blocked_topic` |

The four non-streaming successful responses reported 31 tokens in total. The script checked the SSE terminal marker but did not request/record SSE usage or measure incremental latency. The report does not contain ledger rows, so the final evaluator-specific persisted trace, confirmed charges, zero attempts for the blocked request and test-team deactivation remain an operator check. Do not infer an accounting total or claim (on this evidence alone) that there were zero holds. This is independent from the 16/16 quota test above, for which ledger verification and deactivation were reported.

The evaluator test created one ₹2 synthetic team with a 30 RPM key and blocked-topic policy. Public provisioning is now open for the competition (operator-reported). Protect it using the independent lifetime team ceiling, per-IP and global provisioning RPM, finite evaluator-wide INR cap, per-key limits, provider quota and published operating runbook. Do not publish evaluator-created teams in the read-only demo. See [API contracts](../API_CONTRACTS.md#mandatory-evaluator-contracts) and [deployment](../DEPLOYMENT.md#evaluator-and-refund-budgets).

## 3. Interactive deployment acceptance

The operator reported that the infrastructure/readiness and HTTPS checks, desktop restricted demo login, dashboard, existing prompt/dataset/evaluation views, five-tool MCP Explorer, Copilot follow-ups/refusals/clear and isolated customer refund walkthrough behaved as expected. This is operator acceptance evidence, not an automated recording of each browser interaction. It does not establish that every natural-language phrasing is interpreted correctly.

**Known submission-facing defect:** at a narrow viewport, tapping the admin console hamburger shows the backdrop but not the sidebar. The mobile acceptance gate is not passed. A separate frontend branch is investigating the cause and regression coverage. Re-run the incognito/mobile walkthrough after merging and deploying that fix. The documentation branch does not change runtime code or settings.

Earlier production checks for semantic cache miss/semantic/exact hit, tenant isolation, team budget/key RPM and guardrails are retained in the [24 December evidence](PRODUCTION_VERIFICATION.md). The earlier 64-cell production classification evaluation reached 64 terminal cells but only 46 were scored; that is distinct from the separate fully scored Phase 4 live fixture. Do not claim 64/64 production scoring success or rerun the entire matrix solely for this final documentation pass.

## 4. Outstanding release gates

- Complete final evaluator trace/ledger check above and deactivate only the synthetic verification team/key (not the public provisioning endpoint).
- Merge and deploy the mobile sidebar correction only after its regression tests/CI pass; repeat the clean-session and mobile smoke checks on the final release.
- Re-run a redacted repository secret scan after the final code merges, verify the current branch/CI and complete the portal submission. See [submission audit](SUBMISSION_COMPLIANCE_AUDIT.md).
- Keep the public link, domainless TLS renewal, VM and provider access operational through 31 January as specified in the published competition rules. Monitor aggregate budget, service health and external provider limits.
- The 50-open-stream load workload and accounting integrity were measured, but the under-50 ms p95 target remains unmet; do not present it as achieved. See [final paired GCP benchmark](GATEWAY_INTEGRATION_REPORT.md#final-paired-gcp-comparison-26-december-2026).
