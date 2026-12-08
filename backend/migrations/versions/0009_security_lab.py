"""Phase 4.7: Live Security Lab.

- dow_projects.provider_mode: "provider" (the configured upstream, e.g. live Gemini) or "mock" (always the
  in-process mock provider). Set only when a project is created and never changed afterwards, so Attack Lab
  projects can never reach a paid provider and production projects can never be switched to the mock.
- dow_lab_runs: one row per executed lab scenario: its definition, the protected and unprotected lab projects
  whose real request records it produced, who started it, status and the summary computed from those records.

Revision ID: 0009_security_lab
Revises: 0008_request_provenance
Create Date: 2026-12-01
"""
from alembic import op
import sqlalchemy as sa

revision = "0009_security_lab"
down_revision = "0008_request_provenance"
branch_labels = None
depends_on = None

TS = sa.DateTime(timezone=True)


def upgrade() -> None:
    with op.batch_alter_table("dow_projects") as p:
        p.add_column(sa.Column("provider_mode", sa.String(10), nullable=False, server_default="provider"))
    op.create_table(
        "dow_lab_runs",
        sa.Column("id", sa.String(40), primary_key=True),
        sa.Column("scenario", sa.String(60), nullable=False),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("mode", sa.String(10), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("definition", sa.JSON, nullable=False),
        sa.Column("protected_project_id", sa.String(40), nullable=True),
        sa.Column("unprotected_project_id", sa.String(40), nullable=True),
        sa.Column("started_by", sa.String(200), nullable=False),
        sa.Column("started_at", TS, nullable=False),
        sa.Column("finished_at", TS, nullable=True),
        sa.Column("summary", sa.JSON, nullable=True),
        sa.Column("log", sa.JSON, nullable=True),
        sa.Column("error", sa.Text, nullable=True),
    )
    op.create_index("ix_dow_lab_runs_started", "dow_lab_runs", ["started_at"])


def downgrade() -> None:
    op.drop_index("ix_dow_lab_runs_started", table_name="dow_lab_runs")
    op.drop_table("dow_lab_runs")
    with op.batch_alter_table("dow_projects") as p:
        p.drop_column("provider_mode")
