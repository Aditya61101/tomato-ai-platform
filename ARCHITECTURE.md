# Tomato AI Platform architecture

Tomato is an internal multi-provider gateway designed for 40 teams. The [API contracts](docs/API_CONTRACTS.md), [data model](docs/DATA_MODEL.md) and [ADRs](docs/adr/) describe implementation details.

## Implemented systems

The public GCP deployment is a single 2-vCPU / 8-GB Ubuntu VM in Mumbai. The host TLS ingress serves three independent client boundaries: authenticated gateway callers (including automated evaluators), administrator/read-only judge sessions, and isolated synthetic refund customers. The diagram shows the deployed topology; direct OpenAI is optional and not an enabled production route.

```mermaid
flowchart LR
    Client[API clients and evaluator] --> Host[Host Nginx HTTPS]
    Admin[Operator and judge console] --> Host
    Customer[Customer refund app] --> Host
    subgraph VM[GCE VM - private Docker network]
        Host -->|loopback 8088| Edge[Edge proxy and React apps]
        Host -->|loopback 8090| MCP[MCP and Copilot]
        Edge -->|v1 and eval| Gateway[Gateway data plane]
        Edge -->|admin bearer| Control[Control plane]
        Edge -->|customer bearer| Refund[Refund service and mock tools]
        MCP -->|authorized scoped reads| Control
        MCP -->|dedicated Copilot key| Gateway
        MCP -->|session and conversation state| Redis[(Redis)]
        Refund -->|dedicated refund key| Gateway
        Refund -->|scoped orders and decisions| PG[(PostgreSQL with pgvector)]
        Control -->|teams keys prompts datasets runs| PG
        DBWorker[Evaluation worker] -->|pinned cell through gateway| Gateway
        DBWorker -->|runs leases scores| PG
        DBWorker -->|queue and provider pacing| Redis
        Gateway -->|keys policy cache and durable accounting| PG
        Gateway -->|key RPM provider quota breaker| Redis
        Gateway -. bounded async trace publisher .-> TraceQueue[Redis Streams trace queue]
        TraceQueue --- Redis
        TraceQueue --> TraceWorker[Trace and recovery worker]
        TraceWorker -->|persist before acknowledge; recover leases| PG
        Gateway --> Adapters[Async provider adapters]
    end
    Adapters --> Azure[Azure OpenAI chat and embeddings]
    Adapters --> Gemini[Gemini generation]
    Adapters -. optional .-> OpenAI[Direct OpenAI generation]
```


The control plane accepts a separate admin credential. Chat keys are tenant-scoped and their digests are stored in PostgreSQL. Each gateway replica reads the team's current policy with authentication and maintains its own asynchronous database pool and outbound clients. Application-owned tools execute in the refund service.

Production puts host Nginx on 80/443 in front of the loopback-only Docker edge at `127.0.0.1:8088`. PostgreSQL, Redis, backend services and workers stay on the private Docker bridge. The host replaces public forwarding headers. The edge trusts the bridge gateway's exact IP and the gateway trusts the edge's exact IP. The admin API maintains its bearer boundary. [Network diagram and deployment runbook](docs/DEPLOYMENT.md)

The operator console calls the control plane for teams, keys, policy management, prompts, datasets, evaluations and observability. The public judge session instead uses the MCP service's scoped demo endpoints. Session tokens have short TTLs; the sidecar binds approved active synthetic team IDs server-side and checks scope receipts before returning data. Operator and raw MCP credentials do not reach the viewer, and a demo token cannot authorize gateway generation. The separate refund app exchanges a persona choice for a short-lived customer bearer and uses it for that session's orders. The refund service executes mock tools and calls the gateway for all generation. Model output can propose a quote. A separate customer request confirms or declines it.

The control plane manages team-scoped prompt versions, promotions and immutable evaluation snapshots. A separate evaluation worker uses PostgreSQL leases and a dedicated Redis Stream to execute durable evaluation cells through the gateway. It scores deterministic results in memory and projects financial metrics from the ledger.

