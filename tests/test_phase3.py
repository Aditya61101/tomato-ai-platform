import asyncio
import json
from decimal import Decimal
from uuid import UUID

import httpx
import pytest
from sqlalchemy import func, select, text

from tests.conftest import ROUTES, FakeProvider
from tests.test_phase2 import chat, loopback_client, provision, usage
from tests.test_phase2 import stack as stack
from tomato.accounting.pricing import estimated_input_tokens
from tomato.contracts.chat import ChatRequest, Usage
from tomato.db.phase3 import SemanticEntry
from tomato.gateway.cache import expire_entries
from tomato.gateway.providers.embedding import AzureEmbedding, Embedding
from tomato.gateway.resilience.errors import ProviderError
from tomato.gateway.routing.candidates import prepare
from tomato.observability.worker import TraceWorker

pytestmark = pytest.mark.database
DEFINITION = "What is photosynthesis?"
PARAPHRASE = "Define photosynthesis."
CACHE_CONFIG = {
    "semantic_cache_enabled": True,
    "azure_openai_endpoint": "https://embeddings.example.test",
    "azure_openai_chat_api_key": "synthetic-embedding-credential",
    "azure_openai_embedding_deployment_name": "custom-small-vector",
    "azure_openai_embedding_dimensions": 3,
    "embedding_input_per_million": "0.25",
    "embedding_price_currency": "INR",
    "cache_database_timeout_seconds": 1,
}
SCHEMA = {
    "type": "json_schema",
    "json_schema": {
        "name": "result",
        "strict": True,
        "schema": {
            "type": "object",
            "properties": {"answer": {"type": "string"}},
            "required": ["answer"],
            "additionalProperties": False,
        },
    },
}
SCHEMA_ROUTES = [ROUTES[0] | {"response_formats": ["text", "json_schema"]}]


class MockEmbedding:
    def __init__(self, settings):
        self.calls = []
        self.dimensions = settings.azure_openai_embedding_dimensions

    async def embed(self, value):
        self.calls.append(value)
        return Embedding(
            [1.0, *([0.0] * (self.dimensions - 1))],
            Usage(prompt_tokens=9, completion_tokens=0, total_tokens=12),
        )

    async def aclose(self):
        pass


def prompt(value):
    return [{"role": "user", "content": value}]


async def persist_tests_traces(app, config):
    resources = app.state.resources
    worker = TraceWorker(resources.redis, resources.sessions, config)
    for event in app.state.trace_publisher.events:
        await worker.persist(event)


