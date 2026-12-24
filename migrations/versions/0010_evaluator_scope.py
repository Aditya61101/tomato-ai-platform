"""Persist which teams were provisioned by the public evaluator."""

import sqlalchemy as sa
from alembic import op

revision = "0010_evaluator_scope"
down_revision = "0009_refund_memory"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "teams", sa.Column("is_evaluator", sa.Boolean(), server_default=sa.false(), nullable=False)
    )
    # The original hook inserted the team and key in the same transaction.
    # PostgreSQL's now() defaults match even if the team was later renamed.
    op.execute(
        "UPDATE teams SET is_evaluator = true "
        "WHERE EXISTS (SELECT 1 FROM api_keys "
        "WHERE team_id = teams.id AND name = 'Evaluator key' "
        "AND (created_at = teams.created_at OR "
        "teams.name ~ '^Evaluator [0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-"
        "[89ab][0-9a-f]{3}-[0-9a-f]{12}$'))"
    )
    op.create_index("ix_teams_evaluator", "teams", ["id"], postgresql_where=sa.text("is_evaluator"))


def downgrade():
    op.drop_index("ix_teams_evaluator", table_name="teams")
    op.drop_column("teams", "is_evaluator")
