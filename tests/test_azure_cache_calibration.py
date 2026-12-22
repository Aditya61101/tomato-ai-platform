import json
import os
from collections import Counter
from decimal import Decimal, localcontext
from statistics import median
from uuid import UUID

import pytest
from sqlalchemy import delete, select

from scripts.verify_semantic_cache_azure import MAX_AZURE_EMBEDDINGS
from tests.test_phase2 import provision
from tests.test_phase2 import stack as stack
from tests.test_phase3 import CACHE_CONFIG
from tests.test_semantic_cache_evaluation import CASES, EVAL_ROUTES, evaluated_request, vector_for
from tomato.contracts.chat import Usage
from tomato.db.phase2 import UsageLedger, UsageReservation
from tomato.db.phase3 import SemanticEntry
from tomato.gateway.cache import CacheRepository
from tomato.gateway.providers.config import GatewaySettings
from tomato.gateway.providers.embedding import AzureEmbedding, Embedding
from tomato.gateway.resilience.errors import ProviderError

pytestmark = pytest.mark.database
THRESHOLDS = (0.70, 0.75, 0.80, 0.85, 0.90, 0.93, 0.95)
PAIRS = [case for case in CASES if case["label"] in ("equivalent", "neighbor")]


def emit(kind, **fields):
    print(json.dumps({"kind": kind, **fields}, sort_keys=True))


def metrics(records, threshold):
    valid = [row for row in records if row["label"] == "equivalent"]
    misleading = [row for row in records if row["label"] == "neighbor"]
    correct = sum(row["outcomes"][threshold] == "semantic" for row in valid)
    wrong = sum(row["outcomes"][threshold] == "semantic" for row in misleading)
    return {
        "threshold": threshold,
        "valid_accepted": correct,
        "valid_total": len(valid),
        "valid_acceptance_rate": correct / len(valid),
        "wrong_hits": wrong,
        "misleading_total": len(misleading),
        "precision": correct / (correct + wrong) if correct + wrong else None,
        "false_acceptance_rate": wrong / len(misleading),
        "verifier_rejections": {
            label: sum(row["outcomes"][threshold] == "candidate_rejected" for row in rows)
            for label, rows in (("equivalent", valid), ("neighbor", misleading))
        },
        "below_threshold": sum(row["outcomes"][threshold] == "below_threshold" for row in records),
    }


async def embedding_costs(sessions, team_ids, dispatched):
    async with sessions() as session:
        rows = (
            await session.execute(
                select(UsageReservation.state, UsageLedger.charge_inr)
                .select_from(UsageReservation)
                .outerjoin(UsageLedger)
                .where(
                    UsageReservation.team_id.in_(team_ids),
                    UsageReservation.operation_kind == "embedding",
                )
            )
        ).all()
    states = Counter(row.state for row in rows)
    with localcontext() as ctx:
        ctx.prec = 64
        confirmed_inr = sum((row.charge_inr or Decimal(0) for row in rows), Decimal(0))
    emit(
        "embedding_costs",
        dispatched=dispatched,
        ledger_states=dict(states),
        confirmed_inr=str(confirmed_inr),
    )
    return states


