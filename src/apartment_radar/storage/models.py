import sqlalchemy as sa

metadata = sa.MetaData()
bot_owner = sa.Table(
    "bot_owner",
    metadata,
    sa.Column("slot", sa.Integer, primary_key=True),
    sa.CheckConstraint("slot = 1"),
    sa.Column("user_id", sa.BigInteger, nullable=False),
)
user_criteria = sa.Table(
    "user_criteria",
    metadata,
    sa.Column("user_id", sa.BigInteger, primary_key=True, autoincrement=False),
    sa.Column("chat_id", sa.BigInteger, nullable=False),
    sa.Column("criteria_json", sa.JSON(none_as_null=True)),
    sa.Column("updated_at", sa.DateTime, nullable=False),
    sa.Column("is_active", sa.Boolean, nullable=False),
    sa.Column("notify_since", sa.DateTime),
    sa.Column("notify_cursor", sa.Integer, nullable=False, server_default="0"),
)
listing_events = sa.Table(
    "listing_events",
    metadata,
    sa.Column("id", sa.Integer, primary_key=True),
    sa.Column("raw_id", sa.ForeignKey("raw_messages.id"), nullable=False),
)
shown = sa.Table(
    "shown",
    metadata,
    sa.Column("user_id", sa.ForeignKey("user_criteria.user_id"), primary_key=True),
    sa.Column("listing_id", sa.ForeignKey("raw_messages.id"), primary_key=True),
    sa.Column("shown_at", sa.DateTime, nullable=False),
    sa.Column("status", sa.String, nullable=False),
)
excluded = sa.Table(
    "excluded_revisions",
    metadata,
    sa.Column("raw_id", sa.ForeignKey("raw_messages.id"), primary_key=True),
    sa.Column("parser_version", sa.String, primary_key=True),
)
edits = sa.Table(
    "manual_edits",
    metadata,
    sa.Column("key", sa.String, primary_key=True),
    sa.Column("value", sa.JSON, nullable=False),
)
geo_cache = sa.Table(
    "geo_cache",
    metadata,
    sa.Column("key", sa.String, primary_key=True),
    sa.Column("value", sa.JSON, nullable=False),
)
profiles = sa.Table(
    "criteria_profiles",
    metadata,
    sa.Column("user_id", sa.BigInteger, primary_key=True, autoincrement=False),
    sa.Column("version", sa.Integer, primary_key=True),
    sa.Column("config", sa.JSON, nullable=False),
    sa.Column("active", sa.Boolean, nullable=False),
)
channels = sa.Table(
    "channels",
    metadata,
    sa.Column("telegram_id", sa.BigInteger, primary_key=True, autoincrement=False),
    sa.Column("username", sa.String),
    sa.Column("topic", sa.String, nullable=False),
    sa.Column("last_msg_id", sa.Integer, nullable=False, server_default="0"),
)
raw = sa.Table(
    "raw_messages",
    metadata,
    sa.Column("id", sa.Integer, primary_key=True),
    sa.Column("channel_id", sa.ForeignKey("channels.telegram_id"), nullable=False),
    sa.Column("msg_id", sa.Integer, nullable=False),
    sa.Column("kind", sa.String, nullable=False),
    sa.Column("revision", sa.String(64), nullable=False),
    sa.Column("posted_at", sa.DateTime, index=True),
    sa.Column("edited_at", sa.DateTime),
    sa.Column("collected_at", sa.DateTime, nullable=False),
    sa.Column("text", sa.Text, nullable=False),
    sa.Column("media_refs", sa.JSON, nullable=False),
    sa.Column("forwarded_ref", sa.JSON, nullable=False),
    sa.Column("permalink", sa.String, nullable=False),
    sa.UniqueConstraint("channel_id", "msg_id", "revision"),
)
listings = sa.Table(
    "listings",
    metadata,
    sa.Column("raw_id", sa.ForeignKey("raw_messages.id"), primary_key=True),
    sa.Column("parser_version", sa.String, primary_key=True),
    sa.Column("fields", sa.JSON, nullable=False),
)
joins = sa.Table(
    "subscription_attempts",
    metadata,
    sa.Column("id", sa.Integer, primary_key=True),
    sa.Column("attempted_at", sa.DateTime, nullable=False, index=True),
)
