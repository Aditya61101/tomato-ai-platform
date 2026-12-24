# Hindi PII detection (24 December 2026)

The gateway's shared deterministic inspection path now recognizes Devanagari
decimal digits (including mixed ASCII/Devanagari digits), Devanagari-script
email addresses, and explicitly labelled Hindi sequences of individual spoken
digits for Indian phone and Aadhaar patterns. Existing ASCII phone, email,
Aadhaar and PAN recognition also applies to localized digit forms.

| Synthetic input | Result |
| --- | --- |
| मेरा फ़ोन नंबर +९१ ९८७६५-४३२१० | PHONE |
| आधार संख्या २३४५ ६७८९ ०१२३ | AADHAAR |
| पैन ABCDE१२३४F | PAN |
| उदाहरण@नमूना.भारत | EMAIL |
| फोन नंबर नौ आठ सात छह पाँच चार तीन दो एक शून्य | PHONE |

The original recursive inspector performs this work, before provider dispatch,
embedding/cache eligibility and trace publication; counts use the existing
categories. The existing fail-closed structural-field handling is unchanged.
The exact and semantic cache policy version is bumped to 3 so old answers
indexed under the earlier detection policy cannot be served. Older entries
expire through normal TTL cleanup; expect a cold cache immediately after rollout.
No new infrastructure, dependencies, model calls or schema migration.

## Verification

- 18 focused pytest cases passed locally using the real inspection code and
  the actual `ApiError` class extracted into a temporary isolated module because
  the runtime's Redis dependency was unavailable. This verifies Devanagari
  and mixed digits, Hindi-labelled spoken sequences, email, nested JSON,
  structural rejection, benign input preservation and cache-output filtering.
- Ruff lint and format passed on the changed Python files.
- The new database-backed case in `tests/test_phase3.py` asserts provider input
  redaction, PII cache bypass, zero embeddings, trace counts and no raw PII in
  logs or persisted trace payloads. The full integration run remains required
  in CI or the operator's locked PostgreSQL/Redis environment.
- No paid requests or deployment performed.

## Limits

Pattern detection is not comprehensive multilingual entity recognition. Hindi
spoken digits require an explicit supported Hindi label and individual digit
words; arbitrary Hindi number phrases, transliterated digits, spelled-out
email/PAN, names and addresses are not covered. Common Indian number formats
are detected heuristically, not identity-verified. No accuracy claim beyond
the synthetic cases is made.
