"""Phase 3: scope-creation limits, budget exceptions (approvals), audit log, pricing attribution.

- dow_budgets.child_count / child_limit: on a key's daily row, how many NEW run/agent scopes the
  key created today and the cap (stops run-id rotation from minting fresh run budgets).
- dow_budgets.extension_micros / extension_expires_at / extension_approval_id: a temporary,
  operator-approved addition to ONE budget row's limit, valid until it expires or the window rolls.
- dow_projects: require_run_id, key_daily_new_scopes, key_requests_per_minute, approval_max_extension_micros,
  approval_ttl_s, warn_at_pct, downgrade_models, reasoning_effort, reasoning_reserve_tokens.
- dow_approvals: approval requests raised when a budget refuses a request.
- dow_audit_events: who changed what (approvals, kills, budgets, keys, policy).
- dow_run_predictions: the Digital Twin's cost prediction for a run, the run limits derived from it,
  and the actual gateway spend when the run completes (to measure prediction error).
- dow_requests.pricing: the price version and rates used, so any charge can be recomputed.
- dow_requests.intervention widened from 40 to 200 characters: two interventions on one request
  ("max_tokens_defaulted,max_tokens_clamped_to_budget") already overflowed it on Postgres.

Revision ID: 0004_enforcement_approvals_audit
Revises: 0003_budget_windows_and_keys
Create Date: 2026-11-30
"""
from alembic import op
import sqlalchemy as sa

revision = "0004_enforcement_approvals_audit"
down_revision = "0003_budget_windows_and_keys"
branch_labels = None
depends_on = None

TS = sa.DateTime(timezone=True)


