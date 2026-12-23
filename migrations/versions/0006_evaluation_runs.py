"""Add durable evaluation runs and leased result cells."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0006_evaluation_runs"
down_revision = "0005_prompts_datasets"
branch_labels = None
depends_on = None


def timestamp(name: str, *, default: bool = False) -> sa.Column:
    return sa.Column(
        name,
        sa.DateTime(timezone=True),
        nullable=not default,
        server_default=sa.func.now() if default else None,
    )


def upgrade() -> None:
    op.create_table(
        "evaluation_runs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("team_id", sa.Uuid(), sa.ForeignKey("teams.id"), nullable=False),
        sa.Column("key_id", sa.Uuid(), sa.ForeignKey("api_keys.id"), nullable=False),
        sa.Column("prompt_id", sa.Uuid(), sa.ForeignKey("prompts.id"), nullable=False),
        sa.Column("snapshot_id", sa.Uuid(), sa.ForeignKey("dataset_snapshots.id"), nullable=False),
        sa.Column("idempotency_key", sa.String(80), nullable=False),
        sa.Column("spec", JSONB, nullable=False),
        sa.Column("deployments", JSONB, nullable=False),
        sa.Column(
            "scoring_strategy", sa.String(32), nullable=False, server_default="deterministic_v1"
        ),
        sa.Column("status", sa.String(16), nullable=False, server_default="queued"),
        timestamp("created_at", default=True),
        timestamp("started_at"),
        timestamp("completed_at"),
        timestamp("next_dispatch_at", default=True),
        sa.UniqueConstraint("team_id", "idempotency_key", name="uq_eval_run_idempotency"),
        sa.UniqueConstraint("id", "snapshot_id", name="uq_eval_run_snapshot"),
        sa.CheckConstraint(
            "status IN ('queued','running','cancelling','completed','cancelled')",
            name="ck_eval_run_status",
        ),
    )
    op.create_index("ix_eval_runs_team_created", "evaluation_runs", ["team_id", "created_at", "id"])
    op.create_index("ix_eval_runs_dispatch", "evaluation_runs", ["status", "next_dispatch_at"])
    op.create_table(
        "evaluation_cells",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("snapshot_id", sa.Uuid(), nullable=False),
        sa.Column("case_identifier", sa.String(64), nullable=False),
        sa.Column(
            "prompt_version_id", sa.Uuid(), sa.ForeignKey("prompt_versions.id"), nullable=False
        ),
        sa.Column("prompt_version", sa.Integer(), nullable=False),
        sa.Column("model", sa.String(100), nullable=False),
        sa.Column("request_id", sa.String(32), nullable=False, unique=True),
        sa.Column("status", sa.String(16), nullable=False, server_default="queued"),
        sa.Column("lease_id", sa.Uuid()),
        timestamp("lease_until"),
        sa.Column("execution", JSONB),
        sa.Column("correct", sa.Boolean()),
        sa.Column("failure", sa.String(64)),
        sa.Column("latency_ms", sa.Float()),
        timestamp("started_at"),
        timestamp("completed_at"),
        sa.ForeignKeyConstraint(
            ["run_id", "snapshot_id"],
            ["evaluation_runs.id", "evaluation_runs.snapshot_id"],
            ondelete="CASCADE",
            name="fk_eval_cell_run_snapshot",
        ),
        sa.ForeignKeyConstraint(
            ["snapshot_id", "case_identifier"],
            ["dataset_cases.snapshot_id", "dataset_cases.identifier"],
            name="fk_eval_cell_case",
        ),
        sa.UniqueConstraint(
            "run_id", "prompt_version_id", "model", "case_identifier", name="uq_eval_cell_matrix"
        ),
        sa.CheckConstraint(
            "status IN ('queued','claimed','dispatched','scored','failed',"
            "'indeterminate','cancelled')",
            name="ck_eval_cell_status",
        ),
    )
    op.create_index("ix_eval_cells_run_status", "evaluation_cells", ["run_id", "status", "id"])
    op.create_index("ix_eval_cells_expiry", "evaluation_cells", ["status", "lease_until"])


def downgrade() -> None:
    op.drop_table("evaluation_cells")
    op.drop_table("evaluation_runs")
