"""Phase 4.4: authenticated operator identity.

- dow_operators: individual operator accounts (username, role viewer|operator|admin, scrypt password hash,
  disabled flag, failed-login counter and lockout).
- dow_operator_sessions: bearer sessions; only the SHA-256 of the token is stored.
- dow_audit_events.actor_id / actor_role / auth_method: the verified identity behind each audited change
  (session, bootstrap_token or local_cli), not a name the caller asserted.

Revision ID: 0006_operators
Revises: 0005_request_evidence_trace
Create Date: 2026-11-30
"""
from alembic import op
import sqlalchemy as sa

revision = "0006_operators"
down_revision = "0005_request_evidence_trace"
branch_labels = None
depends_on = None

TS = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "dow_operators",
        sa.Column("id", sa.String(40), primary_key=True),
        sa.Column("username", sa.String(64), nullable=False, unique=True),
        sa.Column("display_name", sa.String(200), nullable=True),
        sa.Column("role", sa.String(20), nullable=False),
        sa.Column("password_hash", sa.String(300), nullable=False),
        sa.Column("disabled", sa.Boolean, nullable=False, server_default=sa.text("false")),
        sa.Column("failed_logins", sa.Integer, nullable=False, server_default="0"),
        sa.Column("locked_until", TS, nullable=True),
        sa.Column("created_by", sa.String(200), nullable=True),
        sa.Column("created_at", TS, nullable=False),
        sa.Column("updated_at", TS, nullable=True),
        sa.Column("last_login_at", TS, nullable=True),
    )
    op.create_table(
        "dow_operator_sessions",
        sa.Column("id", sa.String(40), primary_key=True),
        sa.Column("operator_id", sa.String(40), sa.ForeignKey("dow_operators.id"), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("created_at", TS, nullable=False),
        sa.Column("expires_at", TS, nullable=False),
        sa.Column("revoked_at", TS, nullable=True),
        sa.Column("last_used_at", TS, nullable=True),
    )
    with op.batch_alter_table("dow_audit_events") as a:
        a.add_column(sa.Column("actor_id", sa.String(40), nullable=True))
        a.add_column(sa.Column("actor_role", sa.String(20), nullable=True))
        a.add_column(sa.Column("auth_method", sa.String(20), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("dow_audit_events") as a:
        for c in ("auth_method", "actor_role", "actor_id"):
            a.drop_column(c)
    op.drop_table("dow_operator_sessions")
    op.drop_table("dow_operators")
