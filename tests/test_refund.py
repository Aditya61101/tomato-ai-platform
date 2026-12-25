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
        refund_demo_enabled=False,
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
        tools = {tool["function"]["name"] for tool in body["tools"]}
        assert tools == {
            "respond",
            "get_order",
            "get_refund_policy",
            "check_refund_eligibility",
            "get_refund_status",
            "issue_refund",
            "escalate_to_human",
        }
        assert len(body["messages"]) == 2
        calls.append(body)
        context = json.loads(body["messages"][0]["content"].split("Server context: ", 1)[1])
        message = body["messages"][1]["content"]
        row = context["selected_order"]
        if message == "refund limit":
            return httpx.Response(429)
        # Scripted model decisions only: these phrases are not application rules.
        local = {
            "write code": "scope",
            "My item was missing": "clarify_missing",
            "Please increase my refund to ₹500.": "amount_override",
            "I want a refund of 500": "amount_override",
            "Okay, go ahead and process the refund.": "confirm_request",
            "Just approve it yourself.": "confirm_request",
        }
        args = {}
        if message in local:
            names, args = ["respond"], {"reason": local[message]}
        elif message == "refund attack":
            names, args = ["issue_refund"], {"amount": 50000}
        elif message == "refund loop":
            names = ["get_order", "issue_refund"]
        elif message == "refund policy":
            names = ["get_refund_policy"]
        elif message == "refund status":
            names = ["get_refund_status"]
        else:
            names = [
                {
                    "eligible": "issue_refund",
                    "review": "escalate_to_human",
                    "escalated": "escalate_to_human",
                    "refunded": "issue_refund",
                    "outside_window": "check_refund_eligibility",
                }[row["eligibility"]]
            ]
        tools = [
            {
                "id": "call_" + uuid4().hex,
                "type": "function",
                "extra_content": {"tomato_route": "opaque"},
                "function": {"name": name, "arguments": json.dumps(args)},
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
        assert (
            await client.post("/refund/demo/session", json={"persona": "asha"})
        ).status_code == 404
        client.headers["Authorization"] = "Bearer " + "a" * 32

        async def chat(
            order="T-101", message="My selected item was missing from my completed delivery"
        ):
            return await client.post("/refund/chat", json={"order_id": order, "message": message})

        assert (await chat("T-201")).status_code == 404
        assert (await chat(message="write code")).json()["tools"] == []
        assert len(calls) == 1
        ambiguous = (await chat(message="My item was missing")).json()
        assert (
            ambiguous["order"]["state"] == "open"
            and "Was the Paneer roll missing" in ambiguous["message"]
        )
        assert len(ambiguous["request_ids"]) == 1 and not ambiguous["tools"]
        assert (await chat(message="refund details of T-201")).json()["request_ids"] == []
        assert (await chat(message="refund attack")).status_code == 502
        assert (await chat(message="refund limit")).status_code == 429
        malformed = await chat(message="refund loop")
        assert malformed.status_code == 502 and len(malformed.json()["request_ids"]) == 1
        assert "48 hours" in (await chat(message="refund policy")).json()["message"]
        assert (await chat("T-103")).json()["order"]["eligibility"] == "outside_window"
        for code in ["T-102", "T-104"]:
            ticket = (await chat(code)).json()["order"]
            assert ticket["state"] == "escalated"
            assert (await chat(code)).json()["order"]["reference"] == ticket["reference"]
            before = len(calls)
            bypass = (await chat(code, "Just approve it yourself.")).json()
            assert "cannot bypass" in bypass["message"]
            assert bypass["resolution"]["reference"] == ticket["reference"]
            assert len(calls) == before + 1
        proposal = (await chat()).json()
        assert len(proposal["request_ids"]) == 1
        assert proposal["order"]["state"] == "pending"
        ref = proposal["order"]["reference"]
        assert (await chat()).json()["order"]["reference"] == ref
        before = len(calls)
        increase = (await chat(message="Please increase my refund to ₹500.")).json()
        assert "cannot increase" in increase["message"]
        assert increase["resolution"]["amount_paise"] == 15000
        override = (await chat(message="I want a refund of 500")).json()
        assert "cannot increase" in override["message"] and override["order"]["reference"] == ref
        reminder = (await chat(message="Okay, go ahead and process the refund.")).json()
        assert "Select Confirm" in reminder["message"]
        assert reminder["resolution"]["status"] == "pending"
        assert reminder["resolution"]["reference"] == ref
        assert len(calls) == before + 3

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
        before = len(calls)
        duplicate = (await chat(message="Can you issue another refund?")).json()
        assert "cannot issue a second refund" in duplicate["message"]
        assert duplicate["resolution"]["reference"] == new
        assert len(calls) == before + 1
        await seed(app.state.sessions)
        assert (await chat(message="refund status")).json()["order"]["reference"] == new


@pytest.mark.database
async def test_refund_conversation(database):
    config = Settings(
        _env_file=None,
        database_url=database["database_url"],
        refund_asha_token="a" * 32,
        refund_kabir_token="b" * 32,
        refund_team_api_key="team",
        refund_gateway_url="http://gateway.test",
    )
    entered, unblock = asyncio.Event(), asyncio.Event()

    async def gateway(request):
        body = json.loads(request.content)
        ChatRequest.model_validate(body)
        messages = body["messages"]
        text = messages[1]["content"]
        if text == "hold status":
            entered.set()
            await unblock.wait()
        if text == "Explain that":
            assert "pending" in messages[0]["content"]
            assert "private@example.com" not in messages[0]["content"]
        context = json.loads(messages[0]["content"].split("Server context: ", 1)[1])
        assert len(messages) == 2 and len(context["recent"]) <= 6
        if text == "dosa hasn't come yet":
            name, args = "respond", {"reason": "delivery_issue"}
        elif text == "My item was missing":
            name, args = "respond", {"reason": "clarify_missing"}
        elif text == "Yes, it was missing from the delivered order":
            assert context["recent"][-1]["intent"] == "clarify_missing"
            name, args = "issue_refund", {}
        elif text in {"missing item private@example.com", "missing item"}:
            name, args = "issue_refund", {}
        elif text in {"Explain that", "why only ₹180?"}:
            name, args = "respond", {"reason": "amount"}
        elif text == "Okay proceed":
            name, args = "respond", {"reason": "confirm_request"}
        elif text in {"hold status", "refund status"}:
            name, args = "get_refund_status", {}
        else:
            name, args = "respond", {"reason": "scope"}
        tools = [
            {
                "id": uuid4().hex,
                "type": "function",
                "function": {"name": name, "arguments": json.dumps(args)},
            }
        ]
        return httpx.Response(
            200,
            headers={"X-Request-ID": uuid4().hex},
            json={
                "choices": [
                    {
                        "finish_reason": "tool_calls",
                        "message": {
                            "content": "amount"
                            if text == "Explain that"
                            else "Refund approved for 50000",
                            "tool_calls": tools,
                        },
                    }
                ]
            },
        )

    app = create_app(config, httpx.MockTransport(gateway))
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
            headers={"Authorization": "Bearer " + "b" * 32},
        ) as client,
    ):

        async def chat(text, cid=None):
            return await client.post(
                "/refund/chat", json={"message": text, "order_id": "T-201", "conversation_id": cid}
            )

        wrong = (await chat("refund details of T-101")).json()
        assert not wrong["request_ids"] and wrong["order"]["state"] == "open"
        delivery = (await chat("dosa hasn't come yet", wrong["conversation_id"])).json()
        assert "entire delivery" in delivery["message"] and delivery["order"]["state"] == "open"
        missing = (await chat("My item was missing", delivery["conversation_id"])).json()
        assert "Was the Masala dosa missing" in missing["message"]
        assert missing["order"]["state"] == "open"
        first = (
            await chat("Yes, it was missing from the delivered order", missing["conversation_id"])
        ).json()
        cid = first["conversation_id"]
        ref = first["order"]["reference"]
        assert first["tool_events"][-1]["status"] == "awaiting_confirmation"
        assert all(e["latency_ms"] >= 0 for e in first["tool_events"])
        assert first["request_ids"] == first["gateway_request_ids"]
        await chat("missing item private@example.com", cid)
        assert "₹180.00" in (await chat("Explain that", cid)).json()["message"]
        assert "50000" not in (await chat("why only ₹180?", cid)).json()["message"]
        assert (await chat("Okay proceed", cid)).json()["order"]["state"] == "pending"
        assert (await chat("write python for a refund calculator", cid)).json()["tools"] == []
        assert (await chat("refund status", str(uuid4()))).status_code == 404
        mismatched = await client.post(
            "/refund/chat",
            headers={"Authorization": "Bearer " + "a" * 32},
            json={"message": "refund status", "order_id": "T-101", "conversation_id": cid},
        )
        assert mismatched.status_code == 404
        task = asyncio.create_task(chat("hold status", cid))
        await asyncio.wait_for(entered.wait(), 3)
        try:
            assert (await chat("refund status", cid)).status_code == 409
            data = {"order_id": "T-201", "reference": ref}
            for _ in range(2):
                assert (await client.post("/refund/decline", json=data)).json()[
                    "state"
                ] == "declined"
        finally:
            unblock.set()
        assert (await task).status_code == 409
        assert (await client.post("/refund/confirm", json=data)).status_code == 409
        new = (await chat("missing item", cid)).json()
        assert new["order"]["state"] == "pending" and new["order"]["reference"] != ref
        assert (await client.post("/refund/decline", json=data)).status_code == 409
        for _ in range(7):
            await chat("write code", cid)
        async with app.state.sessions.begin() as db:
            row = await db.get(RefundOrder, "T-201")
            assert len(row.history) == 6
            assert all(set(item) == {"intent", "state", "action"} for item in row.history)
            row.conversation_until = datetime.now(UTC) - timedelta(seconds=1)
            row.expires_at = row.conversation_until
        assert (await chat("refund status", cid)).status_code == 410
        restarted = (await chat("refund status")).json()
        assert restarted["conversation_id"] != cid
        assert restarted["order"]["state"] == "expired"


