# Phase 5B · Operator console and customer demo

The admin console shows gateway request and attempt traces, p50/p95 latency, error rate and confirmed INR spend. It also manages teams, keys, policies, budgets, prompts, datasets and evaluations. The customer refund app opens at `/refund` and can start an isolated, 30-minute session as Asha or Kabir. Each session starts with fresh synthetic order state. The agent still runs its six mock tools locally and submits every model call through the gateway.

| Verification | Result |
| --- | --- |
| Backend integration | Eight focused refund tests passed with temporary PostgreSQL, including concurrent session creation, ownership, expiry and legacy customer compatibility. Models were simulated. |
| Frontend build and Playwright | The production build and all six Chromium tests passed. Browser tests used mocked APIs for desktop and mobile workflows, immediate submitted messages, draft preservation and failure recovery. |
| Operator live walkthrough | The operator verified eligibility, confirmation, escalation, isolation, rejection, decline and immediate-message feedback against the running frontend. |

The release proxy, local integrated verification and deployment follow-up are recorded in [Phase 6A](PHASE_6A_REPORT.md). [Demo setup](../../frontend/README.md#phase-5b--customer-support)
