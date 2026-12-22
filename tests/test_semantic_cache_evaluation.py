import json
import math
from collections import Counter
from decimal import Decimal
from pathlib import Path
from uuid import UUID

import pytest
from sqlalchemy import func, select, update

from tests.conftest import ROUTES
from tests.test_phase2 import chat, provision
from tests.test_phase2 import stack as stack
from tests.test_phase3 import CACHE_CONFIG, MockEmbedding, prompt
from tomato.db.phase2 import UsageLedger, UsageReservation
from tomato.db.phase3 import SemanticEntry
from tomato.gateway.cache import VERSION
from tomato.gateway.cache_intent import informational_intent

pytestmark = pytest.mark.database
CASES = json.loads(
    (Path(__file__).parent / "fixtures/semantic_cache_v2.json").read_text(encoding="utf-8")
)
EVAL_ROUTES = [ROUTES[0] | {"response_formats": ["text", "json_object"]}, ROUTES[1]]
SEED_VECTOR = [1.0, 0.0, 0.0]


class ScriptedEmbedding(MockEmbedding):
    def __init__(self, settings):
        super().__init__(settings)
        self.vectors = {}

    async def embed(self, value):
        result = await super().embed(value)
        result.vector = self.vectors.get(value, SEED_VECTOR) + [0.0] * (self.dimensions - 3)
        return result


def vector_for(cosine):
    return [cosine, math.sqrt(1 - cosine**2), 0.0]


def calibration():
    cases = [case for case in CASES if case["split"] == "calibration"]
    accepted = []
    for threshold in (0.90, 0.93, 0.95, 0.97, 0.99):
        labels = Counter()
        for case in cases:
            first = informational_intent(case["left"])
            second = informational_intent(case["right"])
            if first is not None and first == second and case["cosine"] >= threshold:
                labels[case["label"]] += 1
        accepted.append((threshold, labels["equivalent"], labels["neighbor"]))
    return accepted


async def evaluated_request(app, client, key, question, **options):
    request = await chat(client, key, messages=options.pop("messages", prompt(question)), **options)
    assert request.status_code == 200, (request.status_code, request.json().get("error"))
    events = app.state.trace_publisher.events
    event = events[-1]
    assert event.request_id == request.headers["x-request-id"]
    return event


def lexically_equivalent(case):
    return case["label"] == "equivalent"


async def unsuitable(app, client, key, case):
    mode = case["mode"]
    options = {}
    if mode == "multi_turn":
        options["messages"] = [
            {"role": "user", "content": "Explain a public concept."},
            {"role": "assistant", "content": "Which concept?"},
            *prompt(case["right"]),
        ]
    if mode == "tools":
        options["tools"] = [{"type": "function", "function": {"name": "lookup"}}]
    if mode == "chaos":
        key = key | {"X-Tomato-Chaos": "fail-provider=gemini"}
    if mode == "opt_out":
        key = key | {"X-Tomato-Cache": "bypass"}
    if mode == "structured":
        options["response_format"] = {"type": "json_object"}
    return await evaluated_request(app, client, key, case["right"], **options)


async def isolated(stack, app, client, admin, team, key, config, case, team_ids):
    question = case["right"]
    mode = case["mode"]
    if mode == "team":
        foreign, _, key = await provision(admin)
        team_ids.add(UUID(foreign))
        key |= {"X-Tomato-Cache-Namespace": team}
    elif mode == "temperature":
        return await evaluated_request(app, client, key, question, temperature=0.1)
    elif mode == "output_limit":
        return await evaluated_request(app, client, key, question, max_completion_tokens=12)
    elif mode == "routing_policy":
        response = await admin.patch(
            f"/admin/teams/{team}", json={"default_routing_policy": "best_quality"}
        )
        assert response.status_code == 200
    elif mode == "guardrails":
        response = await admin.patch(
            f"/admin/teams/{team}", json={"blocked_topics": ["financial fraud"]}
        )
        assert response.status_code == 200
    elif mode == "fixed_context":
        return await evaluated_request(
            app,
            client,
            key,
            question,
            messages=[{"role": "system", "content": "Respond in German."}, *prompt(question)],
        )
    elif mode == "policy_version":
        async with app.state.resources.sessions.begin() as session:
            result = await session.execute(
                update(SemanticEntry)
                .where(SemanticEntry.team_id == UUID(team))
                .values(policy_version=VERSION - 1)
            )
            assert result.rowcount == 1
    else:
        settings = CACHE_CONFIG | {"api_key_pepper": config.api_key_pepper}
        routes = EVAL_ROUTES
        if mode == "model_deployment":
            routes = [EVAL_ROUTES[0] | {"upstream_model": "replacement-deployment"}, EVAL_ROUTES[1]]
        elif mode == "embedding_deployment":
            settings["azure_openai_embedding_deployment_name"] = "replacement-embedding"
        elif mode == "embedding_dimensions":
            settings["azure_openai_embedding_dimensions"] = 4
        else:
            pytest.fail(f"Unknown isolation mode {mode}")
        async with stack(
            embedding_factory=ScriptedEmbedding,
            provider_routes=routes,
            **settings,
        ) as (other_app, other, _, _, _, _):
            return await evaluated_request(other_app, other, key, question)
    return await evaluated_request(app, client, key, question)


