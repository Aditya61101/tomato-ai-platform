from decimal import Decimal

import pytest
from pydantic import ValidationError

from tests.conftest import PROVIDER_CONFIG, ROUTES, SERVICE_CONFIG
from tomato.config import EvaluationSettings
from tomato.control.app import ControlSettings
from tomato.gateway.providers.config import GatewaySettings


def test_legacy_azure_settings_resolve_canonical_v1(monkeypatch):
    monkeypatch.setenv("AZURE_OPENAI_API_KEY", "legacy-test-key")
    monkeypatch.setenv("AZURE_OPENAI_ENDPOINT", "https://resource.openai.azure.com/")
    monkeypatch.setenv("AZURE_OPENAI_CHAT_API_KEY", "")
    monkeypatch.setenv("AZURE_OPENAI_CHAT_BASE_URL", "")
    settings = GatewaySettings(
        _env_file=None,
        **SERVICE_CONFIG,
        provider_routes=[ROUTES[2] | {"enabled": True}],
    )
    assert settings.azure_openai_chat_api_key.get_secret_value() == "legacy-test-key"
    assert (
        str(settings.azure_openai_chat_base_url) == "https://resource.openai.azure.com/openai/v1/"
    )


def test_defaults(monkeypatch):
    monkeypatch.delenv("CACHE_SIMILARITY_THRESHOLD", raising=False)
    settings = GatewaySettings(_env_file=None, **SERVICE_CONFIG)
    assert settings.enable_eval_hooks is False
    assert settings.provider_routes == []
    assert isinstance(settings.usd_to_inr, Decimal)
    assert settings.cache_similarity_threshold == 0.80
    monkeypatch.setenv("CACHE_SIMILARITY_THRESHOLD", "0.95")
    assert GatewaySettings(_env_file=None, **SERVICE_CONFIG).cache_similarity_threshold == 0.95


def test_evaluation_pacing_configuration(monkeypatch):
    monkeypatch.delenv("EVALUATION_PROVIDER_RPM", raising=False)
    assert EvaluationSettings(_env_file=None, **SERVICE_CONFIG).evaluation_provider_rpm == {}
    monkeypatch.setenv("EVALUATION_PROVIDER_RPM", '{"gemini":10,"azure_openai":22}')
    settings = EvaluationSettings(_env_file=None, **SERVICE_CONFIG)
    assert settings.evaluation_provider_rpm == {"gemini": 10, "azure_openai": 22}
    for invalid in (
        {"gemini": 0},
        {"openai": 6001},
        {"gemini": True},
        {"Gemini": 10},
        {"gemini": "10"},
    ):
        with pytest.raises(ValidationError):
            EvaluationSettings(_env_file=None, evaluation_provider_rpm=invalid, **SERVICE_CONFIG)


def test_embedding_timeout_defaults_and_environment_overrides(monkeypatch):
    for name in (
        "EMBEDDING_CONNECT_TIMEOUT_SECONDS",
        "EMBEDDING_READ_TIMEOUT_SECONDS",
        "EMBEDDING_DEADLINE_SECONDS",
    ):
        monkeypatch.delenv(name, raising=False)
    settings = GatewaySettings(_env_file=None, **SERVICE_CONFIG)
    assert settings.embedding_connect_timeout_seconds == 5
    assert settings.embedding_read_timeout_seconds == 5
    assert settings.embedding_deadline_seconds == 8

    monkeypatch.setenv("EMBEDDING_CONNECT_TIMEOUT_SECONDS", "6")
    monkeypatch.setenv("EMBEDDING_READ_TIMEOUT_SECONDS", "7")
    monkeypatch.setenv("EMBEDDING_DEADLINE_SECONDS", "4")
    settings = GatewaySettings(_env_file=None, **SERVICE_CONFIG)
    assert settings.embedding_connect_timeout_seconds == 6
    assert settings.embedding_read_timeout_seconds == 7
    assert settings.embedding_deadline_seconds == 4


@pytest.mark.parametrize(
    "overrides",
    [
        {"database_url": "sqlite:///temp.db"},
        {"redis_url": "invalid://redis"},
        {"redis_url": "redis://127.0.0.1:no"},
        {"api_key_pepper": "too-short"},
        {"api_key_pepper": " " * 32},
        {"usd_to_inr": "NaN"},
        {"usd_to_inr": "0"},
        {"eval_provisioning_enabled": "maybe"},
        {"eval_provisioning_ip_rpm": -1},
        {"eval_provisioning_global_rpm": 10_001},
        {"eval_provisioning_max_teams": -1},
        {"eval_aggregate_budget_inr": "-0.01"},
        {"eval_aggregate_budget_inr": "NaN"},
        {"provider_read_timeout_seconds": 0},
        {"embedding_connect_timeout_seconds": 0},
        {"embedding_connect_timeout_seconds": 31},
        {"embedding_read_timeout_seconds": 0},
        {"embedding_read_timeout_seconds": 61},
        {"embedding_deadline_seconds": 0},
        {"embedding_deadline_seconds": 91},
        {"provider_routes": [ROUTES[0], ROUTES[0]]},
        {"provider_routes": [ROUTES[0] | {"alias": "auto"}]},
        {"provider_routes": [ROUTES[0] | {"provider": "fake"}]},
        {"provider_routes": [ROUTES[0] | {"input_per_million": "-1"}]},
        {"openai_chat_api_key": None},
        {"openai_chat_base_url": "http://api.openai.com/v1/"},
        {"openai_chat_base_url": "https://api.openai.com/v1/?x=y"},
    ],
)
def test_invalid_settings(overrides):
    config = SERVICE_CONFIG | PROVIDER_CONFIG | overrides
    with pytest.raises(ValidationError) as exc:
        GatewaySettings(_env_file=None, **config)
    assert PROVIDER_CONFIG["openai_chat_api_key"] not in str(exc.value)


def test_admin_secret_is_independent():
    with pytest.raises(ValidationError, match="separate admin"):
        ControlSettings(
            _env_file=None, **SERVICE_CONFIG, admin_token=SERVICE_CONFIG["api_key_pepper"]
        )
