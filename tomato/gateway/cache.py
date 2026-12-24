import asyncio
from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID, uuid4

from sqlalchemy import delete, func, select, tuple_
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import aliased

from tomato.db.models import Team
from tomato.db.phase3 import SemanticEntry
from tomato.gateway.cache_intent import informational_intent
from tomato.gateway.routing.candidates import signature
from tomato.gateway.routing.engine import Execution

# The Hindi PII policy changes which inputs/outputs are safe to cache.
VERSION = 3
MAX_NEIGHBORS = 5


@dataclass(frozen=True, slots=True)
class CacheKey:
    team_id: UUID
    compatibility: str
    fingerprint: str
    intent: str
    deployment: str
    dimensions: int
    routes: tuple[tuple[str, str, str], ...]

    def verifies(self, entry: SemanticEntry) -> bool:
        return (
            entry.intent == self.intent
            and (entry.route, entry.provider, entry.model) in self.routes
        )


def identify(execution: Execution, text: str, prompt_version: str | None = None) -> CacheKey | None:
    intent = informational_intent(text)
    if intent is None:
        return None
    settings, principal = execution.settings, execution.context.principal
    requested = execution.context.alias
    explicit = requested if requested in execution.router.routes else "auto"
    routes = []
    identities = []
    for candidate in execution.candidates:
        if explicit != "auto" and candidate.route.alias != explicit:
            continue
        route = candidate.route.model_dump(mode="json")
        route["response_formats"] = sorted(route["response_formats"])
        effective = candidate.request.model_dump(
            mode="json",
            by_alias=True,
            exclude_none=True,
            exclude={"stream", "stream_options", "model", "messages"},
        )
        routes.append((candidate.route.alias, candidate.scope, route, effective))
        identities.append(
            (candidate.route.alias, candidate.route.provider, candidate.route.upstream_model)
        )
    if not routes:
        return None
    routes.sort(key=lambda route: route[0])
    namespace = signature(
        settings.api_key_pepper,
        "semantic-cache-compatibility",
        VERSION,
        principal.team_id.hex,
        explicit,
        principal.policy,
        sorted(principal.blocked_topics),
        routes,
        [message.model_dump(mode="json") for message in execution.request.messages[:-1]],
        prompt_version,
        str(settings.azure_openai_chat_base_url),
        settings.azure_openai_embedding_deployment_name,
        settings.azure_openai_embedding_dimensions,
        settings.cache_ttl_seconds,
    )
    return CacheKey(
        principal.team_id,
        namespace,
        signature(settings.api_key_pepper, "semantic-cache-exact", namespace, text),
        signature(settings.api_key_pepper, "semantic-cache-anchors", namespace, *intent),
        settings.azure_openai_embedding_deployment_name,
        settings.azure_openai_embedding_dimensions,
        tuple(identities),
    )


class CacheRepository:
    def __init__(self, sessions, settings):
        self.sessions = sessions
        self.timeout = settings.cache_database_timeout_seconds
        self.ttl = timedelta(seconds=settings.cache_ttl_seconds)
        self.capacity = settings.cache_max_entries_per_team
        self.threshold = settings.cache_similarity_threshold

    def scope(self, key: CacheKey):
        return (
            SemanticEntry.team_id == key.team_id,
            SemanticEntry.compatibility == key.compatibility,
            SemanticEntry.dimensions == key.dimensions,
            SemanticEntry.embedding_deployment == key.deployment,
            SemanticEntry.policy_version == VERSION,
            tuple_(SemanticEntry.route, SemanticEntry.provider, SemanticEntry.model).in_(
                key.routes
            ),
            SemanticEntry.expires_at > func.clock_timestamp(),
        )

    async def exact(self, key: CacheKey) -> SemanticEntry | None:
        async with asyncio.timeout(self.timeout), self.sessions() as session:
            return await session.scalar(
                select(SemanticEntry).where(
                    *self.scope(key), SemanticEntry.fingerprint == key.fingerprint
                )
            )

    async def neighbors(
        self, key: CacheKey, vector: list[float]
    ) -> list[tuple[SemanticEntry, float]]:
        # Materialize the scoped rows before computing distance on variable-width vectors.
        scoped = select(SemanticEntry).where(*self.scope(key)).cte("eligible_cache")
        entry_type = aliased(
            SemanticEntry, scoped.prefix_with("MATERIALIZED", dialect="postgresql")
        )
        distance = entry_type.embedding.cosine_distance(vector)
        async with asyncio.timeout(self.timeout), self.sessions() as session:
            rows = await session.execute(
                select(entry_type, distance)
                .where(distance <= 1 - self.threshold)
                .order_by(distance, entry_type.id)
                .limit(MAX_NEIGHBORS)
            )
            return [(entry, min(1.0, max(0.0, 1 - observed))) for entry, observed in rows]

    async def store(
        self,
        key: CacheKey,
        vector: list[float],
        content: str,
        provider: str,
        route: str,
        model: str,
    ) -> None:
        if (route, provider, model) not in key.routes:
            return
        async with asyncio.timeout(self.timeout), self.sessions.begin() as session:
            # Serialize capacity enforcement and inserts for this tenant on a short transaction.
            await session.execute(select(Team.id).where(Team.id == key.team_id).with_for_update())
            now = await session.scalar(select(func.clock_timestamp()))
            statement = insert(SemanticEntry).values(
                id=uuid4(),
                team_id=key.team_id,
                compatibility=key.compatibility,
                fingerprint=key.fingerprint,
                intent=key.intent,
                embedding_deployment=key.deployment,
                dimensions=key.dimensions,
                embedding=vector,
                content=content,
                route=route,
                provider=provider,
                model=model,
                policy_version=VERSION,
                created_at=now,
                expires_at=now + self.ttl,
            )
            await session.execute(
                statement.on_conflict_do_update(
                    constraint="uq_cache_fingerprint",
                    where=SemanticEntry.expires_at <= now,
                    set_={
                        name: getattr(statement.excluded, name)
                        for name in (
                            "embedding",
                            "content",
                            "provider",
                            "route",
                            "model",
                            "created_at",
                            "expires_at",
                        )
                    },
                )
            )
            overflow = (
                select(SemanticEntry.id)
                .where(SemanticEntry.team_id == key.team_id)
                .order_by(SemanticEntry.expires_at.desc(), SemanticEntry.id)
                .offset(self.capacity)
            )
            await session.execute(
                delete(SemanticEntry).where(
                    SemanticEntry.team_id == key.team_id,
                    SemanticEntry.id.in_(overflow),
                )
            )


async def expire_entries(sessions) -> None:
    async with asyncio.timeout(2), sessions.begin() as session:
        expired = (
            select(SemanticEntry.id)
            .where(SemanticEntry.expires_at <= func.clock_timestamp())
            .order_by(SemanticEntry.expires_at)
            .limit(100)
            .with_for_update(skip_locked=True)
        )
        await session.execute(delete(SemanticEntry).where(SemanticEntry.id.in_(expired)))