def upgrade() -> None:
    with op.batch_alter_table("dow_budgets") as b:
        b.add_column(sa.Column("child_count", sa.Integer, nullable=False, server_default="0"))
        b.add_column(sa.Column("child_limit", sa.Integer, nullable=True))
        b.add_column(sa.Column("extension_micros", sa.BigInteger, nullable=False, server_default="0"))
        b.add_column(sa.Column("extension_expires_at", TS, nullable=True))
        b.add_column(sa.Column("extension_approval_id", sa.String(40), nullable=True))
    with op.batch_alter_table("dow_projects") as p:
        p.add_column(sa.Column("require_run_id", sa.Boolean, nullable=False, server_default=sa.text("false")))
        p.add_column(sa.Column("key_daily_new_scopes", sa.Integer, nullable=True))
        p.add_column(sa.Column("approval_max_extension_micros", sa.BigInteger, nullable=True))
        p.add_column(sa.Column("approval_ttl_s", sa.Integer, nullable=False, server_default="86400"))
        p.add_column(sa.Column("key_requests_per_minute", sa.Integer, nullable=True))
        p.add_column(sa.Column("warn_at_pct", sa.Integer, nullable=True))
        p.add_column(sa.Column("downgrade_models", sa.JSON, nullable=True))
        p.add_column(sa.Column("reasoning_effort", sa.String(10), nullable=True))
        p.add_column(sa.Column("reasoning_reserve_tokens", sa.Integer, nullable=True))
    with op.batch_alter_table("dow_requests") as r:
        r.add_column(sa.Column("pricing", sa.JSON, nullable=True))
        r.add_column(sa.Column("approval_id", sa.String(40), nullable=True))
        r.alter_column("intervention", type_=sa.String(200), existing_type=sa.String(40), existing_nullable=True)
    op.create_table(
        "dow_approvals",
        sa.Column("id", sa.String(40), primary_key=True),
        sa.Column("project_id", sa.String(40), sa.ForeignKey("dow_projects.id"), nullable=False),
        sa.Column("budget_id", sa.String(40), sa.ForeignKey("dow_budgets.id"), nullable=False),
        sa.Column("scope_type", sa.String(20), nullable=False),
        sa.Column("scope_key", sa.String(200), nullable=False),
        sa.Column("period", sa.String(10), nullable=False),
        sa.Column("window_start", TS, nullable=True),
        sa.Column("dedupe_key", sa.String(120), nullable=True, unique=True),  # set only while pending
        sa.Column("status", sa.String(20), nullable=False),  # pending | approved | rejected | expired
        sa.Column("reason", sa.JSON, nullable=False),
        sa.Column("requested_by_key_id", sa.String(40), nullable=True),
        sa.Column("trigger_request_id", sa.String(40), nullable=True),
        sa.Column("spent_micros", sa.BigInteger, nullable=False),
        sa.Column("limit_micros", sa.BigInteger, nullable=True),
        sa.Column("suggested_micros", sa.BigInteger, nullable=False),
        sa.Column("blocked_requests", sa.Integer, nullable=False, server_default="1"),
        sa.Column("granted_micros", sa.BigInteger, nullable=True),
        sa.Column("grant_expires_at", TS, nullable=True),
        sa.Column("decided_by", sa.String(200), nullable=True),
        sa.Column("decision_note", sa.Text, nullable=True),
        sa.Column("created_at", TS, nullable=False),
        sa.Column("expires_at", TS, nullable=False),
        sa.Column("decided_at", TS, nullable=True),
    )
    op.create_index("ix_dow_approvals_project_status", "dow_approvals", ["project_id", "status"])
    op.create_table(
        "dow_audit_events",
        sa.Column("id", sa.String(40), primary_key=True),
        sa.Column("project_id", sa.String(40), nullable=True),
        sa.Column("actor", sa.String(200), nullable=False),
        sa.Column("action", sa.String(60), nullable=False),
        sa.Column("target", sa.String(200), nullable=True),
        sa.Column("details", sa.JSON, nullable=True),
        sa.Column("created_at", TS, nullable=False),
    )
    op.create_index("ix_dow_audit_project_created", "dow_audit_events", ["project_id", "created_at"])
    op.create_table(
        "dow_run_predictions",
        sa.Column("id", sa.String(40), primary_key=True),
        sa.Column("project_id", sa.String(40), sa.ForeignKey("dow_projects.id"), nullable=False),
        sa.Column("run_id", sa.String(200), nullable=False),
        sa.Column("api_key_id", sa.String(40), nullable=True),
        sa.Column("task", sa.JSON, nullable=False),
        sa.Column("plan_name", sa.String(100), nullable=False),
        sa.Column("model", sa.String(200), nullable=False),
        sa.Column("predicted_micros", sa.BigInteger, nullable=False),
        sa.Column("lower_micros", sa.BigInteger, nullable=False),
        sa.Column("upper_micros", sa.BigInteger, nullable=False),
        sa.Column("expected_llm_calls", sa.Integer, nullable=False),
        sa.Column("enforced", sa.Boolean, nullable=False),
        sa.Column("run_limit_micros", sa.BigInteger, nullable=True),
        sa.Column("run_request_limit", sa.Integer, nullable=True),
        sa.Column("status", sa.String(20), nullable=False),  # open | completed
        sa.Column("actual_micros", sa.BigInteger, nullable=True),
        sa.Column("actual_requests", sa.Integer, nullable=True),
        sa.Column("created_at", TS, nullable=False),
        sa.Column("completed_at", TS, nullable=True),
        sa.UniqueConstraint("project_id", "run_id", name="uq_dow_run_prediction"),
    )


def downgrade() -> None:
    op.drop_table("dow_run_predictions")
    op.drop_table("dow_audit_events")
    op.drop_table("dow_approvals")
    with op.batch_alter_table("dow_requests") as r:
        r.alter_column("intervention", type_=sa.String(40), existing_type=sa.String(200), existing_nullable=True)
        r.drop_column("approval_id")
        r.drop_column("pricing")
    with op.batch_alter_table("dow_projects") as p:
        for c in ("reasoning_reserve_tokens", "reasoning_effort", "downgrade_models", "warn_at_pct",
                  "key_requests_per_minute", "approval_ttl_s", "approval_max_extension_micros",
                  "key_daily_new_scopes", "require_run_id"):
            p.drop_column(c)
    with op.batch_alter_table("dow_budgets") as b:
        for c in ("extension_approval_id", "extension_expires_at", "extension_micros", "child_limit", "child_count"):
            b.drop_column(c)