```mermaid
flowchart LR
    Admin --> Control[Control plane]
    Control --> DB[(PostgreSQL runs and cells)]
    DB --> Worker[Evaluation worker]
    Worker <--> Stream[Evaluation Redis Stream]
    Worker -->|private cell lease| Gateway
    Gateway -->|one pinned alias| Provider[Configured provider]
    Gateway -->|usage and trace correlation| DB
```

## Chat request sequence

```mermaid
sequenceDiagram
    participant C as Client
    participant G as Gateway
    participant R as Redis
    participant P as PostgreSQL and pgvector
    participant A as Provider adapters
    participant Q as Redis Streams
    C->>G: Chat Completions or registered prompt
    G->>P: Authenticate and load team policy
    G->>R: Per-key RPM admission
    opt Registered prompt invocation
        G->>P: Resolve one immutable version in the caller's team
        G->>G: Validate variables and render fixed-role messages
    end
    G->>G: Validate schema and tool affinity, check topics, redact PII, plan compatible routes
    opt Cache eligible
        G->>P: Tenant-scoped exact lookup
        opt Exact miss and embedding budget available
            G->>R: Admit Azure provider quota when configured
            G->>P: Reserve and record embedding dispatch
            G->>A: Embed sanitized prompt with configured deployment and dimensions
            G->>P: Settle embedding usage and query bounded cosine candidates
            G->>G: Verify deterministic anchors and candidate provenance
        end
    end
    opt No verified cache hit
        loop Eligible provider attempts within shared deadline
            G->>R: Acquire deployment breaker permit
            G->>R: Admit provider quota when configured
            G->>P: Reserve and record generation dispatch
            G->>A: Route generation or eligible pre-commit retry or fallback
            A-->>G: Completion or stream and usage
            G->>P: Settle reported usage or preserve an unresolved hold
            G->>R: Report outcome with permit epoch
        end
        opt Invalid structured output and an admissible repair
            G->>R: Admit a distinct quota permit on the same provider when configured
            G->>P: Reserve and record a distinct repair dispatch
            G->>A: One repair on the same deployment
            G->>P: Settle repair and validate its output
        end
    end
    G-->>C: Complete JSON or stream with terminal SSE on success
    opt Eligible successful completion
        G->>P: Store vetted answer within team limit
    end
    G--)Q: Queue one metadata trace via background publisher
```

Native text and tool SSE can start before provider settlement. On a committed failure the client receives a sanitized error event and EOF. A successful terminal `[DONE]` follows settlement. Structured SSE is buffered until the answer validates. For both JSON and SSE, an eligible cache insert follows ASGI acceptance of the terminal response write. Trace persistence happens after the response and is independent of accounting.

The generation adapter retains a separate bounded HTTP connection pool per
provider process, with a conservative four-second idle expiry that does not
limit active streams. After a valid upstream terminal choice and `[DONE]`, it can
drain the remaining HTTP body within a short time and byte budget to enable
connection reuse. If the attempt deadline is too close or draining fails, the
connection is closed without re-dispatching the generation. Settlement still
precedes successful downstream `[DONE]`. See the
[connection reuse report](docs/reports/GATEWAY_CONNECTION_REUSE_REPORT.md) for
verification and limitations.

Financial accounting uses three durable transactions per provider attempt. Reservation commits estimated usage before dispatch can authorize the upstream call. Dispatch locks the owning team and reservation, then conditionally advances a live reservation from `reserved` to `dispatched`. Settlement applies PostgreSQL numeric deltas to the original UTC window and writes its ledger evidence before a successful terminal response. Financial writers take the team lock first, the shared advisory lock for evaluator teams second, and then any reservation or usage-window locks. Expired reservations that never crossed dispatch release their holds. Attempts with uncertain delivery remain unconfirmed until reconciled. [Accounting optimization and verification](docs/reports/ACCOUNTING_OPTIMIZATION_REPORT.md)