async def test_semantic_cache_exact_and_paraphrase_account_only_new_work(stack):
    async with stack(embedding_factory=MockEmbedding, **CACHE_CONFIG) as (
        app,
        client,
        _,
        admin,
        _,
        config,
    ):
        team, _, key = await provision(admin, rpm=3)
        first = await chat(client, key, messages=prompt(DEFINITION))
        assert first.status_code == 200 and first.json()["usage"]["total_tokens"] == 13
        exact = await chat(client, key, messages=prompt(DEFINITION))
        assert exact.status_code == 200 and exact.json()["usage"]["total_tokens"] == 0
        assert exact.json()["id"] != first.json()["id"]
        semantic = await chat(
            client,
            key,
            messages=prompt(PARAPHRASE),
            stream=True,
            stream_options={"include_usage": True},
        )
        assert semantic.status_code == 200 and semantic.text.endswith("data: [DONE]\n\n")
        assert first.json()["id"] not in semantic.text and exact.json()["id"] not in semantic.text
        assert '"total_tokens":0' in semantic.text
        assert app.state.embedding.calls == [DEFINITION, PARAPHRASE]
        first_event, exact_event, semantic_event = app.state.trace_publisher.events
        assert [
            event.details.cache_status for event in (first_event, exact_event, semantic_event)
        ] == [
            "miss",
            "exact",
            "semantic",
        ]
        assert exact_event.attempts == [] and exact_event.provider is None
        assert [(a.attempt, a.operation_kind) for a in first_event.attempts] == [
            (1, "embedding"),
            (2, "generation"),
        ]
        assert [(a.attempt, a.operation_kind) for a in semantic_event.attempts] == [
            (1, "embedding")
        ]
        assert semantic_event.details.cached_provider == "openai"
        assert semantic_event.details.similarity == pytest.approx(1.0)
        ledger = (await usage(admin, team))["attempts"]
        embeds = [entry for entry in ledger if entry["operation_kind"] == "embedding"]
        assert len(ledger) == 3 and len(embeds) == 2
        assert all(
            entry["total_tokens"] == 12 and entry["completion_tokens"] == 0 for entry in embeds
        )
        assert sum(Decimal(entry["charge_inr"]) for entry in embeds) == Decimal("0.0000045")
        await persist_tests_traces(app, config)
        report = (await admin.get("/admin/metrics", params={"team_id": team})).json()
        assert (
            report["cache_exact_hits"]
            == report["cache_semantic_hits"]
            == report["cache_misses"]
            == 1
        )
        assert report["cache_hit_rate"] == report["eligible_cache_hit_rate"] == pytest.approx(2 / 3)
        assert Decimal(report["embedding_inr"]) == Decimal("0.0000045")
        assert report["errors"] == 0
        limited = await chat(client, key, messages=prompt(DEFINITION))
        assert limited.status_code == 429
        assert limited.json()["error"]["code"] == "rate_limit_exceeded"
        assert app.state.trace_publisher.events[-1].attempts == []


async def test_cache_sql_isolates_teams_intent_dimensions_and_generation_settings(stack):
    async with stack(embedding_factory=MockEmbedding, **CACHE_CONFIG) as (
        app,
        client,
        _,
        admin,
        _,
        config,
    ):
        team, _, key = await provision(admin)
        other, _, other_key = await provision(admin)
        assert (await chat(client, key, messages=prompt(DEFINITION))).status_code == 200
        assert (await chat(client, key, messages=prompt("Define osmosis."))).json()["usage"][
            "total_tokens"
        ] == 13
        assert (await chat(client, other_key, messages=prompt(DEFINITION))).json()["usage"][
            "total_tokens"
        ] == 13
        assert (await chat(client, key, messages=prompt(DEFINITION), temperature=0.1)).json()[
            "usage"
        ]["total_tokens"] == 13
        for instruction in ("Use a botanical perspective.", "Answer in German."):
            contextual = await chat(
                client,
                key,
                messages=[{"role": "system", "content": instruction}, *prompt(DEFINITION)],
            )
            assert contextual.json()["usage"]["total_tokens"] == 13
        assert len(app.state.embedding.calls) == 4
        # Use the same team and deployment on the second dimensions variant.
        different_config = CACHE_CONFIG | {
            "azure_openai_embedding_dimensions": 4,
            "api_key_pepper": config.api_key_pepper,
        }
        async with stack(embedding_factory=MockEmbedding, **different_config) as (
            other_app,
            other_client,
            _,
            _,
            _,
            _,
        ):
            result = await chat(other_client, key, messages=prompt(PARAPHRASE))
            assert result.json()["usage"]["total_tokens"] == 13
            assert other_app.state.embedding.calls == [PARAPHRASE]
        async with app.state.resources.sessions() as session:
            counts = await session.execute(
                select(SemanticEntry.team_id, SemanticEntry.dimensions).order_by(
                    SemanticEntry.dimensions
                )
            )
            widths = [(str(tid), dim) for tid, dim in counts]
            assert widths.count((team, 3)) == 3 and (team, 4) in widths and (other, 3) in widths
            assert app.state.embedding.calls[1] == "Define osmosis."


