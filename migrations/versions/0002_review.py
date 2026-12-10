"""Исправления пользователя, кэш гео и отметки отсеянных редакций."""

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "excluded_revisions",
        sa.Column("raw_id", sa.Integer, sa.ForeignKey("raw_messages.id"), primary_key=True),
        sa.Column("parser_version", sa.String, primary_key=True),
    )
    for name in ("manual_edits", "geo_cache"):
        op.create_table(
            name,
            sa.Column("key", sa.String, primary_key=True),
            sa.Column("value", sa.JSON, nullable=False),
        )


def downgrade():
    for name in ("geo_cache", "manual_edits", "excluded_revisions"):
        op.drop_table(name)
