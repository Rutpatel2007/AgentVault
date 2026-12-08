"""Budget windows (daily / monthly) and per-key budgets.

Real incidents are about the *rate* of loss (a stolen key: ~$180/month normal spend became $82K in
48h), so a lifetime cap alone is not enough. Each scope can now hold one budget row per period.

Revision ID: 0003_budget_windows_and_keys
Revises: 0002_dashboard_tables
Create Date: 2026-11-30
"""
from alembic import op
import sqlalchemy as sa

revision = "0003_budget_windows_and_keys"
down_revision = "0002_dashboard_tables"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("dow_budgets") as b:
        b.add_column(sa.Column("period", sa.String(10), nullable=False, server_default="total"))
        b.add_column(sa.Column("window_start", sa.DateTime(timezone=True), nullable=True))
        b.drop_constraint("uq_dow_budget_scope", type_="unique")
        b.create_unique_constraint("uq_dow_budget_scope_period", ["project_id", "scope_type", "scope_key", "period"])
    with op.batch_alter_table("dow_projects") as p:
        p.add_column(sa.Column("key_daily_budget_micros", sa.BigInteger, nullable=True))
    with op.batch_alter_table("dow_requests") as r:
        r.add_column(sa.Column("overage_micros", sa.BigInteger, nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("dow_requests") as r:
        r.drop_column("overage_micros")
    with op.batch_alter_table("dow_projects") as p:
        p.drop_column("key_daily_budget_micros")
    op.execute("DELETE FROM dow_budgets WHERE period <> 'total'")
    with op.batch_alter_table("dow_budgets") as b:
        b.drop_constraint("uq_dow_budget_scope_period", type_="unique")
        b.create_unique_constraint("uq_dow_budget_scope", ["project_id", "scope_type", "scope_key"])
        b.drop_column("window_start")
        b.drop_column("period")
