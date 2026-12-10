"""Сырые события, версии разбора, профиль и лимиты подписок."""

import sqlalchemy as sa
from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "criteria_profiles",
        sa.Column("user_id", sa.BigInteger, primary_key=True, autoincrement=False),
        sa.Column("version", sa.Integer, primary_key=True),
        sa.Column("config", sa.JSON, nullable=False),
        sa.Column("active", sa.Boolean, nullable=False),
    )
    op.create_table(
        "channels",
        sa.Column("telegram_id", sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column("username", sa.String(), nullable=True),
        sa.Column("topic", sa.String(), nullable=False),
        sa.Column("last_msg_id", sa.Integer(), server_default="0", nullable=False),
        sa.PrimaryKeyConstraint("telegram_id"),
    )
    op.create_table(
        "subscription_attempts",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("attempted_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_subscription_attempts_attempted_at"),
        "subscription_attempts",
        ["attempted_at"],
        unique=False,
    )
    op.create_table(
        "raw_messages",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("channel_id", sa.BigInteger(), nullable=False),
        sa.Column("msg_id", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("revision", sa.String(length=64), nullable=False),
        sa.Column("posted_at", sa.DateTime(), nullable=True),
        sa.Column("edited_at", sa.DateTime(), nullable=True),
        sa.Column("collected_at", sa.DateTime(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("media_refs", sa.JSON(), nullable=False),
        sa.Column("forwarded_ref", sa.JSON(), nullable=False),
        sa.Column("permalink", sa.String(), nullable=False),
        sa.ForeignKeyConstraint(
            ["channel_id"],
            ["channels.telegram_id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("channel_id", "msg_id", "revision"),
    )
    op.create_index(op.f("ix_raw_messages_posted_at"), "raw_messages", ["posted_at"], unique=False)
    op.create_table(
        "listings",
        sa.Column("raw_id", sa.Integer(), nullable=False),
        sa.Column("parser_version", sa.String(), nullable=False),
        sa.Column("fields", sa.JSON(), nullable=False),
        sa.ForeignKeyConstraint(
            ["raw_id"],
            ["raw_messages.id"],
        ),
        sa.PrimaryKeyConstraint("raw_id", "parser_version"),
    )
    if op.get_bind().dialect.name == "sqlite":
        for action in ("UPDATE", "DELETE"):
            op.execute(f"""CREATE TRIGGER raw_forbid_{action.lower()} BEFORE {action}
                ON raw_messages BEGIN SELECT RAISE(ABORT, 'append-only'); END""")


def downgrade():
    op.drop_table("criteria_profiles")
    op.drop_table("listings")
    op.drop_index(op.f("ix_raw_messages_posted_at"), table_name="raw_messages")
    op.drop_table("raw_messages")
    op.drop_index(op.f("ix_subscription_attempts_attempted_at"), table_name="subscription_attempts")
    op.drop_table("subscription_attempts")
    op.drop_table("channels")
