from datetime import datetime
from uuid import UUID

from pgvector.sqlalchemy import VECTOR
from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from tomato.db.models import Base


class SemanticEntry(Base):
    __tablename__ = "semantic_cache_entries"
    __table_args__ = (
        UniqueConstraint("team_id", "compatibility", "fingerprint", name="uq_cache_fingerprint"),
        Index("ix_cache_match", "team_id", "compatibility", "intent", "expires_at"),
        Index("ix_cache_expiry", "expires_at"),
        CheckConstraint(
            "dimensions > 0 AND vector_dims(embedding) = dimensions", name="ck_cache_dimensions"
        ),
        CheckConstraint("expires_at > created_at", name="ck_cache_expiry"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True)
    team_id: Mapped[UUID] = mapped_column(ForeignKey("teams.id", ondelete="CASCADE"))
    fingerprint: Mapped[str] = mapped_column(String(64))
    compatibility: Mapped[str] = mapped_column(String(64))
    intent: Mapped[str] = mapped_column(String(64))
    embedding_deployment: Mapped[str] = mapped_column(String(200))
    dimensions: Mapped[int]
    embedding: Mapped[list[float]] = mapped_column(VECTOR())
    content: Mapped[str] = mapped_column(Text)
    provider: Mapped[str] = mapped_column(String(32))
    route: Mapped[str] = mapped_column(String(100))
    model: Mapped[str] = mapped_column(String(200))
    policy_version: Mapped[int]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
