"""Operator second factor (TOTP).

dow_operators gains totp_secret, totp_enabled and totp_last_step (replay protection).

Revision ID: 0013_operator_mfa
Revises: 0012_audit_chain
Create Date: 2026-12-08
"""
from alembic import op
import sqlalchemy as sa

revision = "0013_operator_mfa"
down_revision = "0012_audit_chain"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("dow_operators") as t:
        t.add_column(sa.Column("totp_secret", sa.String(64), nullable=True))
        t.add_column(sa.Column("totp_enabled", sa.Boolean(), nullable=False, server_default=sa.false()))
        t.add_column(sa.Column("totp_last_step", sa.BigInteger(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("dow_operators") as t:
        t.drop_column("totp_last_step")
        t.drop_column("totp_enabled")
        t.drop_column("totp_secret")
