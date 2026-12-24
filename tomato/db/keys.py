import hmac
import re
import secrets
from dataclasses import dataclass
from uuid import UUID

from pydantic import SecretStr
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from tomato.contracts.teams import KeyCreate, Policy, TeamCreate
from tomato.db.models import ApiKey, Team

KEY_PATTERN = re.compile(r"tmt_[0-9a-f]{12}\.[A-Za-z0-9_-]{43}")


@dataclass(frozen=True, slots=True)
class Principal:
    team_id: UUID
    key_id: UUID
    policy: Policy = "cheapest"
    rpm: int = 60
    blocked_topics: tuple[str, ...] = ()


def key_digest(plaintext: str, pepper: SecretStr) -> str:
    return hmac.digest(pepper.get_secret_value().encode(), plaintext.encode(), "sha256").hex()


def create_team(session: AsyncSession, data: TeamCreate, *, evaluator: bool = False) -> Team:
    team = Team(**data.model_dump(), is_evaluator=evaluator)
    session.add(team)
    return team


def issue_key(
    session: AsyncSession, team_id: UUID, data: KeyCreate, pepper: SecretStr
) -> tuple[ApiKey, str]:
    prefix = f"tmt_{secrets.token_hex(6)}"
    plaintext = f"{prefix}.{secrets.token_urlsafe(32)}"
    key = ApiKey(
        team_id=team_id, prefix=prefix, digest=key_digest(plaintext, pepper), **data.model_dump()
    )
    session.add(key)
    return key, plaintext


async def authenticate(
    session: AsyncSession, token: str | None, pepper: SecretStr
) -> Principal | None:
    if token is None or KEY_PATTERN.fullmatch(token) is None:
        return None
    statement = (
        select(
            ApiKey.team_id, ApiKey.id, Team.default_routing_policy, ApiKey.rpm, Team.blocked_topics
        )
        .join(Team, Team.id == ApiKey.team_id)
        .where(
            ApiKey.digest == key_digest(token, pepper),
            ApiKey.active.is_(True),
            Team.active.is_(True),
            or_(ApiKey.expires_at.is_(None), ApiKey.expires_at > func.now()),
        )
    )
    row = (await session.execute(statement)).one_or_none()
    if row is None:
        return None
    team, key, policy, rpm, topics = row
    return Principal(team, key, policy, rpm, tuple(topics))
