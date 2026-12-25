# Submission readiness audit · 25 December 2026

Reviewed remote `main` at `a9f6da959ea9427f6587858af51c444502cbde2d` and the
benchmark-only candidate. The observed deployment was
`agents-a9f6da959ea9` on GCP, with healthy application services. Source checks
use the repository's requirements/API specification and the operator-supplied
portal checklist. The private portal, exact unlock timestamp, and final judge
environment have not been independently accessed. No production configuration
was changed; **public evaluator provisioning remains paused** at the operator's
direction. No paid calls were made.

## Portal checklist

| Requirement | Status and evidence |
| --- | --- |
| Public repository and default branch | Verified GitHub metadata: public, default branch `main`. |
| Meaningful commits across five days | GitHub recent commit listing returned 40 commits on Dec 21–25 UTC; by IST they fall on Dec 22–25 (6, 15, 9, 10 commits respectively). The final competition-day check, using the portal's time convention, remains pending. Do not fabricate/backdate history. |
| No secrets in current code or history | Limited pattern audit passed for inspected text and returned patches. Full fetched-ref Git object scan is still required before submission (see below). |
| Live link works in incognito | README now links `https://34.93.135.170/`; previous operator production verification and latest deployment readiness are recorded. Final incognito/mobile check on the release remains an operator action. |
| README setup, .env.example, test logins, feature status, AI usage | Present; this refinement updates the public link, current measured status, optional MCP/Copilot settings, and AI usage log. The public demo sign-in does not publish an admin secret. |
| Architecture diagram, data model, trade-offs | Root [ARCHITECTURE.md](../../ARCHITECTURE.md) includes Mermaid diagrams, system boundaries, data model, trade-offs and walkthrough. |
| Exact required endpoints and tool names | Source and API contract review plus offline gateway/MCP/refund regressions; no route or tool names were changed. Verify deployed provisioning, provider discovery and chaos after activation. |

## Required contracts and feature mapping

