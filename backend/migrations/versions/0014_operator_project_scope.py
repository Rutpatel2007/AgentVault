"""Per-project operator scope.

dow_operators gains project_ids (JSON list). Null keeps today's behaviour: every project.

Revision ID: 0014_operator_project_scope
Revises: 0013_operator_mfa
Create Date: 2026-12-08
"""
from alembic import op
import sqlalchemy as sa

revision = "0014_operator_project_scope"
down_revision = "0013_operator_mfa"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("dow_operators") as t:
        t.add_column(sa.Column("project_ids", sa.JSON(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("dow_operators") as t:
        t.drop_column("project_ids")
