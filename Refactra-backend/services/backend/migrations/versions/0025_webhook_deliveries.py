"""GitHub webhook delivery IDs seen recently, so a replayed delivery is ignored."""

import sqlalchemy as sa
from alembic import op

revision = "0025_webhook_deliveries"
down_revision = "0024_run_titles"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "github_webhook_deliveries",
        sa.Column("delivery_id", sa.String(64), primary_key=True),
        sa.Column(
            "received_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )
    op.create_index(
        "ix_github_webhook_deliveries_received", "github_webhook_deliveries", ["received_at"]
    )


def downgrade():
    op.drop_index("ix_github_webhook_deliveries_received", "github_webhook_deliveries")
    op.drop_table("github_webhook_deliveries")
