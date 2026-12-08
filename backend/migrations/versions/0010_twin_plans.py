"""Phase 4.8: Digital Twin live comparison.

dow_run_predictions keeps, from before the run's first request, all three plans the twin generated (their
assumptions, LLM cost envelope, the twin's policy verdict and the gateway's own policy check), how the plan was
selected, and the margin used for the enforced budget. Older rows keep NULL here.

Revision ID: 0010_twin_plans
Revises: 0009_security_lab
Create Date: 2026-12-01
"""
from alembic import op
import sqlalchemy as sa

revision = "0010_twin_plans"
down_revision = "0009_security_lab"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("dow_run_predictions") as t:
        t.add_column(sa.Column("plans", sa.JSON(), nullable=True))
        t.add_column(sa.Column("selection", sa.JSON(), nullable=True))
        t.add_column(sa.Column("margin", sa.Float(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("dow_run_predictions") as t:
        t.drop_column("margin")
        t.drop_column("selection")
        t.drop_column("plans")
