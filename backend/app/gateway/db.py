"""Persistent store for the gateway: table definitions (SQLAlchemy Core), engine creation and
migrations. Works on Postgres (production, Supabase included) and SQLite (local dev, tests).

Money is stored as integer micro-USD (1 USD = 1_000_000) so arithmetic is exact and the
same on every database."""
import os
from pathlib import Path
from typing import Optional

from sqlalchemy import (
    Float,
    JSON, BigInteger, Boolean, Column, DateTime, ForeignKey, Index, Integer, MetaData, String,
    Table, Text, UniqueConstraint, create_engine, event, false,
)
from sqlalchemy.engine import Engine

from app.gateway.config import get_settings

metadata = MetaData()

projects = Table(
    "dow_projects", metadata,
    Column("id", String(40), primary_key=True),
    Column("name", String(200), nullable=False),
    Column("status", String(20), nullable=False, server_default="active"),  # active | suspended
    Column("allowed_models", JSON, nullable=True),  # null = any priced model
    Column("default_max_output_tokens", Integer, nullable=False, server_default="1024"),
    Column("max_output_tokens", Integer, nullable=False, server_default="4096"),
    Column("allow_clamp", Boolean, nullable=False, server_default="1"),
    Column("min_output_tokens", Integer, nullable=False, server_default="64"),
    Column("agent_budget_micros", BigInteger, nullable=True),  # default limit for new agent budgets
    Column("run_budget_micros", BigInteger, nullable=True),  # default limit for new run budgets
    Column("run_request_limit", Integer, nullable=True),  # default request cap per run
    Column("key_daily_budget_micros", BigInteger, nullable=True),  # default daily limit per API key
    # Phase 3 enforcement policy (migration 0004)
    Column("require_run_id", Boolean, nullable=False, server_default=false()),  # refuse requests without X-DoW-Run
    Column("key_daily_new_scopes", Integer, nullable=True),  # new run/agent scopes one key may create per UTC day
    Column("key_requests_per_minute", Integer, nullable=True),  # THROTTLE: request rate per key
    Column("approval_max_extension_micros", BigInteger, nullable=True),  # null = no approval workflow
    Column("approval_ttl_s", Integer, nullable=False, server_default="86400"),
    Column("warn_at_pct", Integer, nullable=True),  # WARN once a budget passes this % of its limit
    Column("downgrade_models", JSON, nullable=True),  # opt-in {"expensive-model": "cheaper-model"}
    Column("reasoning_effort", String(10), nullable=True),  # forced reasoning_effort (Gemini compat)
    Column("reasoning_reserve_tokens", Integer, nullable=True),  # hidden reasoning tokens reserved per choice
    Column("run_child_limit", Integer, nullable=True),  # child runs one run may create (migration 0007)
    Column("created_at", DateTime(timezone=True), nullable=False),
    # Phase 4.7 (migration 0009): "provider" = configured upstream, "mock" = in-process mock only. Immutable.
    Column("provider_mode", String(10), nullable=False, server_default="provider"),
    Column("twin_policy", JSON, nullable=True),  # Digital Twin policy over engine defaults (migration 0011)
)

