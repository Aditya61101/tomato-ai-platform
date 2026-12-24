import json
import math
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass

from tomato.contracts.chat import ChatRequest
from tomato.runtime import ApiError

# Devanagari letters/marks/digits; exclude danda punctuation from address matches.
HINDI = r"\u0900-\u0963\u0966-\u097f"
EMAIL_LOCAL = rf"A-Z0-9{HINDI}.!#$%&'*+/=?^_\x60{{|}}~-"
EMAIL_DOMAIN = rf"A-Z0-9{HINDI}-"
HINDI_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")
DIGIT_WORDS = {
    "शून्य": "0",
    "जीरो": "0",
    "ज़ीरो": "0",
    "एक": "1",
    "दो": "2",
    "तीन": "3",
    "चार": "4",
    "पांच": "5",
    "पाँच": "5",
    "छह": "6",
    "छः": "6",
    "सात": "7",
    "आठ": "8",
    "नौ": "9",
}
# Require a PII label for individual spoken digits, not ordinary number words.
DIGIT_TOKEN = r"(?:[0-9]|" + "|".join(DIGIT_WORDS) + ")"
SPOKEN_NUMBER = rf"{DIGIT_TOKEN}(?:[ -]+{DIGIT_TOKEN}){{9,11}}"
HINDI_NUMBER = re.compile(
    rf"(?<![\w{HINDI}])(?P<label>"
    r"(?P<phone>फ़ोन|फोन|मोबाइल|दूरभाष|संपर्क)|(?P<aadhaar>आधार कार्ड|आधार))"
    r"(?: +(?:नंबर|नम्बर|संख्या))?(?: +है)? *(?:[:=] *)?"
    rf"(?P<number>{SPOKEN_NUMBER})(?![\w{HINDI}]|[ -]+{DIGIT_TOKEN}(?![\w{HINDI}]))"
)
PATTERNS = (
    (
        re.compile(
            rf"(?<![{EMAIL_LOCAL}])[{EMAIL_LOCAL}]+@[{EMAIL_DOMAIN}]+(?:\.[{EMAIL_DOMAIN}]+)+", re.I
        ),
        "EMAIL",
    ),
    (re.compile(r"\b[A-Z]{5}[0-9]{4}[A-Z]\b", re.I), "PAN"),
    (re.compile(r"(?<![+\w])[2-9]\d{3}[ -]?\d{4}[ -]?\d{4}(?!\w)"), "AADHAAR"),
    (
        re.compile(
            r"(?<!\w)(?:\+?91[ -]?|0[ -]?)?[6-9]"
            r"(?:\d{4}[ -]?\d{5}|\d{2}[ -]\d{3}[ -]\d{4}|\d{4}[ -]\d{3}[ -]\d{2})(?!\w)"
        ),
        "PHONE",
    ),
)
WORDS = re.compile(r"[^\W_]+", re.UNICODE)
UNICODE_ESCAPE = re.compile(r"\\u([0-9a-fA-F]{4})")
ANNOTATIONS = {"description", "title", "examples", "example", "default", "$comment"}


def inspected_object(items):
    result = dict(items)
    if len(result) != len(items):
        raise ApiError(400, "unsafe_json_content", "JSON content contains duplicate keys.")
    return result


def invalid_constant(_value):
    raise ApiError(400, "unsafe_json_content", "JSON content contains a non-finite number.")


def normalized(text: str) -> str:
    return "".join(
        "-" if unicodedata.category(char) == "Pd" else " " if char.isspace() else char
        for char in unicodedata.normalize("NFKC", text)
        if unicodedata.category(char) != "Cf"
    )


def topic_words(text: str) -> str:
    return " ".join(WORDS.findall(normalized(text).casefold()))


@dataclass(frozen=True, slots=True)
class Redaction:
    request: ChatRequest
    counts: dict[str, int]

    @property
    def count(self) -> int:
        return sum(self.counts.values())


