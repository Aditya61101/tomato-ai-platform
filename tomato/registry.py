import json
import math
from uuid import UUID

from sqlalchemy import and_, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from tomato.contracts.registry import (
    PromoteRequest,
    PromptVersionCreate,
    RegistryCreate,
    SnapshotCreate,
)
from tomato.db.models import Team
from tomato.db.phase4 import (
    DatasetCase,
    DatasetSnapshot,
    EvaluationDataset,
    Prompt,
    PromptPromotion,
    PromptVersion,
)
from tomato.gateway.pii import Inspection
from tomato.runtime import ApiError
from tomato.templates import text_size, validate_template


async def team_exists(session: AsyncSession, team_id: UUID) -> None:
    if await session.get(Team, team_id) is None:
        raise ApiError(404, "team_not_found", "Team not found.")


async def create_resource[T: (Prompt, EvaluationDataset)](
    session: AsyncSession, model: type[T], team_id: UUID, body: RegistryCreate
) -> T:
    await team_exists(session, team_id)
    values = body.model_dump()
    for value in values.values():
        if value is not None:
            text_size(value)
    if model is EvaluationDataset:
        Inspection().walk(values, structural=True)
    result = await session.scalar(
        insert(model)
        .values(team_id=team_id, **values)
        .on_conflict_do_nothing(index_elements=["team_id", "identifier"])
        .returning(model)
    )
    if result is None:
        raise ApiError(409, "identifier_exists", "This identifier already exists for this team.")
    return result


async def get_resource[T: (Prompt, EvaluationDataset)](
    session: AsyncSession, model: type[T], team_id: UUID, resource_id: UUID, *, lock: bool = False
) -> T:
    query = select(model).where(model.id == resource_id, model.team_id == team_id)
    found = await session.scalar(query.with_for_update() if lock else query)
    if found is None:
        raise ApiError(404, "registry_resource_not_found", "Registry resource not found.")
    return found


async def resolve_prompt(
    session: AsyncSession, team_id: UUID, identifier: str | UUID, version: int | str
) -> tuple[Prompt, PromptVersion]:
    selector = (
        Prompt.id == identifier if isinstance(identifier, UUID) else Prompt.identifier == identifier
    )
    number = Prompt.production_version if version == "production" else version
    result = (
        await session.execute(
            select(Prompt, PromptVersion)
            .outerjoin(
                PromptVersion,
                and_(PromptVersion.prompt_id == Prompt.id, PromptVersion.version == number),
            )
            .where(Prompt.team_id == team_id, selector)
        )
    ).one_or_none()
    if result is None:
        raise ApiError(404, "prompt_not_found", "Prompt not found.")
    prompt, selected = result
    if selected is None:
        if version == "production":
            raise ApiError(
                409, "production_version_missing", "The prompt has no production version."
            )
        raise ApiError(404, "prompt_version_not_found", "Prompt version not found.")
    return prompt, selected


async def create_prompt_version(
    session: AsyncSession, team_id: UUID, prompt_id: UUID, body: PromptVersionCreate
) -> PromptVersion:
    validate_template(body)
    await get_resource(session, Prompt, team_id, prompt_id, lock=True)
    version = await session.scalar(
        select(func.coalesce(func.max(PromptVersion.version), 0)).where(
            PromptVersion.prompt_id == prompt_id
        )
    )
    row = PromptVersion(prompt_id=prompt_id, version=version + 1, **body.model_dump(mode="json"))
    session.add(row)
    await session.flush()
    return row


async def promote(
    session: AsyncSession, team_id: UUID, prompt_id: UUID, body: PromoteRequest
) -> Prompt:
    prompt = await get_resource(session, Prompt, team_id, prompt_id, lock=True)
    previous = prompt.production_version
    if (
        "expected_current_version" in body.model_fields_set
        and body.expected_current_version != previous
    ):
        raise ApiError(409, "promotion_conflict", "The production version has changed.")
    if previous != body.version:
        await resolve_prompt(session, team_id, prompt_id, body.version)
        prompt.production_version = body.version
        session.add(
            PromptPromotion(prompt_id=prompt_id, version=body.version, previous_version=previous)
        )
        await session.flush()
    return prompt


def check_case(data: dict) -> int:
    pending = [(data, 0)]
    nodes = 0
    while pending:
        value, depth = pending.pop()
        nodes += 1
        if nodes > 512 or depth > 8:
            raise ApiError(
                400, "invalid_dataset", "An evaluation case exceeds the nesting or node limits."
            )
        if isinstance(value, dict):
            for key, item in value.items():
                text_size(key)
                pending.append((item, depth + 1))
        elif isinstance(value, list):
            pending.extend((item, depth + 1) for item in value)
        elif isinstance(value, str):
            text_size(value)
        elif type(value) is int and not -(2**63) <= value < 2**63:
            raise ApiError(400, "invalid_dataset", "Evaluation integers must fit in 64 bits.")
        elif isinstance(value, float) and not math.isfinite(value):
            raise ApiError(400, "invalid_dataset", "Evaluation numbers must be finite.")
    size = text_size(json.dumps(data, ensure_ascii=False, separators=(",", ":")))
    if size > 16_384:
        raise ApiError(400, "invalid_dataset", "An evaluation case exceeds 16 KiB.")
    Inspection().walk(data, structural=True)
    return size


async def create_snapshot(
    session: AsyncSession, team_id: UUID, dataset_id: UUID, body: SnapshotCreate
) -> DatasetSnapshot:
    cases = [case.model_dump(mode="json") for case in body.cases]
    if len({case["identifier"] for case in cases}) != len(cases):
        raise ApiError(400, "invalid_dataset", "Case identifiers must be unique within a snapshot.")
    if sum(check_case(case) for case in cases) > 262_144:
        raise ApiError(400, "invalid_dataset", "The evaluation snapshot exceeds 256 KiB.")
    await get_resource(session, EvaluationDataset, team_id, dataset_id, lock=True)
    version = await session.scalar(
        select(func.coalesce(func.max(DatasetSnapshot.version), 0)).where(
            DatasetSnapshot.dataset_id == dataset_id
        )
    )
    snapshot = DatasetSnapshot(dataset_id=dataset_id, version=version + 1, case_count=len(cases))
    session.add(snapshot)
    await session.flush()
    session.add_all(
        DatasetCase(
            snapshot_id=snapshot.id, identifier=case["identifier"], position=index, data=case
        )
        for index, case in enumerate(cases)
    )
    return snapshot


async def get_snapshot(
    session: AsyncSession, team_id: UUID, dataset_id: UUID, version: int
) -> DatasetSnapshot:
    result = await session.scalar(
        select(DatasetSnapshot)
        .join(EvaluationDataset)
        .where(
            EvaluationDataset.team_id == team_id,
            DatasetSnapshot.dataset_id == dataset_id,
            DatasetSnapshot.version == version,
        )
    )
    if result is None:
        raise ApiError(404, "snapshot_not_found", "Dataset snapshot not found.")
    return result
