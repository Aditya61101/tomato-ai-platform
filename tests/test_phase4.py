import asyncio
from uuid import UUID

import pytest
from pydantic import ValidationError
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError

from scripts.seed_refund_fixtures import seed
from tests.conftest import FakeProvider
from tests.test_phase2 import loopback_client, provision
from tests.test_phase2 import stack as stack
from tests.test_phase3 import CACHE_CONFIG, MockEmbedding, persist_tests_traces
from tomato.contracts.registry import PromptVersionCreate
from tomato.db.phase4 import Prompt
from tomato.gateway.resilience.errors import ProviderError
from tomato.observability.events import TraceEvent
from tomato.runtime import ApiError
from tomato.templates import render, validate_template

RUN = "/v1/prompts/registry-test/run"
VERSION = {
    "messages": [{"role": "user", "content": "Classify {{complaint}}."}],
    "variables": [{"name": "complaint", "type": "string"}],
}
RUN_BODY = {"model": "primary", "variables": {"complaint": "a missing item"}}
GOOD_CASE = {
    "identifier": "missing-item",
    "variables": {"complaint": "a missing item"},
    "expected": "APPROVE",
    "evaluator_type": "normalized_exact_match",
}


async def create_prompt(admin, team, versions=()):
    result = await admin.post(
        f"/admin/teams/{team}/prompts",
        json={"identifier": "registry-test", "name": "Registry test"},
    )
    assert result.status_code == 201
    prefix = f"/admin/teams/{team}/prompts/{result.json()['id']}"
    for body in versions:
        assert (await admin.post(prefix + "/versions", json=body)).status_code == 201
    return prefix


@pytest.mark.parametrize(
    "content",
    [
        "{{missing}}",
        "{{complaint.upper()}}",
        "{{complaint[0]}}",
        "{% include %}",
        "{# comment #}",
        "{{{complaint}}}",
        "{{complaint",
    ],
)
def test_restricted_template_rejects_invalid_syntax(content):
    data = PromptVersionCreate.model_validate(
        VERSION | {"messages": [{"role": "user", "content": content}]}
    )
    with pytest.raises(ApiError, match="template|placeholder"):
        validate_template(data)


def test_template_scalars_limits_and_single_pass():
    data = PromptVersionCreate.model_validate(
        {
            "messages": [{"role": "user", "content": "{{name}} {{amount}} {{flag}} {{count}}"}],
            "variables": [
                {"name": "name", "type": "string"},
                {"name": "amount", "type": "number"},
                {"name": "flag", "type": "boolean", "required": False, "default": False},
                {"name": "count", "type": "integer"},
            ],
        }
    )
    validate_template(data)
    values = {"name": "{{count}}", "amount": 1.5, "count": 4}
    assert render(data, values)[0].content == "{{count}} 1.5 false 4"
    for wrong in (
        {"name": "a", "amount": 1.5},
        values | {"extra": 1},
        values | {"amount": True},
        values | {"count": 1.5},
        values | {"name": "é" * 3000},
    ):
        with pytest.raises(ApiError):
            render(data, wrong)
    duplicated = data.model_copy(update={"variables": data.variables * 2})
    with pytest.raises(ApiError):
        validate_template(duplicated)
    expanded = data.model_copy(
        update={"messages": [data.messages[0].model_copy(update={"content": "{{name}}" * 4})]}
    )
    with pytest.raises(ApiError, match="too large"):
        render(expanded, values | {"name": "x" * 3000})
    for invalid in (
        VERSION | {"messages": [{"role": "tool", "content": "X"}]},
        VERSION | {"variables": [{"name": "bad.name", "type": "string"}]},
        VERSION
        | {
            "variables": [
                {"name": "n", "type": "number", "required": False, "default": float("inf")}
            ]
        },
    ):
        with pytest.raises(ValidationError):
            PromptVersionCreate.model_validate(invalid)
    dynamic_system = PromptVersionCreate.model_validate(
        VERSION
        | {"messages": [{"role": "system", "content": "{{complaint}}"}, *VERSION["messages"]]}
    )
    with pytest.raises(ApiError, match="System messages"):
        validate_template(dynamic_system)


