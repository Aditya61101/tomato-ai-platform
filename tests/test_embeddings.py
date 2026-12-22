import asyncio
import json

import httpx
import pytest

from tomato.gateway.providers.config import GatewaySettings
from tomato.gateway.providers.embedding import AzureEmbedding
from tomato.gateway.resilience.errors import ProviderError


def embedding_settings(settings):
    return GatewaySettings(
        _env_file=None,
        **(
            settings.model_dump()
            | {
                "semantic_cache_enabled": True,
                "azure_openai_endpoint": "https://azure.example.test/",
                "azure_openai_chat_api_key": "synthetic-key",
                "azure_openai_embedding_deployment_name": "custom-embedding-deployment",
                "azure_openai_embedding_dimensions": 3,
            }
        ),
    )


@pytest.mark.parametrize(
    "vector", [[1, 2, 3], [0, 0, 0], [1, 2], [True, 1, 1], [float("nan"), 1, 1]]
)
async def test_azure_v1_passes_configured_deployment_and_dimensions(settings, vector):
    async def respond(request):
        assert request.url.path == "/openai/v1/embeddings"
        assert request.headers["api-key"] == "synthetic-key"
        assert json.loads(request.content) == {
            "model": "custom-embedding-deployment",
            "input": ["Define osmosis."],
            "dimensions": 3,
            "encoding_format": "float",
        }
        return httpx.Response(
            200,
            content=json.dumps(
                {
                    "data": [{"index": 0, "embedding": vector}],
                    "usage": {"prompt_tokens": 7, "total_tokens": 9},
                }
            ),
        )

    client = AzureEmbedding(embedding_settings(settings), httpx.MockTransport(respond))
    try:
        if vector == [1, 2, 3]:
            result = await client.embed("Define osmosis.")
            assert sum(value * value for value in result.vector) == pytest.approx(1)
            assert result.usage.model_dump() == {
                "prompt_tokens": 7,
                "completion_tokens": 0,
                "total_tokens": 9,
            }
        else:
            with pytest.raises(ProviderError) as raised:
                await client.embed("Define osmosis.")
            assert raised.value.category == "protocol" and raised.value.usage.total_tokens == 9
    finally:
        await client.aclose()


async def test_missing_embedding_usage(settings):
    async def respond(request):
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": [1, 0, 0]}]})

    client = AzureEmbedding(embedding_settings(settings), httpx.MockTransport(respond))
    try:
        assert (await client.embed("Define osmosis.")).usage is None
    finally:
        await client.aclose()


@pytest.mark.parametrize(
    ("exception", "category", "nonbillable"),
    [
        (httpx.ConnectTimeout, "connect_timeout", True),
        (httpx.ConnectError, "transport", True),
        (httpx.ReadTimeout, "timeout", False),
        (httpx.ReadError, "transport", False),
    ],
)
async def test_embedding_transport_errors_are_sanitized(settings, exception, category, nonbillable):
    async def respond(request):
        assert request.extensions["timeout"] == {"connect": 5, "read": 5, "write": 5, "pool": 5}
        raise exception("private diagnostics")

    client = AzureEmbedding(embedding_settings(settings), httpx.MockTransport(respond))
    try:
        with pytest.raises(ProviderError) as raised:
            await client.embed("Define osmosis.")
        error = raised.value
        assert error.category == category
        assert error.nonbillable is nonbillable
        assert "private" not in json.dumps(error.body)
        assert error.__suppress_context__
    finally:
        await client.aclose()


@pytest.mark.parametrize(
    ("connect_seconds", "deadline_seconds", "category", "nonbillable"),
    [(0.5, 4, "connect_timeout", True), (4, 0.5, "timeout", False)],
)
async def test_embedding_timeout_during_loopback_tls_handshake(
    settings, connect_seconds, deadline_seconds, category, nonbillable
):
    # Accept TCP and deliberately leave the TLS handshake pending.
    connections = []

    def accept(_reader, writer):
        connections.append(writer)

    async with await asyncio.start_server(accept, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        config = embedding_settings(settings).model_copy(
            update={
                "azure_openai_chat_base_url": f"https://127.0.0.1:{port}/openai/v1/",
                "embedding_connect_timeout_seconds": connect_seconds,
                "embedding_deadline_seconds": deadline_seconds,
            }
        )
        client = AzureEmbedding(config)
        try:
            async with asyncio.timeout(6):
                with pytest.raises(ProviderError) as raised:
                    await client.embed("Define osmosis.")
            assert len(connections) == 1
            assert raised.value.category == category
            assert raised.value.nonbillable is nonbillable
        finally:
            await client.aclose()
            for writer in connections:
                writer.close()
                await writer.wait_closed()
