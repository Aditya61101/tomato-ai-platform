import json
from uuid import uuid4

import pytest

from tomato.contracts.chat import ChatRequest
from tomato.gateway.pii import protect
from tomato.gateway.routing.candidates import attach_route, validate_history
from tomato.runtime import ApiError


def test_nested_escaped_redaction_and_verified_affinity(settings):
    team = uuid4()
    call = {
        "id": "search_1",
        "type": "function",
        "function": {
            "name": "search",
            "arguments": r'{"items":[{"contact":"demo\u0040example.test","pan":"ABCDE1234F"}]}',
        },
        "extra_content": {"google": {"thought_signature": "opaque-trusted-evidence"}},
    }
    attach_route([call], team, "f" * 32, settings.api_key_pepper)
    raw = ChatRequest.model_validate(
        {
            "model": "auto",
            "messages": [
                {"role": "assistant", "tool_calls": [call]},
                {
                    "role": "tool",
                    "tool_call_id": "search_1",
                    "content": '{"email":"another@example.test"}',
                },
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "text",
                            "text": "Call +９１ ９８７６５‑４３２１０ or 2345 6789 0123.",
                        }
                    ],
                },
            ],
            "tools": [
                {
                    "type": "function",
                    "function": {
                        "name": "search",
                        "description": "Contact schema@example.test",
                        "parameters": {
                            "properties": {
                                "description": {
                                    "type": "string",
                                    "examples": ["example@example.test"],
                                }
                            }
                        },
                    },
                }
            ],
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": "answer",
                    "schema": {"type": "object", "description": "Describe hello@example.test"},
                },
            },
        }
    )
    before = raw.model_dump_json()
    assert validate_history(raw, team, settings.api_key_pepper) == "f" * 32
    result = protect(raw)
    assert raw.model_dump_json() == before
    history = result.request.messages[0].tool_calls[0]
    assert history.extra_content == call["extra_content"]
    assert validate_history(result.request, team, settings.api_key_pepper) == "f" * 32
    assert json.loads(history.function.arguments) == {
        "items": [{"contact": "[EMAIL]", "pan": "[PAN]"}]
    }
    assert result.counts == {"EMAIL": 5, "PAN": 1, "PHONE": 1, "AADHAAR": 1}
    assert "Contact [EMAIL]" == result.request.tools[0].function.description
    assert "[EMAIL]" in result.request.response_format.json_schema.schema_["description"]


@pytest.mark.parametrize(
    ("content", "blocked", "error"),
    [
        (r'{"a":"raw@example.test","a":"duplicate"}', (), "unsafe_json_content"),
        ('{"a":9876543210}', (), "sensitive_structure"),
        (r'{"a":"ＣＲＥＤＩＴ\u002dＣＡＲＤ"}', ("credit card",), "blocked_topic"),
        ("The address demo@fraud.test is blocked", ("fraud",), "blocked_topic"),
    ],
)
def test_guardrails_fail_closed(content, blocked, error):
    request = ChatRequest.model_validate(
        {"model": "auto", "messages": [{"role": "user", "content": content}]}
    )
    with pytest.raises(ApiError) as raised:
        protect(request, blocked)
    assert raised.value.code == error
    assert content not in str(raised.value)


def test_topic_matching_uses_whole_words():
    request = ChatRequest.model_validate(
        {
            "model": "auto",
            "messages": [
                {"role": "user", "content": "Discuss fraudulent descriptions and scaffolds."}
            ],
        }
    )
    assert protect(request, ("fraud", "fold")).count == 0