async def test_provider_receives_redacted_nested_values_without_cache_or_log_exposure(
    stack, caplog
):
    async with stack(embedding_factory=MockEmbedding, **CACHE_CONFIG) as (
        app,
        client,
        _,
        admin,
        providers,
        _,
    ):
        team, _, key = await provision(admin)
        payload = [
            {
                "role": "assistant",
                "tool_calls": [
                    {
                        "type": "function",
                        "id": "lookup_1",
                        "function": {
                            "name": "lookup",
                            "arguments": '{"contacts":["demo@example.test"]}',
                        },
                    }
                ],
            },
            {"role": "tool", "tool_call_id": "lookup_1", "content": '{"phone":"+919876543210"}'},
        ]
        result = await chat(client, key, messages=payload)
        assert result.status_code == 200
        (request,) = [request for provider in providers for request, _ in provider.requests]
        assert json.loads(request.messages[0].tool_calls[0].function.arguments) == {
            "contacts": ["[EMAIL]"]
        }
        assert json.loads(request.messages[1].content) == {"phone": "[PHONE]"}
        assert not app.state.embedding.calls
        (event,) = app.state.trace_publisher.events
        assert event.details.redactions == {"EMAIL": 1, "PHONE": 1}
        assert event.details.cache_reason == "pii"
        assert len((await usage(admin, team))["attempts"]) == 1
        for sensitive in ("demo@example.test", "9876543210"):
            assert sensitive not in caplog.text and sensitive not in event.model_dump_json()


async def test_hindi_pii_never_reaches_provider_or_embedding(stack, caplog):
    async with stack(embedding_factory=MockEmbedding, **CACHE_CONFIG) as (
        app,
        client,
        _,
        admin,
        providers,
        _,
    ):
        team, _, key = await provision(admin)
        sensitive = ("९८७६५४३२१०", "२३४५ ६७८९ ०१२३", "ABCDE१२३४F", "उदाहरण@नमूना.भारत")
        raw = "फ़ोन " + " आधार ".join(sensitive)
        response = await chat(client, key, messages=prompt(raw))
        assert response.status_code == 200
        (request,) = [request for provider in providers for request, _ in provider.requests]
        forwarded = request.messages[0].content
        assert all(f"[{kind}]" in forwarded for kind in ("PHONE", "AADHAAR", "PAN", "EMAIL"))
        assert not app.state.embedding.calls
        (event,) = app.state.trace_publisher.events
        assert event.details.redactions == {"PHONE": 1, "AADHAAR": 1, "PAN": 1, "EMAIL": 1}
        assert event.details.cache_reason == "pii"
        assert len((await usage(admin, team))["attempts"]) == 1
        for value in sensitive:
            assert value not in forwarded + caplog.text + event.model_dump_json()


@pytest.mark.parametrize(
    ("left", "right"),
    [
        ("Return after 7 days", "Return after 30 days"),
        ("Eligible for return", "Not eligible for return"),
        ("Order 1234", "Order 1235"),
        ("Cancel an order", "Refund an order"),
        ("From Delhi to Mumbai", "From Mumbai to Delhi"),
        ("Balance for person A", "Balance for person B"),
        ("Compare 5 USD", "Compare 5 INR"),
    ],
)
async def test_risky_near_neighbors_do_not_enter_the_cache(stack, left, right):
    async with stack(embedding_factory=MockEmbedding, **CACHE_CONFIG) as (
        app,
        client,
        _,
        admin,
        _,
        _,
    ):
        _, _, key = await provision(admin)
        for content in (left, right):
            response = await chat(client, key, messages=prompt(content))
            assert response.json()["usage"]["total_tokens"] == 13
        assert not app.state.embedding.calls
        assert all(
            x.details.cache_reason == "unsupported_intent" for x in app.state.trace_publisher.events
        )


