from pydantic import SecretStr, field_validator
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


class ServiceSettings(DatabaseSettings):
    redis_url: SecretStr
    api_key_pepper: SecretStr

    @field_validator("api_key_pepper")
    @classmethod
    def validate_pepper(cls, value: SecretStr) -> SecretStr:
        return validate_secret(value)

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
