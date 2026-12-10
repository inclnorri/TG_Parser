"""Добровольные подписки и журнал новых результатов разбора."""

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("user_criteria", sa.Column("notify_since", sa.DateTime))
    op.add_column(
        "user_criteria", sa.Column("notify_cursor", sa.Integer, nullable=False, server_default="0")
    )
    op.create_table(
        "listing_events",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("raw_id", sa.Integer, sa.ForeignKey("raw_messages.id"), nullable=False),
    )


def downgrade():
    op.drop_table("listing_events")
    with op.batch_alter_table("user_criteria") as batch:
        batch.drop_column("notify_cursor")
        batch.drop_column("notify_since")
