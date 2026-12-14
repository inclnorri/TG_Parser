"""Раздельные профили, карточки и источники без изменения старых критериев."""

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = depends_on = None

metadata = sa.MetaData()
sa.Table("user_criteria", metadata, sa.Column("user_id", sa.BigInteger, primary_key=True))
sa.Table("raw_messages", metadata, sa.Column("id", sa.Integer, primary_key=True))

daily = sa.Table(
    "daily_profiles",
    metadata,
    sa.Column("user_id", sa.ForeignKey("user_criteria.user_id"), primary_key=True),
    sa.Column("criteria_json", sa.JSON(none_as_null=True)),
    sa.Column("updated_at", sa.DateTime, nullable=False),
    sa.Column("notify_since", sa.DateTime),
    sa.Column("notify_cursor", sa.Integer, nullable=False, server_default="0"),
)
personal = sa.Table(
    "personal",
    metadata,
    sa.Column("user_id", sa.ForeignKey("user_criteria.user_id"), primary_key=True),
    sa.Column("mode", sa.String, primary_key=True),
    sa.Column("listing_id", sa.ForeignKey("raw_messages.id"), primary_key=True),
    sa.Column("favorite", sa.Boolean, nullable=False, server_default="0"),
    sa.Column("status", sa.Integer, nullable=False, server_default="0"),
    sa.Column("note", sa.String, nullable=False, server_default=""),
)
hidden = sa.Table(
    "hidden",
    metadata,
    sa.Column("user_id", sa.ForeignKey("user_criteria.user_id"), primary_key=True),
    sa.Column("kind", sa.String, primary_key=True),
    sa.Column("digest", sa.String, primary_key=True),
)
reasons = sa.Table(
    "reasons",
    metadata,
    sa.Column("user_id", sa.ForeignKey("user_criteria.user_id"), primary_key=True),
    sa.Column("mode", sa.String, primary_key=True),
    sa.Column("listing_id", sa.ForeignKey("raw_messages.id"), primary_key=True),
    sa.Column("reason", sa.String, nullable=False),
)
feeds = sa.Table(
    "managed_channels",
    metadata,
    sa.Column("name", sa.String, primary_key=True),
    sa.Column("segment", sa.String, nullable=False),
    sa.Column("enabled", sa.Boolean, nullable=False),
)
preferences = sa.Table(
    "preferences",
    metadata,
    sa.Column("key", sa.String, primary_key=True),
    sa.Column("value", sa.JSON, nullable=False),
)
observations = sa.Table(
    "observations",
    metadata,
    sa.Column("channel_id", sa.BigInteger, primary_key=True),
    sa.Column("msg_id", sa.Integer, primary_key=True),
    sa.Column("seen", sa.DateTime, nullable=False),
    sa.Column("tracks_deletion", sa.Boolean, nullable=False),
    sa.Column("photos", sa.JSON, nullable=False),
)
pushes = sa.Table(
    "pushes",
    metadata,
    sa.Column("user_id", sa.ForeignKey("user_criteria.user_id"), primary_key=True),
    sa.Column("listing_id", sa.ForeignKey("raw_messages.id"), primary_key=True),
    sa.Column("mode", sa.String, nullable=False),
    sa.Column("window", sa.DateTime, nullable=False, index=True),
    sa.Column("state", sa.String, nullable=False),
)

tables = [daily, personal, hidden, reasons, feeds, preferences, observations, pushes]


def upgrade():
    op.add_column(
        "user_criteria", sa.Column("mode", sa.String, nullable=False, server_default="long")
    )
    op.add_column("user_criteria", sa.Column("exported_at", sa.DateTime))
    metadata.create_all(op.get_bind(), tables=tables, checkfirst=False)


def downgrade():
    metadata.drop_all(op.get_bind(), tables=tables, checkfirst=False)
    op.drop_column("user_criteria", "exported_at")
    op.drop_column("user_criteria", "mode")
