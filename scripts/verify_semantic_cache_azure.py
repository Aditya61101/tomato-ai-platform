"""Opt-in Azure embedding verification against an isolated test gateway."""

import argparse
import os
from urllib.parse import urlsplit

import pytest
from dotenv import dotenv_values

MAX_AZURE_EMBEDDINGS = 100


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Calibrate the labelled semantic-cache pairs through the test gateway."
    )
    parser.add_argument(
        "--confirm-paid",
        action="store_true",
        help=f"Allow up to {MAX_AZURE_EMBEDDINGS} Azure embedding requests. Generation is mocked.",
    )
    args = parser.parse_args()
    if not args.confirm_paid:
        parser.error(f"--confirm-paid is required to authorize up to {MAX_AZURE_EMBEDDINGS} calls.")
    if not all(
        os.environ.get(name) for name in ("TOMATO_TEST_DATABASE_URL", "TOMATO_TEST_REDIS_URL")
    ):
        parser.error(
            "Set TOMATO_TEST_DATABASE_URL and TOMATO_TEST_REDIS_URL for isolated test services."
        )
    local = dotenv_values(".env")
    test_redis = urlsplit(os.environ["TOMATO_TEST_REDIS_URL"])
    if test_redis.hostname not in {"127.0.0.1", "localhost", "::1"} or not test_redis.port:
        parser.error("Use a disposable Redis container with an explicit loopback port.")
    for name in ("REDIS_URL", "TOMATO_CONTAINER_REDIS_URL"):
        development = os.environ.get(name) or local.get(name)
        if development:
            if test_redis.port == (urlsplit(development).port or 6379):
                parser.error("Use the dedicated test Redis port documented in the Phase 3 report.")
    os.environ["TOMATO_RUN_LIVE_SEMANTIC_CACHE"] = "1"
    return pytest.main(
        [
            "-q",
            "-s",
            "--tb=short",
            "tests/test_azure_cache_calibration.py::test_opt_in_azure_semantic_verification",
        ]
    )


if __name__ == "__main__":
    raise SystemExit(main())