@pytest.mark.database
async def test_registry_concurrency_promotion_rollback_and_isolation(stack):
    async with stack() as (app, client, _, admin, providers, config):
        team, _, key = await provision(admin)
        other, _, other_key = await provision(admin)
        prefix = await create_prompt(admin, team)
        foreign = await create_prompt(admin, other, [VERSION])
        assert (await admin.get(prefix)).json()["production_version"] is None
        assert (await client.post(RUN, headers=key, json=RUN_BODY)).json()["error"][
            "code"
        ] == "production_version_missing"
        assert (await client.post(RUN, headers=other_key, json=RUN_BODY)).status_code == 409
        assert (
            await client.post(RUN, headers=other_key, json=RUN_BODY | {"version": 2})
        ).status_code == 404
        assert (await client.post(RUN, json=RUN_BODY)).status_code == 401
        assert (await admin.get(prefix, headers={"Authorization": ""})).status_code == 401
        crossed = prefix.replace(team, other, 1)
        assert (await admin.get(crossed)).status_code == 404
        assert (await admin.post(crossed + "/promote", json={"version": 1})).status_code == 404
        assert (await admin.post(prefix + "/promote", json={"version": 1})).status_code == 404
        async with app.state.resources.sessions() as session:
            with pytest.raises(IntegrityError):
                await session.execute(
                    update(Prompt)
                    .where(Prompt.id == UUID(prefix.rsplit("/", 1)[1]))
                    .values(production_version=1)
                )
            await session.rollback()

        bodies = [VERSION | {"description": f"Revision {i}"} for i in range(6)]
        results = await asyncio.gather(*(admin.post(prefix + "/versions", json=b) for b in bodies))
        assert all(result.status_code == 201 for result in results)
        versions = {result.json()["version"]: result.json() for result in results}
        assert set(versions) == set(range(1, 7))
        page = (await admin.get(prefix + "/versions?limit=2")).json()
        assert [item["version"] for item in page["items"]] == [1, 2]
        assert page["next_offset"] == 2
        assert (await admin.get(f"/admin/teams/{team}/prompts?limit=1")).json()["items"][0][
            "id"
        ] == prefix.rsplit("/", 1)[1]
        preview = await admin.post(
            prefix + "/preview", json={"version": 1, "variables": RUN_BODY["variables"]}
        )
        assert preview.json()["messages"] == [
            {"role": "user", "content": "Classify a missing item."}
        ]
        assert preview.headers["cache-control"] == "no-store"
        assert (
            await admin.patch(prefix + "/versions/1", json={"description": "Overwrite"})
        ).status_code == 405
        first = await client.post(RUN, headers=key, json=RUN_BODY | {"version": 1})
        assert first.status_code == 200
        assert app.state.trace_publisher.events[-1].details.prompt.resolution == "explicit"

        changes = await asyncio.gather(
            *(
                admin.post(
                    prefix + "/promote", json={"version": v, "expected_current_version": None}
                )
                for v in (1, 2)
            )
        )
        assert sorted(response.status_code for response in changes) == [200, 409]
        active = (await admin.get(prefix + "/production")).json()["version"]
        assert (
            await admin.post(
                prefix + "/promote", json={"version": 3, "expected_current_version": active}
            )
        ).status_code == 200
        assert (await client.post(RUN, headers=key, json=RUN_BODY)).status_code == 200
        assert app.state.trace_publisher.events[-1].details.prompt.version == 3
        assert (await admin.post(prefix + "/promote", json={"version": 1})).status_code == 200
        assert (await admin.post(prefix + "/promote", json={"version": 1})).status_code == 200
        promotions = (await admin.get(prefix + "/promotions")).json()["items"]
        assert [(p["previous_version"], p["version"]) for p in promotions] == [
            (None, active),
            (active, 3),
            (3, 1),
        ]
        assert (await admin.get(prefix + "/versions/1")).json() == versions[1]
        assert (await admin.get(foreign + "/production")).status_code == 409

        replies = await asyncio.gather(
            *(client.post(RUN, headers=key, json=RUN_BODY) for _ in range(4))
        )
        assert all(reply.status_code == 200 for reply in replies)
        events = app.state.trace_publisher.events
        assert len({event.request_id for event in events}) == len(events)
        assert [event.details.prompt.version for event in events[-4:]] == [1] * 4
        assert sum(len(provider.requests) for provider in providers) == 6
        await persist_tests_traces(app, config)
        persisted = await admin.get(f"/admin/traces/{replies[0].headers['x-request-id']}")
        assert persisted.json()["details"]["prompt"]["version_id"] == versions[1]["id"]
        historical = events[-1].model_dump(mode="json")
        historical["details"].pop("prompt")
        assert TraceEvent.model_validate(historical).details.prompt is None


