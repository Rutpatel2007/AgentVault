"""Stage B: Digital Twin fails closed.

projects.twin_policy: the operator-configured Digital Twin policy (JSON over the engine defaults).
dow_run_predictions gains the operator resolution of a run that was HELD because no plan was admissible
(status held -> open | rejected): who resolved it, when, and what they decided.

Revision ID: 0011_twin_fail_closed
Revises: 0010_twin_plans
Create Date: 2026-12-01
"""
from alembic import op
import sqlalchemy as sa

revision = "0011_twin_fail_closed"
down_revision = "0010_twin_plans"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("dow_projects") as t:
        t.add_column(sa.Column("twin_policy", sa.JSON(), nullable=True))
    with op.batch_alter_table("dow_run_predictions") as t:
        t.add_column(sa.Column("resolved_by", sa.String(200), nullable=True))
        t.add_column(sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True))
        t.add_column(sa.Column("resolution", sa.JSON(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("dow_run_predictions") as t:
        t.drop_column("resolution")
        t.drop_column("resolved_at")
        t.drop_column("resolved_by")
    with op.batch_alter_table("dow_projects") as t:
        t.drop_column("twin_policy")
