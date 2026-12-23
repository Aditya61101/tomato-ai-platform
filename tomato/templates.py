import re

from tomato.contracts.registry import (
    MAX_VARIABLE_BYTES,
    PromptVersionCreate,
    Scalar,
    TemplateMessage,
)
from tomato.runtime import ApiError

PLACEHOLDER = re.compile(r"(?<!{){{[ \t]*([a-zA-Z_][a-zA-Z0-9_]{0,31})[ \t]*}}(?!})")
RESERVED = re.compile(r"{{|}}|{%|%}|{#|#}")
MAX_MESSAGE_BYTES = 8192
MAX_CONTENT_BYTES = 24_576
VARIABLE_TYPES = {"string": (str,), "integer": (int,), "number": (int, float), "boolean": (bool,)}


def text_size(value: str) -> int:
    if "\x00" in value:
        raise ApiError(400, "invalid_content", "Text cannot contain a null character.")
    try:
        return len(value.encode())
    except UnicodeError:
        raise ApiError(400, "invalid_content", "Text must be valid UTF-8.") from None


def check_messages(messages: list[TemplateMessage]) -> None:
    sizes = [text_size(message.content) for message in messages]
    if max(sizes) > MAX_MESSAGE_BYTES or sum(sizes) > MAX_CONTENT_BYTES:
        raise ApiError(400, "prompt_too_large", "The prompt exceeds the allowed size.")
    if any(not message.content.strip() for message in messages):
        raise ApiError(400, "invalid_template", "Message content cannot be blank.")


def check_value(value: Scalar, kind: str) -> None:
    if type(value) not in VARIABLE_TYPES[kind]:
        raise ApiError(400, "invalid_variables", "A variable does not match its declared type.")
    if isinstance(value, str) and text_size(value) > MAX_VARIABLE_BYTES:
        raise ApiError(400, "invalid_variables", "A variable exceeds the allowed size.")


def validate_template(template: PromptVersionCreate) -> None:
    check_messages(template.messages)
    definitions = {item.name: item for item in template.variables}
    if len(definitions) != len(template.variables):
        raise ApiError(400, "invalid_template", "Variable definitions must be unique.")
    if not any(message.role == "user" for message in template.messages):
        raise ApiError(400, "invalid_template", "A user message is required.")
    for message in template.messages:
        if RESERVED.search(PLACEHOLDER.sub(" ", message.content)):
            raise ApiError(400, "invalid_template", "Use only simple variable placeholders.")
        placeholders = set(PLACEHOLDER.findall(message.content))
        if message.role == "system" and placeholders:
            raise ApiError(400, "invalid_template", "System messages must be fixed.")
        if placeholders - definitions.keys():
            raise ApiError(400, "invalid_template", "Every placeholder must be declared.")
    for definition in template.variables:
        if definition.default is not None:
            check_value(definition.default, definition.type)
    if template.description is not None:
        text_size(template.description)


def render(template: PromptVersionCreate, variables: dict[str, Scalar]) -> list[TemplateMessage]:
    if variables.keys() - {item.name for item in template.variables}:
        raise ApiError(400, "invalid_variables", "Unexpected template variables.")
    values = {}
    for definition in template.variables:
        value = variables.get(definition.name, definition.default)
        if value is None:
            raise ApiError(400, "invalid_variables", "A required variable is missing.")
        check_value(value, definition.type)
        values[definition.name] = str(value).lower() if type(value) is bool else str(value)

    rendered = []
    remaining = MAX_CONTENT_BYTES
    for message in template.messages:
        parts = []
        size = 0
        cursor = 0
        for match in PLACEHOLDER.finditer(message.content):
            literal = message.content[cursor : match.start()]
            value = values[match[1]]
            size += text_size(literal) + text_size(value)
            if size > min(remaining, MAX_MESSAGE_BYTES):
                raise ApiError(400, "prompt_too_large", "The rendered prompt is too large.")
            parts.extend((literal, value))
            cursor = match.end()
        tail = message.content[cursor:]
        size += text_size(tail)
        if size > min(remaining, MAX_MESSAGE_BYTES):
            raise ApiError(400, "prompt_too_large", "The rendered prompt is too large.")
        parts.append(tail)
        remaining -= size
        content = "".join(parts)
        if not content.strip():
            raise ApiError(400, "invalid_variables", "A rendered message cannot be blank.")
        rendered.append(TemplateMessage(role=message.role, content=content))
    check_messages(rendered)
    return rendered