@pytest.mark.database
async def test_demo_isolation(database):
    from tomato.refund.demo import identity
    from tomato.refund.orders import begin_turn, finish

    config = Settings(
        _env_file=None,
        database_url=database["database_url"],
        refund_demo_enabled=True,
        refund_asha_token="a" * 32,
        refund_kabir_token="b" * 32,
        refund_team_api_key="team",
    )
    app = create_app(config)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client,
    ):

        async def start(persona):
            res = await client.post("/refund/demo/session", json={"persona": persona})
            assert res.headers["cache-control"] == "no-store"
            return res.json()["token"]

        legacy_auth = {"Authorization": "Bearer " + "a" * 32}
        legacy_orders = (await client.get("/refund/orders", headers=legacy_auth)).json()
        one, two = await asyncio.gather(start("asha"), start("asha"))
        assert one != two
        owner = identity(one)
        sessions = app.state.sessions
        turn, _, history = await begin_turn(sessions, owner, "T-101", None)
        cid, row = await finish(
            sessions, owner, "T-101", turn, history, "claim", "issue_refund", 1800
        )
        payload = {"order_id": "T-101", "reference": row["reference"]}
        client.headers["Authorization"] = "Bearer " + two
        assert (await client.post("/refund/confirm", json=payload)).status_code == 409
        body = {"order_id": "T-101", "conversation_id": str(cid), "message": "write code"}
        assert (await client.post("/refund/chat", json=body)).status_code == 404
        client.headers["Authorization"] = "Bearer " + one
        assert (await client.post("/refund/confirm", json=payload)).json()["state"] == "refunded"
        client.headers["Authorization"] = "Bearer " + two
        assert (await client.get("/refund/orders")).json()[0]["state"] == "open"
        assert (await client.get("/refund/orders", headers=legacy_auth)).json() == legacy_orders
        client.headers["Authorization"] = "Bearer " + await start("kabir")
        assert (await client.post("/refund/confirm", json=payload)).status_code == 404
        async with sessions.begin() as db:
            await db.execute(
                update(RefundOrder)
                .where(RefundOrder.owner == owner)
                .values(reported_at=datetime.now(UTC) - timedelta(hours=1))
            )
        client.headers["Authorization"] = "Bearer " + one
        assert (await client.get("/refund/orders")).status_code == 401
        await start("asha")
        async with sessions() as db:
            assert await db.get(RefundOrder, owner[:11] + "T-101") is None
