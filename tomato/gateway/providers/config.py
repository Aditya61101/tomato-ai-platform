from decimal import Decimal
from typing import Annotated, Literal, Self

from pydantic import (
    AliasChoices,
    Field,
    HttpUrl,
    SecretStr,
    StringConstraints,
    field_validator,
    model_validator,
)

from tomato.config import ServiceSettings
from tomato.contracts.chat import ModelName
from tomato.contracts.teams import BudgetINR, Input

ProviderName = Literal["azure_openai", "openai", "gemini"]
Money = Annotated[Decimal, Field(ge=0, max_digits=18, decimal_places=8)]
TokenParameter = Literal["max_tokens", "max_completion_tokens"]


class ProviderRateLimit(Input):
    rpm: Annotated[int, Field(strict=True, ge=1, le=10_000)]
    tpm: Annotated[int, Field(strict=True, ge=1, le=1_000_000_000)] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    token_mode: Literal["input_only", "input_and_max_output"] = "input_and_max_output"

    @field_validator("tpm", mode="before")
    @classmethod
    def validate_tpm(cls, value: object) -> object:
        if value is None:
            raise ValueError("Omit TPM to configure RPM-only admission.")
        return value


class RouteConfig(Input):
    provider: ProviderName
    alias: Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9_.-]{0,99}$")]
    upstream_model: ModelName
    enabled: bool = True
    priority: Annotated[int, Field(strict=True, ge=0)] = 100
    supports_streaming: bool = True
    supports_tools: bool = True
    supports_tool_results: bool = True
    supports_required_tool_choice: bool = True
    supports_named_tool_choice: bool = True
    supports_stream_usage: bool = True
    supports_temperature: bool = True
    response_formats: frozenset[Literal["text", "json_object", "json_schema"]] = frozenset({"text"})
    token_limit_parameter: TokenParameter | None = None
    interchangeable_token_limits: bool = True
    max_output_tokens: int | None = Field(default=None, gt=0)
    price_currency: Literal["USD", "INR"] = "USD"
    input_per_million: Money | None = None
    output_per_million: Money | None = None
    baseline_latency_ms: float | None = Field(default=None, gt=0, le=600_000)
    baseline_first_token_ms: float | None = Field(default=None, gt=0, le=600_000)
    quality_score: float | None = Field(default=None, ge=0, le=100)

    @model_validator(mode="after")
    def validate_route(self) -> Self:
        if self.alias == "auto":
            raise ValueError("The auto alias is reserved for default routing.")
        if self.provider == "gemini" and self.token_limit_parameter == "max_completion_tokens":
            raise ValueError("Gemini routes use max_tokens.")
        return self


