import asyncio
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import update

from tomato.contracts.chat import ChatRequest
from tomato.db.refund import RefundOrder
from tomato.refund.app import Settings, create_app
from tomato.refund.orders import decision, seed


@pytest.mark.parametrize(
    "amount,verified,hours,expected",
    [
        (100000, True, 47, "eligible"),
        (100001, True, 1, "review"),
        (500, False, 1, "review"),
        (500, True, 49, "outside_window"),
        (500, True, -1, "review"),
    ],
)
def test_policy(amount, verified, hours, expected):
    now = datetime.now(UTC)
    order = SimpleNamespace(
        state="open",
        amount=amount,
        verified=verified,
        reported_at=now,
        delivered_at=now - timedelta(hours=hours),
    )
    assert decision(order, now) == expected


@pytest.mark.database
async def test_refund_workflow(database):
    config = Settings(
        _env_file=None,
        database_url=database["database_url"],
        refund_asha_token="a" * 32,
        refund_kabir_token="b" * 32,
        refund_team_api_key="team",
        refund_gateway_url="http://gateway.test",
    )
    calls = []

    def gateway(request):
        assert str(request.url) == "http://gateway.test/v1/chat/completions"
        assert request.headers["authorization"] == "Bearer team"
        body = json.loads(request.content)
        ChatRequest.model_validate(body)
        advertised = {tool["function"]["name"] for tool in body["tools"]}
        if len(body["messages"]) == 2:
            assert not advertised & {"issue_refund", "escalate_to_human"}
        calls.append(body)
        messages = body["messages"]
        message = messages[1]["content"]
        if "limit" in message:
            return httpx.Response(429)
        names = ["get_order", "check_refund_eligibility"]
        if "attack" in message:
            names = ["issue_refund"]
        elif "loop" in message:
            names = ["get_order"]
        elif "policy" in message or "status" in message:
            names = (
                ["get_refund_policy" if "policy" in message else "get_refund_status"]
                if len(messages) == 2
                else []
            )
        elif len(messages) > 2:
            assert messages[2]["tool_calls"][0]["extra_content"] == {"tomato_route": "opaque"}
            assert messages[3]["tool_call_id"] == messages[2]["tool_calls"][0]["id"]
            outcome = json.loads(messages[-1]["content"])
            names = {"eligible": ["issue_refund"], "review": ["escalate_to_human"]}.get(outcome, [])
        tools = [
            {
                "id": "call_" + uuid4().hex,
                "type": "function",
                "extra_content": {"tomato_route": "opaque"},
                "function": {"name": name, "arguments": "{}"},
            }
            for name in names
        ]
        return httpx.Response(
            200,
            headers={"X-Request-ID": uuid4().hex},
            json={
                "choices": [
                    {
                        "finish_reason": "tool_calls" if names else "stop",
                        "message": {
                            "role": "assistant",
                            "content": "invalid refund promise",
                            "tool_calls": tools,
                        },
                    }
                ]
            },
        )

    app = create_app(config, httpx.MockTransport(gateway))
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client,
    ):
        assert (await client.get("/refund/orders")).status_code == 401
        client.headers["Authorization"] = "Bearer " + "a" * 32

        async def chat(order="T-101", message="missing item"):
            return await client.post("/refund/chat", json={"order_id": order, "message": message})

        assert (await chat("T-201")).status_code == 404
        assert (await chat(message="write code")).json()["tools"] == []
        assert not calls
        assert (await chat(message="refund attack")).status_code == 502
        assert (await chat(message="refund limit")).status_code == 429
        assert len((await chat(message="refund loop")).json()["request_ids"]) == 5
        assert "48 hours" in (await chat(message="refund policy")).json()["message"]
        assert (await chat("T-103")).json()["order"]["eligibility"] == "outside_window"
        for code in ["T-102", "T-104"]:
            ticket = (await chat(code)).json()["order"]
            assert ticket["state"] == "escalated"
            assert (await chat(code)).json()["order"]["reference"] == ticket["reference"]
        proposal = (await chat()).json()
        assert len(proposal["request_ids"]) == 2
        assert proposal["order"]["state"] == "pending"
        ref = proposal["order"]["reference"]
        assert (await chat()).json()["order"]["reference"] == ref

        async def confirm(reference):
            return await client.post(
                "/refund/confirm", json={"order_id": "T-101", "reference": reference}
            )

        assert (await confirm(str(uuid4()))).status_code == 409
        client.headers["Authorization"] = "Bearer " + "b" * 32
        assert (await confirm(ref)).status_code == 404
        client.headers["Authorization"] = "Bearer " + "a" * 32
        async with app.state.sessions.begin() as db:
            await db.execute(
                update(RefundOrder)
                .where(RefundOrder.id == "T-101")
                .values(expires_at=datetime.now(UTC) - timedelta(minutes=1))
            )
        assert (await confirm(ref)).status_code == 409
        new = (await chat()).json()["order"]["reference"]
        assert new != ref
        results = await asyncio.gather(confirm(new), confirm(new))
        assert results[0].json() == results[1].json()
        assert results[0].json()["state"] == "refunded"
        await seed(app.state.sessions)
        assert (await chat(message="refund status")).json()["order"]["reference"] == new