@pytest.mark.database
async def test_inflight_request_keeps_resolved_version_during_promotion(stack):
    started = asyncio.Event()
    release = asyncio.Event()

    class Delayed(FakeProvider):
        async def complete(self, request, route):
            if request.messages[-1].content == "First version.":
                started.set()
                await release.wait()
            return await super().complete(request, route)

    async with stack(provider_type=Delayed) as (app, client, _, admin, _, _):
        team, _, key = await provision(admin)
        prefix = await create_prompt(
            admin,
            team,
            [
                {"messages": [{"role": "user", "content": f"{name} version."}]}
                for name in ("First", "Second")
            ],
        )
        assert (await admin.post(prefix + "/promote", json={"version": 1})).status_code == 200
        async with asyncio.timeout(10), asyncio.TaskGroup() as tasks:
            old = tasks.create_task(client.post(RUN, headers=key, json={}))
            try:
                await started.wait()
                assert (
                    await admin.post(prefix + "/promote", json={"version": 2})
                ).status_code == 200
                assert (await client.post(RUN, headers=key, json={})).status_code == 200
            finally:
                release.set()
        assert old.result().status_code == 200
        assert [event.details.prompt.version for event in app.state.trace_publisher.events] == [
            2,
            1,
        ]


@pytest.mark.database
async def test_prompt_version_cache_isolation(stack):
    body = {"messages": [{"role": "user", "content": "Define photosynthesis."}]}
    async with stack(embedding_factory=MockEmbedding, **CACHE_CONFIG) as (
        app,
        client,
        _,
        admin,
        _,
        _,
    ):
        team, _, key = await provision(admin)
        prefix = await create_prompt(admin, team, [body, body])
        for version, expected in (
            (1, "miss"),
            (1, "exact"),
            (2, "miss"),
            (2, "exact"),
            (1, "exact"),
        ):
            assert (
                await admin.post(prefix + "/promote", json={"version": version})
            ).status_code == 200
            assert (
                await client.post(RUN, headers=key, json={"model": "primary"})
            ).status_code == 200
            assert app.state.trace_publisher.events[-1].details.cache_status == expected


