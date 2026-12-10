"""Личный доступ, критерии пользователей и журнал выдачи."""

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "bot_owner",
        sa.Column("slot", sa.Integer, primary_key=True),
        sa.CheckConstraint("slot = 1"),
        sa.Column("user_id", sa.BigInteger, nullable=False),
    )
    op.create_table(
        "user_criteria",
        sa.Column("user_id", sa.BigInteger, primary_key=True, autoincrement=False),
        sa.Column("chat_id", sa.BigInteger, nullable=False),
        sa.Column("criteria_json", sa.JSON(none_as_null=True)),
        sa.Column("updated_at", sa.DateTime, nullable=False),
        sa.Column("is_active", sa.Boolean, nullable=False),
    )
    op.create_table(
        "shown",
        sa.Column(
            "user_id", sa.BigInteger, sa.ForeignKey("user_criteria.user_id"), primary_key=True
        ),
        sa.Column("listing_id", sa.Integer, sa.ForeignKey("raw_messages.id"), primary_key=True),
        sa.Column("shown_at", sa.DateTime, nullable=False),
        sa.Column("status", sa.String, nullable=False),
    )


def downgrade():
    op.drop_table("shown")
    op.drop_table("user_criteria")
    op.drop_table("bot_owner")
