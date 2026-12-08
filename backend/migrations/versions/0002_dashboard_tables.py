"""Tables used by the dashboard/detector API through the Supabase client: agents, usage_events,
attack_events, policy_actions. Postgres only (Supabase is Postgres). Uses IF NOT EXISTS so an
existing Supabase project that already has these tables is left untouched.

Revision ID: 0002_dashboard_tables
Revises: 0001_gateway_ledger
Create Date: 2026-11-30
"""
from alembic import op

revision = "0002_dashboard_tables"
down_revision = "0001_gateway_ledger"
branch_labels = None
depends_on = None

SQL = """
CREATE TABLE IF NOT EXISTS agents (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    name        text NOT NULL,
    model       text NOT NULL,
    budget      numeric(14, 6) NOT NULL CHECK (budget > 0),
    status      text NOT NULL DEFAULT 'active',
    created_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS usage_events (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    agent_id        uuid NOT NULL REFERENCES agents(id) ON DELETE CASCADE,
    timestamp       timestamptz NOT NULL DEFAULT now(),
    model           text NOT NULL,
    input_tokens    integer NOT NULL DEFAULT 0 CHECK (input_tokens >= 0),
    output_tokens   integer NOT NULL DEFAULT 0 CHECK (output_tokens >= 0),
    tool_calls      integer NOT NULL DEFAULT 0 CHECK (tool_calls >= 0),
    latency_ms      integer NOT NULL DEFAULT 0 CHECK (latency_ms >= 0),
    estimated_cost  numeric(14, 6) NOT NULL DEFAULT 0 CHECK (estimated_cost >= 0),
    metadata        jsonb NOT NULL DEFAULT '{}'::jsonb
);
CREATE INDEX IF NOT EXISTS ix_usage_events_agent_ts ON usage_events (agent_id, timestamp DESC);

CREATE TABLE IF NOT EXISTS attack_events (
    id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    agent_id     uuid NOT NULL REFERENCES agents(id) ON DELETE CASCADE,
    timestamp    timestamptz NOT NULL DEFAULT now(),
    attack_type  text NOT NULL,
    severity     double precision NOT NULL DEFAULT 0,
    confidence   double precision NOT NULL DEFAULT 0,
    details      jsonb NOT NULL DEFAULT '{}'::jsonb
);
CREATE INDEX IF NOT EXISTS ix_attack_events_agent_ts ON attack_events (agent_id, timestamp DESC);

CREATE TABLE IF NOT EXISTS policy_actions (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    agent_id    uuid NOT NULL REFERENCES agents(id) ON DELETE CASCADE,
    timestamp   timestamptz NOT NULL DEFAULT now(),
    action      text NOT NULL,
    reason      text NOT NULL DEFAULT '',
    risk_score  double precision NOT NULL DEFAULT 0,
    metadata    jsonb NOT NULL DEFAULT '{}'::jsonb
);
CREATE INDEX IF NOT EXISTS ix_policy_actions_agent_ts ON policy_actions (agent_id, timestamp DESC);
"""


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return  # local SQLite dev uses the in-memory dashboard store instead
    op.execute(SQL)


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    # Deliberately non-destructive: these tables may predate this migration in Supabase.
    pass