async def test_repeated_implicit_live_observations_never_replay_cached_content(stack):
    class FreshProvider(FakeProvider):
        async def complete(self, request, route):
            result = await super().complete(request, route)
            result.choices[0].message.content = f"Observation {len(self.requests)}"
            return result

    questions = (
        "What is the temperature in Kolkata?",
        "What is the time in Kolkata?",
        "What is the date?",
        "What is Bitcoin worth?",
        "What is the exchange rate?",
    )
    async with stack(
        provider_type=FreshProvider, embedding_factory=MockEmbedding, **CACHE_CONFIG
    ) as (
        app,
        client,
        _,
        admin,
        providers,
        _,
    ):
        team, _, key = await provision(admin)
        for question in questions:
            first = await chat(client, key, messages=prompt(question))
            second = await chat(client, key, messages=prompt(question))
            assert first.status_code == second.status_code == 200
            assert first.json()["usage"]["total_tokens"] == 13
            assert second.json()["usage"]["total_tokens"] == 13
            assert (
                first.json()["choices"][0]["message"]["content"]
                != second.json()["choices"][0]["message"]["content"]
            )
        assert not app.state.embedding.calls
        assert sum(len(provider.requests) for provider in providers) == 2 * len(questions)
        events = app.state.trace_publisher.events
        assert len(events) == 2 * len(questions)
        assert all(
            event.details.cache_status == "bypass"
            and event.details.cache_reason == "unsupported_intent"
            and [attempt.operation_kind for attempt in event.attempts] == ["generation"]
            for event in events
        )
        ledger = (await usage(admin, team))["attempts"]
        assert len(ledger) == 2 * len(questions)
        assert all(entry["operation_kind"] == "generation" for entry in ledger)
        async with app.state.resources.sessions() as session:
            count = await session.scalar(
                select(func.count(SemanticEntry.id)).where(SemanticEntry.team_id == UUID(team))
            )
            assert count == 0


async def test_policy_changes_block_cached_prompts_and_isolate_teams(stack):
    async with stack(embedding_factory=MockEmbedding, **CACHE_CONFIG) as (
        app,
        client,
        _,
        admin,
        providers,
        _,
    ):
        team, _, key = await provision(admin)
        primed = await chat(client, key, messages=prompt(DEFINITION))
        assert primed.status_code == 200
        assert app.state.trace_publisher.events[0].details.cache_status == "miss", (
            app.state.trace_publisher.events[0].details
        )
        cached = await chat(client, key, messages=prompt(DEFINITION))
        assert cached.json()["usage"]["total_tokens"] == 0
        assert (
            await admin.patch(
                f"/admin/teams/{team}",
                json={"blocked_topics": ["photosynthesis"]},
            )
        ).status_code == 200
        for topic in (DEFINITION, "ＰＨＯＴＯＳＹＮＴＨＥＳＩＳ!!!"):
            blocked = await chat(client, key, messages=prompt(topic))
            assert blocked.status_code == 400 and blocked.json()["error"]["code"] == "blocked_topic"
        assert app.state.embedding.calls == [DEFINITION]
        assert sum(len(provider.requests) for provider in providers) == 1
        issued = await client.post("/api/eval/team", json={"blocked_topics": ["credit card"]})
        assert set(issued.json()) == {"api_key"}
        header = {"Authorization": f"Bearer {issued.json()['api_key']}"}
        refused = await chat(client, header, messages=prompt("CREDIT---card"))
        assert refused.status_code == 400 and refused.json()["error"]["code"] == "blocked_topic"
        _, _, clean_key = await provision(admin)
        assert (await chat(client, clean_key, messages=prompt(DEFINITION))).status_code == 200
        assert len(app.state.embedding.calls) == 2
        assert (
            sum(event.details.guardrail_rejected for event in app.state.trace_publisher.events) == 3
        )


