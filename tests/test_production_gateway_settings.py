import pytest

from deploy.check_gateway_settings import main

PROTECTION_SETTINGS = {
    "EVAL_PROVISIONING_IP_RPM": "12",
    "EVAL_PROVISIONING_GLOBAL_RPM": "60",
    "EVAL_PROVISIONING_MAX_TEAMS": "250",
    "EVAL_AGGREGATE_BUDGET_INR": "100",
}


@pytest.fixture
def production_environment(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    for name, value in {
        "DATABASE_URL": "postgresql+asyncpg://tomato:fake@db:5432/tomato",
        "REDIS_URL": "redis://redis:6379/0",
        "API_KEY_PEPPER": "x" * 48,
        "PROVIDER_ROUTES": "[]",
        "ENABLE_EVAL_HOOKS": "true",
        "EVAL_PROVISIONING_ENABLED": "true",
    }.items():
        monkeypatch.setenv(name, value)
    for name, value in PROTECTION_SETTINGS.items():
        monkeypatch.setenv(name, value)


@pytest.mark.parametrize("name", list(PROTECTION_SETTINGS))
def test_production_rejects_missing_public_protection(production_environment, monkeypatch, name):
    monkeypatch.delenv(name)
    with pytest.raises(SystemExit, match=name):
        main()


@pytest.mark.parametrize("name", list(PROTECTION_SETTINGS)[:3])
def test_production_rejects_disabled_public_limits(production_environment, monkeypatch, name):
    monkeypatch.setenv(name, "0")
    with pytest.raises(SystemExit, match=name):
        main()


@pytest.mark.parametrize("value", ["NaN", "Infinity", "-1", ""])
def test_production_rejects_invalid_aggregate_cap(production_environment, monkeypatch, value):
    monkeypatch.setenv("EVAL_AGGREGATE_BUDGET_INR", value)
    with pytest.raises(SystemExit, match="production"):
        main()


def test_production_accepts_explicit_zero_aggregate_cap(production_environment, monkeypatch):
    monkeypatch.setenv("EVAL_AGGREGATE_BUDGET_INR", "0")
    main()


def test_production_validates_provider_limits_without_echoing_values(
    production_environment, monkeypatch
):
    monkeypatch.setenv("PROVIDER_RATE_LIMITS", '{"gemini":{"rpm":8}}')
    main()
    for invalid in ('{"gemini":', '{"gemini":{"rpm":true}}'):
        monkeypatch.setenv("PROVIDER_RATE_LIMITS", invalid)
        with pytest.raises(SystemExit, match="^Gateway settings are invalid\\."):
            main()


@pytest.mark.parametrize("hooks", ["true", "false"])
def test_paused_provisioning_still_requires_evaluator_cap(
    production_environment, monkeypatch, hooks
):
    monkeypatch.setenv("ENABLE_EVAL_HOOKS", hooks)
    monkeypatch.setenv("EVAL_PROVISIONING_ENABLED", "false")
    for name in list(PROTECTION_SETTINGS)[:3]:
        monkeypatch.delenv(name)
    main()
    monkeypatch.delenv("EVAL_AGGREGATE_BUDGET_INR")
    with pytest.raises(SystemExit, match="EVAL_AGGREGATE_BUDGET_INR"):
        main()