async def calibrate(stack, monkeypatch, settings):
    assert Counter((case["split"], case["label"]) for case in PAIRS) == {
        ("calibration", "equivalent"): 10,
        ("calibration", "neighbor"): 10,
        ("held_out", "equivalent"): 15,
        ("held_out", "neighbor"): 15,
    }
    left_inputs = {case["left"] for case in PAIRS}
    right_inputs = {case["right"] for case in PAIRS}
    # This fixture repeats seeds only. Never accidentally dispatch a repeated probe.
    assert len(right_inputs) == len(PAIRS) and not (left_inputs & right_inputs)
    unique_count = len(left_inputs | right_inputs)
    assert unique_count <= MAX_AZURE_EMBEDDINGS
    emit("embedding_plan", distinct_inputs=unique_count, max_calls=MAX_AZURE_EMBEDDINGS)

    dispatched = set()

    class MeasuredAzureEmbedding(AzureEmbedding):
        async def embed(self, value):
            if value in dispatched or len(dispatched) >= MAX_AZURE_EMBEDDINGS:
                emit("embedding_dispatch_refused", reason="duplicate_input_or_call_limit")
                raise ProviderError("unavailable", nonbillable=True)
            dispatched.add(value)
            return await super().embed(value)

    async with stack(
        provider_routes=EVAL_ROUTES,
        embedding_factory=MeasuredAzureEmbedding,
        **(settings | {"cache_similarity_threshold": THRESHOLDS[0]}),
    ) as (app, client, _, admin, providers, config):
        sessions = app.state.resources.sessions
        cache = app.state.cache
        neighbors = cache.neighbors
        last_lookup = None
        teams = set()
        seeds = {}
        receipts = []

        async def capture(key, vector):
            nonlocal last_lookup
            last_lookup = key, vector
            return await neighbors(key, vector)

        monkeypatch.setattr(cache, "neighbors", capture)
        repositories = {
            threshold: CacheRepository(
                sessions, config.model_copy(update={"cache_similarity_threshold": threshold})
            )
            for threshold in THRESHOLDS
        }

        async def evaluate(split, live_threshold, thresholds):
            nonlocal last_lookup
            cache.threshold = live_threshold
            records = []
            for case in (item for item in PAIRS if item["split"] == split):
                if case["left"] not in seeds:
                    team, _, key = await provision(admin)
                    teams.add(UUID(team))
                    prime = await evaluated_request(app, client, key, case["left"])
                    assert prime.details.cache_status == "miss", case["id"]
                    async with sessions() as session:
                        seed_id = await session.scalar(
                            select(SemanticEntry.id).where(SemanticEntry.team_id == UUID(team))
                        )
                    assert seed_id is not None, case["id"]
                    seeds[case["left"]] = team, key, seed_id

                team, key, seed_id = seeds[case["left"]]
                last_lookup = None
                event = await evaluated_request(app, client, key, case["right"])
                assert last_lookup is not None, (case["id"], event.details.cache_reason)
                assert event.details.cache_status in {"miss", "semantic"}, case["id"]
                lookup_key, vector = last_lookup

                # A miss can store its answer. Retain only the paired seed for SQL replays.
                async with sessions.begin() as session:
                    await session.execute(
                        delete(SemanticEntry).where(
                            SemanticEntry.team_id == UUID(team), SemanticEntry.id != seed_id
                        )
                    )
                    score = await session.scalar(
                        select(1 - SemanticEntry.embedding.cosine_distance(vector)).where(
                            SemanticEntry.id == seed_id
                        )
                    )
                assert score is not None, case["id"]
                outcomes = {}
                for threshold in thresholds:
                    candidates = await repositories[threshold].neighbors(lookup_key, vector)
                    outcomes[threshold] = (
                        "semantic"
                        if any(lookup_key.verifies(entry) for entry, _ in candidates)
                        else "candidate_rejected"
                        if candidates
                        else "below_threshold"
                    )

                live_outcome = (
                    event.details.cache_reason or "below_threshold"
                    if event.details.cache_status == "miss"
                    else event.details.cache_status
                )
                assert outcomes[live_threshold] == live_outcome, case["id"]
                record = {
                    "id": case["id"],
                    "label": case["label"],
                    "score": score,
                    "outcomes": outcomes,
                }
                records.append(record)
                emit("pair", split=split, **record)

                if event.cache_hit:
                    async with sessions() as session:
                        row = (
                            await session.execute(
                                select(
                                    UsageReservation.id,
                                    UsageReservation.operation_kind,
                                    UsageLedger.state,
                                    UsageLedger.charge_inr,
                                )
                                .select_from(UsageReservation)
                                .outerjoin(UsageLedger)
                                .where(
                                    UsageReservation.team_id == UUID(team),
                                    UsageReservation.request_id == event.request_id,
                                )
                            )
                        ).one()
                    (attempt,) = event.attempts
                    assert row.id == attempt.reservation_id
                    assert row.operation_kind == "embedding" and row.state == "confirmed"
                    assert row.charge_inr is not None
                    if case["label"] == "equivalent":
                        receipts.append(
                            {
                                "id": case["id"],
                                "split": split,
                                "request_id": event.request_id,
                                "live_threshold": live_threshold,
                                "similarity": event.details.similarity,
                                "reservation_id": str(row.id),
                                "operation_kind": row.operation_kind,
                                "confirmed_inr": str(row.charge_inr),
                            }
                        )
            for label in ("equivalent", "neighbor"):
                scores = [row["score"] for row in records if row["label"] == label]
                emit(
                    "score_distribution",
                    split=split,
                    label=label,
                    count=len(scores),
                    minimum=min(scores),
                    median=median(scores),
                    maximum=max(scores),
                )
            return records

        try:
            calibration = await evaluate("calibration", THRESHOLDS[0], THRESHOLDS)
            calibration_metrics = [metrics(calibration, threshold) for threshold in THRESHOLDS]
            for row in calibration_metrics:
                emit("threshold_metrics", split="calibration", **row)
            eligible = [row for row in calibration_metrics if not row["wrong_hits"]]
            selected = max(
                eligible, key=lambda row: (row["valid_accepted"], row["threshold"]), default=None
            )
            candidate = selected["threshold"] if selected and selected["valid_accepted"] else None
            held_out_threshold = candidate if candidate is not None else THRESHOLDS[-1]
            emit("selection", candidate=candidate, held_out_threshold=held_out_threshold)

            held_out = await evaluate("held_out", held_out_threshold, (held_out_threshold,))
            held_out_metrics = metrics(held_out, held_out_threshold)
            emit("threshold_metrics", split="held_out", **held_out_metrics)
            evidence = next(
                (
                    receipt
                    for receipt in reversed(receipts)
                    if receipt["split"] == "held_out"
                    or (candidate is not None and receipt["similarity"] >= candidate)
                ),
                receipts[0] if receipts else None,
            )
            emit(
                "result",
                candidate=candidate,
                passed_held_out=bool(
                    candidate is not None
                    and not held_out_metrics["wrong_hits"]
                    and held_out_metrics["valid_accepted"]
                ),
                held_out_wrong_hits=held_out_metrics["wrong_hits"],
                held_out_valid_accepted=held_out_metrics["valid_accepted"],
                hit_evidence=evidence,
                mocked_generation_calls=sum(len(provider.requests) for provider in providers),
            )
        finally:
            states = await embedding_costs(sessions, teams, len(dispatched))

        assert len(dispatched) == unique_count
        assert states == {"confirmed": unique_count}
        return candidate, held_out_metrics, evidence


