# Refund conversation refinements (24 December 2026)

The production walkthrough exposed repetitive follow-ups after a refund was quoted,
confirmed or escalated. The initial tool-driven claim flow remains unchanged. The
reply now distinguishes the customer's intent from authoritative order state.

| Follow-up | Behavior |
| --- | --- |
| Why is the price ₹150? | Explain the stored item price. |
| Increase my refund to ₹500 | Explain that the amount cannot be increased. |
| Go ahead and process it | Explain that the customer must select Confirm or Decline. |
| Can you issue another refund? (already refunded) | Return the existing receipt, refuse a duplicate, suggest human support if payment is missing. |
| Just approve it yourself (already escalated) | Return the existing ticket and explain that human review cannot be bypassed. |
| Another customer's order reference | Give an account-scoped response without looking up the referenced order. |

Recognized confirmation and amount-change requests, other-order requests, and
repeated claims against pending, refunded, escalated or rejected orders are
handled locally. No gateway calls or action tools are needed for those turns.
They still use the existing bounded conversation history and transaction. The
actual quote, explicit confirmation endpoint, reference checks, expiration,
amount, owner and eligibility rules are unchanged. New genuine claims still
use the gateway/tool loop; policy and status questions retain the existing path.
There are no extra model calls, dependencies or deployment requirements.

## Verification

- 16 focused pytest cases passed locally using Python 3.13.5 and
  `pytest --noconftest tests/test_refund_conversation_responses.py`.
  Tests exercise classification, replies and mocked transaction boundaries
  (no model or action for deterministic follow-ups).
- Ruff lint and format passed for changed Python files.
- PostgreSQL service-level workflow regression assertions were added to
  `tests/test_refund.py`. The full suite needs the project's locked dependencies
  and isolated PostgreSQL/Redis services; these were unavailable in this
  workspace. CI and the usual isolated integration run remain required.
- No paid calls, production data changes or deployment performed.

The classifier is deliberately conservative and English-oriented. It is not a
general conversational model, does not recognize every paraphrase and never
authorizes financial actions from chat text. Model-assisted classification is
retained for ambiguous follow-ups and model output remains constrained to labels.
