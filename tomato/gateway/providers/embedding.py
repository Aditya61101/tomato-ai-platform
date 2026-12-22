import asyncio
import json
import math
from dataclasses import dataclass

import httpx

from tomato.contracts.chat import Usage
from tomato.gateway.providers.config import GatewaySettings
from tomato.gateway.providers.transport import check_status, read_limited
from tomato.gateway.resilience.errors import ProviderError


@dataclass(slots=True)
class Embedding:
    vector: list[float]
    usage: Usage | None


def unit_vector(raw: object, dimensions: int) -> list[float]:
    if not isinstance(raw, list) or len(raw) != dimensions:
        raise ValueError("Invalid embedding dimension.")
    if any(type(value) not in (int, float) for value in raw):
        raise ValueError("Invalid embedding element.")
    norm = math.hypot(*raw)
    if not math.isfinite(norm) or norm == 0:
        raise ValueError("Invalid embedding norm.")
    return [value / norm for value in raw]


class AzureEmbedding:
    def __init__(
        self, settings: GatewaySettings, transport: httpx.AsyncBaseTransport | None = None
    ):
        self.deployment = settings.azure_openai_embedding_deployment_name
        self.dimensions = settings.azure_openai_embedding_dimensions
        self.deadline = settings.embedding_deadline_seconds
        self.client = httpx.AsyncClient(
            base_url=str(settings.azure_openai_chat_base_url).rstrip("/") + "/",
            headers={
                "api-key": settings.azure_openai_chat_api_key.get_secret_value(),
                "Accept-Encoding": "identity",
            },
            timeout=httpx.Timeout(
                settings.embedding_read_timeout_seconds,
                connect=settings.embedding_connect_timeout_seconds,
            ),
            trust_env=False,
            transport=transport,
        )

    async def embed(self, text: str) -> Embedding:
        usage = None
        try:
            async with (
                asyncio.timeout(self.deadline),
                self.client.stream(
                    "POST",
                    "embeddings",
                    json={
                        "model": self.deployment,
                        "input": [text],
                        "dimensions": self.dimensions,
                        "encoding_format": "float",
                    },
                ) as response,
            ):
                await check_status(response)
                data = json.loads(await read_limited(response, 512_000))
                if data.get("usage") is not None:
                    report = data["usage"]
                    usage = Usage(
                        prompt_tokens=report["prompt_tokens"],
                        completion_tokens=0,
                        total_tokens=report["total_tokens"],
                    )
                rows = data["data"]
                if len(rows) != 1 or rows[0]["index"] != 0:
                    raise ValueError("Invalid embedding batch.")
                return Embedding(unit_vector(rows[0]["embedding"], self.dimensions), usage)
        except httpx.ConnectTimeout:
            raise ProviderError("connect_timeout", nonbillable=True) from None
        except httpx.ConnectError:
            raise ProviderError("transport", nonbillable=True) from None
        except (TimeoutError, httpx.TimeoutException):
            raise ProviderError("timeout") from None
        except httpx.HTTPError:
            raise ProviderError("transport") from None
        except (
            ValueError,
            OverflowError,
            TypeError,
            IndexError,
            KeyError,
            AttributeError,
            RecursionError,
        ):
            raise ProviderError("protocol", usage=usage) from None

    async def aclose(self) -> None:
        await self.client.aclose()