| Requirement | Source/behavior checked | Evidence or outstanding action |
| --- | --- | --- |
| M1 | `POST /v1/chat/completions`, JSON/SSE, tool calls, per-team auth, provider adapters; `POST /api/eval/team` and `GET /api/eval/providers` | [Phase 1](PHASE_1_REPORT.md), [API contracts](../API_CONTRACTS.md); final provisioning disabled. |
| M2 | Three routing policies, fallback/retry, Redis breaker, `X-Tomato-Chaos: fail-provider=<name>` scoped to request | [Phase 1](PHASE_1_REPORT.md), offline routing regressions, earlier deployed smoke. |
| M3 | Token and INR budget ledger, key RPM, 429s, durable settlement | [Phase 2](PHASE_2_REPORT.md), [GCP baseline](../benchmarks/GATEWAY_LOAD_TEST.md#gcp-baseline-25-december-2026); provider-wide gateway quota refinement pending, distinct from existing evaluation pacing. |
| M4 | Tenant-isolated exact-first pgvector cache, embedding accounting, threshold/TTL | [Phase 3](PHASE_3_REPORT.md), operator [production evidence](PRODUCTION_VERIFICATION.md#cache-and-guardrails). Recall limitations retained. |
| M5 | PII and blocked topic checks, bounded JSON schema and one repair, Hindi extension | [Phase 3](PHASE_3_REPORT.md), [Hindi PII](HINDI_PII_REPORT.md), operator [production evidence](PRODUCTION_VERIFICATION.md#cache-and-guardrails). |
| M6 | Prompt registry, immutable versions, promotion, evaluation snapshots and model/version comparisons | [Phase 4](PHASE_4_REPORT.md), [production evidence](PRODUCTION_VERIFICATION.md). |
| M7 | Asynchronous traces and metrics, ledger-derived spend, team dashboard | [Phase 2](PHASE_2_REPORT.md), [Phase 5B](PHASE_5B_REPORT.md), 1,900/1,900 benchmark traces. |
| M8 | Refund chat exclusively via gateway; exact order tool names: `get_order`, `get_refund_policy`, `check_refund_eligibility`, `get_refund_status`, `issue_refund`, `escalate_to_human` | [Phase 5A](PHASE_5A_REPORT.md), [LangChain refactor](CONVERSATIONAL_AGENTS_REPORT.md); final live conversational walkthrough pending. |
| MCP | `get_platform_metrics`, `get_team_spend`, `rank_teams_by_spend`, `get_provider_metrics`, `get_request_trace` | [Sidecar guide](../../platform_mcp/README.md); offline protocol/authorization/dialogue checks passed. |
| G2 | Reproducible 50 open streams | 600/600 each sustained workload on GCP, all six p95 results exceed 50 ms. The native CLI faithfully preserves separate workload definitions, but requires operator remeasurement. |
| Other optional work | Shadow traffic and A/B routing | Explicitly pending; not reported as implemented. |

## Credential hygiene

The staged source snapshot was produced from the prior refactor checkout; critical audit and
benchmark files were hash-compared against remote main (11 matching blobs).
Inspected 213 text files (including added benchmark Python files; before final documentation/template
edits); no binary files in that snapshot. Only the two expected example dotenv files were present.
A metadata-only scan for recognizable OpenAI, Gemini/Google, GitHub, AWS, Tomato key formats, private
key headers and literal hex credential assignments found zero matching lines. Checked the current
template fields rather than reading any live environment values. No credentials were printed or
included in this report.

GitHub's recent default-branch commit listing returned 40 commits. Inspected 632 file entries'
available patches across those commits, including removed lines; no matching credential patterns.
Two patches were unavailable (both frontend package-lock changes). This is NOT a full history
or entropy scan. The local checkout is shallow and a full clone could not be obtained through
the restricted network (TLS trust failure). GitHub commit patches may also truncate large files;
other branches, tags, deleted refs, CI logs and external attachments were not comprehensively
scanned. Do not claim a secret-free Git history solely from this check.

Before submission, from a fully fetched local checkout with Gitleaks installed:

```powershell
git fetch --all --tags --prune
git rev-parse --is-shallow-repository
gitleaks git --redact --log-opts="--all" .
```

If shallow, unshallow first; repeat a redacted scan of the working directory if applicable.
Treat results privately, rotate any exposed active credential, and review historical findings before
deciding whether history remediation is necessary. Never upload actual credentials to the portal,
the public repo or an unredacted audit log. Test fixtures and placeholders are not live secrets.

## Verification scope

- 21 new focused clock, argument and independent arrival tests passed.
- 267 selected non-live tests passed; 96 skipped (real stores not available), 5 paid tests deselected.
- Executed on available Python 3.13.5 using the already installed project dependencies; the pinned
  3.13.15 interpreter and Docker/real PostgreSQL and Redis were not available here. CI is responsible
  for the locked real-store suite.
- All three offline MCP verification scripts passed (protocol, demo authorization and Copilot
  dialogue); the existing dependency emitted a Pydantic settings warning but checks succeeded.
- The operator's earlier GCP baseline is retained without recalculating latency or claiming a new
  performance gain. Fresh native CLI benchmark on GCP is deferred to the next profiling run.
- No production secrets, live apps, database or paid providers were accessed by this audit.

## Release gates

1. Complete full-ref secret scanning and the exact portal timing/commit-window check.
2. Benchmark and optimize gateway performance without weakening accounting; publish both
   burst and staggered results and disclose any target miss.
3. Run final locked CI (database, Redis, mocked agents and frontend) and production smoke.
4. Confirm restricted demo from a clean incognito session, including Copilot, refund, dashboards
   and mobile verification. Verify HTTPS renewal timer/readiness.
5. At the approved evaluator window set `ENABLE_EVAL_HOOKS=true` and
   `EVAL_PROVISIONING_ENABLED=true`, retain positive rate/capacity bounds and finite aggregate
   INR exposure, and run `deploy/release.sh refresh-gateway`. Verify exact provider discovery,
   provisioning response schema with a bounded synthetic team, gateway-only auth and scoped chaos.
   Keep provisioning paused until the operator explicitly authorizes reopening.
6. Submit public repository and live link; prepare AI walkthrough and avoid overstating benchmark
   results or optional unfinished work.
