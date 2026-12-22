import json
from collections.abc import AsyncGenerator, Awaitable, Callable

from anyio import CancelScope, create_task_group
from starlette.responses import Response
from starlette.types import Message, Receive, Scope, Send

from tomato.contracts.chat import CompletionChunk
from tomato.gateway.resilience.errors import ProviderError
from tomato.runtime import ApiError


class ChatStream(Response):
    media_type = "text/event-stream"

    def __init__(
        self,
        chunks: AsyncGenerator[CompletionChunk],
        selection_headers: Callable[[], dict[str, str]] | None = None,
        after_done: Callable[[], Awaitable[None]] | None = None,
    ):
        super().__init__(headers={"Cache-Control": "no-cache, no-store", "X-Accel-Buffering": "no"})
        del self.headers["content-length"]
        self.chunks = chunks
        self.selection_headers = selection_headers
        self.after_done = after_done

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        state = scope.setdefault("state", {})
        sending_terminal = False

        async def write(message: Message) -> None:
            nonlocal sending_terminal
            if message["type"] == "http.response.body" and not message.get("more_body", False):
                sending_terminal = True
            await send(message)

        async with create_task_group() as group:

            async def watch_disconnect() -> None:
                while (await receive())["type"] != "http.disconnect":
                    pass
                # ASGI can also emit this event as part of the terminal write. Let that
                # write return or raise so normal response completion can finish.
                if not sending_terminal:
                    state.setdefault("error_code", "client_cancelled")
                    group.cancel_scope.cancel()

            group.start_soon(watch_disconnect)
            try:
                await self.send_events(scope, receive, write)
            except OSError:
                # ASGI servers may signal a disconnected client directly from send().
                state.setdefault("error_code", "client_cancelled")
            finally:
                group.cancel_scope.cancel()
                with CancelScope(shield=True):
                    await self.chunks.aclose()

    async def send_events(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            first = await anext(self.chunks)
        except ApiError as exc:
            scope.setdefault("state", {})["error_code"] = exc.code
            await exc.response()(scope, receive, send)
            return
        except StopAsyncIteration:
            error = ProviderError("protocol")
            scope.setdefault("state", {})["error_code"] = error.code
            await error.response()(scope, receive, send)
            return

        if self.selection_headers is not None:
            self.headers.update(self.selection_headers())
        await send({"type": "http.response.start", "status": 200, "headers": self.raw_headers})
        await self.send_chunk(send, first)
        try:
            async for chunk in self.chunks:
                await self.send_chunk(send, chunk)
        except ApiError as exc:
            scope.setdefault("state", {})["error_code"] = exc.code
            event = json.dumps(exc.body, separators=(",", ":")).encode()
            end = b"data: " + event + b"\n\n"
        else:
            end = b"data: [DONE]\n\n"
        await send({"type": "http.response.body", "body": end, "more_body": False})
        if end == b"data: [DONE]\n\n" and self.after_done is not None:
            await self.after_done()

    @staticmethod
    async def send_chunk(send: Send, chunk: CompletionChunk) -> None:
        data = chunk.model_dump_json(exclude_unset=True)
        await send(
            {"type": "http.response.body", "body": f"data: {data}\n\n".encode(), "more_body": True}
        )
