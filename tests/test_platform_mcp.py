"""Run the existing MCP SDK and HTTP regression suites under the shared lockfile."""

import os

import pytest

from tomato.platform_mcp import verify, verify_chat, verify_demo


async def test_protocol_and_tools(monkeypatch):
    monkeypatch.delenv("VERIFY_DEMO_REDIS", raising=False)
    await verify.main()


async def test_copilot_dialogue():
    await verify_chat.main()


async def test_demo_authorization(monkeypatch):
    monkeypatch.delenv("VERIFY_DEMO_REDIS", raising=False)
    await verify_demo.main()


@pytest.mark.redis
async def test_copilot_redis_context(monkeypatch):
    url = os.getenv("TOMATO_TEST_REDIS_URL")
    if not url:
        pytest.skip("Set TOMATO_TEST_REDIS_URL to a real isolated test Redis.")
    monkeypatch.setenv("COPILOT_REDIS_URL", url)
    await verify_chat.verify_redis()


@pytest.mark.redis
async def test_demo_redis_sessions(monkeypatch):
    url = os.getenv("TOMATO_TEST_REDIS_URL")
    if not url:
        pytest.skip("Set TOMATO_TEST_REDIS_URL to a real isolated test Redis.")
    monkeypatch.setenv("COPILOT_REDIS_URL", url)
    monkeypatch.setenv("VERIFY_DEMO_REDIS", "1")
    await verify_demo.main()
