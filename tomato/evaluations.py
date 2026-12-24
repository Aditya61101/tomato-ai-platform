from datetime import timedelta
from uuid import UUID, uuid4

from sqlalchemy import exists, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from tomato.config import EvaluationSettings
from tomato.contracts.evaluation import EvaluationCreate, PinnedModel
from tomato.contracts.registry import EvaluationCase, PromptVersionView
from tomato.db.evaluation import EvaluationCell, EvaluationRun
from tomato.db.keys import Principal
from tomato.db.models import ApiKey, Team
from tomato.db.phase4 import DatasetCase, DatasetSnapshot, EvaluationDataset, Prompt, PromptVersion
from tomato.runtime import ApiError
from tomato.templates import render

ACTIVE = ("queued", "running", "cancelling")
PENDING = ("queued", "claimed", "dispatched")
LEASED = ("claimed", "dispatched")
HEARTBEAT = "tomato:phase4:eval:worker"


async def key_principal(session: AsyncSession, team_id: UUID, key_id: UUID) -> Principal | None:
    row = (
        await session.execute(
            select(ApiKey.rpm, Team.default_routing_policy, Team.blocked_topics)
            .select_from(ApiKey)
            .join(Team)
            .where(
                ApiKey.id == key_id,
                ApiKey.team_id == team_id,
                ApiKey.active.is_(True),
                Team.active.is_(True),
                (ApiKey.expires_at.is_(None) | (ApiKey.expires_at > func.now())),
            )
        )
    ).one_or_none()
    if row is None:
        return None
    return Principal(
        team_id, key_id, row.default_routing_policy, row.rpm, tuple(row.blocked_topics)
    )


def same_submission(run: EvaluationRun, body: EvaluationCreate) -> EvaluationRun:
    if run.spec != body.model_dump(mode="json"):
        raise ApiError(
            409, "evaluation_idempotency_conflict", "The submission differs from the existing run."
        )
    return run


async def previous_run(session, team_id, key):
    return await session.scalar(
        select(EvaluationRun).where(
            EvaluationRun.team_id == team_id, EvaluationRun.idempotency_key == key
        )
    )


async def submit(
    session: AsyncSession,
    team_id: UUID,
    key: str,
    body: EvaluationCreate,
    models: dict[str, PinnedModel],
    settings: EvaluationSettings,
) -> EvaluationRun:
    existing = await previous_run(session, team_id, key)
    if existing is not None:
        return same_submission(existing, body)
    if await key_principal(session, team_id, body.key_id) is None:
        raise ApiError(404, "evaluation_key_not_found", "An active key for this team is required.")
    if set(body.models) - models.keys():
        raise ApiError(
            400, "evaluation_model_unavailable", "Every requested alias must be enabled."
        )
    limits = [
        models[name].max_output_tokens or settings.evaluation_max_output_tokens
        for name in body.models
    ]
    if body.max_output_tokens > min(settings.evaluation_max_output_tokens, *limits):
        raise ApiError(
            400,
            "evaluation_output_limit",
            "The generation token limit exceeds the allowed maximum.",
        )
    versions = (
        await session.scalars(
            select(PromptVersion)
            .join(Prompt, PromptVersion.prompt_id == Prompt.id)
            .where(
                Prompt.team_id == team_id,
                Prompt.id == body.prompt_id,
                PromptVersion.version.in_(body.versions),
            )
        )
    ).all()
    snapshot = await session.scalar(
        select(DatasetSnapshot)
        .join(EvaluationDataset)
        .where(EvaluationDataset.team_id == team_id, DatasetSnapshot.id == body.snapshot_id)
    )
    if len(versions) != len(body.versions) or snapshot is None:
        raise ApiError(404, "evaluation_inputs_not_found", "Evaluation inputs not found.")
    query = select(DatasetCase).where(DatasetCase.snapshot_id == snapshot.id)
    if body.case_ids is not None:
        query = query.where(DatasetCase.identifier.in_(body.case_ids))
    cases = (await session.scalars(query.order_by(DatasetCase.position))).all()
    if body.case_ids is not None and len(cases) != len(body.case_ids):
        raise ApiError(404, "evaluation_cases_not_found", "One or more cases were not found.")
    if (
        not cases
        or len(cases) > settings.evaluation_max_cases
        or (len(cases) * len(versions) * len(body.models) > settings.evaluation_max_cells)
    ):
        raise ApiError(
            400, "evaluation_matrix_limit", "The requested evaluation matrix is too large."
        )
    for version in versions:
        template = PromptVersionView.model_validate(version)
        for case in cases:
            try:
                render(template, EvaluationCase.model_validate(case.data).variables)
            except ApiError:
                raise ApiError(
                    400,
                    "evaluation_incompatible_variables",
                    "A case cannot render a selected version.",
                ) from None

    run = await session.scalar(
        insert(EvaluationRun)
        .values(
            team_id=team_id,
            key_id=body.key_id,
            prompt_id=body.prompt_id,
            snapshot_id=snapshot.id,
            idempotency_key=key,
            spec=body.model_dump(mode="json"),
            deployments={name: models[name].model_dump(mode="json") for name in body.models},
        )
        .on_conflict_do_nothing(index_elements=["team_id", "idempotency_key"])
        .returning(EvaluationRun)
    )
    if run is None:
        return same_submission(await previous_run(session, team_id, key), body)
    for version in versions:
        for model in body.models:
            for case in cases:
                identifier = uuid4()
                session.add(
                    EvaluationCell(
                        id=identifier,
                        request_id=identifier.hex,
                        run_id=run.id,
                        snapshot_id=snapshot.id,
                        case_identifier=case.identifier,
                        prompt_version_id=version.id,
                        prompt_version=version.version,
                        model=model,
                    )
                )
    return run


