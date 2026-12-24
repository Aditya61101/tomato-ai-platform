from typing import Annotated, Literal

from pydantic import Field, HttpUrl, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError


class DatabaseSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_ignore_empty=True, extra="ignore", hide_input_in_errors=True
    )

    database_url: SecretStr

    @field_validator("database_url")
    @classmethod
    def validate_database_url(cls, value: SecretStr) -> SecretStr:
        try:
            parsed = make_url(value.get_secret_value())
        except ArgumentError:
            raise ValueError("Provide a PostgreSQL asyncpg URL.") from None
        if parsed.drivername != "postgresql+asyncpg" or not parsed.database:
            raise ValueError("Provide a PostgreSQL asyncpg URL with a database name.")
        return value


def validate_secret(value: SecretStr) -> SecretStr:
    raw = value.get_secret_value()
    if not raw.isascii() or len(raw) < 32 or any(not 33 <= ord(char) <= 126 for char in raw):
        raise ValueError("Use a generated secret of at least 32 visible ASCII characters.")
    return value


class InfrastructureSettings(DatabaseSettings):
    redis_url: SecretStr
    accounting_timeout_seconds: float = Field(default=3, gt=0, le=30)
    trace_queue_capacity: int = Field(default=1024, ge=1, le=32768)
    trace_stream_maxlen: int = Field(default=10000, ge=100, le=1_000_000)
    trace_max_deliveries: int = Field(default=5, ge=1, le=50)
    trace_claim_idle_seconds: float = Field(default=30, ge=1, le=600)
    reconciliation_interval_seconds: float = Field(default=15, gt=0, le=3600)

    @field_validator("redis_url")
    @classmethod
    def validate_redis_url(cls, value: SecretStr) -> SecretStr:
        from urllib.parse import urlsplit

        try:
            parsed = urlsplit(value.get_secret_value())
            if parsed.scheme in {"redis", "rediss"} and parsed.hostname:
                _ = parsed.port
                return value
        except ValueError:
            pass
        raise ValueError("Provide a redis:// or rediss:// URL.")


class EvaluationSettings(InfrastructureSettings):
    evaluation_token: SecretStr | None = None
    evaluation_gateway_url: HttpUrl = HttpUrl("http://127.0.0.1:8000")
    evaluation_concurrency: int = Field(default=2, ge=1, le=8)
    evaluation_provider_rpm: dict[
        Literal["azure_openai", "gemini", "openai"],
        Annotated[int, Field(strict=True, ge=1, le=6000)],
    ] = Field(default_factory=dict)
    evaluation_poll_seconds: float = Field(default=1, ge=0.1, le=2)
    evaluation_recovery_seconds: int = Field(default=5, ge=1, le=60)
    evaluation_claim_idle_seconds: int = Field(default=120, ge=1, le=900)
    evaluation_request_seconds: int = Field(default=90, ge=1, le=660)
    evaluation_max_cases: int = Field(default=50, ge=2, le=200)
    evaluation_max_cells: int = Field(default=128, ge=8, le=512)
    evaluation_max_output_tokens: int = Field(default=256, ge=1, le=1024)

    @field_validator("evaluation_token")
    @classmethod
    def validate_evaluation_token(cls, value: SecretStr | None) -> SecretStr | None:
        return validate_secret(value) if value else None

    @field_validator("evaluation_gateway_url")
    @classmethod
    def validate_gateway_url(cls, value: HttpUrl) -> HttpUrl:
        if (
            value.username
            or value.password
            or value.query
            or value.fragment
            or value.path not in ("", "/")
        ):
            raise ValueError("Use a clean gateway origin.")
        return value


class ServiceSettings(EvaluationSettings):
    api_key_pepper: SecretStr

    @field_validator("api_key_pepper")
    @classmethod
    def validate_pepper(cls, value: SecretStr) -> SecretStr:
        return validate_secret(value)
