"""Phase 4.6: per-request provenance.

- dow_requests.requested_model: the model the client asked for (model holds the one forwarded, which differs
  after a DOWNGRADE).
- dow_requests.gateway_version / gateway_commit / gateway_instance: which gateway build and which process
  (instance id, new at every start) handled the request.

Revision ID: 0008_request_provenance
Revises: 0007_run_rollup
Create Date: 2026-12-01
"""
from alembic import op
import sqlalchemy as sa

revision = "0008_request_provenance"
down_revision = "0007_run_rollup"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("dow_requests") as r:
        r.add_column(sa.Column("requested_model", sa.String(200), nullable=True))
        r.add_column(sa.Column("gateway_version", sa.String(40), nullable=True))
        r.add_column(sa.Column("gateway_commit", sa.String(64), nullable=True))
        r.add_column(sa.Column("gateway_instance", sa.String(40), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("dow_requests") as r:
        for c in ("gateway_instance", "gateway_commit", "gateway_version", "requested_model"):
            r.drop_column(c)
