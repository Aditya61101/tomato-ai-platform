"""Preserve evidence for separate INR charge reconciliation."""

import sqlalchemy as sa
from alembic import op

revision = "0003_usage_charge_evidence"
down_revision = "0002_accounting_observability"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("usage_ledger", sa.Column("charge_reconciled_at", sa.DateTime(timezone=True)))
    op.add_column("usage_ledger", sa.Column("charge_evidence_ref", sa.String(length=120)))


def downgrade() -> None:
    op.drop_column("usage_ledger", "charge_evidence_ref")
    op.drop_column("usage_ledger", "charge_reconciled_at")
