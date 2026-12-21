from decimal import Decimal
from typing import Annotated, Literal, Self

from pydantic import Field, HttpUrl, SecretStr, StringConstraints, model_validator

from tomato.config import ServiceSettings
from tomato.contracts.chat import ModelName
from tomato.contracts.teams import Input

ProviderName = Literal["azure_openai", "openai", "gemini"]
Money = Annotated[Decimal, Field(ge=0, max_digits=18, decimal_places=8)]


class RouteConfig(Input):
    provider: ProviderName
    alias: Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9_.-]{0,99}$")]
    upstream_model: ModelName
    enabled: bool = True
    priority: Annotated[int, Field(strict=True, ge=0)] = 100
    supports_streaming: bool = True
    supports_tools: bool = True
    supports_stream_usage: bool = True
    supports_temperature: bool = True
    response_formats: frozenset[Literal["text", "json_object", "json_schema"]] = frozenset({"text"})
    token_limit_parameter: Literal["max_tokens", "max_completion_tokens"] | None = None
    price_currency: Literal["USD", "INR"]
    input_per_million: Money
    output_per_million: Money

    @model_validator(mode="after")
    def validate_route(self) -> Self:
        if self.alias == "auto":
            raise ValueError("The auto alias is reserved for default routing.")
        if self.provider == "gemini" and self.token_limit_parameter == "max_completion_tokens":
            raise ValueError("Gemini routes use max_tokens.")
        return self


class GatewaySettings(ServiceSettings):
    enable_eval_hooks: bool = False
    provider_routes: list[RouteConfig] = Field(default_factory=list)
    usd_to_inr: Decimal = Field(default=Decimal("85.00"), gt=0, max_digits=12, decimal_places=6)
    provider_connect_timeout_seconds: float = Field(default=5, gt=0, le=60)
    provider_read_timeout_seconds: float = Field(default=20, gt=0, le=120)
    provider_deadline_seconds: float = Field(default=60, gt=0, le=600)

    openai_chat_api_key: SecretStr | None = None
    openai_chat_base_url: HttpUrl = HttpUrl("https://api.openai.com/v1/")
    azure_openai_chat_api_key: SecretStr | None = None
    azure_openai_chat_base_url: HttpUrl | None = None
    gemini_chat_api_key: SecretStr | None = None
    gemini_chat_base_url: HttpUrl = HttpUrl(
        "https://generativelanguage.googleapis.com/v1beta/openai/"
    )

    @model_validator(mode="after")
    def validate_routes(self) -> Self:
        aliases = [route.alias for route in self.provider_routes]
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
