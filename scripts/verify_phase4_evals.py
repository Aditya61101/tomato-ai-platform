"""Run an explicitly authorized Phase 4 evaluation through the local control plane."""

import argparse
import asyncio
import json
from decimal import Decimal, localcontext
from itertools import product
from pathlib import Path
from uuid import UUID, uuid4

import httpx

from scripts.seed_refund_fixtures import list_items, seed
from tomato.control.app import ControlSettings

MODELS = {"primary": "azure_openai", "gemini": "gemini"}
SMOKE_CASES = ["missing-item", "delayed-order"]


async def wait_for_run(client, path, seconds):
    try:
        async with asyncio.timeout(seconds):
            while True:
                run = (await client.get(path)).raise_for_status().json()
                if run["status"] in {"completed", "cancelled"}:
                    return run
                await asyncio.sleep(1)
    except (TimeoutError, asyncio.CancelledError):
        # Quiesce future work when possible. Already dispatched calls use normal settlement.
        try:
            await client.post(f"{path}/cancel")
        except httpx.RequestError:
            pass
        raise


async def wait_for_trace(client, team_id, cell):
    url = f"/admin/traces/{cell['request_id']}"
    while True:
        response = await client.get(url, params={"team_id": team_id})
        if response.status_code == 404:
            await asyncio.sleep(0.25)
            continue
        return response.raise_for_status().json()


async def check_traces(client, team_id, run_id, cells):
    issues = []

    async def inspect(cell):
        trace = await wait_for_trace(client, team_id, cell)
        details = trace["details"]
        evaluation = details.get("evaluation")
        prompt = details.get("prompt")
        expected = (
            trace["request_id"] == cell["request_id"]
            and evaluation is not None
            and evaluation["run_id"] == run_id
            and evaluation["cell_id"] == cell["id"]
            and evaluation["case_identifier"] == cell["case_identifier"]
            and evaluation["model"] == cell["model"]
            and evaluation["execution_kind"] == "evaluation"
            and prompt is not None
            and prompt["version_id"] == cell["prompt_version_id"]
            and prompt["resolution"] == "explicit"
            and details["cache_status"] == "bypass"
            and not trace["cache_hit"]
            and not trace["fallback"]
            and trace["attempts"]
            and all(
                attempt["operation_kind"] == "generation"
                and attempt["provider"] == MODELS[cell["model"]]
                and attempt["route"] == cell["model"]
                for attempt in trace["attempts"]
            )
        )
        if not expected:
            issues.append({"cell_id": cell["id"], "issue": "trace_mismatch"})

    try:
        async with asyncio.timeout(45):
            for start in range(0, len(cells), 8):
                await asyncio.gather(*(inspect(cell) for cell in cells[start : start + 8]))
    except TimeoutError:
        issues.append({"issue": "trace_poll_timeout"})
    return issues