The two optimizations are independent: HTTP cleanup can enable connection reuse, while the SQL changes shorten the durable accounting path. Their combined behavior and verification gates are documented in the [gateway integration report](docs/reports/GATEWAY_INTEGRATION_REPORT.md). The three accounting commits and successful DONE boundary are unchanged.

Provider quotas apply Redis-backed rolling RPM and estimated TPM to each configured provider. The gateway checks quota after breaker admission and before creating a financial reservation. Compatible alternatives retain existing ranking, tool affinity and evaluation constraints. Azure embeddings share Azure generation capacity. Evaluation pacing remains at the worker, and the gateway enforces quota at actual attempt admission, including retries and repairs. An exact cache hit makes no upstream call; a semantic lookup can consume an embedding admission even if generation is avoided.

### Provider-wide admission and evaluator protection

```mermaid
flowchart TD
    R[Compatible candidate] --> B{Breaker permit available?}
    B -->|No| Alt[Consider another compatible route]
    B -->|Yes| Q{Redis provider quota available?}
    Q -->|No - release probe neutrally| Alt
    Q -->|Yes| P{Durable financial admission?}
    P -->|Denied before invocation| Free[Release unused quota best effort]
    P -->|Reserved and dispatched| U[Invoke provider once]
    U --> S[Settle usage or retain uncertain hold]
    Alt -->|No eligible route; local quota exhaustion| E[429 provider_quota_exceeded and Retry-After]
    Alt -->|Candidate available| R
```

An atomic Lua admission uses Redis server time and a rolling 60-second set of attempt IDs and estimated weights. RPM and TPM are checked together; one configured provider counter is shared by aliases, teams and replicas. Quota rejection creates no financial reservation and is not an upstream failure sample. The diagram focuses on the local quota path; existing budget, upstream error, deadline and breaker precedence remains in force. If Redis quota state is unreliable, configured provider admission fails closed. Never release an invocation's capacity merely because actual usage is lower or a provider call failed; only known unused admissions are best-effort released. Ledger settlement remains based on reported usage rather than quota estimates.

Operator-reported production ceilings on 26 December: Azure 60 RPM/200,000 estimated TPM (input plus max output, shared with embedding input), Gemini 12 RPM/200,000 estimated input TPM; evaluation worker pacing 30 and 8 RPM respectively. These are configurable safeguards, not provider promises, and do not reserve interactive capacity. Upstream direct traffic and daily limits remain outside this enforcement. The public evaluator creates isolated teams within per-IP/global provisioning and durable lifetime team limits; a separate finite aggregate INR budget includes all evaluator teams' confirmed charges and holds. [Quota design and production evidence](docs/reports/FINAL_PRODUCTION_VERIFICATION.md#1-distributed-provider-quota-1616) · [Evaluator accounting ADR](docs/adr/0008-public-evaluator-accounting.md)

## Data model

The core financial relationships are independent from asynchronous trace delivery. A logical request can create several attempt reservations (embedding, generation, retry, repair); a quota-denied candidate creates none. Each reservation has at most one ledger row, while trace evidence correlates by request ID and attempt, not by requiring a trace before settlement.

```mermaid
erDiagram
    TEAMS ||--o{ API_KEYS : issues
    TEAMS ||--o{ TEAM_USAGE_WINDOWS : owns
    API_KEYS ||--o{ USAGE_RESERVATIONS : authorizes
    TEAM_USAGE_WINDOWS ||--o{ USAGE_RESERVATIONS : bounds
    USAGE_RESERVATIONS ||--o| USAGE_LEDGER : settles
    TEAMS ||--o{ TRACES : owns
    TRACES ||--o{ TRACE_ATTEMPTS : contains
    TEAMS ||--o{ SEMANTIC_CACHE_ENTRIES : isolates
    TEAMS ||--o{ PROMPTS : owns
    PROMPTS ||--o{ PROMPT_VERSIONS : versions
    TEAMS ||--o{ EVALUATION_DATASETS : owns
    EVALUATION_DATASETS ||--o{ DATASET_SNAPSHOTS : versions
    TEAMS ||--o{ EVALUATION_RUNS : owns
    EVALUATION_RUNS ||--o{ EVALUATION_CELLS : contains
```

