"""Send one small synthetic request through a running Tomato gateway."""

import argparse
import asyncio
import os

import httpx
from openai import APIError, AsyncOpenAI

MESSAGES = [{"role": "user", "content": "Reply with the single word OK."}]


async def create_eval_key(client: httpx.AsyncClient, base_url: str) -> str:
    response = await client.post(f"{base_url.rstrip('/')}/api/eval/team")
    if response.status_code != 200:
        raise RuntimeError(f"Evaluator key creation returned HTTP {response.status_code}.")
    return response.json()["api_key"]


async def smoke(args: argparse.Namespace) -> None:
    base_url = args.gateway.rstrip("/")
    async with httpx.AsyncClient(timeout=90, trust_env=False) as http:
        if args.create_team:
            key = await create_eval_key(http, base_url)
        else:
            key = os.environ.get("TOMATO_TEAM_API_KEY")
            if not key:
                raise RuntimeError(
                    "Set TOMATO_TEAM_API_KEY or pass --create-team for local evaluation."
                )

        async with AsyncOpenAI(
            api_key=key, base_url=f"{base_url}/v1", http_client=http, max_retries=0
        ) as sdk:
            limit = {args.token_parameter: 64}
            if args.stream:
                stream = await sdk.chat.completions.create(
                    model=args.model, messages=MESSAGES, stream=True, **limit
                )
                async with stream:
                    terminal = [
                        choice.finish_reason
                        async for chunk in stream
                        for choice in chunk.choices
                        if choice.finish_reason
                    ]
                if not terminal:
                    raise RuntimeError("The stream ended without a terminal choice.")
                print(f"Stream completed with finish reason {terminal[-1]}.")
            else:
                result = await sdk.chat.completions.create(
                    model=args.model, messages=MESSAGES, **limit
                )
                if not result.choices:
                    raise RuntimeError("The provider returned no choices.")
                print(f"Completion {result.id} finished with {result.choices[0].finish_reason}.")
                count = result.usage.total_tokens if result.usage else "unavailable"
                print(f"Reported total tokens: {count}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gateway", default="http://127.0.0.1:8000")
    parser.add_argument("--model", default="auto")
    parser.add_argument("--create-team", action="store_true")
    parser.add_argument("--stream", action="store_true")
    parser.add_argument(
        "--token-parameter",
        choices=("max_tokens", "max_completion_tokens"),
        default="max_tokens",
    )
    args = parser.parse_args()
    try:
        asyncio.run(smoke(args))
    except APIError as exc:
        status = getattr(exc, "status_code", "unavailable")
        parser.exit(1, f"Gateway SDK request failed (status {status}).\n")
    except httpx.HTTPError:
        parser.exit(1, "The gateway connection failed.\n")
    except RuntimeError as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