async def verify(client: httpx.AsyncClient, args) -> dict:
    ready = (await client.get("/admin/evaluations/ready")).raise_for_status().json()
    models = ready["models"]
    if any(models.get(alias, {}).get("provider") != provider for alias, provider in MODELS.items()):
        raise ValueError("Configure primary for Azure OpenAI and gemini for Gemini on the gateway.")
    team = (
        (
            await client.post(
                "/admin/teams",
                json={
                    "name": f"Phase 4 evaluation {uuid4().hex[:8]}",
                    "budget_tokens": args.budget_tokens,
                    "budget_inr": str(args.budget_inr),
                },
            )
        )
        .raise_for_status()
        .json()
    )
    root = f"/admin/teams/{team['id']}"
    key = (
        (await client.post(f"{root}/keys", json={"name": "Evaluation admission", "rpm": 90}))
        .raise_for_status()
        .json()
    )
    key_id = key["id"]
    del key
    fixture = await seed(client, UUID(team["id"]))
    if args.mode == "smoke":
        case_ids = SMOKE_CASES
    else:
        snapshot = (
            f"{root}/datasets/{fixture['dataset_id']}/snapshots/{fixture['snapshot_version']}"
        )
        case_ids = [row["identifier"] async for row in list_items(client, f"{snapshot}/cases")]
        if len(set(case_ids)) != 16:
            raise ValueError("Full verification requires the 16-case refund fixture.")
    body = {
        "key_id": key_id,
        "prompt_id": fixture["prompt_id"],
        "versions": fixture["prompt_versions"],
        "snapshot_id": fixture["snapshot_id"],
        "models": list(MODELS),
        "max_output_tokens": 128,
    }
    if args.mode == "smoke":
        body["case_ids"] = case_ids
    expected_matrix = set(product(case_ids, fixture["prompt_versions"], MODELS))
    expected = len(expected_matrix)
    response = await client.post(
        f"{root}/evaluations", json=body, headers={"Idempotency-Key": uuid4().hex}
    )
    run = response.raise_for_status().json()
    path = f"{root}/evaluations/{run['id']}"
    print(
        f"Submitted {expected} logical requests for evaluation {run['id']} on team {team['id']}.",
        flush=True,
    )
    run = await wait_for_run(client, path, args.wait_seconds)
    rows = (
        (await client.get(f"{path}/results", params={"limit": 100}))
        .raise_for_status()
        .json()["items"]
    )
    groups = (await client.get(f"{path}/comparison")).raise_for_status().json()
    findings = []
    combinations = {
        (cell["case_identifier"], cell["prompt_version"], cell["model"]) for cell in rows
    }
    if len(rows) != expected or combinations != expected_matrix or len(groups) != 4:
        findings.append({"issue": "unexpected_matrix"})
    attempted = []
    for cell in rows:
        evidence = cell["accounting"]
        identity = cell["execution"] or {}
        if evidence["attempts"]:
            attempted.append(cell)
        if (
            cell["status"] != "scored"
            or not isinstance(cell["correct"], bool)
            or identity.get("provider") != MODELS.get(cell["model"])
            or identity.get("deployment") != models.get(cell["model"], {}).get("deployment")
            or not evidence["confirmed_attempts"]
            or evidence["confirmed_inr"] is None
            or evidence["outstanding_attempts"]
            or evidence["unconfirmed_attempts"]
            or evidence["unpriced_confirmed_attempts"]
        ):
            findings.append({"cell_id": cell["id"], "issue": "incomplete_execution_or_accounting"})
    for group in groups:
        selected = [
            cell
            for cell in rows
            if (cell["prompt_version"], cell["model"]) == (group["prompt_version"], group["model"])
        ]
        correct = sum(cell["correct"] is True for cell in selected)
        amounts = [cell["accounting"]["confirmed_inr"] for cell in selected]
        measured = [Decimal(value) for value in amounts if value is not None]
        reported = group["confirmed_inr"]
        with localcontext() as context:
            context.prec = 64
            total = sum(measured, Decimal(0)) if measured else None
        if (
            group["expected"] != expected // 4
            or group["correct"] != correct
            or (group["end_to_end_accuracy"] != correct / (expected // 4))
            or (total is not None and (reported is None or Decimal(reported) != total))
        ):
            findings.append({"issue": "comparison_mismatch"})
    findings.extend(await check_traces(client, team["id"], run["id"], attempted))
    print(f"{'version':>7} {'alias':<12} {'correct':>9} {'mean ms':>11} {'confirmed INR':>15}")
    for group in groups:
        rating = f"{group['correct']}/{group['expected']}"
        latency = group["mean_latency_ms"]
        rendered = f"{latency:.1f}" if latency is not None else "-"
        cost = str(group["confirmed_inr"])
        print(
            f"{group['prompt_version']:>7} {group['model']:<12} {rating:>9} "
            f"{rendered:>11} {cost:>15}"
        )
    return {
        "mode": args.mode,
        "run": run,
        "comparison": groups,
        "results": rows,
        "findings": findings,
    }


async def run(args):
    token = ControlSettings().admin_token.get_secret_value()
    async with httpx.AsyncClient(
        base_url="http://127.0.0.1:8001",
        trust_env=False,
        timeout=10,
        headers={"Authorization": f"Bearer {token}"},
    ) as client:
        result = await verify(client, args)
    args.report.write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(f"Sanitized report written to {args.report}")
    return bool(result["findings"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--confirm-paid", action="store_true")
    parser.add_argument("--mode", choices=("smoke", "full"), default="smoke")
    parser.add_argument("--budget-tokens", type=int, default=80_000)
    parser.add_argument("--budget-inr", type=Decimal, default=Decimal("25"))
    parser.add_argument("--wait-seconds", type=int, default=900)
    parser.add_argument("--report", type=Path, default=Path("phase4-evaluation-verification.json"))
    args = parser.parse_args()
    if not args.confirm_paid:
        if args.mode == "full":
            parser.error("Full mode requires --confirm-paid.")
        print("No evaluation was submitted. Use --confirm-paid for an 8-request smoke run.")
        return 0
    if not (
        1 <= args.budget_tokens <= 500_000
        and args.budget_inr.is_finite()
        and 0 < args.budget_inr <= 100
        and 1 <= args.wait_seconds <= 1800
    ):
        parser.error(
            "Supply bounded positive budgets and a polling deadline of at most 1800 seconds."
        )
    try:
        return int(asyncio.run(run(args)))
    except httpx.HTTPStatusError as error:
        parser.exit(1, f"Verification API returned HTTP {error.response.status_code}.\n")
    except (TimeoutError, httpx.RequestError):
        parser.exit(
            1, "Verification could not finish within the deadline. Inspect the submitted run.\n"
        )
    except ValueError:
        parser.exit(1, "Invalid verification configuration or gateway model catalog.\n")


if __name__ == "__main__":
    raise SystemExit(main())