| Table | Identity and relationships |
| --- | --- |
| `teams` | Team UUID, routing policy, active status, token and INR budgets, blocked topics, server-assigned evaluator origin. |
| `api_keys` | Key UUID and FK to `teams`. Unique digest, display prefix, RPM, active and expiry state. |
| `team_usage_windows` | Team FK and UTC month, with reserved, confirmed, unconfirmed and unpriced usage counters. |
| `usage_reservations` | Reservation UUID with request/attempt identity, team and key, original month, pricing snapshot, dispatch lease and operation kind. |
| `usage_ledger` | One row per reservation, with actual provider counts, Decimal INR charge, status and reconciliation evidence. |
| `traces` | One row per logical request, with tenant, timing, downstream outcome and sanitized cache and guardrail details. |
| `trace_attempts` | Trace request ID and attempt number, with provider routing and accounting evidence. |
| `semantic_cache_entries` | Team FK, compatibility and exact fingerprints, intent anchors, vector and dimensions, expiry and vetted answer provenance. |
| `prompts`, `prompt_versions`, `prompt_promotions` | Team-scoped identifier, immutable numbered messages and variables, same-prompt production pointer, and promotion history. |
| `evaluation_datasets`, `dataset_snapshots`, `dataset_cases` | Team-scoped dataset identity, immutable numbered snapshots and ordered labelled cases. |
| `evaluation_runs`, `evaluation_cells` | Immutable evaluation inputs, per-cell execution leases, gateway request IDs and score evidence. |
| `refund_orders` | Synthetic orders scoped by owner, offer and resolution state, and bounded conversation summaries with turn leases. |

Evaluation runs freeze a prompt/dataset selection, gateway route identity and parameters. Cells uniquely combine a run, prompt version, model alias and case. A gateway-accepted dispatch cannot be reclaimed as queued even if its worker disappears. The refund service owns mock orders and refund state. [Durable evaluation ADR](docs/adr/0007-durable-evaluations.md)

## Trade-offs

| Choice | Effect |
| --- | --- |
| PostgreSQL and pgvector | Team isolation, metadata filtering, transactions and vector storage share one database. Exact cosine scans are bounded by team capacity and compatibility. A separate vector service could become relevant at higher data volumes and would add consistency and isolation work. |
| Redis RPM, provider quota, breaker and latency state | Multiple gateways coordinate through atomic Redis operations. Configured quota failures fail closed; loss of all counter state or asynchronous failover can forget recent admissions. Breaker permits are fenced against late completions. |
| Provider-wide quota instead of deployment quota | One simple configurable aggregate across teams, route aliases and Azure embeddings. Conservative shared estimates can underutilize independent upstream allocations; the local cap cannot guarantee upstream acceptance or enforce externally consumed capacity. |
| Redis Streams for traces | The gateway uses a bounded in-memory queue and a background publisher. The worker commits before acknowledgment and can reclaim pending messages. Failures and overload can drop traces. |
| Independent financial accounting | PostgreSQL reservations and settlements survive trace loss. Accounting failure stops further paid work. Optional cache failures can bypass the cache and continue through normal generation admission. Team locks serialize accounting updates and cache capacity checks. |
| Conservative cache | Exact lookup comes first. A semantic candidate must pass the configured threshold and deterministic checks for intent, retained wording and route compatibility. The 0.80 default is calibrated for Azure OpenAI text-embedding-3-large at 1536 dimensions. Recalibrate when changing the embedding deployment or dimensions. SQL scopes by tenant, policy version, configuration and expiry. Deployment changes behind a reused identity can leave old entries until expiry. |
| Pattern guardrails | Bounded PII checks and normalized phrase matching cost little and keep matched sensitive input away from providers. Coverage is limited by supported formats, encodings and exact policy phrases. |
| Immutable prompt registry | A short parent-row lock serializes version allocation and promotion. Every registered invocation reads the version once, so changes take effect without a rollout. Exact and semantic cache comparisons include the prompt and version UUIDs. Template syntax bounds substitution work. Natural-language prompt injection remains a separate concern. |
| Structured response buffering | Validation and one budgeted repair finish before structured SSE starts. This improves downstream correctness at the cost of first-content latency. Text and tool streams use incremental forwarding. The bounded JSON Schema subset and no-network resolver cap validation work. |
| Single-VM Compose | Reproducible local and production topology, with host TLS, loopback ingress, root-only secrets and bounded Docker logs. Low operational overhead and predictable credit use, but VM/disk/Redis failure can interrupt the entire deployment; it is not a high-availability or multi-region system. |
| Same-origin release proxy | Routes admin and refund APIs before serving the browser entry points. Gateway SSE remains unbuffered. Demo issuance and chat have separate per-client and per-proxy limits. These controls complement the shared refund team's durable spend ceiling. PostgreSQL and Redis retain named volumes and have no published ports in the release topology. |
| Public evaluator accounting | Atomic Redis provisioning limits handle short bursts. A PostgreSQL transaction guard serializes evaluator reservation admission and settlement against the existing usage windows. Requests retain their team policies and budgets and the lifetime cap incorporates spend from every evaluator team. [Decision record](docs/adr/0008-public-evaluator-accounting.md) |

