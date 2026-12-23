# ADR 0006 — Immutable prompt and evaluation inputs

Store team-scoped prompt identities separately from immutable numbered versions. A composite foreign key connects a prompt's production pointer to a version of the same prompt. A parent-row lock serializes version creation and promotion. Promotion updates the pointer and inserts its history row in one transaction. The optional expected-current value distinguishes an omitted precondition from explicit null. The shared admin credential provides no individual actor identity.

Use one team-scoped PostgreSQL query to resolve a requested version and capture its UUID before rendering. PostgreSQL is the source of truth across replicas. In-flight invocations keep their resolved version while later invocations see a newly promoted version. Rollback promotes an older immutable version.

Store ordered system and user messages. Keep system messages fixed and substitute only declared scalar values into user text in a single bounded pass. Reject unknown or malformed syntax. No expression engine or recursive substitution is required. The gateway runs its existing guardrails over the rendered messages. Natural-language prompt injection remains possible.

Store evaluation datasets as identities with ordered, immutable snapshots. A Turn 2 run can pin the dataset snapshot UUID and prompt version UUIDs. Evaluators are a closed set with bounded literal JSON paths. Dataset writes reject recognizable PII with the existing inspector. Heuristics cannot identify all forms of customer data.

Preserve the chat entry point and reuse its execution path for the registered prompt endpoint. Hash both resolved IDs into the existing cache compatibility component. Keep the same eligibility, routing and accounting rules. Record only the resolved IDs, number and resolution mode in the async trace details.
