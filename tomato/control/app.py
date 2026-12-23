import hmac
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Annotated, Self
from uuid import UUID

import httpx
from fastapi import APIRouter, Depends, FastAPI, Request, Response
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import SecretStr, field_validator, model_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from tomato.config import ServiceSettings, validate_secret
from tomato.contracts.teams import (
    KeyCreate,
    KeyCreated,
    KeyPatch,
    KeyView,
    TeamCreate,
    TeamPatch,
    TeamView,
)
from tomato.control.evaluation import register_evaluation_routes
from tomato.control.registry import register_registry_routes
from tomato.control.usage import register_usage_routes
from tomato.db.keys import create_team, issue_key
from tomato.db.models import ApiKey, Team
from tomato.runtime import ApiError, SingleBearer, install_common_routes, open_resources, sessions

admin_bearer = SingleBearer(scheme_name="AdminBearer", auto_error=False)


class ControlSettings(ServiceSettings):
    admin_token: SecretStr

    @field_validator("admin_token")
    @classmethod
    def validate_admin_token(cls, value: SecretStr) -> SecretStr:
        return validate_secret(value)

    @model_validator(mode="after")
    def separate_secrets(self) -> Self:
        if self.admin_token == self.api_key_pepper:
            raise ValueError("Generate separate admin and key digest secrets.")
        if self.evaluation_token in (self.admin_token, self.api_key_pepper):
            raise ValueError("Generate a separate evaluation service secret.")
        return self


async def get_team(session: AsyncSession, team_id: UUID) -> Team:
    team = await session.get(Team, team_id)
    if team is None:
        raise ApiError(404, "team_not_found", "Team not found.")
    return team


def create_app(settings: ControlSettings | None = None) -> FastAPI:
    settings = settings or ControlSettings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        async with AsyncExitStack() as stack:
            app.state.resources = await stack.enter_async_context(open_resources(settings))
            app.state.evaluation_http = None
            if settings.evaluation_token is not None:
                evaluation_token = settings.evaluation_token.get_secret_value()
                app.state.evaluation_http = await stack.enter_async_context(
                    httpx.AsyncClient(
                        base_url=str(settings.evaluation_gateway_url),
                        trust_env=False,
                        timeout=3,
                        headers={"Authorization": f"Bearer {evaluation_token}"},
                    )
                )
            yield

    app = FastAPI(title="Tomato Control Plane", lifespan=lifespan)
    install_common_routes(app)

    async def require_admin(
        credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(admin_bearer)],
    ) -> None:
        if credentials is None or not hmac.compare_digest(
            credentials.credentials.encode(), settings.admin_token.get_secret_value().encode()
        ):
            raise ApiError(401, "invalid_api_key", "A valid admin credential is required.")

    router = APIRouter(prefix="/admin/teams", dependencies=[Depends(require_admin)])

    @router.post("", status_code=201)
    async def add_team(data: TeamCreate, request: Request) -> TeamView:
        async with sessions(request).begin() as session:
            team = create_team(session, data)
            await session.flush()
            return TeamView.model_validate(team)

    @router.get("")
    async def list_teams(request: Request) -> list[TeamView]:
        async with sessions(request)() as session:
            teams = await session.scalars(select(Team).order_by(Team.created_at, Team.id))
            return [TeamView.model_validate(team) for team in teams]

    @router.patch("/{team_id}")
    async def patch_team(team_id: UUID, data: TeamPatch, request: Request) -> TeamView:
        async with sessions(request).begin() as session:
            team = await get_team(session, team_id)
            for field, value in data.model_dump(exclude_unset=True).items():
                setattr(team, field, value)
            await session.flush()
            await session.refresh(team)
            return TeamView.model_validate(team)

    @router.post("/{team_id}/keys", status_code=201)
    async def add_key(
        team_id: UUID, data: KeyCreate, request: Request, response: Response
    ) -> KeyCreated:
        async with sessions(request).begin() as session:
            await get_team(session, team_id)
            key, plaintext = issue_key(session, team_id, data, settings.api_key_pepper)
            await session.flush()
            result = KeyCreated(**KeyView.model_validate(key).model_dump(), api_key=plaintext)
        response.headers["Cache-Control"] = "no-store"
        return result

    @router.get("/{team_id}/keys")
    async def list_keys(team_id: UUID, request: Request) -> list[KeyView]:
        async with sessions(request)() as session:
            await get_team(session, team_id)
            keys = await session.scalars(
                select(ApiKey)
                .where(ApiKey.team_id == team_id)
                .order_by(ApiKey.created_at, ApiKey.id)
            )
            return [KeyView.model_validate(key) for key in keys]

    @router.patch("/{team_id}/keys/{key_id}")
    async def patch_key(team_id: UUID, key_id: UUID, data: KeyPatch, request: Request) -> KeyView:
        async with sessions(request).begin() as session:
            key = await session.scalar(
                select(ApiKey).where(ApiKey.team_id == team_id, ApiKey.id == key_id)
            )
            if key is None:
                raise ApiError(404, "key_not_found", "Key not found.")
            for field, value in data.model_dump(exclude_unset=True).items():
                setattr(key, field, value)
            await session.flush()
            return KeyView.model_validate(key)

    app.state.settings = settings
    app.include_router(router)
    register_usage_routes(app, require_admin)
    register_registry_routes(app, require_admin)
    register_evaluation_routes(app, require_admin)
    return app
