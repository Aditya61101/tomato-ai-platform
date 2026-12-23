import json
import math

from tomato.contracts.registry import EvaluationCase


def unique_fields(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Duplicate field.")
    return obj


def reject_constant(_value):
    raise ValueError("Non-finite JSON.")


def finite_json_float(value: str) -> float:
    result = float(value)
    if not math.isfinite(result):
        reject_constant(value)
    return result


def normalize(text: str) -> str:
    return " ".join(text.split()).casefold()


def equal_json(left, right) -> bool:
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(
            equal_json(left[key], right[key]) for key in right
        )
    if isinstance(left, list):
        return len(left) == len(right) and all(
            equal_json(a, b) for a, b in zip(left, right, strict=True)
        )
    return left == right


def score_reason(case: EvaluationCase, output: str | None, finish="stop", refusal=None) -> str:
    if refusal:
        return "provider_refusal"
    if finish == "length":
        return "output_truncated"
    if finish != "stop":
        return "incomplete_output"
    if not isinstance(output, str) or not output.strip():
        return "empty_output"
    if len(output.encode("utf-8", errors="surrogatepass")) > 32_768:
        return "output_too_large"
    if case.evaluator_type == "exact_match":
        return "matched" if output == case.expected else "value_mismatch"
    if case.evaluator_type == "normalized_exact_match":
        return "matched" if normalize(output) == normalize(case.expected) else "value_mismatch"
    try:
        selected = json.loads(
            output,
            object_pairs_hook=unique_fields,
            parse_constant=reject_constant,
            parse_float=finite_json_float,
        )
        for segment in case.evaluator_config.path:
            if (isinstance(segment, str) and not isinstance(selected, dict)) or (
                isinstance(segment, int) and not isinstance(selected, list)
            ):
                return "type_mismatch"
            selected = selected[segment]
        if type(selected) is not type(case.expected):
            return "type_mismatch"
        return "matched" if equal_json(selected, case.expected) else "value_mismatch"
    except (KeyError, IndexError):
        return "missing_field"
    except (ValueError, RecursionError):
        return "invalid_json"


def score(case: EvaluationCase, output: str | None) -> bool:
    return score_reason(case, output) == "matched"
