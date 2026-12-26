"""Validate the gateway's effective Compose environment for a production release."""

from sys import exit

from pydantic import ValidationError
from pydantic_settings import SettingsError

from tomato.gateway.providers.config import GatewaySettings


def main() -> None:
    try:
        settings = GatewaySettings()
    except (SettingsError, ValidationError):
        exit("Gateway settings are invalid. Review the production environment.")

    # Issued keys can still make paid requests when the public hooks are disabled.
    if settings.eval_aggregate_budget_inr is None:
        exit("Set an explicit production EVAL_AGGREGATE_BUDGET_INR. Zero is allowed.")
    if settings.enable_eval_hooks and settings.eval_provisioning_enabled:
        for name in (
            "eval_provisioning_ip_rpm",
            "eval_provisioning_global_rpm",
            "eval_provisioning_max_teams",
        ):
            if getattr(settings, name) <= 0:
                exit(f"Public evaluator provisioning requires a positive {name.upper()}.")


if __name__ == "__main__":
    main()