async def test_expiration_concurrent_insert_and_bypass(stack):
    async with stack(
        embedding_factory=MockEmbedding, **(CACHE_CONFIG | {"cache_ttl_seconds": 7})
    ) as (
        app,
        one,
        two,
        admin,
        _,
        _,
    ):
        team, _, key = await provision(admin)
        results = await asyncio.gather(
            chat(one, key, messages=prompt(DEFINITION)),
            chat(two, key, messages=prompt(DEFINITION)),
        )
        assert all(result.status_code == 200 for result in results)
        sessions = app.state.resources.sessions
        predicate = SemanticEntry.team_id == UUID(team)
        async with sessions.begin() as session:
            (stored,) = (await session.scalars(select(SemanticEntry).where(predicate))).all()
            assert (stored.expires_at - stored.created_at).total_seconds() == 7
            await session.execute(
                text(
                    "UPDATE semantic_cache_entries SET "
                    "created_at=clock_timestamp()-interval '2 hours', "
                    "expires_at=clock_timestamp()-interval '1 hour' WHERE team_id=:team"
                ),
                {"team": UUID(team)},
            )
        await expire_entries(sessions)
        async with sessions() as session:
            assert await session.scalar(select(func.count(SemanticEntry.id)).where(predicate)) == 0
        assert (await chat(one, key, messages=prompt(DEFINITION))).json()["usage"][
            "total_tokens"
        ] == 13
        for headers, content in (
            ({"X-Tomato-Cache": "bypass"}, DEFINITION),
            ({"X-Tomato-Chaos": "fail-provider=gemini"}, DEFINITION),
            ({}, DEFINITION + " demo@example.test"),
        ):
            assert (await chat(one, key | headers, messages=prompt(content))).json()["usage"][
                "total_tokens"
            ] == 13
        assert [event.details.cache_reason for event in app.state.trace_publisher.events[-3:]] == [
            "opt_out",
            "chaos",
            "pii",
        ]


@pytest.mark.parametrize("price", [None, "100000"])
async def test_embedding_budget_bypass_does_not_prevent_affordable_generation(stack, price):
    async with stack(
        embedding_factory=MockEmbedding,
        **(CACHE_CONFIG | {"embedding_input_per_million": price}),
    ) as (app, client, _, admin, _, _):
        team, _, key = await provision(admin, budget_inr="0.05")
        result = await chat(client, key, messages=prompt(DEFINITION))
        assert result.status_code == 200
        assert not app.state.embedding.calls
        assert app.state.trace_publisher.events[0].details.cache_reason == "embedding_budget"
        assert [row["operation_kind"] for row in (await usage(admin, team))["attempts"]] == [
            "generation"
        ]


@pytest.mark.parametrize(
    ("exception", "category"),
    [(httpx.ConnectTimeout, "connect_timeout"), (httpx.ConnectError, "transport")],
)
async def test_embedding_connection_failure_releases_reservation_and_allows_generation(
    stack, exception, category
):
    embedding_calls = []

    async def fail_connection(request):
        embedding_calls.append(request)
        raise exception("private connection diagnostics")

    def embedding_factory(settings):
        return AzureEmbedding(settings, httpx.MockTransport(fail_connection))

    async with stack(embedding_factory=embedding_factory, **CACHE_CONFIG) as (
        app,
        client,
        _,
        admin,
        _,
        config,
    ):
        team, _, key = await provision(admin, budget_inr="0.05")
        result = await chat(client, key, messages=prompt(DEFINITION))
        assert result.status_code == 200
        assert result.json()["usage"]["total_tokens"] == 13
        assert len(embedding_calls) == 1

        balance = await usage(admin, team)
        entries = {row["operation_kind"]: row for row in balance["attempts"]}
        assert len(balance["attempts"]) == 2
        embedding, generation = entries["embedding"], entries["generation"]
        assert embedding["outcome"] == category and embedding["state"] == "released"
        assert embedding["total_tokens"] is None and embedding["charge_inr"] is None
        assert generation["state"] == "confirmed" and generation["total_tokens"] == 13
        assert balance["confirmed_inr"] == generation["charge_inr"]
        assert balance["reserved_tokens"] == balance["unconfirmed_tokens"] == 0
        assert balance["reserved_inr"] == balance["unconfirmed_inr"] == "0"

        await persist_tests_traces(app, config)
        request_id = result.headers["x-request-id"]
        trace = await admin.get(f"/admin/traces/{request_id}", params={"team_id": team})
        assert trace.status_code == 200
        assert "private connection diagnostics" not in trace.text
        trace = trace.json()
        assert trace["error_code"] is None
        assert trace["details"]["cache_status"] == "bypass"
        assert trace["details"]["cache_reason"] == "embedding_unavailable"
        assert [(row["failure"], row["usage_state"]) for row in trace["attempts"]] == [
            (category, "released"),
            (None, "confirmed"),
        ]


