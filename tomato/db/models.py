from datetime import datetime
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Numeric,
    String,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class Team(Base):
    __tablename__ = "teams"
    __table_args__ = (
        CheckConstraint("length(trim(name)) > 0", name="ck_teams_name"),
        CheckConstraint(
            "default_routing_policy IN ('cheapest', 'fastest', 'best_quality')",
            name="ck_teams_routing_policy",
        ),
        CheckConstraint("budget_inr >= 0 AND budget_inr < 'Infinity'", name="ck_teams_budget_inr"),
        CheckConstraint("budget_tokens >= 0", name="ck_teams_budget_tokens"),
        CheckConstraint("cardinality(blocked_topics) <= 100", name="ck_teams_blocked_topics"),
        Index("ix_teams_evaluator", "id", postgresql_where=text("is_evaluator")),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    name: Mapped[str] = mapped_column(String(120))
    active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    is_evaluator: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    default_routing_policy: Mapped[str] = mapped_column(String(20), server_default="cheapest")
    budget_inr: Mapped[Decimal | None] = mapped_column(Numeric(18, 6))
    budget_tokens: Mapped[int | None] = mapped_column(BigInteger)
    blocked_topics: Mapped[list[str]] = mapped_column(
        ARRAY(String(120)), server_default=text("'{}'")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class ApiKey(Base):
    __tablename__ = "api_keys"
    __table_args__ = (
        CheckConstraint("length(trim(name)) > 0", name="ck_api_keys_name"),
        CheckConstraint("rpm > 0", name="ck_api_keys_rpm"),
        CheckConstraint("digest ~ '^[0-9a-f]{64}$'", name="ck_api_keys_digest"),
        CheckConstraint("prefix ~ '^tmt_[0-9a-f]{12}$'", name="ck_api_keys_prefix"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    team_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("teams.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(120))
    digest: Mapped[str] = mapped_column(String(64), unique=True)
    prefix: Mapped[str] = mapped_column(String(16))
    active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    rpm: Mapped[int] = mapped_column(server_default="60")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
