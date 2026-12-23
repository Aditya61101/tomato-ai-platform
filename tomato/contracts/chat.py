from typing import Annotated, Literal, Self

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    StringConstraints,
    model_validator,
)

from tomato.contracts.teams import Input

ModelName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
FunctionName = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,64}$")]
TokenLimit = Annotated[int, Field(strict=True, gt=0, le=2_147_483_647)]


class TextPart(Input):
    type: Literal["text"]
    text: str


class FunctionCall(Input):
    name: FunctionName
    arguments: str


class ToolCall(Input):
    id: str
    type: Literal["function"]
    function: FunctionCall
    # Gemini's OpenAI-compatible API can return opaque function-call metadata for replay.
    extra_content: dict[str, JsonValue] | None = None
    index: Annotated[int, Field(ge=0)] | None = None


class Message(Input):
    role: Literal["system", "developer", "user", "assistant", "tool"]
    content: str | list[TextPart] | None = None
    name: str | None = None
    tool_calls: Annotated[list[ToolCall], Field(min_length=1)] | None = None
    tool_call_id: str | None = None
    refusal: str | None = None
    annotations: list[dict[str, JsonValue]] | None = None

    @model_validator(mode="after")
    def validate_role_fields(self) -> Self:
        if self.role != "assistant" and (
            self.tool_calls is not None or self.refusal is not None or self.annotations is not None
        ):
            raise ValueError("Only assistant messages support tool calls or refusal.")
        if self.content is None and self.tool_calls is None and self.refusal is None:
            raise ValueError("Message content is required.")
        if (self.role == "tool") != bool(self.tool_call_id):
            raise ValueError("A tool call ID is required only for tool messages.")
        return self


class FunctionDefinition(Input):
    name: FunctionName
    description: str | None = None
    parameters: dict[str, JsonValue] | None = None
    strict: bool | None = None


class Tool(Input):
    type: Literal["function"]
    function: FunctionDefinition


class FunctionSelection(Input):
    name: FunctionName


class NamedToolChoice(Input):
    type: Literal["function"]
    function: FunctionSelection


class StreamOptions(Input):
    include_usage: bool = False


class JSONSchema(Input):
    name: FunctionName
    description: str | None = None
    schema_: dict[str, JsonValue] = Field(alias="schema")
    strict: bool | None = None


class SimpleResponseFormat(Input):
    type: Literal["text", "json_object"]


class SchemaResponseFormat(Input):
    type: Literal["json_schema"]
    json_schema: JSONSchema


class CompletionOptions(Input):
    model: ModelName
    stream: bool = False
    temperature: Annotated[float, Field(ge=0, le=2)] | None = None
    max_tokens: TokenLimit | None = None
    max_completion_tokens: TokenLimit | None = None
    tools: Annotated[list[Tool], Field(min_length=1, max_length=128)] | None = None
    tool_choice: Literal["none", "auto", "required"] | NamedToolChoice | None = None
    stream_options: StreamOptions | None = None
    response_format: (
        Annotated[SimpleResponseFormat | SchemaResponseFormat, Field(discriminator="type")] | None
    ) = None

    @model_validator(mode="after")
    def validate_combinations(self) -> Self:
        if self.max_tokens is not None and self.max_completion_tokens is not None:
            raise ValueError("Specify a single token limit.")
        if self.stream_options is not None and not self.stream:
            raise ValueError("Stream options require streaming.")
        if self.tool_choice not in (None, "none") and not self.tools:
            raise ValueError("Tool selection requires tool definitions.")
        names = [tool.function.name for tool in self.tools or []]
        if len(set(names)) != len(names):
            raise ValueError("Tool names must be unique.")
        if isinstance(self.tool_choice, NamedToolChoice):
            if self.tool_choice.function.name not in names:
                raise ValueError("The selected tool must be defined.")
        return self


class ChatRequest(CompletionOptions):
    messages: Annotated[list[Message], Field(min_length=1)]


class Output(BaseModel):
    model_config = ConfigDict(extra="allow", strict=True)


NonNegativeInt = Annotated[int, Field(ge=0)]


class Usage(Output):
    prompt_tokens: NonNegativeInt
    completion_tokens: NonNegativeInt
    total_tokens: NonNegativeInt


ToolId = Annotated[str, Field(min_length=1, max_length=512, pattern=r"^\S+$")]


class UpstreamFunction(Output):
    name: FunctionName
    arguments: str


class UpstreamToolCall(Output):
    id: ToolId
    type: Literal["function"]
    function: UpstreamFunction
    index: NonNegativeInt | None = None
    extra_content: dict[str, JsonValue] | None = None


class UpstreamFunctionFragment(Output):
    name: FunctionName | None = None
    arguments: str | None = None


class UpstreamToolFragment(Output):
    id: ToolId | None = None
    type: Literal["function"] | None = None
    index: NonNegativeInt | None = None
    function: UpstreamFunctionFragment | None = None
    extra_content: dict[str, JsonValue] | None = None

    @model_validator(mode="after")
    def validate_fragment(self) -> Self:
        if (
            self.index is None
            and self.id is None
            and self.function is None
            and self.extra_content is None
        ):
            raise ValueError("Tool delta must identify a tool call or carry a fragment.")
        return self


def validate_tool_call(value: dict[str, JsonValue]) -> dict[str, JsonValue]:
    UpstreamToolCall.model_validate(value)
    return value


def validate_tool_fragment(value: dict[str, JsonValue]) -> dict[str, JsonValue]:
    UpstreamToolFragment.model_validate(value)
    return value


class ChoiceMessage(Output):
    role: Literal["assistant"]
    content: str | None = None
    tool_calls: list[Annotated[dict[str, JsonValue], AfterValidator(validate_tool_call)]] | None = (
        None
    )
    refusal: str | None = None


class Choice(Output):
    index: NonNegativeInt
    message: ChoiceMessage
    finish_reason: Annotated[str, Field(min_length=1)]


class Delta(Output):
    role: Literal["assistant"] | None = None
    content: str | None = None
    tool_calls: (
        list[Annotated[dict[str, JsonValue], AfterValidator(validate_tool_fragment)]] | None
    ) = None
    refusal: str | None = None


class ChunkChoice(Output):
    index: NonNegativeInt
    delta: Delta
    finish_reason: str | None = None


class Completion(Output):
    object: Literal["chat.completion"]
    id: Annotated[str, Field(min_length=1)]
    created: NonNegativeInt
    model: Annotated[str, Field(min_length=1)]
    choices: Annotated[list[Choice], Field(min_length=1)]
    usage: Usage | None = None


class CompletionChunk(Output):
    object: Literal["chat.completion.chunk"]
    id: str
    created: NonNegativeInt
    model: str
    choices: list[ChunkChoice]
    usage: Usage | None = None