@pytest.mark.parametrize("failure", ["timeout", "missing"])
async def test_embedding_failure_or_missing_usage_keeps_durable_hold(stack, failure):
    class Uncertain(MockEmbedding):
        async def embed(self, value):
            if failure == "timeout":
                raise ProviderError("timeout")
            result = await super().embed(value)
            result.usage = None
            return result

    async with stack(embedding_factory=Uncertain, **CACHE_CONFIG) as (_, client, _, admin, _, _):
        team, _, key = await provision(admin)
        assert (await chat(client, key, messages=prompt(DEFINITION))).status_code == 200
        rows = (await usage(admin, team))["attempts"]
        entry = next(row for row in rows if row["operation_kind"] == "embedding")
        assert entry["state"] == "unconfirmed" and entry["total_tokens"] is None
        assert entry["charge_inr"] is None


@pytest.mark.parametrize(
    ("answers", "streaming", "expected"),
    [
        (['{"answer":"ok"}'], False, 200),
        (["bad json", '{"answer":"ok"}'], True, 200),
        (['{"wrong":"key"}', '{"answer":"ok"}'], False, 200),
        (['{"wrong":"key"}', "still invalid"], True, 502),
    ],
)
async def test_structured_repair_has_independent_accounting_and_no_invalid_sse(
    stack,
    answers,
    streaming,
    expected,
):
    class StructuredProvider(FakeProvider):
        async def complete(self, request, route):
            response = await super().complete(request, route)
            assert not request.stream
            response.choices[0].message.content = answers[len(self.requests) - 1]
            return response

    async with stack(
        provider_routes=SCHEMA_ROUTES,
        provider_type=StructuredProvider,
        max_provider_attempts=2,
    ) as (app, client, _, admin, providers, _):
        team, _, key = await provision(admin, rpm=1)
        result = await chat(client, key, response_format=SCHEMA, stream=streaming)
        assert result.status_code == expected
        if expected == 502:
            assert result.json()["error"]["code"] == "invalid_structured_output"
            assert "[DONE]" not in result.text and "still invalid" not in result.text
        elif streaming:
            assert result.text.endswith("data: [DONE]\n\n") and "bad json" not in result.text
            frames = [
                json.loads(line[6:])
                for line in result.text.splitlines()
                if line.startswith("data: {")
            ]
            assert json.loads(frames[0]["choices"][0]["delta"]["content"]) == {"answer": "ok"}
        else:
            assert json.loads(result.json()["choices"][0]["message"]["content"]) == {"answer": "ok"}
            assert result.json()["usage"]["total_tokens"] == 13
        ledger = (await usage(admin, team))["attempts"]
        assert len(ledger) == len(answers) and all(row["state"] == "confirmed" for row in ledger)
        assert sum(len(provider.requests) for provider in providers) == len(answers)
        event = app.state.trace_publisher.events[0]
        assert event.details.repair == (
            "failed" if expected == 502 else "success" if len(answers) == 2 else None
        )
        assert (await chat(client, key)).json()["error"]["code"] == "rate_limit_exceeded"


