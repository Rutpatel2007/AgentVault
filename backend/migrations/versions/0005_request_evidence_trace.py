"""Phase 4.3: request evidence and lifecycle trace.

- dow_requests.provider_response_id / provider_model: the id and model the provider returned
  (the model actually served can differ from the one requested).
- dow_requests.provider_usage: the provider's usage numbers as reported (numbers only, no text),
  including reasoning and cached token details when present.
- dow_requests.uncertainty: why a charge is not based on authoritative provider usage, and what it
  was based on instead (estimate or the full reservation). Null when provider usage settled it.
- dow_requests.execution_mode: live | mock | unverified, from the upstream that served the request.
- dow_request_events: append-only lifecycle trace per request (RECEIVED, AUTHENTICATED,
  POLICY_EVALUATED, RESERVATION_CREATED / BLOCKED, PROVIDER_FORWARDED, PROVIDER_RESPONSE,
  USAGE_EXTRACTED, SETTLEMENT, RECONCILIATION, ...).

Revision ID: 0005_request_evidence_trace
Revises: 0004_enforcement_approvals_audit
Create Date: 2026-11-30
"""
from alembic import op
import sqlalchemy as sa

revision = "0005_request_evidence_trace"
down_revision = "0004_enforcement_approvals_audit"
branch_labels = None
depends_on = None

TS = sa.DateTime(timezone=True)


def upgrade() -> None:
    with op.batch_alter_table("dow_requests") as r:
        r.add_column(sa.Column("provider_response_id", sa.String(200), nullable=True))
        r.add_column(sa.Column("provider_model", sa.String(200), nullable=True))
        r.add_column(sa.Column("provider_usage", sa.JSON, nullable=True))
        r.add_column(sa.Column("uncertainty", sa.JSON, nullable=True))
        r.add_column(sa.Column("execution_mode", sa.String(12), nullable=True))
    op.create_table(
        "dow_request_events",
        sa.Column("id", sa.String(40), primary_key=True),
        sa.Column("request_id", sa.String(40), nullable=False),
        sa.Column("project_id", sa.String(40), nullable=True),
        sa.Column("seq", sa.Integer, nullable=False),
        sa.Column("stage", sa.String(40), nullable=False),
        sa.Column("at", TS, nullable=False),
        sa.Column("data", sa.JSON, nullable=True),
        sa.UniqueConstraint("request_id", "seq", name="uq_dow_request_event_seq"),
    )
    op.create_index("ix_dow_request_events_request", "dow_request_events", ["request_id"])


def downgrade() -> None:
    op.drop_index("ix_dow_request_events_request", table_name="dow_request_events")
    op.drop_table("dow_request_events")
    with op.batch_alter_table("dow_requests") as r:
        for c in ("execution_mode", "uncertainty", "provider_usage", "provider_model", "provider_response_id"):
            r.drop_column(c)
