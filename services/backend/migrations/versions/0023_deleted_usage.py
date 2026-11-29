"""Usage kept from deleted accounts, so deleting and signing in again cannot reset limits."""

import sqlalchemy as sa
from alembic import op

revision = "0023_deleted_usage"
down_revision = "0022_user_access"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "deleted_usage",
        # A keyed one-way fingerprint of the GitHub user ID; never the login or the ID itself.
        sa.Column("user_key", sa.String(64), primary_key=True),
        sa.Column("budget_month", sa.Date(), nullable=False),
        sa.Column("cost_usd", sa.Numeric(14, 6), nullable=False),
        sa.Column("usage_day", sa.Date(), nullable=False),
        sa.Column("runs", sa.Integer(), nullable=False),
        sa.CheckConstraint("runs >= 0 AND cost_usd >= 0", name="ck_deleted_usage_amounts"),
    )


def downgrade():
    op.drop_table("deleted_usage")