async def test_invalid_input_schema_and_budget_can_prevent_repair(stack):
    invalid = {
        "type": "json_schema",
        "json_schema": {"name": "unsafe", "schema": {"$ref": "https://remote.example.test/schema"}},
    }
    async with stack(provider_routes=SCHEMA_ROUTES, max_provider_attempts=2) as (
        _,
        client,
        _,
        admin,
        providers,
        config,
    ):
        team, _, key = await provision(admin)
        denied = await chat(client, key, response_format=invalid)
        assert denied.status_code == 400 and denied.json()["error"]["code"] == "invalid_json_schema"
        assert not any(provider.requests for provider in providers)
        body = ChatRequest.model_validate(
            {
                "model": "primary",
                "messages": prompt("Return JSON."),
                "response_format": SCHEMA,
                "max_completion_tokens": 16,
            }
        )
        prepared, _ = prepare(body, config.provider_routes[0])
        budget = estimated_input_tokens(prepared) + 16
        await admin.patch(f"/admin/teams/{team}", json={"budget_tokens": budget})
        denied = await chat(
            client,
            key,
            messages=prompt("Return JSON."),
            response_format=SCHEMA,
            max_completion_tokens=16,
        )
        assert (
            denied.status_code == 429 and denied.json()["error"]["code"] == "token_budget_exceeded"
        )
        assert len((await usage(admin, team))["attempts"]) == 1


async def test_disconnect_during_structured_buffering_settles_without_repair(stack):
    started, ended = asyncio.Event(), asyncio.Event()

    class Waiting(FakeProvider):
        async def complete(self, request, route):
            self.requests.append((request, route))
            started.set()
            await asyncio.Event().wait()

    async with stack(provider_type=Waiting, provider_routes=SCHEMA_ROUTES) as (
        app,
        _,
        _,
        admin,
        _,
        _,
    ):
        team, _, key = await provision(admin)

        async def observe(scope, receive, send):
            await app(scope, receive, send)
            ended.set()

        async with loopback_client(observe) as client:
            task = asyncio.create_task(chat(client, key, response_format=SCHEMA, stream=True))
            async with asyncio.timeout(5):
                await started.wait()
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
                await ended.wait()
        (event,) = app.state.trace_publisher.events
        assert event.error_code == "client_cancelled" and event.http_status == 499
        assert event.details.repair is None
        (entry,) = (await usage(admin, team))["attempts"]
        assert entry["state"] == "unconfirmed"


@pytest.mark.parametrize(("threshold", "expected_tokens"), [(0.95, 13), (0.79, 0)])
async def test_semantic_similarity_threshold_is_enforced_in_sql(stack, threshold, expected_tokens):
    class DifferentVectors(MockEmbedding):
        async def embed(self, value):
            result = await super().embed(value)
            if value == PARAPHRASE:
                result.vector = [0.8, 0.6, 0]
            return result

    async with stack(
        embedding_factory=DifferentVectors,
        **(CACHE_CONFIG | {"cache_similarity_threshold": threshold}),
    ) as (_, client, _, admin, _, _):
        _, _, key = await provision(admin)
        await chat(client, key, messages=prompt(DEFINITION))
        result = await chat(client, key, messages=prompt(PARAPHRASE))
        assert result.json()["usage"]["total_tokens"] == expected_tokens


async def test_cache_database_timeout_and_customer_output_do_not_fail_generation(
    stack, monkeypatch
):
    class SensitiveAnswer(FakeProvider):
        async def complete(self, request, route):
            result = await super().complete(request, route)
            result.choices[0].message.content = "example@example.test"
            return result

    async with stack(
        embedding_factory=MockEmbedding,
        provider_type=SensitiveAnswer,
        **CACHE_CONFIG,
    ) as (app, client, _, admin, _, _):
        team, _, key = await provision(admin)

        async def unavailable(_key):
            raise TimeoutError

        real_lookup = app.state.cache.exact
        monkeypatch.setattr(app.state.cache, "exact", unavailable)
        first = await chat(client, key, messages=prompt(DEFINITION))
        assert first.status_code == 200
        assert app.state.trace_publisher.events[0].details.cache_reason == "cache_unavailable"
        assert not app.state.embedding.calls
        monkeypatch.setattr(app.state.cache, "exact", real_lookup)
        second = await chat(client, key, messages=prompt(DEFINITION))
        assert second.status_code == 200 and app.state.embedding.calls == [DEFINITION]
        async with app.state.resources.sessions() as session:
            assert (
                await session.scalar(
                    select(func.count(SemanticEntry.id)).where(SemanticEntry.team_id == UUID(team))
                )
                == 0
            )
        assert "example@example.test" not in app.state.trace_publisher.events[1].model_dump_json()


