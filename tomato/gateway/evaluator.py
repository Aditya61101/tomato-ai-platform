from collections.abc import AsyncIterator
from uuid import uuid4

from fastapi import HTTPException, Request
from fastapi.routing import APIRoute
from sqlalchemy import func, select

from tomato.accounting.service import Accounting, lock_evaluator_scope
from tomato.contracts.teams import EvalTeamCreate, KeyCreate, TeamCreate
from tomato.db.keys import create_team, issue_key
from tomato.db.models import Team
from tomato.gateway.providers.config import GatewaySettings
from tomato.gateway.resilience.rate_limit import RateLimiter
from tomato.runtime import ApiError

MAX_TEAM_BODY_BYTES = 192 * 1024


class ProvisioningRequest(Request):
    async def stream(self) -> AsyncIterator[bytes]:
        size = 0
        async for chunk in super().stream():
            size += len(chunk)
            if size > MAX_TEAM_BODY_BYTES:
                raise HTTPException(413)
            yield chunk


class ProvisioningRoute(APIRoute):
    def get_route_handler(self):
        handle = super().get_route_handler()

        async def bounded_body(request: Request):
            return await handle(ProvisioningRequest(request.scope, request.receive))

        return bounded_body


async def provision(
    request: Request, data: EvalTeamCreate, settings: GatewaySettings, accounting: Accounting
) -> str:
    if not settings.eval_provisioning_enabled:
        raise ApiError(
            503,
            "evaluator_provisioning_disabled",
            "Evaluator provisioning is paused.",
            "server_error",
        )
    await RateLimiter(request.app.state.resources.redis).admit_provisioning(
        request.client.host if request.client else "",
        settings.api_key_pepper,
        settings.eval_provisioning_ip_rpm,
        settings.eval_provisioning_global_rpm,
        request.state.request_id,
    )
    async with accounting.transaction() as session:
        if settings.eval_provisioning_max_teams:
            await lock_evaluator_scope(session)
            count = await session.scalar(
                select(func.count()).select_from(Team).where(Team.is_evaluator)
            )
            if count >= settings.eval_provisioning_max_teams:
                raise ApiError(
                    429,
                    "evaluator_provisioning_capacity_exceeded",
                    "Evaluator team capacity is exhausted.",
                    "rate_limit_error",
                )
        team = create_team(
            session,
            TeamCreate(
                name=f"Evaluator {uuid4()}",
                budget_inr=data.budget_inr,
                blocked_topics=data.blocked_topics or [],
            ),
            evaluator=True,
        )
        await session.flush()
        _, key = issue_key(
            session,
            team.id,
            KeyCreate(name="Evaluator key", rpm=data.rpm if data.rpm is not None else 60),
            settings.api_key_pepper,
        )
    return key