class Inspection:
    def __init__(self, topics: tuple[str, ...] = ()):
        self.topics = tuple(f" {phrase} " for topic in topics if (phrase := topic_words(topic)))
        self.counts: Counter[str] = Counter()
        self.nodes = 0
        self.characters = 0

    def check_topics(self, text: str) -> None:
        if self.topics:
            words = f" {topic_words(text)} "
            if any(topic in words for topic in self.topics):
                raise ApiError(400, "blocked_topic", "This request is blocked by the team policy.")

    def inspect(self, text: str, *, structural: bool = False, match_topics: bool = True) -> str:
        self.characters += len(text)
        if self.characters > 1_048_576:
            raise ApiError(400, "request_too_complex", "The request exceeds the inspection limits.")
        unescaped = UNICODE_ESCAPE.sub(lambda match: chr(int(match[1], 16)), text)
        safe = normalized(unescaped)
        if match_topics:
            self.check_topics(safe)
        safe = safe.translate(HINDI_DIGITS)
        changed = False

        def redact_spoken(match):
            nonlocal changed
            digits = "".join(
                DIGIT_WORDS.get(token, token) for token in re.split(r"[ -]+", match["number"])
            )
            category = "PHONE" if match["phone"] else "AADHAAR"
            valid = (
                re.fullmatch(r"[6-9][0-9]{9}", digits)
                if category == "PHONE"
                else re.fullmatch(r"[2-9][0-9]{11}", digits)
            )
            if not valid:
                return match[0]
            changed = True
            self.counts[category] += 1
            return match["label"] + " [" + category + "]"

        safe = HINDI_NUMBER.sub(redact_spoken, safe)
        for pattern, category in PATTERNS:
            safe, count = pattern.subn(f"[{category}]", safe)
            if count:
                changed = True
                self.counts[category] += count
        if changed and structural:
            raise ApiError(
                400, "sensitive_structure", "Sensitive data appeared in a protocol field."
            )
        return safe if changed else text

    def walk(self, value, *, structural: bool = False, depth: int = 0):
        self.nodes += 1
        if self.nodes > 20_000 or depth > 32:
            raise ApiError(400, "request_too_complex", "The request exceeds the inspection limits.")
        if isinstance(value, dict):
            for name in value:
                self.inspect(name, structural=True)
            return {
                name: self.walk(item, structural=structural, depth=depth + 1)
                for name, item in value.items()
            }
        if isinstance(value, list):
            return [self.walk(item, structural=structural, depth=depth + 1) for item in value]
        if isinstance(value, str):
            if len(value) > 262_144:
                raise ApiError(
                    400, "request_too_complex", "The request exceeds the inspection limits."
                )
            if value.lstrip().startswith(("{", "[", '"')):
                try:
                    parsed = json.loads(
                        value, object_pairs_hook=inspected_object, parse_constant=invalid_constant
                    )
                except (ValueError, RecursionError):
                    pass
                else:
                    safe = self.walk(parsed, structural=structural, depth=depth + 1)
                    if safe != parsed:
                        return json.dumps(
                            safe, ensure_ascii=True, separators=(",", ":"), allow_nan=False
                        )
                    return value
            return self.inspect(value, structural=structural)
        if type(value) is int and 9 <= value.bit_length() <= 48:
            self.inspect(str(value), structural=True)
        if isinstance(value, float):
            if not math.isfinite(value):
                invalid_constant(value)
            if 10**9 <= value < 10**13 and value.is_integer():
                self.inspect(str(int(value)), structural=True)
        return value

    def schema(self, value, depth: int = 0):
        self.nodes += 1
        if depth > 32 or self.nodes > 20_000:
            raise ApiError(400, "request_too_complex", "The request exceeds the inspection limits.")
        if isinstance(value, dict):
            result = {}
            for name, item in value.items():
                self.inspect(name, structural=True, match_topics=False)
                if name in ANNOTATIONS:
                    result[name] = self.walk(item, depth=depth + 1)
                elif name in {
                    "properties",
                    "patternProperties",
                    "$defs",
                    "definitions",
                    "dependentSchemas",
                } and isinstance(item, dict):
                    for key in item:
                        self.inspect(key, structural=True)
                    result[name] = {
                        key: self.schema(child, depth + 1) for key, child in item.items()
                    }
                elif name in {"enum", "const", "required"}:
                    result[name] = self.walk(item, structural=True, depth=depth + 1)
                else:
                    result[name] = self.schema(item, depth + 1)
            return result
        if isinstance(value, list):
            return [self.schema(item, depth + 1) for item in value]
        return self.walk(value, structural=True, depth=depth + 1)


def protect(request: ChatRequest, topics: tuple[str, ...] = ()) -> Redaction:
    inspector = Inspection(topics)
    safe = request.model_copy(deep=True)
    inspector.inspect(safe.model, structural=True, match_topics=False)
    for message in safe.messages:
        if isinstance(message.content, str):
            message.content = inspector.walk(message.content)
        elif message.content is not None:
            inspector.check_topics(" ".join(part.text for part in message.content))
            for part in message.content:
                part.text = inspector.walk(part.text)
            if len(message.content) > 1:
                for separator in ("", " "):
                    inspector.inspect(
                        separator.join(part.text for part in message.content), structural=True
                    )
        message.refusal = inspector.walk(message.refusal)
        inspector.walk(message.name, structural=True)
        if message.tool_call_id:
            inspector.inspect(message.tool_call_id, structural=True, match_topics=False)
        # Provider adapters discard replay annotations. Opaque tool metadata is signed.
        for call in message.tool_calls or ():
            inspector.inspect(call.id, structural=True, match_topics=False)
            inspector.walk(call.function.name, structural=True)
            if call.extra_content:
                inspector.walk(
                    {
                        key: value
                        for key, value in call.extra_content.items()
                        if key != "tomato_route"
                    },
                    structural=True,
                )
            call.function.arguments = inspector.walk(call.function.arguments)
    for tool in safe.tools or ():
        inspector.walk(tool.function.name, structural=True)
        tool.function.description = inspector.walk(tool.function.description)
        if tool.function.parameters is not None:
            tool.function.parameters = inspector.schema(tool.function.parameters)
    if safe.response_format and safe.response_format.type == "json_schema":
        schema = safe.response_format.json_schema
        inspector.walk(schema.name, structural=True)
        schema.description = inspector.walk(schema.description)
        schema.schema_ = inspector.schema(schema.schema_)
    return Redaction(safe, dict(inspector.counts))


def redact_messages(request: ChatRequest) -> ChatRequest:
    return protect(request).request


def redact_text(text: str) -> str:
    return Inspection().walk(text)


def cache_safe_output(text: str, topics: tuple[str, ...]) -> bool:
    inspector = Inspection(topics)
    try:
        inspector.walk(text)
    except ApiError:
        return False
    return not inspector.counts
