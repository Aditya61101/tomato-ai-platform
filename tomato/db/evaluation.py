from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from tomato.db.models import Base


class EvaluationRun(Base):
    __tablename__ = "evaluation_runs"
    __table_args__ = (
        UniqueConstraint("team_id", "idempotency_key", name="uq_eval_run_idempotency"),
        UniqueConstraint("id", "snapshot_id", name="uq_eval_run_snapshot"),
        Index("ix_eval_runs_team_created", "team_id", "created_at", "id"),
        Index("ix_eval_runs_dispatch", "status", "next_dispatch_at"),
        CheckConstraint(
            "status IN ('queued','running','cancelling','completed','cancelled')",
            name="ck_eval_run_status",
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    team_id: Mapped[UUID] = mapped_column(ForeignKey("teams.id"))
    key_id: Mapped[UUID] = mapped_column(ForeignKey("api_keys.id"))
    prompt_id: Mapped[UUID] = mapped_column(ForeignKey("prompts.id"))
    snapshot_id: Mapped[UUID] = mapped_column(ForeignKey("dataset_snapshots.id"))
    idempotency_key: Mapped[str] = mapped_column(String(80))
    spec: Mapped[dict] = mapped_column(JSONB)
    deployments: Mapped[dict] = mapped_column(JSONB)
    scoring_strategy: Mapped[str] = mapped_column(String(32), server_default="deterministic_v1")
    status: Mapped[str] = mapped_column(String(16), server_default="queued")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    next_dispatch_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class EvaluationCell(Base):
    __tablename__ = "evaluation_cells"
    __table_args__ = (
        ForeignKeyConstraint(
            ["run_id", "snapshot_id"],
            ["evaluation_runs.id", "evaluation_runs.snapshot_id"],
            ondelete="CASCADE",
            name="fk_eval_cell_run_snapshot",
        ),
        ForeignKeyConstraint(
            ["snapshot_id", "case_identifier"],
            ["dataset_cases.snapshot_id", "dataset_cases.identifier"],
            name="fk_eval_cell_case",
        ),
        UniqueConstraint(
            "run_id", "prompt_version_id", "model", "case_identifier", name="uq_eval_cell_matrix"
        ),
        Index("ix_eval_cells_run_status", "run_id", "status", "id"),
        Index("ix_eval_cells_expiry", "status", "lease_until"),
        CheckConstraint(
            "status IN ('queued','claimed','dispatched','scored','failed',"
            "'indeterminate','cancelled')",
            name="ck_eval_cell_status",
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True)
    run_id: Mapped[UUID]
    snapshot_id: Mapped[UUID]
    case_identifier: Mapped[str] = mapped_column(String(64))
    prompt_version_id: Mapped[UUID] = mapped_column(ForeignKey("prompt_versions.id"))
    prompt_version: Mapped[int]
    model: Mapped[str] = mapped_column(String(100))
    request_id: Mapped[str] = mapped_column(String(32), unique=True)
    status: Mapped[str] = mapped_column(String(16), server_default="queued")
    lease_id: Mapped[UUID | None]
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    execution: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    correct: Mapped[bool | None]
    score_reason: Mapped[str | None] = mapped_column(String(32))
    failure: Mapped[str | None] = mapped_column(String(64))
    latency_ms: Mapped[float | None]
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
