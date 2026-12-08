"""Gateway ledger: projects, API keys, budgets, reservations, request log.

Revision ID: 0001_gateway_ledger
Revises:
Create Date: 2026-11-30
"""
from alembic import op
import sqlalchemy as sa

revision = "0001_gateway_ledger"
down_revision = None
branch_labels = None
depends_on = None

TS = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "dow_projects",
        sa.Column("id", sa.String(40), primary_key=True),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("status", sa.String(20), nullable=False, server_default="active"),
        sa.Column("allowed_models", sa.JSON, nullable=True),
        sa.Column("default_max_output_tokens", sa.Integer, nullable=False, server_default="1024"),
        sa.Column("max_output_tokens", sa.Integer, nullable=False, server_default="4096"),
        sa.Column("allow_clamp", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("min_output_tokens", sa.Integer, nullable=False, server_default="64"),
        sa.Column("agent_budget_micros", sa.BigInteger, nullable=True),
        sa.Column("run_budget_micros", sa.BigInteger, nullable=True),
        sa.Column("run_request_limit", sa.Integer, nullable=True),
        sa.Column("created_at", TS, nullable=False),
    )
    op.create_table(
        "dow_api_keys",
        sa.Column("id", sa.String(40), primary_key=True),
        sa.Column("project_id", sa.String(40), sa.ForeignKey("dow_projects.id"), nullable=False),
        sa.Column("name", sa.String(200), nullable=False, server_default=""),
        sa.Column("key_prefix", sa.String(32), nullable=False),
        sa.Column("key_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("created_at", TS, nullable=False),
        sa.Column("revoked_at", TS, nullable=True),
        sa.Column("last_used_at", TS, nullable=True),
    )
    op.create_table(
        "dow_budgets",
        sa.Column("id", sa.String(40), primary_key=True),
        sa.Column("project_id", sa.String(40), sa.ForeignKey("dow_projects.id"), nullable=False),
        sa.Column("scope_type", sa.String(20), nullable=False),
        sa.Column("scope_key", sa.String(200), nullable=False, server_default=""),
        sa.Column("parent_key", sa.String(200), nullable=True),
        sa.Column("limit_micros", sa.BigInteger, nullable=True),
        sa.Column("spent_micros", sa.BigInteger, nullable=False, server_default="0"),
        sa.Column("reserved_micros", sa.BigInteger, nullable=False, server_default="0"),
        sa.Column("request_limit", sa.Integer, nullable=True),
        sa.Column("request_count", sa.Integer, nullable=False, server_default="0"),
        sa.Column("status", sa.String(20), nullable=False, server_default="active"),
        sa.Column("created_at", TS, nullable=False),
        sa.Column("updated_at", TS, nullable=False),
        sa.UniqueConstraint("project_id", "scope_type", "scope_key", name="uq_dow_budget_scope"),
        sa.CheckConstraint("spent_micros >= 0 AND reserved_micros >= 0", name="ck_dow_budget_nonneg"),
    )
    op.create_table(
        "dow_reservations",
        sa.Column("id", sa.String(40), primary_key=True),
        sa.Column("project_id", sa.String(40), nullable=False),
        sa.Column("request_id", sa.String(40), nullable=False),
        sa.Column("budget_ids", sa.JSON, nullable=False),
        sa.Column("amount_micros", sa.BigInteger, nullable=False),
        sa.Column("actual_micros", sa.BigInteger, nullable=True),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("created_at", TS, nullable=False),
        sa.Column("expires_at", TS, nullable=False),
        sa.Column("settled_at", TS, nullable=True),
    )
    op.create_index("ix_dow_reservations_request_id", "dow_reservations", ["request_id"])
    op.create_index("ix_dow_reservations_status_expires", "dow_reservations", ["status", "expires_at"])
    op.create_table(
        "dow_requests",
        sa.Column("id", sa.String(40), primary_key=True),
        sa.Column("project_id", sa.String(40), nullable=False),
        sa.Column("api_key_id", sa.String(40), nullable=True),
        sa.Column("agent_id", sa.String(200), nullable=True),
        sa.Column("run_id", sa.String(200), nullable=True),
        sa.Column("parent_run_id", sa.String(200), nullable=True),
        sa.Column("model", sa.String(200), nullable=True),
        sa.Column("stream", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("decision", sa.String(20), nullable=False),
        sa.Column("intervention", sa.String(40), nullable=True),
        sa.Column("reasons", sa.JSON, nullable=True),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("est_input_tokens", sa.Integer, nullable=True),
        sa.Column("max_output_tokens", sa.Integer, nullable=True),
        sa.Column("reserved_micros", sa.BigInteger, nullable=True),
        sa.Column("input_tokens", sa.Integer, nullable=True),
        sa.Column("output_tokens", sa.Integer, nullable=True),
        sa.Column("actual_micros", sa.BigInteger, nullable=True),
        sa.Column("usage_source", sa.String(20), nullable=True),
        sa.Column("upstream_status", sa.Integer, nullable=True),
        sa.Column("overhead_ms", sa.Integer, nullable=True),
        sa.Column("created_at", TS, nullable=False),
        sa.Column("completed_at", TS, nullable=True),
    )
    op.create_index("ix_dow_requests_project_created", "dow_requests", ["project_id", "created_at"])
    op.create_index("ix_dow_requests_run", "dow_requests", ["project_id", "run_id"])


def downgrade() -> None:
    op.drop_table("dow_requests")
    op.drop_table("dow_reservations")
    op.drop_table("dow_budgets")
    op.drop_table("dow_api_keys")
    op.drop_table("dow_projects")
