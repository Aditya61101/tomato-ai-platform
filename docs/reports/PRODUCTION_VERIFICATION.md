# Production verification · 24 December 2026

Historical baseline. For the updated 26 December release, provider quotas and public evaluator results, see [final production verification](FINAL_PRODUCTION_VERIFICATION.md).

Tested revision `591c17afec29` on a single Mumbai GCE VM with 2 vCPUs and 8 GB RAM. Evidence comes from operator tests, production traces and ledger exports. Costs use the configured prices and exchange rate. No credentials or raw exports are included.

## Deployment and gateway

All eight Compose services were healthy. Private readiness checks passed for the gateway, control plane and refund service. HTTPS certificate issuance and a renewal dry run succeeded. Only the edge published a Docker port, bound to loopback.

After correcting the Gemini credential, operator checks passed for automatic routing, both directions of forced provider fallback and SSE completion. All 13 initial attempt IDs matched ledger entries. Ten confirmed charges totalled ₹0.0584834. Three earlier Gemini rejections retained ₹0.0708985 in unconfirmed holds.

A zero-budget team with a one-RPM key received HTTP 429 twice, first for `inr_budget_exceeded`, then for `rate_limit_exceeded` with Retry-After 60. Both requests were traced with zero accounting attempts.

## Cache and guardrails

One live sequence used Gemini with a 512-token output limit and Azure text-embedding-3-large at 1536 dimensions. The paraphrase was a previously calibrated positive control. Timings include provider and network time.

| Input | Outcome | Embeddings | Generations | Client ms | Confirmed INR |
|---|---|---:|---:|---:|---:|
| Who wrote Pride and Prejudice? | Cold miss | 1 | 1 | 4342.30 | 0.00515440 |
| Who is the author of Pride and Prejudice? | Semantic hit, cosine 0.887073 | 1 | 0 | 1450.22 | 0.00012155 |
| Original repeated | Exact hit | 0 | 0 | 169.35 | 0 |

Both hits returned the original answer. Repeating the original across teams A, B, B, A produced exact, miss, exact, exact. Four equivalent photosynthesis definitions had six pairwise scores from 0.671953 to 0.798637. All missed the 0.80 cutoff despite matching intent and namespace. This illustrates a recall limitation.

Two blocked topics returned HTTP 400 before provider dispatch. Trace counters recorded one email, phone, PAN and Aadhaar redaction each. A structured response passed schema validation without exercising repair. These observations do not independently verify upstream payload contents.

## Refund classification benchmark

Run 1 used 16 labelled cases per combination and normalized exact match. All 64 cells reached a terminal state and had matching traces. Only 46 produced scores.

| Model | Version | Correct / scored | Correct / planned | Failed | Reported p95 ms | Confirmed INR |
|---|---|---:|---:|---:|---:|---:|
| Azure OpenAI | v1 | 13/14 | 13/16 | 2 | 1647 | 0.3884500 |
| Azure OpenAI | v2 | 14/14 | 14/16 | 2 | 791 | 1.2779750 |
| Gemini | v1 | 8/9 | 8/16 | 7 | 4210 | 0.0291975 |
| Gemini | v2 | 9/9 | 9/16 | 7 | 2761 | 0.1028670 |

V2 corrected two scored errors, an undelivered order on Azure and suspected unauthorized payments on Gemini. Neither model scored the injection case. The run cannot establish injection resistance or comparable accuracy across models with different coverage.

Failures comprised 10 provider unavailable, four gateway rate limits, two provider rate limits and two content filters. The ledger recorded 51 attempts, including 46 confirmed charges totalling ₹1.7984895 and five unconfirmed holds totalling ₹1.1851125. Preserve this baseline and rerun with provider-aware pacing before deciding promotion.

## Refund demo

The operator observed a ₹150 mock refund with the same receipt on follow-up, escalation with a stable ticket, expiry rejection and refusal to disclose another customer's order. All 26 refund-team gateway requests returned HTTP 200 through Gemini with explicit cache opt-out. All 26 ledger charges reconciled across 12,044 tokens for ₹0.353124. Gateway p50 was 1117 ms and p95 was 3558 ms. The export does not establish individual tool calls or order mutations.

## Remaining measurements

Measure idle CPU after health-check optimization. Benchmark 50 concurrent streams with provider time excluded before claiming the gateway overhead target. The single-request timings above cannot establish that result.
