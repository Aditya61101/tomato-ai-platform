from datetime import UTC, datetime
from decimal import Decimal, localcontext
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints, model_validator

from tomato.contracts.teams import Policy
from tomato.gateway.providers.config import ProviderName

Alias = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9_.-]{0,99}$")]
Code = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,63}$")]
Count = Annotated[int, Field(ge=0, le=2**63 - 1)]
Millis = Annotated[float, Field(ge=0, le=86_400_000)]
Amount = Annotated[Decimal, Field(ge=0, max_digits=50, decimal_places=20)]


class Event(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class AttemptEvent(Event):
    attempt: int = Field(ge=1, le=21)
    operation_kind: Literal["generation", "embedding"] = "generation"
    reservation_id: UUID
    provider: ProviderName
    route: Alias
    latency_ms: Millis
    first_meaningful_ms: Millis | None
    outcome: Literal["success", "failure", "neutral", "cancelled"]
    failure: Code | None
    fallback: bool
    usage_state: Literal["outstanding", "unconfirmed", "confirmed", "released"]
    actual_prompt_tokens: Count | None
    actual_completion_tokens: Count | None
    actual_tokens: Count | None
    charge_inr: Amount | None
    held_tokens: Count = 0
    held_inr: Amount | None


class PromptInvocation(Event):
    prompt_id: UUID
    version_id: UUID
    version: int = Field(ge=1, le=2_147_483_647)
    resolution: Literal["production", "explicit"]


class EvaluationInvocation(Event):
    run_id: UUID
    cell_id: UUID
    case_identifier: Alias
    model: Alias
    execution_kind: Literal["evaluation"] = "evaluation"


class ProviderQuotaRejection(Event):
    provider: ProviderName
    route: Alias
    operation: Literal["generation", "repair", "embedding"]
    reason: Literal["rpm", "tpm", "rpm_and_tpm", "too_large", "unavailable"]
    retry_after: int | None = Field(default=None, ge=1, le=60)


MAX_QUOTA_REJECTIONS = 16


class RequestDetails(Event):
    cache_status: Literal["exact", "semantic", "miss", "bypass"] | None = None
    cache_reason: Code | None = None
    lookup_ms: Millis | None = None
    similarity: float | None = Field(default=None, ge=0, le=1)
    cached_provider: ProviderName | None = None
    cached_route: Alias | None = None
    redaction_count: Count = 0
    redactions: dict[Literal["EMAIL", "PHONE", "PAN", "AADHAAR"], Count] = Field(
        default_factory=dict
    )
    guardrail_rejected: bool = False
    schema_status: Literal["valid", "invalid", "refusal", "tool_call", "mixed_tool"] | None = None
    repair: Literal["attempted", "success", "failed", "unavailable"] | None = None
    prompt: PromptInvocation | None = Field(default=None, exclude_if=lambda value: value is None)
    evaluation: EvaluationInvocation | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    provider_quota_rejections: list[ProviderQuotaRejection] = Field(
        default_factory=list, max_length=MAX_QUOTA_REJECTIONS, exclude_if=lambda value: not value
    )


class TraceEvent(Event):
    request_id: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{32}$")]
    occurred_at: AwareDatetime
    team_id: UUID
    key_id: UUID
    provider: ProviderName | None
    route: Alias | None
    policy: Policy
    stream: bool
    http_status: int = Field(ge=100, le=599)
    error_code: Code | None
    latency_ms: Millis
    first_event_ms: Millis | None
    fallback: bool
    cache_hit: bool = False
    details: RequestDetails = Field(default_factory=RequestDetails)
    attempts: list[AttemptEvent] = Field(max_length=21)

    @model_validator(mode="after")
    def attempt_sequence(self) -> Self:
        if [item.attempt for item in self.attempts] != list(range(1, len(self.attempts) + 1)):
            raise ValueError("Trace attempts must be consecutive.")
        return self

    def usage_totals(self) -> dict:
        charges = [a.charge_inr for a in self.attempts if a.charge_inr is not None]
        holds = [a.held_inr for a in self.attempts if a.held_inr is not None]
        actual = [
            a.actual_tokens
            for a in self.attempts
            if a.usage_state == "confirmed" and a.actual_tokens is not None
        ]
        with localcontext() as ctx:
            ctx.prec = 64
            return {
                "confirmed_tokens": sum(actual) if actual else None,
                "confirmed_inr": str(sum(charges)) if charges else None,
                "unconfirmed_tokens": sum(a.held_tokens for a in self.attempts),
                "unconfirmed_inr": str(sum(holds)) if holds else None,
                "unconfirmed_attempts": sum(a.usage_state == "unconfirmed" for a in self.attempts),
                "outstanding_attempts": sum(a.usage_state == "outstanding" for a in self.attempts),
                "unpriced_confirmed_attempts": sum(
                    a.usage_state == "confirmed" and a.charge_inr is None for a in self.attempts
                ),
            }


def utc_now() -> datetime:
    return datetime.now(UTC)