## Walkthrough

1. **Where does the hot path end?** The client-facing path ends at response delivery. Authentication, RPM, guardrails, cache lookup, provider work, durable settlement and structured validation run on that path. Successful SSE sends `[DONE]` after settlement and can perform a bounded cache write after the terminal send. Trace publication and persistence run in the background.
2. **How does the breaker open and close?** Redis opens it after the configured failure threshold. The first eligible request after cooldown obtains the half-open lease. Success closes it, failure reopens it and a neutral result releases the probe. Lease expiry allows a replacement probe. Epochs fence stale results. Routing can choose a compatible alternative before stream commitment.
3. **How do you stop the cache from serving a wrong answer?** Start with a restricted informational grammar and an exact key scoped to tenant and compatibility. For semantic lookup, require cosine similarity and an exact anchor match before serving an unexpired, vetted entry. Tools, personalization, unsupported contexts, chaos and structured tasks bypass reuse.
4. **What breaks first at 10× traffic?** Likely pressure points are upstream quotas and long concurrent streams, database connection pools and per-team lock contention during paid bursts, cosine scans as entries fill, and trace queue or worker throughput. The paired GCP benchmark isolated provider timing and completed 4,000/4,000 sustained streams with 50 or more open streams. Median trial gateway-added DONE p95 was 2,514.846 ms closed-loop and 122.244 ms staggered after optimizations: both exceed the under-50 ms objective. Further SQL lock/CPU profiling and scaling are future work, not claimed performance gains.

## Refund reference service

A dedicated FastAPI process serves one gateway team. The service receives a team key and uses the gateway for provider access. It supports two legacy synthetic customers and opt-in temporary customer identities with isolated copies of the persona's orders. A request selects one owned order. A LangChain `create_agent` instance uses the shared asynchronous Tomato chat-model adapter and one direct-return tool per semantic turn. Each model call goes to the existing gateway, not an upstream provider SDK. Each turn returns the server-issued gateway request IDs for administrator trace lookup. Model prose is discarded to keep customer-facing claims grounded in persisted state.

The PostgreSQL refund_orders row holds one synthetic item, evidence, report time, quote, resolution reference and state. One reference serves as either a mock ticket or an offer that becomes a receipt. This deliberately limits the demo to one missing-item claim per order. Row locks serialize writes. The model cannot confirm, select another customer, or set a price. No database transaction spans a gateway call. The mock ledger has no external payment side effects or human ticket delivery.

### Refund conversation concurrency