@pytest.mark.parametrize("refusal", [True, False])
async def test_structured_refusal_is_preserved_and_mixed_tool_content_is_rejected(stack, refusal):
    class NonFinal(FakeProvider):
        async def complete(self, request, route):
            result = await super().complete(request, route)
            choice = result.choices[0]
            if refusal:
                choice.finish_reason = "content_filter"
                choice.message.refusal = "Unable to answer."
            else:
                choice.finish_reason = "tool_calls"
                choice.message.tool_calls = [
                    {
                        "type": "function",
                        "id": "call_1",
                        "function": {"name": "lookup", "arguments": "{}"},
                    }
                ]
            return result

    async with stack(provider_type=NonFinal, provider_routes=SCHEMA_ROUTES) as (
        app,
        client,
        _,
        admin,
        _,
        _,
    ):
        team, _, key = await provision(admin)
        result = await chat(client, key, response_format=SCHEMA, stream=refusal)
        assert result.status_code == (200 if refusal else 502)
        if refusal:
            assert '"refusal":"Unable to answer."' in result.text
            assert '"finish_reason":"content_filter"' in result.text
            assert '"content":"OK"' not in result.text and result.text.endswith("data: [DONE]\n\n")
        else:
            assert result.json()["error"]["code"] == "invalid_structured_output"
        assert len((await usage(admin, team))["attempts"]) == 1
        assert app.state.trace_publisher.events[0].details.repair is None


async def test_failed_committed_stream_is_never_cached(stack):
    class Partial(FakeProvider):
        async def stream(self, request, route, *, deadline=None):
            source = super().stream(request, route, deadline=deadline)
            try:
                yield await anext(source)
                raise ProviderError("transport")
            finally:
                await source.aclose()

    async with stack(
        embedding_factory=MockEmbedding,
        provider_type=Partial,
        **CACHE_CONFIG,
    ) as (app, client, _, admin, _, _):
        team, _, key = await provision(admin)
        first = await chat(client, key, messages=prompt(DEFINITION), stream=True)
        assert first.status_code == 200 and "[DONE]" not in first.text
        async with app.state.resources.sessions() as session:
            assert (
                await session.scalar(
                    select(func.count(SemanticEntry.id)).where(SemanticEntry.team_id == UUID(team))
                )
                == 0
            )
        second = await chat(client, key, messages=prompt(DEFINITION))
        assert second.json()["usage"]["total_tokens"] == 13


async def test_failed_json_response_write_is_never_cached(stack):
    async with stack(embedding_factory=MockEmbedding, **CACHE_CONFIG) as (
        app,
        client,
        _,
        admin,
        _,
        _,
    ):
        team, _, key = await provision(admin)

        async def fail_body_write(scope, receive, send):
            async def write(message):
                if message["type"] == "http.response.body":
                    raise BrokenPipeError("simulated disconnect during JSON response")
                await send(message)

            await app(scope, receive, write)

        async with loopback_client(fail_body_write) as loopback:
            with pytest.raises(httpx.RemoteProtocolError):
                await chat(loopback, key, messages=prompt(DEFINITION))

        attempts = (await usage(admin, team))["attempts"]
        assert len(attempts) == 2
        assert {row["operation_kind"] for row in attempts} == {"embedding", "generation"}
        assert all(row["state"] == "confirmed" for row in attempts)

        miss = await chat(client, key, messages=prompt(DEFINITION))
        assert miss.status_code == 200 and miss.json()["usage"]["total_tokens"] == 13
        assert app.state.trace_publisher.events[-1].details.cache_status == "miss"
        hit = await chat(client, key, messages=prompt(DEFINITION))
        assert hit.status_code == 200 and hit.json()["usage"]["total_tokens"] == 0
        assert app.state.trace_publisher.events[-1].details.cache_status == "exact"
