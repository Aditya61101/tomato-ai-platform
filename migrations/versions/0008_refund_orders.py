"""Synthetic order and resolution records for the reference application."""

import sqlalchemy as sa
from alembic import op

revision = "0008_refund_orders"
down_revision = "0007_score_reason"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "refund_orders",
        sa.Column("id", sa.String(16), primary_key=True),
        sa.Column("owner", sa.String(32), nullable=False),
        sa.Column("item", sa.String(64), nullable=False),
        sa.Column("amount", sa.Integer(), nullable=False),
        sa.Column("verified", sa.Boolean(), nullable=False),
        sa.Column("reported_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("reference", sa.Uuid(), unique=True),
        sa.Column("expires_at", sa.DateTime(timezone=True)),
        sa.Column("quoted_amount", sa.Integer()),
        sa.Column("resolved_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint("amount > 0", name="ck_refund_amount"),
        sa.CheckConstraint(
            "state in ('open','pending','refunded','escalated')", name="ck_refund_state"
        ),
    )


def downgrade():
    op.drop_table("refund_orders")
