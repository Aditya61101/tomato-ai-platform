import asyncio
import hmac
from contextlib import asynccontextmanager
from typing import Annotated, Literal
from uuid import UUID

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from tomato.db.refund import RefundOrder
from tomato.platform_mcp.gateway_model import GatewayModelError
from tomato.refund.agent import InvalidTurn, run
from tomato.refund.demo import authenticate, create_session
from tomato.refund.orders import catalog, resolve, seed


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", hide_input_in_errors=True)
    database_url: SecretStr
    refund_gateway_url: str = "http://127.0.0.1:8000"
    refund_team_api_key: SecretStr = Field(min_length=1)
    refund_asha_token: SecretStr = Field(min_length=24)
    refund_kabir_token: SecretStr = Field(min_length=24)
    refund_demo_enabled: bool = False
    refund_model: str = "auto"
    refund_conversation_ttl_seconds: int = Field(default=1800, ge=120, le=86400)


class Demo(BaseModel):
    model_config = ConfigDict(extra="forbid")
    persona: Literal["asha", "kabir"]


class Selection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    order_id: str = Field(pattern=r"^T-[0-9]{3}$")


class Chat(Selection):
    conversation_id: UUID | None = None
    message: str = Field(min_length=1, max_length=1500)


class Confirmation(Selection):
    reference: UUID


def create_app(settings: Settings | None = None, transport=None):
    config = settings or Settings()
    customers = {
        "asha": config.refund_asha_token.get_secret_value(),
        "kabir": config.refund_kabir_token.get_secret_value(),
    }
    if (
        len(set(customers.values())) != 2
        or config.refund_team_api_key.get_secret_value() in customers.values()
    ):
        raise ValueError("Use distinct credentials")

    @asynccontextmanager
    async def lifespan(app):
        engine = create_async_engine(
            config.database_url.get_secret_value(), hide_parameters=True, pool_timeout=5
        )
        app.state.sessions = async_sessionmaker(engine, expire_on_commit=False)
        try:
            await seed(app.state.sessions)
            async with httpx.AsyncClient(
                base_url=config.refund_gateway_url,
                trust_env=False,
                timeout=httpx.Timeout(45, connect=5),
                transport=transport,
                headers={
                    "Authorization": "Bearer " + config.refund_team_api_key.get_secret_value(),
                    "X-Tomato-Cache": "bypass",
                },
            ) as client:
                app.state.client = client
                yield
        finally:
            await engine.dispose()

    app = FastAPI(title="Tomato mock refund service", lifespan=lifespan)

    if config.refund_demo_enabled:

        @app.post("/refund/demo/session")
        async def demo(body: Demo):
            result = await create_session(app.state.sessions, body.persona)
            return JSONResponse(result, headers={"Cache-Control": "no-store"})

    async def customer(
        auth: Annotated[HTTPAuthorizationCredentials | None, Depends(HTTPBearer(auto_error=False))],
    ):
        for name, secret in customers.items():
            if auth and hmac.compare_digest(auth.credentials.encode(), secret.encode()):
                return name
        if config.refund_demo_enabled and auth and auth.credentials.startswith("demo_"):
            return await authenticate(app.state.sessions, auth.credentials)
        raise HTTPException(401, "Invalid demo customer token")

    actor = Annotated[str, Depends(customer)]

    @app.exception_handler(RequestValidationError)
    async def invalid(request: Request, exc: RequestValidationError):
        return JSONResponse({"detail": "Invalid refund request"}, status_code=422)

    @app.get("/readyz")
    async def ready():
        async with app.state.sessions() as db:
            await db.scalar(select(RefundOrder.id).limit(1))
        return {"status": "ready"}

    @app.get("/refund/orders")
    async def orders(owner: actor):
        return await catalog(app.state.sessions, owner)

    @app.post("/refund/chat")
    async def chat(body: Chat, owner: actor):
        events, ids = [], []
        detail = "Unable to complete this turn. Check order status before retrying."
        try:
            async with asyncio.timeout(90):
                return await run(
                    app.state.client,
                    app.state.sessions,
                    owner,
                    body.order_id,
                    body.message,
                    config.refund_model,
                    events,
                    ids,
                    body.conversation_id,
                    config.refund_conversation_ttl_seconds,
                )
        except GatewayModelError as exc:
            status = {400: 400, 429: 429}.get(exc.status, 502)
            if exc.code == "provider_quota_exceeded":
                detail = "The model provider is at capacity. Check order status before retrying."
            elif exc.code == "provider_quota_request_too_large":
                detail = "This turn exceeds the model provider's token capacity."
            elif exc.code == "provider_quota_unavailable":
                status = 503
                detail = "Model provider capacity checks are temporarily unavailable."
        except httpx.HTTPStatusError as exc:
            status = {400: 400, 429: 429}.get(exc.response.status_code, 502)
        except (
            InvalidTurn,
            httpx.HTTPError,
            ValueError,
            KeyError,
            TypeError,
            IndexError,
            RecursionError,
            TimeoutError,
        ):
            status = 502
        return JSONResponse(
            {
                "detail": detail,
                "request_ids": ids,
                "tools": [e["name"] for e in events],
                "tool_events": events,
                "gateway_request_ids": ids,
            },
            status_code=status,
        )

    @app.post("/refund/confirm")
    async def confirm(body: Confirmation, owner: actor):
        return await resolve(app.state.sessions, owner, body.order_id, "confirm", body.reference)

    @app.post("/refund/decline")
    async def decline(body: Confirmation, owner: actor):
        return await resolve(app.state.sessions, owner, body.order_id, "decline", body.reference)

    return app
