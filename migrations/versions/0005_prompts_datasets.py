"""Add team-scoped prompts, immutable versions and evaluation datasets."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0005_prompts_datasets"
down_revision = "0004_guardrails_cache"
branch_labels = None
depends_on = None


def timestamp(*, wall_clock=False) -> sa.Column:
    return sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.func.clock_timestamp() if wall_clock else sa.func.now(),
    )


def registry_columns():
    return (
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "team_id", sa.Uuid(), sa.ForeignKey("teams.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("identifier", sa.String(64), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("description", sa.Text()),
        timestamp(),
    )


def upgrade() -> None:
    op.create_table(
        "prompts",
        *registry_columns(),
        sa.Column("production_version", sa.Integer()),
        sa.UniqueConstraint("team_id", "identifier", name="uq_prompts_team_identifier"),
    )
    op.create_table(
        "prompt_versions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "prompt_id", sa.Uuid(), sa.ForeignKey("prompts.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("messages", JSONB, nullable=False),
        sa.Column("variables", JSONB, nullable=False),
        sa.Column("description", sa.Text()),
        timestamp(),
        sa.UniqueConstraint("prompt_id", "version", name="uq_prompt_versions_number"),
        sa.CheckConstraint("version > 0", name="ck_prompt_versions_number"),
    )
    op.create_foreign_key(
        "fk_prompts_production_version",
        "prompts",
        "prompt_versions",
        ["id", "production_version"],
        ["prompt_id", "version"],
    )
    op.create_table(
        "prompt_promotions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("prompt_id", sa.Uuid(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("previous_version", sa.Integer()),
        timestamp(wall_clock=True),
        sa.ForeignKeyConstraint(
            ["prompt_id", "version"],
            ["prompt_versions.prompt_id", "prompt_versions.version"],
            name="fk_prompt_promotions_version",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["prompt_id", "previous_version"],
            ["prompt_versions.prompt_id", "prompt_versions.version"],
            name="fk_prompt_promotions_previous_version",
            ondelete="CASCADE",
        ),
    )
    op.create_index(
        "ix_prompt_promotions_order", "prompt_promotions", ["prompt_id", "created_at", "id"]
    )
    op.create_table(
        "evaluation_datasets",
        *registry_columns(),
        sa.UniqueConstraint("team_id", "identifier", name="uq_eval_datasets_team_identifier"),
    )
    op.create_table(
        "dataset_snapshots",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "dataset_id",
            sa.Uuid(),
            sa.ForeignKey("evaluation_datasets.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("case_count", sa.Integer(), nullable=False),
        timestamp(),
        sa.UniqueConstraint("dataset_id", "version", name="uq_dataset_snapshots_number"),
        sa.CheckConstraint("version > 0", name="ck_dataset_snapshots_number"),
        sa.CheckConstraint("case_count BETWEEN 1 AND 200", name="ck_dataset_snapshots_case_count"),
    )
    op.create_table(
        "dataset_cases",
        sa.Column(
            "snapshot_id",
            sa.Uuid(),
            sa.ForeignKey("dataset_snapshots.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("identifier", sa.String(64), primary_key=True),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("data", JSONB, nullable=False),
        sa.UniqueConstraint("snapshot_id", "position", name="uq_dataset_cases_position"),
        sa.CheckConstraint("position BETWEEN 0 AND 199", name="ck_dataset_cases_position"),
    )


def downgrade() -> None:
    op.drop_table("dataset_cases")
    op.drop_table("dataset_snapshots")
    op.drop_table("evaluation_datasets")
    op.drop_table("prompt_promotions")
    op.drop_constraint("fk_prompts_production_version", "prompts", type_="foreignkey")
    op.drop_table("prompt_versions")
    op.drop_table("prompts")
