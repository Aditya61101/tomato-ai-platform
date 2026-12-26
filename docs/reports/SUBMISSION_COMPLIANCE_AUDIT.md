# Submission compliance audit · 26 December 2026

**Reviewed source:** `main` at `f32a5de5109f8c25abb069f33fd553b486deff24` (provider rate limiting), before the separate final frontend correction and documentation branch. Anonymous, non-shallow Git clone and GitHub repository metadata were checked on 26 December. The base commit's [main CI run](https://github.com/Aditya61101/tomato-ai-platform/actions/runs/51951413473) completed successfully. No production settings, provider credentials, database or live endpoints were accessed by this documentation audit; production checks are operator-reported with their supplied evidence in [final verification](FINAL_PRODUCTION_VERIFICATION.md).

This supersedes the 25 December snapshot audit, which could not clone the full repository. The exact private portal brief-unlock timestamp and final portal submission form have not been independently inspected. The [public competition rules](https://acciojob.com/aiopen/rules) observed on 26 December give the submission deadline as **26 Dec, 11:59 PM IST**, the public link availability requirement through **31 Jan**, and a short post-submission AI walkthrough (one attempt, 15–20 minutes). Check the signed-in portal for any more specific instructions.

## Portal checklist

| Requirement | Status and evidence |
| --- | --- |
| Public repository and default branch | **Verified.** GitHub metadata: `public`, default `main`; full anonymous clone succeeded. |
| Fresh repo after brief unlock | Prior GitHub metadata recorded creation on Dec 21, 21:57 IST; first main-reachable commit author timestamp Dec 21, 23:59 IST and committer timestamp Dec 22, 00:08 IST. Public rules specify Dec 21 unlock date, not precise time. Operator must confirm unlock preceded creation. |
| Meaningful commits across five days | **Verified for Dec 22–26 IST by committer timestamp.** 50 main-reachable commits; see breakdown below. No history rewriting or backdating. |
| No secrets in source or reachable Git history | **No actionable findings in audited refs/snapshot.** Gitleaks history and working-directory scans each flagged two occurrences of deliberately synthetic test-key constructors. Supplemental direct scan of all 706 unique reachable blobs found zero recognizable live key patterns or non-template credential paths. Limitations below. Repeat after final merge. |
| Live link works in incognito | [HTTPS deployment](https://34.93.135.170/), operator reported working desktop judge session, Copilot, refund and evaluator. Mobile menu has known defect; final deployed incognito/mobile check pending. |
| README setup, `.env.example`, test logins, feature status, AI usage | Present. README links public judge and customer access, local setup, requirements, deployment, phase evidence and AI usage. No real login token is published. Production/development example env templates are tracked. |
| Root architecture diagram, data model and trade-offs | [ARCHITECTURE.md](../../ARCHITECTURE.md) includes topology, request sequence, provider admission, database relationships, trust boundaries and trade-offs. |
| Exact required endpoints/tool names | Source/contracts reviewed; final evaluator smoke passed 6/6 and provisioning/discovery; six refund and five MCP names preserved. See below. |
| Final runtime and performance claims | Production RPM smoke passed 16/16 with ledger evidence. Full locked non-live 464 tests and base CI passed; paired GCP benchmarking completed but under-50 ms target remains unmet. No new code tests executed for this documentation-only audit. |
| Portal submission and walkthrough | Operator must submit public repo URL, live HTTPS URL and three-line build description by deadline, then complete the one-attempt walkthrough themselves. Keep infrastructure/TLS/provider availability beyond the competition window. |

### Commit history (IST)

`git log main --format=%cI`, converted to IST for every commit reachable from main:

| Date (Dec 2026) | Commits |
| --- | ---: |
| 22 | 6 |
| 23 | 15 |
| 24 | 9 |
| 25 | 12 |
| 26 | 8 |
| Total (pre-final merge) | 50 |

Author date differs for the first commit: one on Dec 21 and five on Dec 22. Both timestamp conventions cover the full Dec 22–26 competition-day interval, with authentic successive foundation, gateway, accounting, cache, registry/evaluation, frontend/agents, deployment, MCP, performance and quota work. Includes merge and documentation commits; this is not a claim that every commit is a distinct feature. The frontend in-progress branch was not yet published at fetch time. Do not manipulate dates or create artificial commits.

## Required contracts and feature mapping

| Requirement | Source/behavior checked | Evidence or remaining limitation |
| --- | --- | --- |
| M1 | `POST /v1/chat/completions`, JSON/SSE, tool calls, per-team auth, provider adapters; `POST /api/eval/team`, `GET /api/eval/providers` | [Phase 1](PHASE_1_REPORT.md), [Final evaluator smoke](FINAL_PRODUCTION_VERIFICATION.md#2-public-evaluator-66); two enabled live providers. |
| M2 | Cheapest, fastest and best-quality, fallback/retry, Redis breaker, request-local `X-Tomato-Chaos: fail-provider=<name>` | Public Azure-to-Gemini fallback passed; quota fallback separately proven; circuit breaker and streaming commitment regressions in [Phase 1](PHASE_1_REPORT.md). |
| M3 | Token/INR budgets, key RPM, provider quota, durable settlement | [Phase 2](PHASE_2_REPORT.md), [provider rate limiting](PROVIDER_RATE_LIMITING_REPORT.md), [16/16 live quota check](FINAL_PRODUCTION_VERIFICATION.md#1-distributed-provider-quota-1616). Final separate evaluator ledger inspection pending. |
| M4 | Tenant-isolated exact-first pgvector cache, embedding accounting, threshold and TTL | [Phase 3](PHASE_3_REPORT.md), [production miss/semantic/exact checks](PRODUCTION_VERIFICATION.md#cache-and-guardrails); conservative recall limitations retained. |
| M5 | PII/blocked topics, bounded JSON schema repair, Hindi PII extension | [Phase 3](PHASE_3_REPORT.md), [Hindi PII](HINDI_PII_REPORT.md); final blocked-topic HTTP 400. No universal PII or injection guarantee. |
| M6 | Immutable prompt versions/datasets, promotion, background evaluations, version/model comparisons | [Phase 4](PHASE_4_REPORT.md), [production dataset evidence](PRODUCTION_VERIFICATION.md#refund-classification-benchmark). Distinguish fully scored Phase 4 64-cell fixture from production 64 terminal / 46 scored. |
| M7 | Async request and provider-attempt traces, latency/error/cache metrics and ledger-derived spend | [Phase 2](PHASE_2_REPORT.md), final RPM test traces and desktop operator walkthrough. Trace loss is possible; settlement is independent. |
| M8 | Gateway-only refund LLM integration; `get_order`, `get_refund_policy`, `check_refund_eligibility`, `get_refund_status`, `issue_refund`, `escalate_to_human` | [LangChain refactor](CONVERSATIONAL_AGENTS_REPORT.md), final operator walkthrough; deterministic confirmation and ownership, mock payments only. |
| Read-only MCP / Copilot | `get_platform_metrics`, `get_team_spend`, `rank_teams_by_spend`, `get_provider_metrics`, `get_request_trace` | [MCP guide](../PLATFORM_MCP.md), operator verified desktop demo, scoped analytics and conversational follow-ups. |
| Admin UI | React/TypeScript/Tailwind/shadcn operator and viewer workflows | Desktop operator verification passed; **mobile hamburger backdrop without sidebar** reported, separate frontend correction pending. |
| G2 | Reproducible 50 open streams | 4,000/4,000 sustained streams across paired 20 GCP trials; no normal-path integrity failures, but median trial p95 2,514.846 ms closed-loop and 122.244 ms staggered, both over 50 ms. [Evidence](GATEWAY_INTEGRATION_REPORT.md#final-paired-gcp-comparison-26-december-2026). |
| Optional shadow traffic and A/B routing | Not implemented | Explicitly disclosed; do not imply these features exist. |

## Credential hygiene

A full anonymous clone (not shallow) fetched 24 named remote branches, no tags, 50 reachable commits (46 non-merge and four merges), and 221 tracked working-tree paths at the reviewed base. The previously unavailable full-ref check was performed using Gitleaks v8.24.2 (official release archive SHA-256 checked against its published checksum):

```bash
git fetch --all --tags --prune
git rev-parse --is-shallow-repository
gitleaks git --redact=100 --log-opts="--all --full-history" --report-format json --report-path /private/history.json .
gitleaks dir --redact=100 --report-format json --report-path /private/current.json .
```

Use a private writable output directory appropriate to your OS; do not commit scan reports. The history scanner processed 46 non-merge commits and flagged two `generic-api-key` occurrences in `tests/deployment_checks.py`. The directory scan flagged two occurrences in the same file. Both exit codes were 1 because the rules flagged synthetic strings. Source context at the current and historical commits was reviewed: these are deterministic placeholder key constructors used by isolated deployment lifecycle fixtures (fixed fake prefixes and repeated characters), not real issued credentials. No ignore rule was added and no credential was printed.

To cover complete objects rather than only patch lines, a separate local script inspected every unique blob reachable from fetched refs (706 blobs, no binary-like blobs). Recognition patterns covered complete Tomato-issued tokens, Azure/admin/service literal hex assignments, Google/Gemini and OpenAI secret formats, GitHub and AWS tokens, and private key headers; zero matching patterns and zero non-template credential file paths. No arbitrary-entropy scan can prove that all possible secrets are absent. There are no tracked production `.env` files or private keys in that snapshot. Example dotenv files are deliberately tracked and contain placeholder configuration, not real production credentials. Historical synthetic test and CI-only passwords are not production secrets.

Scope is all fetched reachable branch/tag objects and the reviewed worktree; it excludes unreachable/deleted remote refs, external attachments/CI logs, the operator's private production env, unpublished branches and later commits. Re-run both scans on the final merged tree, inspect any new findings privately, and rotate genuinely exposed credentials before publishing. Never include raw secrets, live tokens, unredacted scan logs or production environment files in submission artifacts. A scan is evidence of hygiene within its scope, not a mathematical guarantee.

## Release gates and known limitations

1. Finish the evaluator-specific ledger/trace inspection and deactivate its synthetic test key/team; the 6/6 public response test did not export ledger rows. The distinct quota test did and passed all 16 assertions.
2. Merge the frontend fix after targeted browser regressions and CI; deploy the final commit using the immutable release workflow. Re-test incognito and mobile navigation, confirm live public evaluator availability within the bounded budget, and verify TLS renewal.
3. Confirm the exact brief-unlock time with the portal, that final `main` is public, CI is green, the final ref scan has no actionable findings, and the portal has the correct repository and live links. Do not wait until the deadline to submit.
4. Keep the live link up through 31 Jan. Ensure cloud credits/billing, provider credentials/quotas and the aggregate evaluator allowance remain available beyond any promotional expiry; monitor VM, renewal timer, disk, service readiness and cost. The single VM is not HA, and the public demo/competition caps can be exhausted. Do not disable safeguards to hide a failure.
5. The walkthrough is the operator's own attempt: explain why settlement precedes DONE, quota versus billing, cache false-hit/recall trade-offs, scoped MCP/refund tools, measurable performance limitations and AI-assisted choices with human validation. See [architecture walkthrough](../../ARCHITECTURE.md#walkthrough), [AI usage log](../AI_USAGE_LOG.md), and [official rules](https://acciojob.com/aiopen/rules).

Final verdict at this snapshot: repository/documentation and production functionality evidence satisfy the inspected checklist with the explicit remaining gates above. Do **not** label the entire submission approved until the mobile release, Step 25, final scan and portal confirmation are complete. There is no measured proof of the under-50 ms target and no claim of optional unimplemented work.
