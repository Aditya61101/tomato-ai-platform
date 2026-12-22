import json

import httpx
import pytest
from pydantic import BaseModel, ConfigDict, Field

from tests.test_phase2 import chat, provision, usage
from tests.test_phase2 import stack as stack
from tomato.gateway.providers.config import GatewaySettings
from tomato.gateway.providers.transport import CompatibleProvider

pytestmark = pytest.mark.database

AZURE = {
    "azure_openai_chat_api_key": "synthetic",
    "azure_openai_chat_base_url": "https://azure.example.test/openai/v1/",
}
VALID = {"items": [{"quantity": 2, "note": None}], "fallback": "none"}
INVALID = {"items": [{"quantity": 0, "note": None}], "fallback": "none"}


class Item(BaseModel):
    model_config = ConfigDict(extra="forbid")

    quantity: int = Field(ge=1, description="Sample contact demo@example.test")
    note: str | None = Field(default=None, json_schema_extra={"deprecated": True})


class Manifest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[Item]
    fallback: Item | str


class Recursive(BaseModel):
    children: list["Recursive"]


def format_for(schema):
    return {"type": "json_schema", "json_schema": {"name": "manifest", "schema": schema}}


@pytest.fixture
def upstream(stack, settings):
    def run(provider, handler):
        transport_settings = GatewaySettings(_env_file=None, **(settings.model_dump() | AZURE))
        return stack(
            provider_type=lambda name: CompatibleProvider(
                name,
                transport_settings,
                httpx.MockTransport(handler),
            ),
            provider_routes=[
                {
                    "provider": provider,
                    "alias": "primary",
                    "upstream_model": "synthetic-deployment",
                    "response_formats": ["json_schema"],
                }
            ],
            max_provider_attempts=2,
            **AZURE,
        )

    return run


@pytest.mark.parametrize("provider", ["azure_openai", "gemini"])
@pytest.mark.parametrize(
    "scenario", ["valid", "repair_stream", "failed_repair", "upstream_rejected"]
)
async def test_pydantic_schema_reaches_provider_without_weakening(
    upstream,
    provider,
    scenario,
):
    original = Manifest.model_json_schema()
    sanitized = json.loads(json.dumps(original))
    sanitized["$defs"]["Item"]["properties"]["quantity"]["description"] = "Sample contact [EMAIL]"
    expected_calls = 2 if scenario in {"repair_stream", "failed_repair"} else 1
    received = []

    async def handler(request):
        if provider == "azure_openai":
            assert request.url.host == "azure.example.test"
        else:
            assert request.url.host == "generativelanguage.googleapis.com"
        body = json.loads(request.content)
        assert body["response_format"] == format_for(sanitized)
        assert body["stream"] is False
        received.append(body)
        if scenario == "upstream_rejected":
            return httpx.Response(400, json={"error": {"message": "private provider diagnostic"}})
        content = (
            VALID
            if scenario == "valid" or (scenario == "repair_stream" and len(received) == 2)
            else INVALID
        )
        return httpx.Response(
            200,
            json={
                "id": "mock-structured",
                "object": "chat.completion",
                "model": "synthetic-deployment",
                "created": 1,
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": json.dumps(content)},
                    }
                ],
                "usage": {"prompt_tokens": 5, "completion_tokens": 2, "total_tokens": 7},
            },
        )

    async with upstream(provider, handler) as (app, client, _, admin, _, _):
        team, _, key = await provision(admin, rpm=1)
        streamed = scenario in {"repair_stream", "failed_repair"}
        result = await chat(client, key, response_format=format_for(original), stream=streamed)
        assert len(received) == expected_calls
        if scenario == "repair_stream":
            assert result.status_code == 200 and result.text.endswith("data: [DONE]\n\n")
            content = []
            for line in result.text.splitlines():
                if line.startswith("data: {"):
                    frame = json.loads(line[6:])
                    content.extend(
                        c["delta"]["content"] for c in frame["choices"] if c["delta"].get("content")
                    )
            assert json.loads("".join(content)) == VALID
        elif scenario == "failed_repair":
            assert result.status_code == 502
            assert result.json()["error"]["code"] == "invalid_structured_output"
            assert "[DONE]" not in result.text and "quantity" not in result.text
        elif scenario == "upstream_rejected":
            assert result.status_code == 400
            assert result.json()["error"]["code"] == "provider_rejected_request"
            assert "private provider diagnostic" not in result.text
        else:
            assert result.status_code == 200
            assert json.loads(result.json()["choices"][0]["message"]["content"]) == VALID
        attempts = (await usage(admin, team))["attempts"]
        assert len(attempts) == expected_calls
        if scenario != "upstream_rejected":
            assert all(row["state"] == "confirmed" and row["total_tokens"] == 7 for row in attempts)
        if expected_calls == 2:
            assert app.state.trace_publisher.events[0].details.repair in {"success", "failed"}
            assert all(
                json.dumps(INVALID) not in message.get("content", "")
                for message in received[1]["messages"]
            )


def ref(name):
    return {"$ref": f"#/$defs/{name}"}


def rejected_schemas():
    expanded = {"A": {"type": "integer"}}
    previous = "A"
    for index in range(8):
        name = f"N{index}"
        expanded[name] = {"anyOf": [ref(previous), ref(previous)]}
        previous = name
    deep = {"type": "integer"}
    for _ in range(22):
        deep = {"type": "array", "items": deep}
    return [
        Recursive.model_json_schema(),
        {"$defs": {"A": ref("B"), "B": ref("A")}, **ref("A")},
        {"$defs": {"A": {"items": ref("A")}}, **ref("A")},
        {"$ref": "https://external.example.test/schema"},
        {"$ref": "file:///external/example"},
        {"$ref": "#/properties/x", "properties": {"x": {"type": "string"}}},
        {"$defs": {"A": {"type": "string"}}, "$ref": "#/$defs/A/type"},
        {"$defs": {"A": {"type": "string"}}, "$ref": "#/$defs/%41"},
        {"$defs": {"A": {"type": "string"}}, "$dynamicRef": "#/$defs/A"},
        {"$defs": {"A": {"$id": "other", "type": "string"}}, **ref("A")},
        ref("missing"),
        {"$defs": expanded, **ref(previous)},
        {"anyOf": [{"type": "integer"}] * 5},
        {"type": "string", "pattern": "(a+)+$"},
        {"type": "integer", "description": "x" * 17000},
        deep,
    ]


async def test_unsafe_schemas_never_reach_transport(upstream):
    async def handler(_request):
        pytest.fail("A rejected schema reached the upstream provider.")

    async with upstream("azure_openai", handler) as (_, client, _, admin, _, _):
        team, _, key = await provision(admin)
        for schema in rejected_schemas():
            response = await chat(client, key, response_format=format_for(schema))
            assert response.status_code == 400, schema
            assert response.json()["error"]["code"] == "invalid_json_schema", schema
        assert (await usage(admin, team))["attempts"] == []