Each owned order carries one resumable conversation UUID, expiry, up to six recent intent/action/outcome summaries, and a separate short-lived turn lease. A short locked transaction claims a 105-second lease before the 90-second chat loop. Another transaction verifies the lease, rechecks policy and commits the tool action and history together. Failed turns release only their own lease. A crashed process leaves a reclaimable lease. Explicit confirmation or decline invalidates an in-flight turn so a late model result cannot undo the decision.

The model sees the server-loaded selected order, policy, and recent typed state summaries. It selects one read, eligible claim action, or bounded local response; no regex or phrase intent routing precedes that model call. A generic or ambiguous missing-item complaint should select clarification, not a claim. The action handler uses the trusted order and eligibility snapshot and the final locked transaction rechecks both before writing. Explicit foreign order identifiers are rejected independently of language intent. The six existing tool names remain; a seventh internal `respond` tool handles clarification and refusals. The server renders text using current order data. No arbitrary model prose, raw transcript, tool arguments, provider metadata or customer credentials are stored in conversation history. This sacrifices verbatim recall. Expiry stops reuse and the next successful new conversation overwrites old summaries. There is no background deletion job.


## Shared conversational model boundary

Both the refund service and Platform Copilot use LangChain's async
`create_agent` with direct-return tools. The shared
`tomato/platform_mcp/gateway_model.py` adapter sends OpenAI-compatible requests
through each application's existing authenticated HTTPX gateway client.
The model receives bounded semantic context, allowed tool definitions and
the user message; it never receives provider credentials, administrator tokens
or mutable database/Redis access. The adapter disables model caching and external
LangSmith tracing for these turns, requires exactly one declared tool call,
validates JSON and schema before tool execution, rejects duplicate keys and
retains sanitized gateway request IDs. An adapter-level continuation test
ensures opaque signed tool metadata can be replayed intact; current agents
do not need a second completion. No retry or summary model call is added.

Copilot discovers the existing five read-only MCP tools, exposes them plus
local context recall/clarification as LangChain tools, binds the chosen team
alias or current reference against the authorized directory, and validates
the original MCP schema before a read. The model selects a period or
`same_period`; the server resolves the verified time anchor, not a date guessed
by the model. Local formatting renders authoritative metrics, rankings, budget,
provider and trace facts. The existing Redis six-selection memory, expiry,
scope, lease and clear behavior are unchanged. A multi-team list does not
establish a singular referent.

Intent is probabilistic, while authorization, accounting, ownership, amount,
eligibility, idempotency and separate customer confirmation stay deterministic.
A valid but semantically mistaken tool selection is possible; strict arguments
do not prove semantic correctness. Refusals and clarification also normally
consume one gateway completion. The trade-off is bounded natural-language
flexibility instead of brittle English string matching or a second classifier.
See [conversational agent refactor](docs/reports/CONVERSATIONAL_AGENTS_REPORT.md).

## MCP package and release boundary

MCP Explorer and Platform Copilot now run from `tomato.platform_mcp` with the same uv lockfile and backend image as the other services. The process remains separate; it receives only the existing admin, MCP and Copilot credentials plus Redis and demo configuration. The host proxy and port 8090 remain unchanged. No gateway hot-path, tool contract, database migration or cache change is introduced. See [managed release cutover](docs/DEPLOYMENT.md#managed-mcp-cutover).

## Submission operations

The production release script builds immutable version-tagged backend and edge images, validates protected settings, backs up PostgreSQL, migrates and waits for health checks before advancing the release marker. The root-owned environment stays outside the Git checkout. IP-address TLS uses scheduled certificate renewal; the edge and MCP host bindings are loopback-only. Retain rollback images and protected backups. Operator smoke passed desktop judge/refund/Copilot and public evaluator APIs, while mobile sidebar remediation and final evaluator trace reconciliation remain open at this report's snapshot. [Final verification](docs/reports/FINAL_PRODUCTION_VERIFICATION.md) · [Deployment runbook](docs/DEPLOYMENT.md) · [Submission audit](docs/reports/SUBMISSION_COMPLIANCE_AUDIT.md).