api_keys = Table(
    "dow_api_keys", metadata,
    Column("id", String(40), primary_key=True),
    Column("project_id", String(40), ForeignKey("dow_projects.id"), nullable=False),
    Column("name", String(200), nullable=False, server_default=""),
    Column("key_prefix", String(32), nullable=False),
    Column("key_hash", String(64), nullable=False, unique=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("revoked_at", DateTime(timezone=True), nullable=True),
    Column("last_used_at", DateTime(timezone=True), nullable=True),
)

budgets = Table(
    "dow_budgets", metadata,
    Column("id", String(40), primary_key=True),
    Column("project_id", String(40), ForeignKey("dow_projects.id"), nullable=False),
    Column("scope_type", String(20), nullable=False),  # project | key | agent | run
    Column("scope_key", String(200), nullable=False, server_default=""),
    Column("period", String(10), nullable=False, server_default="total"),  # total | day | month (UTC windows)
    Column("window_start", DateTime(timezone=True), nullable=True),
    Column("parent_key", String(200), nullable=True),  # run: parent run id (execution graph)
    Column("limit_micros", BigInteger, nullable=True),  # null = no money cap at this scope
    Column("spent_micros", BigInteger, nullable=False, server_default="0"),
    Column("reserved_micros", BigInteger, nullable=False, server_default="0"),
    Column("request_limit", Integer, nullable=True),
    Column("request_count", Integer, nullable=False, server_default="0"),
    Column("status", String(20), nullable=False, server_default="active"),  # active | killed | held
    # key day rows: new run/agent scopes created by the key in the current window, and the cap
    Column("child_count", Integer, nullable=False, server_default="0"),
    Column("child_limit", Integer, nullable=True),
    # operator-approved temporary extension of limit_micros (reset when the window rolls)
    Column("extension_micros", BigInteger, nullable=False, server_default="0"),
    Column("extension_expires_at", DateTime(timezone=True), nullable=True),
    Column("extension_approval_id", String(40), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint("project_id", "scope_type", "scope_key", "period", name="uq_dow_budget_scope_period"),
)

reservations = Table(
    "dow_reservations", metadata,
    Column("id", String(40), primary_key=True),
    Column("project_id", String(40), nullable=False),
    Column("request_id", String(40), nullable=False, index=True),
    Column("budget_ids", JSON, nullable=False),
    Column("rollup_ids", JSON, nullable=True),  # ancestor run rows charged money only (migration 0007)
    Column("amount_micros", BigInteger, nullable=False),
    Column("actual_micros", BigInteger, nullable=True),
    Column("status", String(20), nullable=False),  # held | settled | released | expired
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("expires_at", DateTime(timezone=True), nullable=False, index=True),
    Column("settled_at", DateTime(timezone=True), nullable=True),
)

requests = Table(
    "dow_requests", metadata,
    Column("id", String(40), primary_key=True),
    Column("project_id", String(40), nullable=False, index=True),
    Column("api_key_id", String(40), nullable=True),
    Column("agent_id", String(200), nullable=True),
    Column("run_id", String(200), nullable=True),
    Column("parent_run_id", String(200), nullable=True),
    Column("model", String(200), nullable=True),
    Column("stream", Boolean, nullable=False, server_default="0"),
    Column("decision", String(20), nullable=False),  # ALLOW | BLOCK
    Column("intervention", String(200), nullable=True),  # e.g. max_tokens_defaulted,max_tokens_clamped_to_budget
    Column("reasons", JSON, nullable=True),
    Column("status", String(20), nullable=False),  # blocked | in_flight | completed | cut_off | upstream_error | expired
    Column("est_input_tokens", Integer, nullable=True),
    Column("max_output_tokens", Integer, nullable=True),
    Column("reserved_micros", BigInteger, nullable=True),
    Column("input_tokens", Integer, nullable=True),
    Column("output_tokens", Integer, nullable=True),
    Column("actual_micros", BigInteger, nullable=True),
    Column("overage_micros", BigInteger, nullable=True),  # actual above the reservation (should be ~0)
    Column("usage_source", String(20), nullable=True),  # provider | estimated
    Column("upstream_status", Integer, nullable=True),
    Column("overhead_ms", Integer, nullable=True),  # gateway time before forwarding
    Column("pricing", JSON, nullable=True),  # price version and rates used for this request
    Column("approval_id", String(40), nullable=True),  # approval raised by (or extension used by) this request
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("completed_at", DateTime(timezone=True), nullable=True),
    # Phase 4.3 evidence (migration 0005)
    Column("provider_response_id", String(200), nullable=True),  # id the provider returned
    Column("provider_model", String(200), nullable=True),  # model the provider says served the request
    Column("provider_usage", JSON, nullable=True),  # provider usage numbers as reported (numbers only)
    Column("uncertainty", JSON, nullable=True),  # why the charge is not from provider usage, and its basis
    Column("execution_mode", String(12), nullable=True),  # live | mock | unverified
    # Phase 4.6 provenance (migration 0008)
    Column("requested_model", String(200), nullable=True),  # what the client asked for (model = forwarded)
    Column("gateway_version", String(40), nullable=True),
    Column("gateway_commit", String(64), nullable=True),
    Column("gateway_instance", String(40), nullable=True),  # process instance id, new at each start
)

request_events = Table(
    "dow_request_events", metadata,
    Column("id", String(40), primary_key=True),
    Column("request_id", String(40), nullable=False),
    Column("project_id", String(40), nullable=True),
    Column("seq", Integer, nullable=False),
    Column("stage", String(40), nullable=False),
    Column("at", DateTime(timezone=True), nullable=False),
    Column("data", JSON, nullable=True),
    UniqueConstraint("request_id", "seq", name="uq_dow_request_event_seq"),
    Index("ix_dow_request_events_request", "request_id"),
)

approvals = Table(
    "dow_approvals", metadata,
    Column("id", String(40), primary_key=True),
    Column("project_id", String(40), ForeignKey("dow_projects.id"), nullable=False),
    Column("budget_id", String(40), ForeignKey("dow_budgets.id"), nullable=False),
    Column("scope_type", String(20), nullable=False),
    Column("scope_key", String(200), nullable=False),
    Column("period", String(10), nullable=False),
    Column("window_start", DateTime(timezone=True), nullable=True),
    Column("dedupe_key", String(120), nullable=True, unique=True),  # set only while pending
    Column("status", String(20), nullable=False),  # pending | approved | rejected | expired
    Column("reason", JSON, nullable=False),
    Column("requested_by_key_id", String(40), nullable=True),
    Column("trigger_request_id", String(40), nullable=True),
    Column("spent_micros", BigInteger, nullable=False),
    Column("limit_micros", BigInteger, nullable=True),
    Column("suggested_micros", BigInteger, nullable=False),
    Column("blocked_requests", Integer, nullable=False, server_default="1"),
    Column("granted_micros", BigInteger, nullable=True),
    Column("grant_expires_at", DateTime(timezone=True), nullable=True),
    Column("decided_by", String(200), nullable=True),
    Column("decision_note", Text, nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("expires_at", DateTime(timezone=True), nullable=False),
    Column("decided_at", DateTime(timezone=True), nullable=True),
    Index("ix_dow_approvals_project_status", "project_id", "status"),
)

audit_events = Table(
    "dow_audit_events", metadata,
    Column("id", String(40), primary_key=True),
    Column("project_id", String(40), nullable=True),
    Column("actor", String(200), nullable=False),
    Column("action", String(60), nullable=False),
    Column("target", String(200), nullable=True),
    Column("details", JSON, nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    # Phase 4.4 (migration 0006): the verified identity behind the change
    Column("actor_id", String(40), nullable=True),  # operator id (null for the bootstrap token / CLI)
    Column("actor_role", String(20), nullable=True),  # viewer | operator | admin
    Column("auth_method", String(20), nullable=True),  # session | bootstrap_token | local_cli
    # Migration 0012: hash chain (app.gateway.audit_chain). Null on events written before it.
    Column("seq", BigInteger, nullable=True, unique=True),
    Column("prev_hash", String(64), nullable=True),
    Column("hash", String(64), nullable=True),
    Index("ix_dow_audit_project_created", "project_id", "created_at"),
)

# One row (id=1): the last chained audit event's seq and hash. Writers update it first, which serializes them.
audit_head = Table(
    "dow_audit_head", metadata,
    Column("id", Integer, primary_key=True),
    Column("seq", BigInteger, nullable=False),
    Column("hash", String(64), nullable=False),
)

# Where notifications go (docs/notifications.md). project_id null: every project. url is a secret (Slack webhook
# URLs are credentials); secret signs webhook bodies.
notification_channels = Table(
    "dow_notification_channels", metadata,
    Column("id", String(40), primary_key=True),
    Column("name", String(200), nullable=False),
    Column("kind", String(20), nullable=False),  # webhook | slack
    Column("url", Text, nullable=False),
    Column("secret", String(100), nullable=True),
    Column("project_id", String(40), ForeignKey("dow_projects.id"), nullable=True),
    Column("events", JSON, nullable=False),
    Column("enabled", Boolean, nullable=False),
    Column("created_by", String(200), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
)

# Outbox: one row per (channel, event); a dispatcher loop on every replica claims and delivers them.
notifications = Table(
    "dow_notifications", metadata,
    Column("id", String(40), primary_key=True),
    Column("channel_id", String(40), nullable=False, index=True),
    Column("project_id", String(40), nullable=True),
    Column("event", String(40), nullable=False),
    Column("dedupe_key", String(40), nullable=False, unique=True),
    Column("payload", JSON, nullable=False),
    Column("status", String(20), nullable=False),  # pending | sending | delivered | failed
    Column("attempts", Integer, nullable=False),
    Column("next_attempt_at", DateTime(timezone=True), nullable=False),
    Column("claim", String(32), nullable=True),
    Column("claimed_at", DateTime(timezone=True), nullable=True),
    Column("last_error", String(100), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("delivered_at", DateTime(timezone=True), nullable=True),
    Index("ix_dow_notifications_due", "status", "next_attempt_at"),
)

operators = Table(
    "dow_operators", metadata,
    Column("id", String(40), primary_key=True),
    Column("username", String(64), nullable=False, unique=True),
    Column("display_name", String(200), nullable=True),
    Column("role", String(20), nullable=False),  # viewer | operator | admin
    Column("password_hash", String(300), nullable=False),  # scrypt$N$r$p$salt$hash
    Column("disabled", Boolean, nullable=False, server_default=false()),
    Column("failed_logins", Integer, nullable=False, server_default="0"),
    Column("locked_until", DateTime(timezone=True), nullable=True),
    Column("created_by", String(200), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=True),
    Column("last_login_at", DateTime(timezone=True), nullable=True),
    # Migration 0013: TOTP second factor (app.gateway.operators)
    Column("totp_secret", String(64), nullable=True),
    Column("totp_enabled", Boolean, nullable=False, server_default=false()),
    Column("totp_last_step", BigInteger, nullable=True),  # last accepted time step: codes cannot be replayed
    # Migration 0014: projects this operator may see and act on (JSON list); null = every project
    Column("project_ids", JSON, nullable=True),
)

operator_sessions = Table(
    "dow_operator_sessions", metadata,
    Column("id", String(40), primary_key=True),
    Column("operator_id", String(40), ForeignKey("dow_operators.id"), nullable=False),
    Column("token_hash", String(64), nullable=False, unique=True),  # SHA-256 of the bearer token
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("expires_at", DateTime(timezone=True), nullable=False),
    Column("revoked_at", DateTime(timezone=True), nullable=True),
    Column("last_used_at", DateTime(timezone=True), nullable=True),
)

run_predictions = Table(
    "dow_run_predictions", metadata,
    Column("id", String(40), primary_key=True),
    Column("project_id", String(40), ForeignKey("dow_projects.id"), nullable=False),
    Column("run_id", String(200), nullable=False),
    Column("api_key_id", String(40), nullable=True),
    Column("task", JSON, nullable=False),
    Column("plan_name", String(100), nullable=False),
    Column("model", String(200), nullable=False),
    Column("predicted_micros", BigInteger, nullable=False),  # Digital Twin LLM cost prediction
    Column("lower_micros", BigInteger, nullable=False),
    Column("upper_micros", BigInteger, nullable=False),
    Column("expected_llm_calls", Integer, nullable=False),
    Column("enforced", Boolean, nullable=False),
    Column("run_limit_micros", BigInteger, nullable=True),
    Column("run_request_limit", Integer, nullable=True),
    Column("status", String(20), nullable=False),  # held | open | completed | rejected
    Column("actual_micros", BigInteger, nullable=True),  # gateway-measured spend of the run at completion
    Column("actual_requests", Integer, nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("completed_at", DateTime(timezone=True), nullable=True),
    Column("plans", JSON, nullable=True),  # all three twin plans as stored before execution (Phase 4.8)
    Column("selection", JSON, nullable=True),  # how the plan was chosen
    Column("margin", Float, nullable=True),
    Column("resolved_by", String(200), nullable=True),  # operator who resolved a held run (migration 0011)
    Column("resolved_at", DateTime(timezone=True), nullable=True),
    Column("resolution", JSON, nullable=True),
    UniqueConstraint("project_id", "run_id", name="uq_dow_run_prediction"),
)

_engine: Optional[Engine] = None


def make_engine(url: str) -> Engine:
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    if url.startswith("postgresql://"):
        url = "postgresql+psycopg://" + url[len("postgresql://"):]
    if url.startswith("sqlite"):
        eng = create_engine(url, connect_args={"check_same_thread": False, "timeout": 30})

        @event.listens_for(eng, "connect")
        def _sqlite_pragmas(dbapi_conn, _):
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA foreign_keys=ON")
            cur.execute("PRAGMA journal_mode=WAL")
            cur.close()

        return eng
    # Each replica opens at most pool_size + max_overflow connections. Size Postgres max_connections for
    # replicas x that + the reconciler, migrate and backup jobs; when the pool is busy a request waits up to
    # pool_timeout for a connection, and only then fails closed (503), instead of exhausting the server.
    return create_engine(url, pool_pre_ping=True, pool_size=_pool_int("DOW_DB_POOL_SIZE", 10),
                         max_overflow=_pool_int("DOW_DB_MAX_OVERFLOW", 5),
                         pool_timeout=_pool_int("DOW_DB_POOL_TIMEOUT_S", 10))


def _pool_int(name: str, default: int) -> int:
    """Validated at startup by config (check-config); a bad value here falls back to the default."""
    try:
        v = int(os.getenv(name) or default)
    except ValueError:
        return default
    return v if v >= 0 else default


def get_engine() -> Engine:
    global _engine
    if _engine is None:
        _engine = make_engine(get_settings().database_url)
    return _engine


def set_engine(engine: Optional[Engine]) -> None:
    """Used by tests and the CLI to point the gateway at a specific database."""
    global _engine
    _engine = engine


BACKEND_DIR = Path(__file__).resolve().parents[2]


def migrate(engine: Optional[Engine] = None) -> None:
    """Applies all Alembic migrations up to head."""
    from alembic import command
    from alembic.config import Config

    eng = engine or get_engine()
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "migrations"))
    sqlite = eng.dialect.name == "sqlite"
    with eng.connect() as conn:
        if sqlite:
            # SQLite batch migrations rebuild tables (copy, drop, rename); with foreign keys enforced the
            # drop of a referenced table fails. Alembic's documented approach: disable them meanwhile.
            conn.exec_driver_sql("PRAGMA foreign_keys=OFF")
            conn.commit()  # ends SQLAlchemy's autobegun transaction; the pragma only works outside one
        try:
            with conn.begin():
                cfg.attributes["connection"] = conn
                command.upgrade(cfg, "head")
        finally:
            if sqlite:
                conn.exec_driver_sql("PRAGMA foreign_keys=ON")
                conn.commit()


lab_runs = Table(
    "dow_lab_runs", metadata,
    Column("id", String(40), primary_key=True),
    Column("scenario", String(60), nullable=False),
    Column("kind", String(20), nullable=False),  # attack | legit | intervention | failure | demo
    Column("mode", String(10), nullable=False),  # mock | live
    Column("status", String(20), nullable=False),  # running | waiting_approval | completed | failed
    Column("definition", JSON, nullable=False),
    Column("protected_project_id", String(40), nullable=True),
    Column("unprotected_project_id", String(40), nullable=True),
    Column("started_by", String(200), nullable=False),
    Column("started_at", DateTime(timezone=True), nullable=False),
    Column("finished_at", DateTime(timezone=True), nullable=True),
    Column("summary", JSON, nullable=True),
    Column("log", JSON, nullable=True),  # step log: what was sent and what came back (no secrets)
    Column("error", Text, nullable=True),
    Index("ix_dow_lab_runs_started", "started_at"),
)


def downgrade(revision: str, engine: Optional[Engine] = None) -> None:
    """Downgrades the schema to `revision`. Destructive for data in columns/tables added later: back up first."""
    from alembic import command
    from alembic.config import Config

    eng = engine or get_engine()
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "migrations"))
    sqlite = eng.dialect.name == "sqlite"
    with eng.connect() as conn:
        if sqlite:
            conn.exec_driver_sql("PRAGMA foreign_keys=OFF")
            conn.commit()
        try:
            with conn.begin():
                cfg.attributes["connection"] = conn
                command.downgrade(cfg, revision)
        finally:
            if sqlite:
                conn.exec_driver_sql("PRAGMA foreign_keys=ON")
                conn.commit()