async def scoped_run(session, team_id, run_id, *, lock=False):
    query = select(EvaluationRun).where(
        EvaluationRun.team_id == team_id, EvaluationRun.id == run_id
    )
    run = await session.scalar(query.with_for_update() if lock else query)
    if run is None:
        raise ApiError(404, "evaluation_not_found", "Evaluation run not found.")
    return run


async def now(session):
    return await session.scalar(select(func.clock_timestamp()))


async def finish_run(session, run, when):
    if run.status in ACTIVE and not await session.scalar(
        select(exists().where(EvaluationCell.run_id == run.id, EvaluationCell.status.in_(PENDING)))
    ):
        run.status = "cancelled" if run.status == "cancelling" else "completed"
        run.completed_at = when


async def cancel(session, run):
    if run.status not in ACTIVE:
        return
    stamp = await now(session)
    run.status = "cancelling"
    await session.execute(
        update(EvaluationCell)
        .where(EvaluationCell.run_id == run.id, EvaluationCell.status.in_(("queued", "claimed")))
        .values(status="cancelled", completed_at=stamp, lease_id=None, lease_until=None)
    )
    await finish_run(session, run, stamp)


async def run_lock(session, run_id):
    return await session.scalar(
        select(EvaluationRun).where(EvaluationRun.id == run_id).with_for_update()
    )


def queued_cells(run_id):
    return (
        select(EvaluationCell)
        .where(EvaluationCell.run_id == run_id, EvaluationCell.status == "queued")
        .order_by(
            EvaluationCell.case_identifier, EvaluationCell.prompt_version, EvaluationCell.model
        )
    )


async def pacing_candidates(session, run_id):
    run = await session.get(EvaluationRun, run_id)
    if run is None or run.status not in ("queued", "running"):
        return []
    rows = await session.execute(
        queued_cells(run_id).with_only_columns(EvaluationCell.id, EvaluationCell.model)
    )
    return [(cell_id, run.deployments[alias]["provider"]) for cell_id, alias in rows]


async def claim(session, run_id, concurrency, lease_seconds, *, admitted=None):
    run = await run_lock(session, run_id)
    if run is None or run.status not in ("queued", "running"):
        return []
    query = queued_cells(run_id)
    if admitted is not None:
        query = query.where(EvaluationCell.id.in_(admitted))
    cells = (await session.scalars(query.limit(concurrency))).all()
    if not cells:
        return []
    stamp = await now(session)
    run.status = "running"
    run.started_at = run.started_at or stamp
    jobs = []
    for cell in cells:
        cell.status = "claimed"
        cell.lease_id = uuid4()
        cell.lease_until = stamp + timedelta(seconds=lease_seconds)
        case = await session.get(DatasetCase, (run.snapshot_id, cell.case_identifier))
        jobs.append((cell.id, cell.lease_id, EvaluationCase.model_validate(case.data)))
    return jobs


