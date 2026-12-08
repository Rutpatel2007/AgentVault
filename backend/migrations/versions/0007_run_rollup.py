"""Phase 4.5: parent-run cost roll-up.

- dow_reservations.rollup_ids: ancestor run budget rows a reservation is also charged to (money only;
  their request counts are not touched). Lets a parent run's budget bound its whole subtree.
- dow_projects.run_child_limit: default cap on how many child runs one run may create (amplification guard).
  A run's own cap can be set with PUT /admin/projects/{id}/budgets {scope_type: run, child_limit}.

Revision ID: 0007_run_rollup
Revises: 0006_operators
Create Date: 2026-12-01
"""
from alembic import op
import sqlalchemy as sa

revision = "0007_run_rollup"
down_revision = "0006_operators"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("dow_reservations") as r:
        r.add_column(sa.Column("rollup_ids", sa.JSON, nullable=True))
    with op.batch_alter_table("dow_projects") as p:
        p.add_column(sa.Column("run_child_limit", sa.Integer, nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("dow_projects") as p:
        p.drop_column("run_child_limit")
    with op.batch_alter_table("dow_reservations") as r:
        r.drop_column("rollup_ids")
