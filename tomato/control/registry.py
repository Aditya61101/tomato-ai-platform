from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, FastAPI, Path, Request, Response
from sqlalchemy import select

from tomato import registry
from tomato.contracts.registry import (
    EvaluationCase,
    Identifier,
    Page,
    PreviewRequest,
    PreviewView,
    PromoteRequest,
    PromotionView,
    PromptVersionCreate,
    PromptVersionView,
    PromptView,
    RegistryCreate,
    RegistryView,
    SnapshotCreate,
    SnapshotView,
)
from tomato.control.usage import Limit, Offset
from tomato.db.phase4 import (
    DatasetCase,
    DatasetSnapshot,
    EvaluationDataset,
    Prompt,
    PromptPromotion,
    PromptVersion,
)
from tomato.runtime import ApiError, sessions
from tomato.templates import render

VersionPath = Annotated[int, Path(ge=1, le=2_147_483_647)]


def no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"


async def read_page(session, query, view, limit, offset):
    rows = (await session.scalars(query.limit(limit + 1).offset(offset))).all()
    return Page[view](
        items=rows[:limit],
        next_offset=offset + limit if len(rows) > limit and offset + limit <= 10_000 else None,
    )


def register_registry_routes(app: FastAPI, require_admin) -> None:
    router = APIRouter(
        prefix="/admin/teams/{team_id}",
        dependencies=[Depends(require_admin), Depends(no_store)],
    )
    prompt = "/prompts/{prompt_id}"
    dataset = "/datasets/{dataset_id}"
    snapshot = dataset + "/snapshots/{version}"

    @router.post("/prompts", status_code=201)
    async def create_prompt(team_id: UUID, body: RegistryCreate, request: Request) -> PromptView:
        async with sessions(request).begin() as session:
            row = await registry.create_resource(session, Prompt, team_id, body)
            return PromptView.model_validate(row)

    @router.get("/prompts")
    async def list_prompts(
        team_id: UUID, request: Request, limit: Limit = 25, offset: Offset = 0
    ) -> Page[PromptView]:
        async with sessions(request)() as session:
            await registry.team_exists(session, team_id)
            query = select(Prompt).where(Prompt.team_id == team_id).order_by(Prompt.identifier)
            return await read_page(session, query, PromptView, limit, offset)

    @router.get(prompt)
    async def get_prompt(team_id: UUID, prompt_id: UUID, request: Request) -> PromptView:
        async with sessions(request)() as session:
            row = await registry.get_resource(session, Prompt, team_id, prompt_id)
            return PromptView.model_validate(row)

    @router.post(prompt + "/versions", status_code=201)
    async def create_version(
        team_id: UUID, prompt_id: UUID, body: PromptVersionCreate, request: Request
    ) -> PromptVersionView:
        async with sessions(request).begin() as session:
            row = await registry.create_prompt_version(session, team_id, prompt_id, body)
            return PromptVersionView.model_validate(row)

    @router.get(prompt + "/versions")
    async def list_versions(
        team_id: UUID, prompt_id: UUID, request: Request, limit: Limit = 25, offset: Offset = 0
    ) -> Page[PromptVersionView]:
        async with sessions(request)() as session:
            await registry.get_resource(session, Prompt, team_id, prompt_id)
            query = (
                select(PromptVersion)
                .where(PromptVersion.prompt_id == prompt_id)
                .order_by(PromptVersion.version)
            )
            return await read_page(session, query, PromptVersionView, limit, offset)

    @router.get(prompt + "/versions/{version}")
    async def get_version(
        team_id: UUID, prompt_id: UUID, version: VersionPath, request: Request
    ) -> PromptVersionView:
        async with sessions(request)() as session:
            _, row = await registry.resolve_prompt(session, team_id, prompt_id, version)
            return PromptVersionView.model_validate(row)

    @router.get(prompt + "/production")
    async def get_production(team_id: UUID, prompt_id: UUID, request: Request) -> PromptVersionView:
        async with sessions(request)() as session:
            _, row = await registry.resolve_prompt(session, team_id, prompt_id, "production")
            return PromptVersionView.model_validate(row)

    @router.post(prompt + "/preview")
    async def preview(
        team_id: UUID, prompt_id: UUID, body: PreviewRequest, request: Request
    ) -> PreviewView:
        async with sessions(request)() as session:
            _, row = await registry.resolve_prompt(session, team_id, prompt_id, body.version)
        template = PromptVersionView.model_validate(row)
        return PreviewView(version=row.version, messages=render(template, body.variables))

    @router.post(prompt + "/promote")
    async def set_production(
        team_id: UUID, prompt_id: UUID, body: PromoteRequest, request: Request
    ) -> PromptView:
        async with sessions(request).begin() as session:
            row = await registry.promote(session, team_id, prompt_id, body)
            return PromptView.model_validate(row)

    @router.get(prompt + "/promotions")
    async def list_promotions(
        team_id: UUID, prompt_id: UUID, request: Request, limit: Limit = 25, offset: Offset = 0
    ) -> Page[PromotionView]:
        async with sessions(request)() as session:
            await registry.get_resource(session, Prompt, team_id, prompt_id)
            query = (
                select(PromptPromotion)
                .where(PromptPromotion.prompt_id == prompt_id)
                .order_by(PromptPromotion.created_at, PromptPromotion.id)
            )
            return await read_page(session, query, PromotionView, limit, offset)

    @router.post("/datasets", status_code=201)
    async def create_dataset(team_id: UUID, body: RegistryCreate, request: Request) -> RegistryView:
        async with sessions(request).begin() as session:
            row = await registry.create_resource(session, EvaluationDataset, team_id, body)
            return RegistryView.model_validate(row)

    @router.get("/datasets")
    async def list_datasets(
        team_id: UUID, request: Request, limit: Limit = 25, offset: Offset = 0
    ) -> Page[RegistryView]:
        async with sessions(request)() as session:
            await registry.team_exists(session, team_id)
            query = (
                select(EvaluationDataset)
                .where(EvaluationDataset.team_id == team_id)
                .order_by(EvaluationDataset.identifier)
            )
            return await read_page(session, query, RegistryView, limit, offset)

    @router.get(dataset)
    async def get_dataset(team_id: UUID, dataset_id: UUID, request: Request) -> RegistryView:
        async with sessions(request)() as session:
            row = await registry.get_resource(session, EvaluationDataset, team_id, dataset_id)
            return RegistryView.model_validate(row)

    @router.post(dataset + "/snapshots", status_code=201)
    async def create_snapshot(
        team_id: UUID, dataset_id: UUID, body: SnapshotCreate, request: Request
    ) -> SnapshotView:
        async with sessions(request).begin() as session:
            row = await registry.create_snapshot(session, team_id, dataset_id, body)
            return SnapshotView.model_validate(row)

    @router.get(dataset + "/snapshots")
    async def list_snapshots(
        team_id: UUID, dataset_id: UUID, request: Request, limit: Limit = 25, offset: Offset = 0
    ) -> Page[SnapshotView]:
        async with sessions(request)() as session:
            await registry.get_resource(session, EvaluationDataset, team_id, dataset_id)
            query = (
                select(DatasetSnapshot)
                .where(DatasetSnapshot.dataset_id == dataset_id)
                .order_by(DatasetSnapshot.version)
            )
            return await read_page(session, query, SnapshotView, limit, offset)

    @router.get(snapshot)
    async def get_snapshot(
        team_id: UUID, dataset_id: UUID, version: VersionPath, request: Request
    ) -> SnapshotView:
        async with sessions(request)() as session:
            row = await registry.get_snapshot(session, team_id, dataset_id, version)
            return SnapshotView.model_validate(row)

    @router.get(snapshot + "/cases")
    async def list_cases(
        team_id: UUID,
        dataset_id: UUID,
        version: VersionPath,
        request: Request,
        limit: Limit = 25,
        offset: Offset = 0,
    ) -> Page[EvaluationCase]:
        async with sessions(request)() as session:
            row = await registry.get_snapshot(session, team_id, dataset_id, version)
            query = (
                select(DatasetCase.data)
                .where(DatasetCase.snapshot_id == row.id)
                .order_by(DatasetCase.position)
            )
            return await read_page(session, query, EvaluationCase, limit, offset)

    @router.get(snapshot + "/cases/{case_identifier}")
    async def get_case(
        team_id: UUID,
        dataset_id: UUID,
        version: VersionPath,
        case_identifier: Identifier,
        request: Request,
    ) -> EvaluationCase:
        async with sessions(request)() as session:
            row = await registry.get_snapshot(session, team_id, dataset_id, version)
            case = await session.get(DatasetCase, (row.id, case_identifier))
            if case is None:
                raise ApiError(404, "evaluation_case_not_found", "Evaluation case not found.")
            return EvaluationCase.model_validate(case.data)

    app.include_router(router)