class GatewaySettings(ServiceSettings):
    enable_eval_hooks: bool = False
    eval_provisioning_enabled: bool = True
    eval_provisioning_ip_rpm: int = Field(default=0, ge=0, le=10_000)
    eval_provisioning_global_rpm: int = Field(default=0, ge=0, le=10_000)
    eval_provisioning_max_teams: int = Field(default=0, ge=0, le=100_000)
    eval_aggregate_budget_inr: BudgetINR | None = None
    provider_routes: list[RouteConfig] = Field(default_factory=list)
    provider_rate_limits: dict[ProviderName, ProviderRateLimit] = Field(default_factory=dict)
    provider_quota_redis_timeout_seconds: float = Field(default=0.25, gt=0, le=2)
    usd_to_inr: Decimal = Field(default=Decimal("85.00"), gt=0, max_digits=12, decimal_places=6)
    provider_connect_timeout_seconds: float = Field(default=5, gt=0, le=60)
    provider_read_timeout_seconds: float = Field(default=20, gt=0, le=120)
    provider_deadline_seconds: float = Field(default=60, gt=0, le=600)
    provider_max_connections: int = Field(default=100, ge=1, le=512)
    provider_max_keepalive_connections: int = Field(default=60, ge=0, le=512)
    provider_keepalive_expiry_seconds: float = Field(default=4, gt=0, le=120)
    provider_stream_drain_seconds: float = Field(default=0.05, ge=0, le=0.25)
    gateway_deadline_seconds: float = Field(default=75, gt=0, le=600)
    max_provider_attempts: int = Field(default=2, ge=1, le=10)
    max_total_attempts: int = Field(default=4, ge=1, le=20)
    retry_initial_seconds: float = Field(default=0.2, ge=0, le=30)
    retry_max_seconds: float = Field(default=2, ge=0, le=60)
    breaker_failure_threshold: int = Field(default=3, ge=1, le=100)
    breaker_cooldown_seconds: float = Field(default=30, gt=0, le=3600)
    breaker_probe_lease_seconds: float = Field(default=65, gt=0, le=600)
    stream_precommit_seconds: float = Field(default=15, gt=0, le=120)
    stream_precommit_events: int = Field(default=64, ge=1, le=1024)
    stream_precommit_bytes: int = Field(default=262144, ge=1024, le=4_194_304)
    unrequested_output_estimate: int = Field(default=512, ge=1, le=100_000)
    default_output_tokens: int = Field(default=512, ge=1, le=100_000)
    semantic_cache_enabled: bool = False
    cache_similarity_threshold: float = Field(default=0.80, gt=0, le=1)
    cache_ttl_seconds: int = Field(default=3600, ge=1, le=86_400)
    cache_max_entry_bytes: int = Field(default=8192, ge=256, le=65_536)
    cache_max_entries_per_team: int = Field(default=512, ge=1, le=2000)
    cache_database_timeout_seconds: float = Field(default=0.2, gt=0, le=2)
    cache_max_embedding_input_bytes: int = Field(default=1024, ge=32, le=8192)
    azure_openai_embedding_deployment_name: ModelName | None = None
    azure_openai_embedding_dimensions: int = Field(default=1536, ge=1, le=3072)
    embedding_connect_timeout_seconds: float = Field(default=5, gt=0, le=30)
    embedding_read_timeout_seconds: float = Field(default=5, gt=0, le=60)
    embedding_deadline_seconds: float = Field(default=8, gt=0, le=90)
    embedding_input_per_million: Money | None = None
    embedding_price_currency: Literal["USD", "INR"] = "USD"

    openai_chat_api_key: SecretStr | None = None
    openai_chat_base_url: HttpUrl = HttpUrl("https://api.openai.com/v1/")
    azure_openai_chat_api_key: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices("azure_openai_chat_api_key", "azure_openai_api_key"),
    )
    azure_openai_chat_base_url: HttpUrl | None = None
    azure_openai_endpoint: HttpUrl | None = None
    gemini_chat_api_key: SecretStr | None = None
    gemini_chat_base_url: HttpUrl = HttpUrl(
        "https://generativelanguage.googleapis.com/v1beta/openai/"
    )

    @model_validator(mode="after")
    def validate_routes(self) -> Self:
        if self.provider_max_keepalive_connections > self.provider_max_connections:
            raise ValueError("Idle provider connections must fit within the connection pool.")
        if self.retry_initial_seconds > self.retry_max_seconds:
            raise ValueError("The initial retry delay must fit within the backoff limit.")
        if self.azure_openai_chat_base_url is None and self.azure_openai_endpoint is not None:
            endpoint = self.azure_openai_endpoint
            if (
                endpoint.scheme != "https"
                or endpoint.username
                or endpoint.password
                or endpoint.query
                or endpoint.fragment
                or (endpoint.path or "").rstrip("/") not in ("", "/openai/v1")
            ):
                raise ValueError("Configure a clean HTTPS Azure resource endpoint.")
            self.azure_openai_chat_base_url = HttpUrl(
                str(endpoint).rstrip("/").removesuffix("/openai/v1") + "/openai/v1/"
            )
        aliases = [route.alias for route in self.provider_routes]
        if self.semantic_cache_enabled:
            endpoint = self.azure_openai_chat_base_url
            if (
                not self.azure_openai_embedding_deployment_name
                or self.azure_openai_chat_api_key is None
                or not self.azure_openai_chat_api_key.get_secret_value().strip()
                or endpoint is None
                or endpoint.scheme != "https"
                or endpoint.username
                or endpoint.password
                or endpoint.query
                or endpoint.fragment
                or not (endpoint.path or "").rstrip("/").endswith("/openai/v1")
            ):
                raise ValueError(
                    "Semantic cache needs Azure v1 credentials and an embedding deployment."
                )
        if len(aliases) != len(set(aliases)):
            raise ValueError("Gateway model aliases must be unique.")
        for provider in {route.provider for route in self.provider_routes if route.enabled}:
            credential = getattr(self, f"{provider}_chat_api_key")
            endpoint = getattr(self, f"{provider}_chat_base_url")
            if credential is None or not credential.get_secret_value().strip():
                raise ValueError(f"Missing chat credentials for enabled provider {provider}.")
            if (
                endpoint is None
                or endpoint.scheme != "https"
                or (endpoint.username or endpoint.password or endpoint.query or endpoint.fragment)
            ):
                raise ValueError(f"Configure an HTTPS chat base URL for {provider}.")
        return self
