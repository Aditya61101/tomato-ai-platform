# AI usage log

| Phase | Tool | Assistance | Human decision or verification | Evidence |
| --- | --- | --- | --- | --- |
| 0 | OpenAI Codex | Scaffolded the gateway and control plane, integrated the provider adapters and helped diagnose Azure streaming compatibility. | The operator selected Python 3.13.15 and Docker Compose for local dependencies and supplied the Azure deployment settings. | [Phase 0 report](reports/PHASE_0_REPORT.md) |
| 1 | OpenAI Codex | Implemented and tested routing, fallback, distributed breaker state and provider compatibility. | The operator authorized bounded live Azure and Gemini checks and targeted follow-ups for tool compatibility. | [Phase 1 report](reports/PHASE_1_REPORT.md) |
| 2 | OpenAI Codex | Implemented admission, durable accounting and async traces. Investigated the pending-message regression and streaming cancellation classification and helped resolve confirmed unpriced usage. | The operator manually verified streaming and non-streaming usage and INR accounting for both providers and reported the trace discrepancy. | [Phase 2 report](reports/PHASE_2_REPORT.md) |
| 3 | OpenAI Codex | Implemented the guardrails and cache, generalized cache eligibility, added schema compatibility checks and prepared local verification and submission documentation. | The operator specified the existing Azure embedding deployment, configurable dimensions with a 1536 default, and required independent review. Paid Phase 3 verification is pending. | [Phase 3 report](reports/PHASE_3_REPORT.md) |

For each future phase, add the phase or known date, AI tool or model when known, its contribution, human decisions or verification and a link to evidence. Record live verification and independent review when they occur. Keep credentials, raw conversations and customer data out of this log.
