import asyncio
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from starlette.datastructures import MutableHeaders
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from tomato.config import ServiceSettings
from tomato.db.models import ApiKey, Team


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, kind: str = "invalid_request_error"):
        super().__init__(message)
        self.status = status
        self.body = {"error": {"message": message, "type": kind, "param": None, "code": code}}

    def response(self) -> JSONResponse:
        headers = {"WWW-Authenticate": "Bearer"} if self.status == 401 else None
        return JSONResponse(self.body, status_code=self.status, headers=headers)


class RequestIdMiddleware:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request_id = uuid4().hex
        scope.setdefault("state", {})["request_id"] = request_id

        async def send_with_id(message: Message) -> None:
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)["X-Request-ID"] = request_id
            await send(message)

        await self.app(scope, receive, send_with_id)


@dataclass(slots=True)
class Resources:
    sessions: async_sessionmaker[AsyncSession]
    redis: Redis


@asynccontextmanager
async def open_resources(settings: ServiceSettings) -> AsyncIterator[Resources]:
    async with AsyncExitStack() as stack:
        engine = create_async_engine(
            settings.database_url.get_secret_value(),
            hide_parameters=True,
            pool_pre_ping=True,
            pool_timeout=5,
            connect_args={
                "timeout": 5,
                "command_timeout": 5,
                "server_settings": {"timezone": "UTC"},
            },
        )
        stack.push_async_callback(engine.dispose)
        redis = Redis.from_url(
            settings.redis_url.get_secret_value(), socket_connect_timeout=2, socket_timeout=2
        )
        stack.push_async_callback(redis.aclose)
        yield Resources(async_sessionmaker(engine, expire_on_commit=False), redis)


def sessions(request: Request) -> async_sessionmaker[AsyncSession]:
    return request.app.state.resources.sessions


class SingleBearer(HTTPBearer):
    async def __call__(self, request: Request) -> HTTPAuthorizationCredentials | None:
        if len(request.headers.getlist("authorization")) != 1:
            return None
        return await super().__call__(request)


def install_common_routes(app: FastAPI) -> None:
    app.add_middleware(RequestIdMiddleware)

    @app.exception_handler(ApiError)
    async def api_error(_request: Request, exc: ApiError) -> JSONResponse:
        return exc.response()

    @app.exception_handler(RequestValidationError)
    async def validation_error(_request: Request, _exc: RequestValidationError) -> JSONResponse:
        return ApiError(
            400, "invalid_request", "The request body or parameters are invalid."
        ).response()

    @app.exception_handler(HTTPException)
    async def http_error(_request: Request, exc: HTTPException) -> JSONResponse:
        if exc.status_code == 404:
            return ApiError(404, "not_found", "Resource not found.").response()
        headers = exc.headers
        return JSONResponse(
            ApiError(exc.status_code, "http_error", "The request could not be handled.").body,
            status_code=exc.status_code,
            headers=headers,
        )

    @app.exception_handler(SQLAlchemyError)
    @app.exception_handler(OSError)
    async def database_error(_request: Request, _exc: Exception) -> JSONResponse:
        return ApiError(
            503, "database_unavailable", "The database operation failed.", "server_error"
        ).response()

    @app.get("/healthz")
    async def liveness() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz")
    async def readiness(request: Request) -> dict[str, str]:
        resources: Resources = request.app.state.resources
        try:
            async with asyncio.timeout(5), resources.sessions() as session:
                await session.execute(select(Team.id).limit(0))
                await session.execute(select(ApiKey.id).limit(0))
                await resources.redis.ping()
        except (SQLAlchemyError, RedisError, OSError, TimeoutError):
            raise ApiError(
                503, "not_ready", "A required dependency is unavailable.", "server_error"
            ) from None
        return {"status": "ready"}
