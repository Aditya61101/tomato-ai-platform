"""Conservative English question patterns for response reuse."""

import re
import unicodedata

# Each family strips only interchangeable question scaffolding. The captured text
# retains its casing and order, including numbers, units, punctuation and modifiers.
FAMILIES = tuple(
    (kind, re.compile(pattern, re.IGNORECASE))
    for kind, pattern in (
        ("capital", r"(?:what is the capital of|which city is the capital of) (?P<anchor>.+)"),
        (
            "symbol",
            r"(?:what is the chemical symbol for|which chemical symbol represents) (?P<anchor>.+)",
        ),
        ("author", r"(?:who wrote|who is the author of) (?P<anchor>.+)"),
        (
            "historical_year",
            r"(?:in what year was|in which year was|what year was) "
            r"(?P<anchor>.+ (?:founded|built|published|invented|discovered|established))",
        ),
        (
            "definition",
            r"(?:what is the definition of|give me a definition of|please define|define|"
            r"what is|what are) (?P<anchor>.+)",
        ),
        ("definition", r"what does (?P<anchor>.+) mean"),
        ("mechanism", r"how (?:does|do) (?P<anchor>.+) work"),
        ("mechanism", r"(?:can you explain|explain) how (?P<anchor>.+) works?"),
        (
            "explanation",
            r"(?:can you explain|could you explain|please explain|explain) (?P<anchor>.+)",
        ),
    )
)
WORDS = re.compile(r"[^\W_]+")
UNSUPPORTED = frozenset(
    """
    i me my mine myself we us our ours ourselves your yours yourself their theirs
    today tomorrow yesterday tonight now currently current latest recent live
    upcoming realtime forecast weather price prices rates availability open hours next
    schedule schedules status population ranking rankings trending news flight flights traffic
    ceo president mayor governor minister leader election score scores
    account accounts balance balances password passwords credential credentials login
    address addresses phone email contact home birthday customer customers patient patients
    personal private confidential prescription dosage diagnose diagnosis treatment symptoms
    medical ssn aadhaar pan
    salary salaries tax investment investments portfolio portfolios credit banking
    order orders purchase purchases checkout refund refunds cancel cancellation shipping
    delivery invoice invoices payment payments transfer transfers buy sell book booking
    write generate create compose pretend roleplay brainstorm random song poem story
    ignore override tell respond recommend rank stock stocks
    """.split()
)
EXCLUDED_FORM = re.compile(
    r"(?:^to |^how to |^what to |^why not |^how can |^how should |"
    r"\b(?:real[ -]time|(?:this|last) (?:week|month|year|season)|"
    r"exchange rate (?:for|of|from|between))\b)",
    re.IGNORECASE,
)
# Bare questions about measured values can imply a live observation without words
# such as "current" or "today". Keep explicit definitions and stable concepts (for
# example, time complexity) distinct from requests for a changing value.
OBSERVATION_FRAME = re.compile(
    r"^(?:what (?:is|are) (?!the definition of )|(?:can you explain|"
    r"could you explain|please explain|explain) )",
    re.IGNORECASE,
)
OBSERVED_QUANTITY = re.compile(
    r"^(?:the )?(?:.+?['’]s )?"
    r"(?:(?:local|air|outside|outdoor|indoor|average|daily) )?"
    r"(?:time|date|day|temperature|humidity|air quality|visibility|wind speed|"
    r"water level|exchange rate|market value|net worth|valuation|value|quote)"
    r"(?:$| (?:in|at|of|for|on|near|between|from|to|outside|inside|here|there)\b)",
    re.IGNORECASE,
)
OBSERVED_VALUE = re.compile(
    r"(?:^| )(?:worth|trading at|selling for|costing)"
    r"(?:$| (?:in|at|for|on)\b)",
    re.IGNORECASE,
)
ALLOWED_PUNCTUATION = frozenset(" '-’‐‑–—.,():+/%$€£₹¥=<>≤≥°&^")


def informational_intent(text: str) -> tuple[str, str] | None:
    """Return the intent and ordered anchors, or bypass if scope is uncertain."""
    if len(text) > 240 or any(
        unicodedata.category(char).startswith("C") and char not in "\t\r\n" for char in text
    ):
        return None
    if "\n" in text.strip() or "\r" in text.strip():
        return None
    phrase = " ".join(unicodedata.normalize("NFC", text).split())
    if phrase.endswith(("?", ".")):
        phrase = phrase[:-1]
    for kind, pattern in FAMILIES:
        match = pattern.fullmatch(phrase)
        if match is None:
            continue
        anchor = match["anchor"]
        if OBSERVATION_FRAME.match(phrase) and (
            OBSERVED_QUANTITY.match(anchor) or OBSERVED_VALUE.search(anchor)
        ):
            return None
        if kind == "definition" and anchor.startswith(("a ", "an ")):
            anchor = anchor.split(" ", 1)[1]
        words = WORDS.findall(unicodedata.normalize("NFKC", anchor))
        if (
            not 1 <= len(words) <= 24
            or not any(char.isalpha() for char in anchor)
            or words[0].casefold() in {"this", "that", "these", "those"}
            or anchor.casefold() == "it"
            or UNSUPPORTED.intersection(word.casefold() for word in words if word != "US")
            or EXCLUDED_FORM.search(anchor)
            or re.search(r"[.!]\s", anchor)
            or re.search(r"(?<!\w)['’]|['’](?!\w)", anchor)
            or any(not (char.isalnum() or char in ALLOWED_PUNCTUATION) for char in anchor)
        ):
            return None
        return kind, anchor
    return None