def cache_metrics(results):
    accepted = [case for case, event in results if event.cache_hit]
    correct = sum(lexically_equivalent(case) for case in accepted)
    wrong = len(accepted) - correct
    positives = sum(lexically_equivalent(case) for case, _ in results)
    negatives = len(results) - positives
    embeds = [
        attempt
        for _, event in results
        for attempt in event.attempts
        if attempt.operation_kind == "embedding"
    ]
    return {
        "cases": len(results),
        "valid_accepted": correct,
        "valid_total": positives,
        "valid_acceptance_rate": correct / positives,
        "precision": correct / len(accepted) if accepted else None,
        "wrong_hits": wrong,
        "false_acceptance_rate": wrong / negatives,
        "bypasses": sum(event.details.cache_status == "bypass" for _, event in results),
        "generation_calls_avoided": len(accepted),
        "embedding_calls": len(embeds),
        "embedding_inr": str(sum((item.charge_inr for item in embeds), Decimal(0))),
        "exact_hits": sum(event.details.cache_status == "exact" for _, event in results),
        "semantic_hits": sum(event.details.cache_status == "semantic" for _, event in results),
    }


async def test_labelled_semantic_cache_evaluation(stack):
    assert Counter(case["label"] for case in CASES) == {
        "equivalent": 25,
        "neighbor": 25,
        "bypass": 10,
        "isolation": 10,
    }
    scores = calibration()
    # Freeze the strictest threshold reaching 80% acceptance and zero wrong hits
    # on calibration only, then run the untouched held-out pairs through the gateway.
    threshold = max(score for score, valid, wrong in scores if valid >= 8 and wrong == 0)
    assert threshold == 0.95
    settings = CACHE_CONFIG | {"cache_similarity_threshold": threshold}
    async with stack(
        embedding_factory=ScriptedEmbedding,
        provider_routes=EVAL_ROUTES,
        **settings,
    ) as (app, client, _, admin, _, config):
        results = []
        controls = []
        team_ids = set()
        for case in CASES:
            team, _, key = await provision(admin)
            team_ids.add(UUID(team))
            app.state.embedding.vectors = {case["left"]: SEED_VECTOR}
            seed = await evaluated_request(app, client, key, case["left"])
            assert seed.details.cache_status == "miss", (case["id"], seed.details)
            if case["label"] == "equivalent":
                exact = await evaluated_request(app, client, key, case["left"])
                assert exact.details.cache_status == "exact" and exact.attempts == []
                controls.append(exact)
            if "cosine" in case:
                app.state.embedding.vectors[case["right"]] = vector_for(case["cosine"])
                event = await evaluated_request(app, client, key, case["right"])
                assert app.state.embedding.calls[-1] == case["right"]
                if case["label"] == "neighbor":
                    # Both inputs were eligible and SQL returned the high-score candidate.
                    assert event.details.cache_reason == "candidate_rejected", case["id"]
                expected = (
                    "semantic"
                    if lexically_equivalent(case) and case["cosine"] >= threshold
                    else "miss"
                )
                assert event.details.cache_status == expected, (case["id"], event.details)
            elif case["label"] == "bypass":
                event = await unsuitable(app, client, key, case)
                assert event.details.cache_status == "bypass", (case["id"], event.details)
            else:
                event = await isolated(stack, app, client, admin, team, key, config, case, team_ids)
                expected = "bypass" if case["mode"] == "fixed_context" else "miss"
                assert event.details.cache_status == expected, (case["id"], event.details)
            results.append((case, event))

        overall = cache_metrics(results)
        held_out = cache_metrics(
            [(case, event) for case, event in results if case["split"] == "held_out"]
        )
        assert overall["wrong_hits"] == held_out["wrong_hits"] == 0
        assert held_out["valid_acceptance_rate"] >= 0.7
        assert len(controls) == 25
        async with app.state.resources.sessions() as session:
            billed, cost = (
                await session.execute(
                    select(func.count(), func.sum(UsageLedger.charge_inr))
                    .select_from(UsageReservation)
                    .join(UsageLedger)
                    .where(
                        UsageReservation.team_id.in_(team_ids),
                        UsageReservation.operation_kind == "embedding",
                    )
                )
            ).one()
        assert billed == overall["embedding_calls"] + len(CASES)
        assert cost == billed * Decimal("0.00000225")
        print(
            json.dumps(
                {
                    "calibration": scores,
                    "threshold": threshold,
                    "labelled_queries": overall,
                    "held_out": held_out,
                    "exact_controls": len(controls),
                    "embedding_ledger_with_primes": {"calls": billed, "inr": str(cost)},
                },
                sort_keys=True,
            )
        )


async def test_closer_incompatible_neighbor_does_not_hide_next_verified_candidate(stack):
    async with stack(embedding_factory=ScriptedEmbedding, **CACHE_CONFIG) as (
        app,
        client,
        _,
        admin,
        _,
        _,
    ):
        _, _, key = await provision(admin)
        app.state.embedding.vectors = {"Define agate.": vector_for(0.975)}
        await evaluated_request(app, client, key, "Define agate.")
        await evaluated_request(app, client, key, "Define basalt.")
        verified = await evaluated_request(app, client, key, "What is agate?")
        assert verified.details.cache_status == "semantic"
        assert verified.details.similarity == pytest.approx(0.975)
        assert len(verified.attempts) == 1 and verified.attempts[0].operation_kind == "embedding"


async def test_explicitly_high_temperature_bypasses_semantic_cache(stack):
    async with stack(embedding_factory=ScriptedEmbedding, **CACHE_CONFIG) as (
        app,
        client,
        _,
        admin,
        _,
        _,
    ):
        _, _, key = await provision(admin)
        response = await evaluated_request(
            app, client, key, "Define centripetal force.", temperature=0.8
        )
        assert response.details.cache_status == "bypass"
        assert response.details.cache_reason == "temperature"
        assert not app.state.embedding.calls