@pytest.mark.live
async def test_opt_in_azure_semantic_verification(stack, monkeypatch):
    if os.environ.get("TOMATO_RUN_LIVE_SEMANTIC_CACHE") != "1":
        pytest.skip("Run scripts.verify_semantic_cache_azure with explicit paid opt-in.")
    configured = GatewaySettings(provider_routes=[])
    if (
        not configured.azure_openai_embedding_deployment_name
        or not configured.azure_openai_chat_api_key
        or not configured.azure_openai_chat_base_url
        or not configured.embedding_input_per_million
    ):
        pytest.fail("Configure Azure v1 embedding deployment, credentials and positive pricing.")
    settings = {
        field: getattr(configured, field)
        for field in (
            "azure_openai_chat_base_url",
            "azure_openai_chat_api_key",
            "azure_openai_embedding_deployment_name",
            "azure_openai_embedding_dimensions",
            "embedding_input_per_million",
            "embedding_price_currency",
            "usd_to_inr",
            "embedding_connect_timeout_seconds",
            "embedding_read_timeout_seconds",
            "embedding_deadline_seconds",
        )
    }
    await calibrate(stack, monkeypatch, CACHE_CONFIG | settings)


async def test_azure_calibration_deduplicates_and_verifies_gateway_hits(stack, monkeypatch, capsys):
    rights = {case["right"]: case["cosine"] for case in PAIRS}
    calls = []

    async def mock_embed(_self, value):
        calls.append(value)
        return Embedding(
            vector_for(rights.get(value, 1.0)),
            Usage(prompt_tokens=9, completion_tokens=0, total_tokens=12),
        )

    monkeypatch.setattr(AzureEmbedding, "embed", mock_embed)
    threshold, held_out, evidence = await calibrate(stack, monkeypatch, CACHE_CONFIG)
    assert len(calls) == len(set(calls)) == 99
    assert threshold == 0.90
    assert held_out["wrong_hits"] == 0 and held_out["valid_accepted"] > 0
    assert evidence["split"] == "held_out"
    assert evidence["operation_kind"] == "embedding"
    output = [
        json.loads(line) for line in capsys.readouterr().out.splitlines() if line.startswith("{")
    ]
    partitions = Counter(row["split"] for row in output if row["kind"] == "pair")
    assert partitions == {"calibration": 20, "held_out": 30}
    (cost,) = [row for row in output if row["kind"] == "embedding_costs"]
    assert Decimal(cost["confirmed_inr"]) == Decimal("0.00000225") * 99
