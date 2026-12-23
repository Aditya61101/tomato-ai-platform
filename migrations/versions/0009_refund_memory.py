"""Bounded refund conversations and explicit declines."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0009_refund_memory"
down_revision = "0008_refund_orders"
branch_labels = None
depends_on = None
TABLE = "refund_orders"


def upgrade():
    for name, kind in (
        ("conversation_id", sa.Uuid()),
        ("conversation_until", sa.DateTime(timezone=True)),
        ("history", JSONB()),
        ("turn_id", sa.Uuid()),
        ("turn_until", sa.DateTime(timezone=True)),
    ):
        op.add_column(TABLE, sa.Column(name, kind, nullable=True))
    op.create_unique_constraint("uq_refund_conversation", TABLE, ["conversation_id"])
    op.drop_constraint("ck_refund_state", TABLE, type_="check")
    op.create_check_constraint(
        "ck_refund_state", TABLE, "state in ('open','pending','refunded','escalated','declined')"
    )


def downgrade():
    op.execute(
        "UPDATE refund_orders SET state='open',reference=NULL,quoted_amount=NULL,"
        "resolved_at=NULL WHERE state='declined'"
    )
    op.drop_constraint("ck_refund_state", TABLE, type_="check")
    op.create_check_constraint(
        "ck_refund_state", TABLE, "state in ('open','pending','refunded','escalated')"
    )
    op.drop_constraint("uq_refund_conversation", TABLE, type_="unique")
    for name in ("turn_until", "turn_id", "history", "conversation_until", "conversation_id"):
        op.drop_column(TABLE, name)