@pytest.mark.database
async def test_prompt_guardrails_streaming_and_budget(stack):
    async with stack() as (app, client, _, admin, providers, config):
        team, _, key = await provision(admin, blocked_topics=["forbidden phrase"])
        await create_prompt(admin, team, [VERSION])
        options = {"version": 1, "stream": True, "stream_options": {"include_usage": True}}
        blocked = await client.post(
            RUN, headers=key, json=options | {"variables": {"complaint": "forbidden phrase"}}
        )
        assert blocked.status_code == 400 and blocked.json()["error"]["code"] == "blocked_topic"
        assert all(not provider.requests for provider in providers)
        assert (
            await client.post(RUN, headers=key, json=options | {"messages": []})
        ).status_code == 400
        assert (await client.post(RUN, headers=key, json=options)).json()["error"][
            "code"
        ] == "invalid_variables"
        sensitive = "customer@example.test"
        reply = await client.post(
            RUN, headers=key, json=options | {"variables": {"complaint": sensitive}}
        )
        assert reply.status_code == 200 and reply.text.endswith("data: [DONE]\n\n")
        assert "total_tokens" in reply.text
        dispatched = next(provider.requests[0][0] for provider in providers if provider.requests)
        assert dispatched.messages[0].content == "Classify [EMAIL]."
        await persist_tests_traces(app, config)
        trace = await admin.get(f"/admin/traces/{reply.headers['x-request-id']}")
        assert trace.json()["details"]["redactions"]["EMAIL"] == 1
        assert trace.json()["details"]["prompt"]["version"] == 1
        assert sensitive not in trace.text and "Classify" not in trace.text
        assert (
            await admin.patch(f"/admin/teams/{team}", json={"budget_tokens": 0})
        ).status_code == 200
        denied = await client.post(RUN, headers=key, json=RUN_BODY | {"version": 1})
        assert denied.status_code == 429
        assert denied.json()["error"]["code"] == "token_budget_exceeded"


@pytest.mark.database
async def test_prompt_fallback_consumes_rpm_once(stack):
    class Fallback(FakeProvider):
        async def complete(self, request, route):
            if self.name == "openai":
                raise ProviderError("upstream_server", upstream_status=503)
            return await super().complete(request, route)

    async with stack(provider_type=Fallback) as (app, client, _, admin, _, _):
        team, key_id, key = await provision(admin, rpm=1)
        await create_prompt(admin, team, [VERSION])
        response = await client.post(RUN, headers=key, json=RUN_BODY | {"version": 1})
        assert response.status_code == 200
        (event,) = app.state.trace_publisher.events
        assert event.fallback and [attempt.provider for attempt in event.attempts] == [
            "openai",
            "gemini",
        ]
        assert await app.state.resources.redis.zcard(f"tomato:phase2:rpm:{UUID(key_id).hex}") == 1
        assert (
            await client.post(RUN, headers=key, json=RUN_BODY | {"version": 1})
        ).status_code == 429


@pytest.mark.database
async def test_prompt_stream_cancellation_is_traced_once(stack):
    closed = asyncio.Event()

    class Slow(FakeProvider):
        async def stream(self, request, route, *, deadline=None):
            source = super().stream(request, route, deadline=deadline)
            try:
                yield await anext(source)
                await asyncio.Future()
            finally:
                await source.aclose()
                closed.set()

    async with stack(provider_type=Slow) as (app, _, _, admin, _, _):
        team, _, key = await provision(admin)
        await create_prompt(admin, team, [VERSION])
        async with asyncio.timeout(10), loopback_client(app) as client:
            async with client.stream(
                "POST", RUN, headers=key, json=RUN_BODY | {"version": 1, "stream": True}
            ) as reply:
                assert reply.status_code == 200
                assert (await anext(reply.aiter_lines())).startswith("data: ")
            await closed.wait()
        (event,) = app.state.trace_publisher.events
        assert event.error_code == "client_cancelled" and event.details.prompt.version == 1


