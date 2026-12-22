import json
import math
import re
from dataclasses import dataclass

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from referencing import Registry

from tomato.contracts.chat import Completion, SchemaResponseFormat
from tomato.runtime import ApiError

MAX_SCHEMA_BYTES = 16_384
MAX_OUTPUT_BYTES = 262_144
MAX_DEPTH = 20
MAX_EXPANDED_WEIGHT = 256
MAX_ALTERNATIVES = 4
MAX_VALIDATION_WORK = 262_144
DIALECT = "https://json-schema.org/draft/2020-12/schema"
LOCAL_REF = re.compile(r"#/\$defs/([A-Za-z0-9_.-]+)")
KEYWORDS = {
    "$schema",
    "$defs",
    "$ref",
    "anyOf",
    "type",
    "description",
    "title",
    "$comment",
    "default",
    "examples",
    "deprecated",
    "readOnly",
    "writeOnly",
    "properties",
    "required",
    "additionalProperties",
    "items",
    "enum",
    "const",
    "minimum",
    "maximum",
    "exclusiveMinimum",
    "exclusiveMaximum",
    "minLength",
    "maxLength",
    "minItems",
    "maxItems",
    "minProperties",
    "maxProperties",
}


def check_tree(value, limit: int) -> int:
    pending = [(value, 0)]
    count = 0
    while pending:
        node, depth = pending.pop()
        count += 1
        if (
            count > limit
            or depth > MAX_DEPTH
            or isinstance(node, float)
            and not math.isfinite(node)
        ):
            raise ValueError("JSON exceeds supported limits.")
        if isinstance(node, dict):
            pending.extend((child, depth + 1) for child in node.values())
        elif isinstance(node, list):
            pending.extend((child, depth + 1) for child in node)
    return count


def expanded_weight(root: dict) -> int:
    """Measure the reference graph without copying expanded schemas."""
    definitions = root.get("$defs", {})
    active = set()
    measured = {}

    def measure(schema) -> tuple[int, int]:
        if isinstance(schema, bool):
            return 1, 1
        identity = id(schema)
        if identity in active or len(active) >= MAX_DEPTH:
            raise ValueError("Cyclic or overly deep schema.")
        if identity in measured:
            return measured[identity]
        if (
            set(schema) - KEYWORDS
            or schema is not root
            and "$defs" in schema
            or schema.get("$schema", DIALECT) != DIALECT
        ):
            raise ValueError("Unsupported schema.")
        alternatives = schema.get("anyOf", [])
        if len(alternatives) > MAX_ALTERNATIVES:
            raise ValueError("Too many alternatives.")
        children = [*schema.get("properties", {}).values(), *alternatives]
        children.extend(schema[key] for key in ("items", "additionalProperties") if key in schema)
        if "$ref" in schema:
            match = LOCAL_REF.fullmatch(schema["$ref"])
            if match is None or match[1] not in definitions:
                raise ValueError("Unsupported reference target.")
            children.append(definitions[match[1]])

        active.add(identity)
        weight, depth = 1 + len(schema.get("required", [])), 1
        for keyword in ("enum", "const"):
            if keyword in schema:
                weight += check_tree(schema[keyword], MAX_EXPANDED_WEIGHT)
        for child in children:
            child_weight, child_depth = measure(child)
            weight += child_weight
            depth = max(depth, 1 + child_depth)
            if weight > MAX_EXPANDED_WEIGHT or depth > MAX_DEPTH:
                raise ValueError("Expanded schema exceeds supported limits.")
        active.remove(identity)
        if weight > MAX_EXPANDED_WEIGHT:
            raise ValueError("Expanded schema exceeds supported limits.")
        measured[identity] = weight, depth
        return weight, depth

    weight, _ = measure(root)
    for definition in definitions.values():
        measure(definition)
    return weight


def unique_object(items):
    result = dict(items)
    if len(result) != len(items):
        raise ValueError("Duplicate JSON key.")
    return result


@dataclass(frozen=True, slots=True)
class Structured:
    validator: Draft202012Validator
    weight: int

    @classmethod
    def compile(cls, format: SchemaResponseFormat) -> "Structured":
        try:
            schema = format.json_schema.schema_
            check_tree(schema, 2048)
            if len(json.dumps(schema, allow_nan=False).encode()) > MAX_SCHEMA_BYTES:
                raise ValueError("Schema exceeds supported limits.")
            Draft202012Validator.check_schema(schema)
            weight = expanded_weight(schema)
            return cls(Draft202012Validator(schema, registry=Registry()), weight)
        except (ValueError, AttributeError, SchemaError, RecursionError):
            raise ApiError(
                400,
                "invalid_json_schema",
                "Use a valid schema in the supported Draft 2020-12 subset.",
            ) from None

    def result(self, completion: Completion) -> str:
        choices = completion.choices
        if any(c.finish_reason == "content_filter" or c.message.refusal for c in choices):
            return "refusal"
        if len(choices) != 1:
            return "invalid"
        choice = choices[0]
        content = choice.message.content
        if choice.message.tool_calls:
            return (
                "tool_call"
                if choice.finish_reason == "tool_calls" and not (content or "").strip()
                else "mixed_tool"
            )
        if choice.finish_reason != "stop" or not content:
            return "invalid"
        try:
            if len(content.encode()) > MAX_OUTPUT_BYTES:
                return "invalid"
            parsed = json.loads(content, object_pairs_hook=unique_object)
            check_tree(parsed, min(8192, MAX_VALIDATION_WORK // self.weight))
            return "valid" if self.validator.is_valid(parsed) else "invalid"
        except (ValueError, RecursionError, OverflowError):
            return "invalid"


def structured_error() -> ApiError:
    return ApiError(
        502,
        "invalid_structured_output",
        "The provider did not return valid structured output.",
        "server_error",
    )
