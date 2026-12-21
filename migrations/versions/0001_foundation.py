"""Enable vector support and create the team and key tables."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import ARRAY

revision = "0001_foundation"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.create_table(
        "teams",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column(
            "default_routing_policy", sa.String(20), nullable=False, server_default="cheapest"
        ),
        sa.Column("budget_inr", sa.Numeric(18, 6)),
        sa.Column("budget_tokens", sa.BigInteger()),
        sa.Column(
            "blocked_topics", ARRAY(sa.String(120)), nullable=False, server_default=sa.text("'{}'")
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.CheckConstraint("length(trim(name)) > 0", name="ck_teams_name"),
        sa.CheckConstraint(
            "default_routing_policy IN ('cheapest', 'fastest', 'best_quality')",
            name="ck_teams_routing_policy",
        ),
        sa.CheckConstraint(
            "budget_inr >= 0 AND budget_inr < 'Infinity'", name="ck_teams_budget_inr"
        ),
        sa.CheckConstraint("budget_tokens >= 0", name="ck_teams_budget_tokens"),
        sa.CheckConstraint("cardinality(blocked_topics) <= 100", name="ck_teams_blocked_topics"),
    )
    op.create_table(
        "api_keys",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "team_id", sa.Uuid(), sa.ForeignKey("teams.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("digest", sa.String(64), unique=True, nullable=False),
        sa.Column("prefix", sa.String(16), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("rpm", sa.Integer(), nullable=False, server_default="60"),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint("length(trim(name)) > 0", name="ck_api_keys_name"),
        sa.CheckConstraint("rpm > 0", name="ck_api_keys_rpm"),
        sa.CheckConstraint("digest ~ '^[0-9a-f]{64}$'", name="ck_api_keys_digest"),
        sa.CheckConstraint("prefix ~ '^tmt_[0-9a-f]{12}$'", name="ck_api_keys_prefix"),
    )
    op.create_index("ix_api_keys_team_id", "api_keys", ["team_id"])


def downgrade() -> None:
    op.drop_index("ix_api_keys_team_id", table_name="api_keys")
    op.drop_table("api_keys")
    op.drop_table("teams")
    # The extension may have been installed independently by the database administrator.
