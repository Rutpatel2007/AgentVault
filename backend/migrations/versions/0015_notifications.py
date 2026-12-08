"""Notifications: channels (Slack, signed webhooks) and a delivery outbox.

Revision ID: 0015_notifications
Revises: 0014_operator_project_scope
Create Date: 2026-12-09
"""
from alembic import op
import sqlalchemy as sa

revision = "0015_notifications"
down_revision = "0014_operator_project_scope"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "dow_notification_channels",
        sa.Column("id", sa.String(40), primary_key=True),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("secret", sa.String(100), nullable=True),
        sa.Column("project_id", sa.String(40), sa.ForeignKey("dow_projects.id"), nullable=True),
        sa.Column("events", sa.JSON(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("created_by", sa.String(200), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "dow_notifications",
        sa.Column("id", sa.String(40), primary_key=True),
        sa.Column("channel_id", sa.String(40), nullable=False),
        sa.Column("project_id", sa.String(40), nullable=True),
        sa.Column("event", sa.String(40), nullable=False),
        sa.Column("dedupe_key", sa.String(40), nullable=False, unique=True),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("claim", sa.String(32), nullable=True),
        sa.Column("claimed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.String(100), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_dow_notifications_channel_id", "dow_notifications", ["channel_id"])
    op.create_index("ix_dow_notifications_due", "dow_notifications", ["status", "next_attempt_at"])


def downgrade() -> None:
    op.drop_index("ix_dow_notifications_due", table_name="dow_notifications")
    op.drop_index("ix_dow_notifications_channel_id", table_name="dow_notifications")
    op.drop_table("dow_notifications")
    op.drop_table("dow_notification_channels")
