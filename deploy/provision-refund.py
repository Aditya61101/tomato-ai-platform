"""Create a dedicated service team through the private control-plane listener."""

import os
import sys
from decimal import Decimal, InvalidOperation

import httpx

TEAM_NAME = "Production refund demo"
KEY_NAME = "Production refund service"


def provision(inr: Decimal, tokens: int, rpm: int) -> str:
    if not inr.is_finite() or inr < 0 or tokens < 0 or rpm <= 0:
        raise ValueError
    with httpx.Client(
        base_url="http://127.0.0.1:8000",
        headers={"Authorization": f"Bearer {os.environ['ADMIN_TOKEN']}"},
        timeout=10,
        trust_env=False,
    ) as client:
        teams = client.get("/admin/teams").raise_for_status().json()
        matches = [team for team in teams if team["name"] == TEAM_NAME]
        if len(matches) > 1:
            raise ValueError
        if matches:
            team = matches[0]
            if (
                not team["active"]
                or team["budget_inr"] is None
                or Decimal(team["budget_inr"]) != inr
                or team["budget_tokens"] != tokens
            ):
                raise ValueError
        else:
            team = (
                client.post(
                    "/admin/teams",
                    json={"name": TEAM_NAME, "budget_inr": str(inr), "budget_tokens": tokens},
                )
                .raise_for_status()
                .json()
            )
        path = f"/admin/teams/{team['id']}/keys"
        keys = client.get(path).raise_for_status().json()
        for key in keys:
            if key["name"] == KEY_NAME and key["active"]:
                # A prior bootstrap may have stopped before saving the one-time key.
                client.patch(f"{path}/{key['id']}", json={"active": False}).raise_for_status()
        return (
            client.post(path, json={"name": KEY_NAME, "rpm": rpm})
            .raise_for_status()
            .json()["api_key"]
        )


if __name__ == "__main__":
    if sys.stdout.isatty():
        sys.exit("Use release.sh to capture and store the one-time service key.")
    if sys.argv[4:] == ["copilot"]:
        TEAM_NAME = "Production Platform Copilot"
        KEY_NAME = "Production Copilot service"
    elif sys.argv[4:]:
        sys.exit("Unknown provisioning target.")
    try:
        key = provision(Decimal(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3]))
        sys.stdout.write(key + "\n")
    except (httpx.HTTPError, InvalidOperation, ValueError, KeyError, IndexError):
        sys.exit("Private service provisioning failed. Check the dedicated team and its budgets.")
