from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints, model_validator

Policy = Literal["cheapest", "fastest", "best_quality"]
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
Rpm = Annotated[int, Field(strict=True, gt=0, le=2_147_483_647)]
BudgetINR = Annotated[Decimal, Field(ge=0, max_digits=18, decimal_places=6)]
BudgetTokens = Annotated[int, Field(strict=True, ge=0, le=2**63 - 1)]
Topics = Annotated[list[Name], Field(max_length=100)]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class TeamCreate(Input):
    name: Name
    default_routing_policy: Policy = "cheapest"
    budget_inr: BudgetINR | None = None
    budget_tokens: BudgetTokens | None = None
    blocked_topics: Topics = Field(default_factory=list)


class TeamPatch(Input):
    name: Name | None = None
    active: bool | None = None
    default_routing_policy: Policy | None = None
    budget_inr: BudgetINR | None = None
    budget_tokens: BudgetTokens | None = None
    blocked_topics: Topics | None = None

    @model_validator(mode="after")
    def validate_nulls(self) -> Self:
        for field in ("name", "active", "default_routing_policy", "blocked_topics"):
            if field in self.model_fields_set and getattr(self, field) is None:
                raise ValueError(f"{field} cannot be null.")
        return self


class TeamView(TeamCreate):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    active: bool
    created_at: datetime
    updated_at: datetime


class KeyCreate(Input):
    name: Name
    rpm: Rpm = 60
    expires_at: AwareDatetime | None = None

    @model_validator(mode="after")
    def validate_expiry(self) -> Self:
        if self.expires_at is not None and self.expires_at <= datetime.now(UTC):
            raise ValueError("Key expiry must be in the future.")
        return self


class KeyPatch(Input):
    active: bool | None = None
    rpm: Rpm | None = None

    @model_validator(mode="after")
    def validate_nulls(self) -> Self:
        if any(getattr(self, field) is None for field in self.model_fields_set):
            raise ValueError("Key updates cannot contain null values.")
        return self


class KeyView(Input):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    team_id: UUID
    name: Name
    prefix: str
    active: bool
    rpm: Rpm
    created_at: datetime
    expires_at: datetime | None


class KeyCreated(KeyView):
    api_key: str


class EvalTeamCreate(Input):
    rpm: Rpm | None = None
    budget_inr: BudgetINR | None = None
    blocked_topics: Topics | None = None


class EvalTeamCreated(Input):
    api_key: str


class EvalProviders(Input):
    providers: list[str]
