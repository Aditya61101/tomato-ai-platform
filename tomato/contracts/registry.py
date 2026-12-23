from datetime import datetime
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    FiniteFloat,
    JsonValue,
    StrictBool,
    StringConstraints,
    model_validator,
)

from tomato.contracts.chat import CompletionOptions, ModelName
from tomato.contracts.teams import Input, Name

Identifier = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_-]{0,63}$")]
VariableName = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z_][a-zA-Z0-9_]{0,31}$")]
VersionNumber = Annotated[int, Field(strict=True, ge=1, le=2_147_483_647)]
MAX_VARIABLE_BYTES = 4096


def bounded_scalar(value):
    if isinstance(value, str):
        try:
            size = len(value.encode())
        except UnicodeError:
            raise ValueError("A variable must be valid UTF-8.") from None
        if size > MAX_VARIABLE_BYTES or "\x00" in value:
            raise ValueError("A string variable exceeds the allowed size or contains a null.")
    if type(value) is int and not -(2**63) <= value < 2**63:
        raise ValueError("An integer variable must fit in 64 bits.")
    return value


Scalar = Annotated[
    Annotated[str, StringConstraints(max_length=MAX_VARIABLE_BYTES)]
    | StrictBool
    | Annotated[int, Field(strict=True)]
    | Annotated[FiniteFloat, Field(strict=True)],
    BeforeValidator(bounded_scalar),
]
Variables = Annotated[dict[VariableName, Scalar], Field(max_length=32)]
Description = Annotated[str, StringConstraints(max_length=2000)]


class RegistryCreate(Input):
    identifier: Identifier
    name: Name
    description: Description | None = None


class RegistryView(RegistryCreate):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    team_id: UUID
    created_at: datetime


class PromptView(RegistryView):
    production_version: VersionNumber | None


class TemplateMessage(Input):
    role: Literal["system", "user"]
    content: Annotated[str, StringConstraints(min_length=1, max_length=8192)]


class VariableDefinition(Input):
    name: VariableName
    type: Literal["string", "integer", "number", "boolean"]
    required: StrictBool = True
    default: Scalar | None = None

    @model_validator(mode="after")
    def validate_default(self) -> Self:
        if self.required == (self.default is not None):
            raise ValueError("Optional variables need a default. Required variables omit it.")
        return self


class PromptVersionCreate(Input):
    messages: Annotated[list[TemplateMessage], Field(min_length=1, max_length=8)]
    variables: Annotated[list[VariableDefinition], Field(max_length=32)] = Field(
        default_factory=list
    )
    description: Description | None = None


class PromptVersionView(PromptVersionCreate):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    prompt_id: UUID
    version: VersionNumber
    created_at: datetime


class PreviewRequest(Input):
    version: VersionNumber | Literal["production"] = "production"
    variables: Variables = Field(default_factory=dict)


class PreviewView(BaseModel):
    version: VersionNumber
    messages: list[TemplateMessage]


class PromoteRequest(Input):
    version: VersionNumber
    expected_current_version: VersionNumber | None = None


class PromotionView(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    version: VersionNumber
    previous_version: VersionNumber | None
    created_at: datetime


class PromptRun(CompletionOptions):
    model: ModelName = "auto"
    version: VersionNumber | Literal["production"] = "production"
    variables: Variables = Field(default_factory=dict)


class FieldPathConfig(Input):
    path: Annotated[
        list[
            Annotated[str, StringConstraints(pattern=r"^[a-zA-Z_][a-zA-Z0-9_-]{0,63}$")]
            | Annotated[int, Field(strict=True, ge=0, le=199)]
        ],
        Field(min_length=1, max_length=8),
    ]


class EvaluationCase(Input):
    identifier: Identifier
    variables: Variables
    expected: JsonValue
    evaluator_type: Literal["exact_match", "normalized_exact_match", "json_field_equals"]
    evaluator_config: FieldPathConfig | None = None

    @model_validator(mode="after")
    def validate_evaluator(self) -> Self:
        if self.evaluator_type == "json_field_equals":
            if self.evaluator_config is None:
                raise ValueError("JSON field equality requires a field path.")
        elif self.evaluator_config is not None or not isinstance(self.expected, str):
            raise ValueError("Exact-match evaluators require a string and omit configuration.")
        return self


class SnapshotCreate(Input):
    cases: Annotated[list[EvaluationCase], Field(min_length=1, max_length=200)]


class SnapshotView(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    dataset_id: UUID
    version: VersionNumber
    case_count: int
    created_at: datetime


class Page[T](BaseModel):
    items: list[T]
    next_offset: int | None
