from typing import Annotated
from uuid import UUID

import httpx
from fastapi import APIRouter, Depends, FastAPI, Header, Request
from pydantic import TypeAdapter, ValidationError
from redis.exceptions import RedisError
from sqlalchemy import select

from tomato.contracts.evaluation import (
    CellView,
    ComparisonView,
    EvaluationCreate,
    IdempotencyKey,
    PinnedModel,
    RunView,
)
from tomato.contracts.registry import Page
from tomato.control.registry import no_store
from tomato.control.usage import Limit, Offset
from tomato.db.evaluation import EvaluationCell, EvaluationRun
from tomato.evaluation_reports import account, attempts_by_request, comparison, progress
from tomato.evaluations import HEARTBEAT, cancel, previous_run, same_submission, scoped_run, submit
from tomato.runtime import ApiError, sessions

CATALOG = TypeAdapter(dict[str, PinnedModel])


async def catalog(request: Request) -> dict[str, PinnedModel]:
    client = request.app.state.evaluation_http
    if client is None:
        raise ApiError(503, "evaluation_disabled", "Configure evaluation service authentication.")
    try:
        response = await client.get("/internal/evaluations/models")
        response.raise_for_status()
        return CATALOG.validate_json(response.content)
    except (httpx.HTTPError, ValidationError):
        raise ApiError(
            503, "evaluation_gateway_unavailable", "The evaluation catalog is unavailable."
        ) from None


def run_view(run, counts):
    return RunView(
        **{key: getattr(run, key) for key in RunView.model_fields if key != "progress"},
        progress=counts,
    )


def cell_view(cell, accounting):
    return CellView(
        **{key: getattr(cell, key) for key in CellView.model_fields if key != "accounting"},
        accounting=accounting,
    )


def register_evaluation_routes(app: FastAPI, require_admin) -> None:
    ready = APIRouter(
        prefix="/admin/evaluations", dependencies=[Depends(require_admin), Depends(no_store)]
    )
    router = APIRouter(
        prefix="/admin/teams/{team_id}/evaluations",
        dependencies=[Depends(require_admin), Depends(no_store)],
    )

    @ready.get("/ready")
    async def readiness(request: Request) -> dict:
        models = await catalog(request)
        try:
            alive = await request.app.state.resources.redis.exists(HEARTBEAT)
        except (OSError, RedisError):
            alive = False
        if not alive:
            raise ApiError(
                503,
                "evaluation_worker_unavailable",
                "The evaluation worker has no active heartbeat.",
            )
        return {
            "status": "ready",
            "models": {
                alias: {"provider": item.provider, "deployment": item.deployment}
                for alias, item in models.items()
            },
        }

    @router.post("", status_code=202)
    async def create_run(
        team_id: UUID,
        body: EvaluationCreate,
        request: Request,
        key: Annotated[IdempotencyKey, Header(alias="Idempotency-Key")],
    ) -> RunView:
        async with sessions(request)() as session:
            existing = await previous_run(session, team_id, key)
            if existing is not None:
                counts = await progress(session, [existing.id])
                return run_view(same_submission(existing, body), counts[existing.id])
        models = await catalog(request)
        async with sessions(request).begin() as session:
            run = await submit(session, team_id, key, body, models, request.app.state.settings)
            counts = await progress(session, [run.id])
            return run_view(run, counts[run.id])

    @router.get("")
    async def list_runs(
        team_id: UUID,
        request: Request,
        limit: Limit = 25,
        offset: Offset = 0,
    ) -> Page[RunView]:
        async with sessions(request)() as session:
            rows = (
                await session.scalars(
                    select(EvaluationRun)
                    .where(EvaluationRun.team_id == team_id)
                    .order_by(EvaluationRun.created_at.desc(), EvaluationRun.id)
                    .limit(limit + 1)
                    .offset(offset)
                )
            ).all()
            counts = await progress(session, [row.id for row in rows[:limit]])
            return Page[RunView](
                items=[run_view(row, counts[row.id]) for row in rows[:limit]],
                next_offset=offset + limit
                if len(rows) > limit and offset + limit <= 10_000
                else None,
            )

    @router.get("/{run_id}")
    async def get_run(team_id: UUID, run_id: UUID, request: Request) -> RunView:
        async with sessions(request)() as session:
            run = await scoped_run(session, team_id, run_id)
            counts = await progress(session, [run_id])
            return run_view(run, counts[run_id])

    @router.post("/{run_id}/cancel")
    async def cancel_run(team_id: UUID, run_id: UUID, request: Request) -> RunView:
        async with sessions(request).begin() as session:
            run = await scoped_run(session, team_id, run_id, lock=True)
            await cancel(session, run)
            counts = await progress(session, [run_id])
            return run_view(run, counts[run_id])

    @router.get("/{run_id}/results")
    async def results(
        team_id: UUID,
        run_id: UUID,
        request: Request,
        limit: Limit = 25,
        offset: Offset = 0,
    ) -> Page[CellView]:
        async with sessions(request)() as session:
            await scoped_run(session, team_id, run_id)
            rows = (
                await session.scalars(
                    select(EvaluationCell)
                    .where(EvaluationCell.run_id == run_id)
                    .order_by(
                        EvaluationCell.prompt_version,
                        EvaluationCell.model,
                        EvaluationCell.case_identifier,
                    )
                    .limit(limit + 1)
                    .offset(offset)
                )
            ).all()
            ledger = await attempts_by_request(session, team_id, rows[:limit])
            return Page[CellView](
                items=[cell_view(row, account([ledger[row.request_id]])) for row in rows[:limit]],
                next_offset=offset + limit
                if len(rows) > limit and offset + limit <= 10_000
                else None,
            )

    @router.get("/{run_id}/results/{cell_id}")
    async def result(team_id: UUID, run_id: UUID, cell_id: UUID, request: Request) -> CellView:
        async with sessions(request)() as session:
            await scoped_run(session, team_id, run_id)
            row = await session.scalar(
                select(EvaluationCell).where(
                    EvaluationCell.run_id == run_id, EvaluationCell.id == cell_id
                )
            )
            if row is None:
                raise ApiError(404, "evaluation_cell_not_found", "Evaluation cell not found.")
            ledger = await attempts_by_request(session, team_id, [row])
            return cell_view(row, account([ledger[row.request_id]]))

    @router.get("/{run_id}/comparison")
    async def compare(team_id: UUID, run_id: UUID, request: Request) -> list[ComparisonView]:
        async with sessions(request)() as session:
            await scoped_run(session, team_id, run_id)
            cells = (
                await session.scalars(select(EvaluationCell).where(EvaluationCell.run_id == run_id))
            ).all()
            return comparison(cells, await attempts_by_request(session, team_id, cells))

    app.include_router(ready)
    app.include_router(router)