@pytest.mark.database
async def test_dataset_immutable_snapshots_validation_and_isolation(stack):
    async with stack() as (_, _, _, admin, _, _):
        team, _, _ = await provision(admin)
        other, _, _ = await provision(admin)
        create = {"identifier": "refund-cases", "name": "Refund classification"}
        response = await admin.post(f"/admin/teams/{team}/datasets", json=create)
        assert response.status_code == 201
        dataset = response.json()["id"]
        prefix = f"/admin/teams/{team}/datasets/{dataset}"
        assert (await admin.post(f"/admin/teams/{team}/datasets", json=create)).status_code == 409
        assert (await admin.post(f"/admin/teams/{other}/datasets", json=create)).status_code == 201
        assert (await admin.get(f"/admin/teams/{team}/datasets")).json()["items"][0][
            "id"
        ] == dataset
        assert (await admin.get(prefix.replace(team, other, 1) + "/snapshots")).status_code == 404
        assert (await admin.get(prefix)).json()["name"] == create["name"]
        valid_json_case = GOOD_CASE | {
            "evaluator_type": "json_field_equals",
            "expected": {"status": "APPROVE"},
            "evaluator_config": {"path": ["results", 0, "decision"]},
        }
        deep = "APPROVE"
        for _ in range(10):
            deep = [deep]
        for case in (
            GOOD_CASE | {"evaluator_type": "custom"},
            GOOD_CASE | {"evaluator_type": "json_field_equals"},
            valid_json_case | {"evaluator_config": {"path": ["$.results[*]"]}},
            valid_json_case | {"expected": deep},
            valid_json_case | {"expected": "x" * 17_000},
            GOOD_CASE | {"variables": {"complaint": "customer@example.test"}},
            GOOD_CASE | {"variables": {"complaint": "é" * 3000}},
            valid_json_case | {"expected": {"customer@example.test": "secret"}},
        ):
            response = await admin.post(prefix + "/snapshots", json={"cases": [case]})
            assert response.status_code == 400
            assert "customer@example.test" not in response.text

        assert (
            await admin.post(prefix + "/snapshots", json={"cases": [GOOD_CASE, GOOD_CASE]})
        ).status_code == 400
        responses = await asyncio.gather(
            *(
                admin.post(prefix + "/snapshots", json={"cases": [case]})
                for case in (GOOD_CASE, valid_json_case)
            )
        )
        assert all(response.status_code == 201 for response in responses)
        assert {response.json()["version"] for response in responses} == {1, 2}
        selected = f"{prefix}/snapshots/{responses[0].json()['version']}"
        first = (await admin.get(selected + "/cases")).json()["items"][0]
        assert first["expected"] == "APPROVE"
        assert (await admin.get(selected + "/cases/missing-item")).json() == first
        assert (
            await admin.patch(selected + "/cases/missing-item", json={"expected": "REJECT"})
        ).status_code == 405
        assert (await admin.get(selected.replace(team, other, 1) + "/cases")).status_code == 404
        assert (await admin.get(prefix + "/snapshots?limit=1")).json()["next_offset"] == 1


@pytest.mark.database
async def test_refund_fixture_seed_is_repeatable_and_leaves_promotion_explicit(stack):
    async with stack() as (_, _, _, admin, providers, _):
        team, _, _ = await provision(admin)
        first = await seed(admin, UUID(team))
        assert await seed(admin, UUID(team)) == first
        assert first["prompt_versions"] == [1, 2] and first["snapshot_version"] == 1
        path = f"/admin/teams/{team}"
        prompt = f"{path}/prompts/{first['prompt_id']}"
        assert (await admin.get(prompt)).json()["production_version"] is None
        assert len((await admin.get(prompt + "/versions")).json()["items"]) == 2
        snapshots = f"{path}/datasets/{first['dataset_id']}/snapshots"
        assert len((await admin.get(snapshots)).json()["items"]) == 1
        cases = (await admin.get(snapshots + "/1/cases")).json()["items"]
        assert len(cases) == 16
        for case in cases:
            values = case["variables"]
            if values["evidence"] == "conflicting":
                expected = "ESCALATE"
            elif values["refund_already_paid"] or values["complaint_resolved"]:
                expected = "REJECT"
            elif values["issue"] == "unclear" or values["evidence"] == "unverified":
                expected = "ESCALATE"
            elif values["issue"] == "delay":
                expected = "REJECT"
            else:
                expected = "ESCALATE" if values["order_value"] >= 5000 else "APPROVE"
            assert case["expected"] == expected, case["identifier"]
        assert all(not provider.requests for provider in providers)
