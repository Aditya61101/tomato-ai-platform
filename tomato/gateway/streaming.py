import json
from collections.abc import AsyncGenerator, Callable

from anyio import CancelScope, create_task_group
from starlette.responses import Response
from starlette.types import Receive, Scope, Send

from tomato.contracts.chat import CompletionChunk
from tomato.gateway.resilience.errors import ProviderError
from tomato.runtime import ApiError


class ChatStream(Response):
    media_type = "text/event-stream"

    def __init__(
        self,
        chunks: AsyncGenerator[CompletionChunk],
        selection_headers: Callable[[], dict[str, str]] | None = None,
    ):
        super().__init__(headers={"Cache-Control": "no-cache, no-store", "X-Accel-Buffering": "no"})
        del self.headers["content-length"]
        self.chunks = chunks
        self.selection_headers = selection_headers

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        async with create_task_group() as group:

            async def watch_disconnect() -> None:
                while (await receive())["type"] != "http.disconnect":
                    pass
                group.cancel_scope.cancel()

            group.start_soon(watch_disconnect)
            try:
                await self.send_events(scope, receive, send)
            except OSError:
                # ASGI servers may signal a disconnected client directly from send().
                pass
            finally:
                with CancelScope(shield=True):
                    await self.chunks.aclose()
                group.cancel_scope.cancel()

    async def send_events(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            first = await anext(self.chunks)
        except ApiError as exc:
            await exc.response()(scope, receive, send)
            return
        except StopAsyncIteration:
            error = ProviderError("protocol")
            await error.response()(scope, receive, send)
            return

        if self.selection_headers is not None:
            self.headers.update(self.selection_headers())
        await send({"type": "http.response.start", "status": 200, "headers": self.raw_headers})
        await self.send_chunk(send, first)
        try:
            async for chunk in self.chunks:
                await self.send_chunk(send, chunk)
        except ProviderError as exc:
            event = json.dumps(exc.body, separators=(",", ":")).encode()
            end = b"data: " + event + b"\n\n"
        else:
            end = b"data: [DONE]\n\n"
        await send({"type": "http.response.body", "body": end, "more_body": False})

    @staticmethod
    async def send_chunk(send: Send, chunk: CompletionChunk) -> None:
        data = chunk.model_dump_json(exclude_unset=True)
        await send(
            {"type": "http.response.body", "body": f"data: {data}\n\n".encode(), "more_body": True}
        )
