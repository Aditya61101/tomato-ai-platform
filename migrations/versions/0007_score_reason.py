"""Keep historical comparisons intact while adding optional scoring diagnostics."""

import sqlalchemy as sa
from alembic import op

revision = "0007_score_reason"
down_revision = "0006_evaluation_runs"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("evaluation_cells", sa.Column("score_reason", sa.String(32), nullable=True))


def downgrade():
    op.drop_column("evaluation_cells", "score_reason")
