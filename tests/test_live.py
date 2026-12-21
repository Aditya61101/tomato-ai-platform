import os
from urllib.parse import urlsplit

import httpx
import pytest
from openai import APIError, AsyncOpenAI
from pydantic import ValidationError

from scripts.smoke import MESSAGES, create_eval_key
from tomato.gateway.providers.config import GatewaySettings

pytestmark = pytest.mark.live


@pytest.mark.parametrize("provider", ["azure_openai", "openai", "gemini"])
async def test_live_provider_through_gateway(provider):
    if os.environ.get("TOMATO_RUN_LIVE") != "1":
        pytest.skip("Paid checks require TOMATO_RUN_LIVE=1.")
    try:
        settings = GatewaySettings()
    except ValidationError as exc:
        problems = "; ".join(error["msg"] for error in exc.errors(include_input=False))
        pytest.fail(f"Live gateway configuration is incomplete: {problems}", pytrace=False)
    routes = sorted(
        (
            route
            for route in settings.provider_routes
            if route.enabled and route.provider == provider
        ),
        key=lambda route: (not route.supports_streaming, route.priority, route.alias),
    )
    if not routes:
        pytest.skip(f"No enabled route for {provider}. Configure its model and credentials.")
    route = routes[0]
    url = os.environ.get("TOMATO_LIVE_GATEWAY", "http://127.0.0.1:8000").rstrip("/")
    if urlsplit(url).hostname not in {"localhost", "127.0.0.1", "::1"}:
        pytest.fail("Use a loopback gateway for this live check.")
    limit_param = route.token_limit_parameter or (
        "max_tokens" if provider == "gemini" else "max_completion_tokens"
    )
    async with httpx.AsyncClient(timeout=90, trust_env=False) as client:
        team_key = os.environ.get("TOMATO_TEAM_API_KEY")
        if not team_key:
            discovered = await client.get(f"{url}/api/eval/providers")
            assert discovered.status_code == 200, (
                "Enable local evaluator hooks or supply TOMATO_TEAM_API_KEY."
            )
            assert provider in discovered.json()["providers"]
            team_key = await create_eval_key(client, url)
        async with AsyncOpenAI(
            base_url=f"{url}/v1", api_key=team_key, http_client=client, max_retries=0
        ) as sdk:
            try:
                result = await sdk.chat.completions.create(
                    model=route.alias, messages=MESSAGES, **{limit_param: 64}
                )
                assert result.choices and result.choices[0].finish_reason
            except APIError as exc:
                status = getattr(exc, "status_code", "unavailable")
                pytest.fail(
                    f"{provider} gateway completion failed (status {status}).", pytrace=False
                )
        if route.supports_streaming:
            frames = []
            async with httpx.AsyncClient(timeout=90, trust_env=False) as streaming:
                async with streaming.stream(
                    "POST",
                    f"{url}/v1/chat/completions",
                    headers={"Authorization": f"Bearer {team_key}"},
                    json={
                        "model": route.alias,
                        "messages": MESSAGES,
                        "stream": True,
                        limit_param: 64,
                    },
                ) as response:
                    assert response.status_code == 200, f"{provider} streaming failed."
                    assert response.headers["content-type"].startswith("text/event-stream")
                    frames = [
                        line async for line in response.aiter_lines() if line.startswith("data: ")
                    ]
            assert frames and frames[-1] == "data: [DONE]", f"{provider} stream did not finish."
