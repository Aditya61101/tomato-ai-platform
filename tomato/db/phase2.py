from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Numeric,
    String,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from tomato.db.models import Base

INR = Numeric(50, 20)


class TeamUsageWindow(Base):
    __tablename__ = "team_usage_windows"
    __table_args__ = (
        CheckConstraint("EXTRACT(DAY FROM window_start) = 1", name="ck_window_month_start"),
        CheckConstraint(
            "confirmed_tokens >= 0 AND reserved_tokens >= 0 AND unconfirmed_tokens >= 0 "
            "AND confirmed_inr >= 0 AND reserved_inr >= 0 AND unconfirmed_inr >= 0 "
            "AND unpriced_attempts >= 0",
            name="ck_window_amounts",
        ),
    )

    team_id: Mapped[UUID] = mapped_column(ForeignKey("teams.id"), primary_key=True)
    window_start: Mapped[date] = mapped_column(Date, primary_key=True)
    confirmed_tokens: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    reserved_tokens: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    unconfirmed_tokens: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    confirmed_inr: Mapped[Decimal] = mapped_column(INR, default=0, server_default="0")
    reserved_inr: Mapped[Decimal] = mapped_column(INR, default=0, server_default="0")
    unconfirmed_inr: Mapped[Decimal] = mapped_column(INR, default=0, server_default="0")
    unpriced_attempts: Mapped[int] = mapped_column(default=0, server_default="0")


class UsageReservation(Base):
    __tablename__ = "usage_reservations"
    __table_args__ = (
        ForeignKeyConstraint(
            ["team_id", "window_start"],
            ["team_usage_windows.team_id", "team_usage_windows.window_start"],
        ),
        UniqueConstraint("request_id", "attempt", name="uq_reservation_request_attempt"),
        Index("ix_reservation_team_window", "team_id", "window_start"),
        Index(
            "ix_reservation_expiry",
            "expires_at",
            postgresql_where=text("state IN ('reserved', 'dispatched')"),
        ),
        CheckConstraint(
            "attempt > 0 AND estimated_input > 0 AND "
            "((operation_kind = 'generation' AND output_limit > 0) OR "
            "(operation_kind = 'embedding' AND output_limit = 0))",
            name="ck_reservation_estimate",
        ),
        CheckConstraint("reserved_inr >= 0", name="ck_reservation_cost"),
        CheckConstraint(
            "state IN ('reserved', 'dispatched', 'confirmed', 'unconfirmed', 'released')",
            name="ck_reservation_state",
        ),
        CheckConstraint(
            "currency IN ('USD', 'INR') AND fx_to_inr > 0 "
            "AND input_price >= 0 AND output_price >= 0",
            name="ck_reservation_price",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    request_id: Mapped[str] = mapped_column(String(32))
    attempt: Mapped[int]
    team_id: Mapped[UUID] = mapped_column(Uuid)
    key_id: Mapped[UUID] = mapped_column(ForeignKey("api_keys.id"))
    window_start: Mapped[date] = mapped_column(Date)
    provider: Mapped[str] = mapped_column(String(32))
    operation_kind: Mapped[str] = mapped_column(String(16), server_default="generation")
    route: Mapped[str] = mapped_column(String(100))
    model: Mapped[str] = mapped_column(String(200))
    estimated_input: Mapped[int] = mapped_column(BigInteger)
    output_limit: Mapped[int] = mapped_column(BigInteger)
    reserved_inr: Mapped[Decimal | None] = mapped_column(INR)
    input_price: Mapped[Decimal | None] = mapped_column(Numeric(18, 8))
    output_price: Mapped[Decimal | None] = mapped_column(Numeric(18, 8))
    currency: Mapped[str] = mapped_column(String(3))
    fx_to_inr: Mapped[Decimal] = mapped_column(Numeric(12, 6))
    state: Mapped[str] = mapped_column(String(16), server_default="reserved")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    @property
    def tokens(self) -> int:
        return self.estimated_input + self.output_limit


class UsageLedger(Base):
    __tablename__ = "usage_ledger"
    __table_args__ = (
        Index("ix_ledger_settled_at", "settled_at"),
        CheckConstraint(
            "state IN ('confirmed', 'unconfirmed', 'released')", name="ck_ledger_state"
        ),
        CheckConstraint("charge_inr >= 0", name="ck_ledger_cost"),
        CheckConstraint(
            "(state = 'confirmed' AND prompt_tokens IS NOT NULL AND completion_tokens IS NOT NULL "
            "AND total_tokens IS NOT NULL) OR (state <> 'confirmed' AND prompt_tokens IS NULL "
            "AND completion_tokens IS NULL AND total_tokens IS NULL AND charge_inr IS NULL)",
            name="ck_ledger_actual",
        ),
        CheckConstraint(
            "prompt_tokens >= 0 AND completion_tokens >= 0 AND total_tokens >= 0",
            name="ck_ledger_nonnegative",
        ),
    )

    reservation_id: Mapped[UUID] = mapped_column(
        ForeignKey("usage_reservations.id"), primary_key=True
    )
    state: Mapped[str] = mapped_column(String(16))
    outcome: Mapped[str] = mapped_column(String(40))
    prompt_tokens: Mapped[int | None] = mapped_column(BigInteger)
    completion_tokens: Mapped[int | None] = mapped_column(BigInteger)
    total_tokens: Mapped[int | None] = mapped_column(BigInteger)
    charge_inr: Mapped[Decimal | None] = mapped_column(INR)
    settled_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    reconciled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    evidence_ref: Mapped[str | None] = mapped_column(String(120))
    charge_reconciled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    charge_evidence_ref: Mapped[str | None] = mapped_column(String(120))


class Trace(Base):
    __tablename__ = "traces"
    __table_args__ = (
        Index("ix_traces_team_time", "team_id", "occurred_at", "request_id"),
        Index("ix_traces_time", "occurred_at", "request_id"),
        CheckConstraint(
            "http_status BETWEEN 100 AND 599 AND latency_ms >= 0", name="ck_trace_status_latency"
        ),
    )

    request_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    team_id: Mapped[UUID] = mapped_column(ForeignKey("teams.id"))
    key_id: Mapped[UUID] = mapped_column(Uuid)
    provider: Mapped[str | None] = mapped_column(String(32))
    route: Mapped[str | None] = mapped_column(String(100))
    policy: Mapped[str] = mapped_column(String(20))
    stream: Mapped[bool] = mapped_column(Boolean)
    http_status: Mapped[int]
    error_code: Mapped[str | None] = mapped_column(String(64))
    latency_ms: Mapped[float] = mapped_column(Float)
    first_event_ms: Mapped[float | None] = mapped_column(Float)
    attempt_count: Mapped[int]
    fallback: Mapped[bool] = mapped_column(Boolean)
    cache_hit: Mapped[bool] = mapped_column(Boolean)
    usage: Mapped[dict] = mapped_column(JSONB)
    details: Mapped[dict] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))


class TraceAttempt(Base):
    __tablename__ = "trace_attempts"
    __table_args__ = (CheckConstraint("attempt > 0", name="ck_trace_attempt_number"),)

    request_id: Mapped[str] = mapped_column(
        ForeignKey("traces.request_id", ondelete="CASCADE"), primary_key=True
    )
    attempt: Mapped[int] = mapped_column(primary_key=True)
    evidence: Mapped[dict] = mapped_column(JSONB)
