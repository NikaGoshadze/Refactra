"""A short title per run: written by the model with the first plan, renamable by its owner."""

import sqlalchemy as sa
from alembic import op

revision = "0024_run_titles"
down_revision = "0023_deleted_usage"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("runs", sa.Column("title", sa.String(100)))


def downgrade():
    op.drop_column("runs", "title")