async def lock_cell(session, cell_id):
    run_id = await session.scalar(select(EvaluationCell.run_id).where(EvaluationCell.id == cell_id))
    if run_id is None:
        return None, None
    run = await run_lock(session, run_id)
    cell = await session.get(EvaluationCell, cell_id)
    return run, cell


async def accept_dispatch(session, cell_id, lease_id):
    run, cell = await lock_cell(session, cell_id)
    stamp = await now(session)
    if (
        run is None
        or run.status != "running"
        or cell.status != "claimed"
        or cell.lease_id != lease_id
        or cell.lease_until <= stamp
    ):
        raise ApiError(
            409, "evaluation_claim_unavailable", "The evaluation claim is no longer available."
        )
    return run, cell, stamp


async def continue_run(session, run_id):
    run = await run_lock(session, run_id)
    if run and run.status == "running":
        run.next_dispatch_at = await now(session)


async def complete_cell(
    session, cell_id, lease_id, *, correct, failure, uncertain, latency, score_reason=None
):
    run, cell = await lock_cell(session, cell_id)
    stamp = await now(session)
    if (
        cell is None
        or cell.status not in LEASED
        or cell.lease_id != lease_id
        or cell.lease_until <= stamp
    ):
        return False
    if cell.status == "claimed":
        cell.status = "failed"
        cell.failure = failure or "gateway_claim_not_accepted"
    elif uncertain:
        cell.status = "indeterminate"
        cell.failure = failure
    else:
        cell.status = "scored" if correct is not None else "failed"
        cell.failure = failure
        cell.correct = correct
        cell.score_reason = score_reason if correct is not None else None
    cell.completed_at = stamp
    cell.latency_ms = latency
    cell.lease_until = cell.lease_id = None
    await session.flush()
    await finish_run(session, run, stamp)
    return True


async def recover(session):
    stamp = await now(session)
    runs = (
        await session.scalars(
            select(EvaluationRun)
            .where(
                EvaluationRun.status.in_(ACTIVE),
                exists().where(
                    EvaluationCell.run_id == EvaluationRun.id,
                    EvaluationCell.status.in_(LEASED),
                    EvaluationCell.lease_until <= stamp,
                ),
            )
            .order_by(EvaluationRun.created_at)
            .limit(32)
            .with_for_update(skip_locked=True)
        )
    ).all()
    for run in runs:
        expired = (
            await session.scalars(
                select(EvaluationCell).where(
                    EvaluationCell.run_id == run.id,
                    EvaluationCell.status.in_(LEASED),
                    EvaluationCell.lease_until <= stamp,
                )
            )
        ).all()
        for cell in expired:
            if cell.status == "dispatched":
                cell.status, cell.failure = "indeterminate", "evaluation_lease_expired"
            else:
                cell.status = "cancelled" if run.status == "cancelling" else "queued"
            cell.completed_at = stamp if cell.status != "queued" else None
            cell.lease_until = cell.lease_id = None
        await session.flush()
        await finish_run(session, run, stamp)


async def due_runs(session, interval):
    stamp = await now(session)
    runs = (
        await session.scalars(
            select(EvaluationRun)
            .where(
                EvaluationRun.status.in_(("queued", "running")),
                EvaluationRun.next_dispatch_at <= stamp,
                exists().where(
                    EvaluationCell.run_id == EvaluationRun.id, EvaluationCell.status == "queued"
                ),
            )
            .order_by(EvaluationRun.next_dispatch_at, EvaluationRun.id)
            .limit(16)
            .with_for_update(skip_locked=True)
        )
    ).all()
    for run in runs:
        run.next_dispatch_at = stamp + timedelta(seconds=interval)
    return [run.id for run in runs]
