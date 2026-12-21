import re

from tomato.contracts.chat import ChatRequest

PATTERNS = (
    (re.compile(r"[A-Z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Z0-9-]+(?:\.[A-Z0-9-]+)+", re.I), "[EMAIL]"),
    (re.compile(r"\b[A-Z]{5}[0-9]{4}[A-Z]\b", re.I), "[PAN]"),
    (re.compile(r"(?<![+\d])[2-9]\d{3}[ -]?\d{4}[ -]?\d{4}(?!\d)"), "[AADHAAR]"),
    (
        re.compile(
            r"(?<!\w)(?:\+91[ -]?|0)?[6-9](?:\d{4}[ -]?\d{5}|\d{2}[ -]\d{3}[ -]\d{4})(?!\w)"
        ),
        "[PHONE]",
    ),
)


def redact_text(text: str) -> str:
    for pattern, substitution in PATTERNS:
        text = pattern.sub(substitution, text)
    return text


def redact_messages(request: ChatRequest) -> ChatRequest:
    safe = request.model_copy(deep=True)
    for message in safe.messages:
        if isinstance(message.content, str):
            message.content = redact_text(message.content)
        elif message.content is not None:
            for part in message.content:
                part.text = redact_text(part.text)
        if message.refusal is not None:
            message.refusal = redact_text(message.refusal)
    return safe
