"""Run readiness checks on the worker's own loop and connection pools."""

import os
import socket
from contextlib import asynccontextmanager


@asynccontextmanager
async def serve_worker_health(check):
    path = os.environ.get("WORKER_HEALTH_SOCKET")
    if not path:
        yield
        return

    import asyncio

    async def respond(writer):
        try:
            async with asyncio.timeout(3):
                if await check():
                    writer.write(b"1")
                    await writer.drain()
        except (OSError, TimeoutError):
            pass
        finally:
            writer.close()

    async with asyncio.TaskGroup() as clients:
        async with await asyncio.start_unix_server(
            lambda _, writer: clients.create_task(respond(writer)), path=path, backlog=4
        ):
            yield


def probe():
    try:
        with socket.socket(socket.AF_UNIX) as client:
            client.settimeout(3.5)
            client.connect(os.environ["WORKER_HEALTH_SOCKET"])
            return client.recv(1) == b"1"
    except (KeyError, OSError):
        return False


if __name__ == "__main__":
    raise SystemExit(not probe())
