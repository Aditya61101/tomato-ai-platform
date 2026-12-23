from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from tomato.contracts.registry import Identifier, VersionNumber
from tomato.contracts.teams import Input

Alias = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9_.-]{0,99}$")]
IdempotencyKey = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9_-]{1,80}$")]
RunStatus = Literal["queued", "running", "cancelling", "completed", "cancelled"]
CellStatus = Literal[
    "queued", "claimed", "dispatched", "scored", "failed", "indeterminate", "cancelled"
]


class EvaluationCreate(Input):
    key_id: UUID
    prompt_id: UUID
    versions: Annotated[list[VersionNumber], Field(min_length=2, max_length=4)]
    snapshot_id: UUID
    models: Annotated[list[Alias], Field(min_length=2, max_length=4)]
    case_ids: Annotated[list[Identifier], Field(min_length=1, max_length=200)] | None = None
    max_output_tokens: Annotated[int, Field(strict=True, ge=1, le=1024)] = 128

    @model_validator(mode="after")
    def distinct_inputs(self) -> Self:
        for values in (self.versions, self.models, self.case_ids or []):
            if len(values) != len(set(values)):
                raise ValueError("The selection contains duplicates.")
            values.sort()
        return self


class PinnedModel(Input):
    provider: Literal["azure_openai", "gemini", "openai"]
    deployment: str
    fingerprint: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
    max_output_tokens: int | None


class ClaimRequest(Input):
    lease_id: UUID


class RunView(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    team_id: UUID
    prompt_id: UUID
    snapshot_id: UUID
    status: RunStatus
    spec: EvaluationCreate
    deployments: dict[str, PinnedModel]
    scoring_strategy: str
    created_at: datetime
    started_at: datetime | None
    completed_at: datetime | None
    progress: dict[str, int]


class AccountingView(BaseModel):
    attempts: int = 0
    confirmed_attempts: int = 0
    unconfirmed_attempts: int = 0
    outstanding_attempts: int = 0
    unpriced_confirmed_attempts: int = 0
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    total_tokens: int | None = None
    confirmed_inr: Decimal | None = None
    average_confirmed_inr: Decimal | None = None


class CellView(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    case_identifier: str
    prompt_version_id: UUID
    prompt_version: int
    model: str
    status: CellStatus
    request_id: str
    correct: bool | None
    score_reason: str | None = None
    failure: str | None
    latency_ms: float | None
    started_at: datetime | None
    completed_at: datetime | None
    execution: PinnedModel | None
    accounting: AccountingView


class ComparisonView(AccountingView):
    prompt_version: int
    model: str
    expected: int
    completed: int
    correct: int
    incorrect: int
    failed: int
    indeterminate: int
    cancelled: int
    end_to_end_accuracy: float
    successful_response_accuracy: float | None
    execution_success_rate: float
    mean_latency_ms: float | None
    p50_latency_ms: float | None
    p95_latency_ms: float | None
