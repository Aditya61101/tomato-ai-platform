# ADR 0007 — Durable evaluation cells and gateway dispatch fencing

Store the complete evaluation matrix in PostgreSQL in the submission transaction. A next-dispatch timestamp on the run acts as a durable wakeup schedule. Workers periodically scan due runs and publish identifiers to their own Redis Stream. Redis consumer groups distribute wakeups. Workers reclaim pending deliveries and acknowledge after the claimed batch has finished. A lost or trimmed wakeup can be recreated from PostgreSQL.

Use short PostgreSQL transactions to serialize cell claims against cancellation and completion. Each claim has a fresh lease UUID. The private gateway endpoint checks the lease and run state, then commits the dispatch boundary before rendering and provider work. Only expired claims that never crossed that boundary can be queued again. An expired dispatch becomes indeterminate. Stale workers cannot overwrite terminal cells. The worker does not repeat interrupted HTTP calls. This provides duplicate prevention without claiming exactly-once provider execution.

Use a separate service bearer shared by gateway, control and evaluation worker on the private network. A run references an existing active team API key by UUID for RPM, and all attempts use the team's current guardrails and budget. The gateway reads the immutable cell inputs itself. It ignores public chaos options on the evaluation path, bypasses caching and admits only the frozen alias and deployment identity. Public routing and required evaluator hooks keep their original behavior.

Store score flags, sanitized outcomes and identifiers. The result endpoint projects usage from the durable ledger by team and stable request ID, so later reconciliations update the monetary view without rewriting evaluation history. Provider output is scored in memory and discarded. When the response was lost, reconciled accounting cannot reconstruct its score.

After a batch settles, the worker locks the run and makes any remaining queued work due on the next scan before acknowledging Redis. A crash before this update leaves the original recovery deadline intact. This removes the normal recovery delay between batches. Scans still select only runs with queued work.

The readiness API uses a fleet heartbeat. Docker checks the local container hostname's heartbeat instead. Use one process per container with a unique hostname. Both signals expire after the request deadline plus 30 seconds to accommodate an active batch. A stopped loop may therefore appear healthy until expiry.
