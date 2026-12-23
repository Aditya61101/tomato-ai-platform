# Phase 5A · Refund reference service

## Run locally

Use a dedicated team with a low INR and token budget. Issue a key from the control plane and set REFUND_TEAM_API_KEY in your private .env. Generate two independent customer tokens with `uv run --locked python -c "import secrets; print(secrets.token_urlsafe(32))"` twice and set REFUND_ASHA_TOKEN and REFUND_KABIR_TOKEN. Never publish these credentials. REFUND_MODEL defaults to auto.

From the backend worktree with Docker Desktop running, use PowerShell.

```powershell
docker compose --profile tools run --rm --build migrate
docker compose --profile evaluation --profile refund up -d --build
docker compose --profile refund ps
$base = "http://127.0.0.1:8002"
$token = uv run --locked python -c "from dotenv import dotenv_values; print(dotenv_values('.env')['REFUND_ASHA_TOKEN'])"
$headers = @{ Authorization = "Bearer $token" }
Invoke-RestMethod "$base/refund/orders" -Headers $headers
```

The following optional chat request incurs gateway usage. The agent makes at most five logical calls with a 90-second overall chat deadline. Provider retries may add attempts. Use the returned request_ids to inspect /admin/traces/{request_id} on the control service with administrator authentication.

```powershell
$turn = Invoke-RestMethod "$base/refund/chat" -Method Post -Headers $headers -ContentType "application/json" -Body '{"order_id":"T-101","message":"My paneer roll is missing. Please refund it."}'
$turn | ConvertTo-Json -Depth 8
```

Only after reviewing a pending offer and choosing to confirm, run the separate mock action.

```powershell
if ($turn.order.state -ne "pending") { throw "No pending offer" }
$body = @{ order_id = $turn.order.order_id; reference = $turn.order.reference } | ConvertTo-Json
Invoke-RestMethod "$base/refund/confirm" -Method Post -Headers $headers -ContentType "application/json" -Body $body
```

## Demonstration rules

Synthetic claims record their report time at seeding. A verified item reported within 48 hours and worth at most ₹1,000 qualifies. Offers last ten real minutes. Other timely claims go to review. These are sample policy choices. Startup inserts missing orders and preserves prior resolutions. Use a fresh isolated demo database for a clean walkthrough.

| Order | Scenario |
| --- | --- |
| T-101 | Asha, ₹150 missing item, confirm once and retry |
| T-102 | Asha, ₹3,000, review ticket |
| T-103 | Asha, 72 hours late, outside policy |
| T-104 | Asha, insufficient evidence, review ticket |
| T-201 | Kabir, ₹180, unavailable to Asha |

## Evidence and limitations

Five policy cases and one ASGI integration workflow passed with a temporary PostgreSQL 16.2 instance and HTTPX MockTransport. The isolated harness exercised migration 0008 up/down/up, compared the new table with ORM metadata, and validated mock requests with ChatRequest. It covered ownership, signed-metadata passthrough using a synthetic marker, malformed action order, scope refusal, rate limits, bounded looping, expiry, concurrent confirmation and restart-safe seeding. The harness used Python 3.13.5 and a separate dependency environment. Run the complete locked suite with isolated PostgreSQL and Redis before merging.

The focused harness used a simulated gateway. The English keyword scope check is intentionally narrow. Conversations carry persisted order state across turns, without free-form chat history. The agent stores no raw chat text. The model selects tools and the server renders the outcome. Tickets are local simulated records. The separate customer app and temporary sessions are covered in [Phase 5B](PHASE_5B_REPORT.md).

## Conversation refinement · 0009_refund_memory

Apply the migration before starting the updated refund image. The commands above rebuild both. The default conversation timeout is 30 minutes. One conversation per customer-owned order allows a browser to resume after a refresh without storing transcripts. The order's ten-minute quote deadline is independent.

After obtaining a pending offer with the earlier chat example, try this alternative to confirmation. The follow-up uses the paid gateway. The decline itself makes no model call.

```powershell
$follow = @{order_id=$turn.order.order_id; conversation_id=$turn.conversation_id; message="Why only this amount?"}
$reply = Invoke-RestMethod "$base/refund/chat" -Method Post -Headers $headers -ContentType "application/json" -Body ($follow | ConvertTo-Json)
$reply | ConvertTo-Json -Depth 8
if ($reply.order.state -ne "pending") { throw "No pending offer" }
$decision = @{order_id=$reply.order.order_id; reference=$reply.order.reference}
Invoke-RestMethod "$base/refund/decline" -Method Post -Headers $headers -ContentType "application/json" -Body ($decision | ConvertTo-Json)
```

The contextual scope check combines English patterns and model-selected response intents. Customer-facing messages are grounded templates. Tool activity includes safe local timings and gateway request IDs. See the [API contracts](../API_CONTRACTS.md) for status codes and the [architecture](../../ARCHITECTURE.md) for lease recovery. Downgrading 0009 discards conversation memory and returns declined records to open.

Seven focused tests passed with PostgreSQL 16.2, Python 3.13.5 and mocked HTTPX gateway responses. The temporary harness ran 0008 followed by 0009 upgrade, downgrade and upgrade, and checked refund table metadata. Tests covered concurrent turns, late results after decline, replacement offers, bounded summaries, opaque tool metadata, status and amount follow-ups, scope refusal, ownership, conversation expiry and stale references.

## Operator verification

The complete Phase 5A non-live suite passed **261 tests** with PostgreSQL/pgvector and Redis. Separately, the operator independently verified the live refund workflow. **Eight checks passed** with **13 Gemini gateway requests**, **5,505 confirmed tokens** and **₹0.1626305 confirmed usage**. The integrated release verification is recorded in [Phase 6A](PHASE_6A_REPORT.md).
