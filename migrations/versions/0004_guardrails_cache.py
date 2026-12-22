"""Add semantic cache, embedding accounting and guardrail traces."""

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import VECTOR
from sqlalchemy.dialects.postgresql import JSONB

revision = "0004_guardrails_cache"
down_revision = "0003_usage_charge_evidence"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "usage_reservations",
        sa.Column("operation_kind", sa.String(16), server_default="generation", nullable=False),
    )
    op.drop_constraint("ck_reservation_estimate", "usage_reservations", type_="check")
    op.create_check_constraint(
        "ck_reservation_estimate",
        "usage_reservations",
        "attempt > 0 AND estimated_input > 0 AND "
        "((operation_kind = 'generation' AND output_limit > 0) OR "
        "(operation_kind = 'embedding' AND output_limit = 0))",
    )
    op.add_column(
        "traces",
        sa.Column("details", JSONB(), server_default=sa.text("'{}'::jsonb"), nullable=False),
    )
    op.create_table(
        "semantic_cache_entries",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "team_id", sa.Uuid(), sa.ForeignKey("teams.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("compatibility", sa.String(64), nullable=False),
        sa.Column("intent", sa.String(64), nullable=False),
        sa.Column("embedding_deployment", sa.String(200), nullable=False),
        sa.Column("dimensions", sa.Integer(), nullable=False),
        sa.Column("embedding", VECTOR(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("provider", sa.String(32), nullable=False),
        sa.Column("route", sa.String(100), nullable=False),
        sa.Column("model", sa.String(200), nullable=False),
        sa.Column("policy_version", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("team_id", "compatibility", "fingerprint", name="uq_cache_fingerprint"),
        sa.CheckConstraint(
            "dimensions > 0 AND vector_dims(embedding) = dimensions", name="ck_cache_dimensions"
        ),
        sa.CheckConstraint("expires_at > created_at", name="ck_cache_expiry"),
    )
    op.create_index(
        "ix_cache_match",
        "semantic_cache_entries",
        ["team_id", "compatibility", "intent", "expires_at"],
    )
    op.create_index("ix_cache_expiry", "semantic_cache_entries", ["expires_at"])


def downgrade() -> None:
    # Phase 2 cannot represent input-only operations. Keep the financial ledger intact.
    if op.get_bind().scalar(
        sa.text(
            "SELECT EXISTS (SELECT 1 FROM usage_reservations WHERE operation_kind = 'embedding')"
        )
    ):
        raise RuntimeError("Phase 2 cannot represent existing embedding accounting records.")
    op.drop_table("semantic_cache_entries")
    op.drop_column("traces", "details")
    op.drop_constraint("ck_reservation_estimate", "usage_reservations", type_="check")
    op.create_check_constraint(
        "ck_reservation_estimate",
        "usage_reservations",
        "attempt > 0 AND estimated_input > 0 AND output_limit > 0",
    )
    op.drop_column("usage_reservations", "operation_kind")
