"""Seed synthetic Phase 4 examples through the local admin API."""

import argparse
import asyncio
import json
from pathlib import Path
from uuid import UUID

import httpx

from tomato.contracts.registry import PromptVersionCreate, SnapshotCreate
from tomato.control.app import ControlSettings

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "refund_classification.json"


async def list_items(client: httpx.AsyncClient, path: str):
    offset = 0
    while offset is not None:
        data = (await client.get(path, params={"limit": 100, "offset": offset})).raise_for_status()
        page = data.json()
        for row in page["items"]:
            yield row
        offset = page["next_offset"]


def matches(row: dict, expected: dict) -> bool:
    return all(row.get(name) == value for name, value in expected.items())


async def ensure_resource(client: httpx.AsyncClient, path: str, body: dict) -> dict:
    response = await client.post(path, json=body)
    if response.status_code != 409:
        return response.raise_for_status().json()
    async for row in list_items(client, path):
        if row["identifier"] == body["identifier"]:
            if matches(row, body):
                return row
            raise ValueError("An existing fixture identifier has different metadata.")
    raise ValueError("Could not find the existing fixture resource within the pagination limit.")


async def seed(client: httpx.AsyncClient, team_id: UUID) -> dict:
    fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
    path = f"/admin/teams/{team_id}"
    prompt = await ensure_resource(client, f"{path}/prompts", fixture["prompt"])
    dataset = await ensure_resource(client, f"{path}/datasets", fixture["dataset"])
    versions_path = f"{path}/prompts/{prompt['id']}/versions"
    versions = [row async for row in list_items(client, versions_path)]
    installed = []
    for payload in fixture["versions"]:
        body = PromptVersionCreate.model_validate(payload).model_dump(mode="json")
        version = next((row for row in versions if matches(row, body)), None)
        if version is None:
            response = await client.post(versions_path, json=body)
            version = response.raise_for_status().json()
        installed.append(version["version"])

    snapshots_path = f"{path}/datasets/{dataset['id']}/snapshots"
    snapshot_body = SnapshotCreate.model_validate(fixture["snapshot"]).model_dump(mode="json")
    async for snapshot in list_items(client, snapshots_path):
        if snapshot["case_count"] == len(snapshot_body["cases"]):
            cases = [
                row
                async for row in list_items(client, f"{snapshots_path}/{snapshot['version']}/cases")
            ]
            if cases == snapshot_body["cases"]:
                break
    else:
        response = await client.post(snapshots_path, json=snapshot_body)
        snapshot = response.raise_for_status().json()

    return {
        "prompt_id": prompt["id"],
        "prompt_versions": installed,
        "dataset_id": dataset["id"],
        "snapshot_id": snapshot["id"],
        "snapshot_version": snapshot["version"],
    }


async def run(team_id: UUID) -> None:
    token = ControlSettings().admin_token.get_secret_value()
    async with httpx.AsyncClient(
        base_url="http://127.0.0.1:8001",
        headers={"Authorization": f"Bearer {token}"},
        timeout=10,
        trust_env=False,
    ) as client:
        print(json.dumps(await seed(client, team_id)))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--team-id", required=True, type=UUID)
    args = parser.parse_args()
    try:
        asyncio.run(run(args.team_id))
    except httpx.HTTPStatusError as error:
        parser.exit(1, f"Seed request returned HTTP {error.response.status_code}.\n")
    except httpx.RequestError:
        parser.exit(1, "Could not reach the local control plane.\n")
    except ValueError as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
