"""Track invitation delivery on the waitlist entry."""

import sqlalchemy as sa
from alembic import op

revision = "0026_waitlist_invitation_email"
down_revision = "0025_webhook_deliveries"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("user_access", sa.Column("invitation_email", sa.String(254)))
    op.add_column("user_access", sa.Column("invitation_delivery", sa.String(16)))
    op.add_column(
        "user_access",
        sa.Column("invitation_attempt", sa.Integer(), server_default="0", nullable=False),
    )
    op.add_column("user_access", sa.Column("invitation_started_at", sa.DateTime(timezone=True)))


def downgrade():
    op.drop_column("user_access", "invitation_started_at")
    op.drop_column("user_access", "invitation_attempt")
    op.drop_column("user_access", "invitation_delivery")
    op.drop_column("user_access", "invitation_email")
