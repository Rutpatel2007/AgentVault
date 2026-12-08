"""Upgrading an existing Phase 2 database (revision 0003, with data) to head must keep the data and
give new columns safe defaults; downgrade and re-upgrade must work. SQLite and (optionally) Postgres."""
import os

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text

from app.gateway import db

URLS = ["sqlite"] + ([os.environ["DOW_TEST_POSTGRES_URL"]] if os.getenv("DOW_TEST_POSTGRES_URL") else [])


def _cfg():
    cfg = Config(str(db.BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(db.BACKEND_DIR / "migrations"))
    return cfg


def _run(eng, fn):
    with eng.connect() as conn:
        if eng.dialect.name == "sqlite":
            conn.exec_driver_sql("PRAGMA foreign_keys=OFF")
            conn.commit()
        with conn.begin():
            cfg = _cfg()
            cfg.attributes["connection"] = conn
            fn(cfg)


@pytest.mark.parametrize("url", URLS)
def test_upgrade_from_phase2_keeps_data(url, tmp_path):
    eng = db.make_engine(f"sqlite:///{tmp_path}/m.db" if url == "sqlite" else url)
    if url != "sqlite":
        with eng.begin() as c:
            for t in ("dow_notifications", "dow_notification_channels", "dow_lab_runs", "dow_operator_sessions", "dow_operators", "dow_request_events", "dow_run_predictions", "dow_audit_head", "dow_audit_events", "dow_approvals", "dow_requests", "dow_reservations", "dow_budgets",
                      "dow_api_keys", "dow_projects", "alembic_version", "policy_actions", "attack_events",
                      "usage_events", "agents"):
                c.exec_driver_sql(f"DROP TABLE IF EXISTS {t} CASCADE")
    _run(eng, lambda cfg: command.upgrade(cfg, "0003_budget_windows_and_keys"))
    with eng.begin() as c:
        c.execute(text("INSERT INTO dow_projects (id,name,status,default_max_output_tokens,max_output_tokens,allow_clamp,"
                       "min_output_tokens,created_at) VALUES ('p1','old','active',1024,4096,true,64,CURRENT_TIMESTAMP)"))
        c.execute(text("INSERT INTO dow_budgets (id,project_id,scope_type,scope_key,period,spent_micros,reserved_micros,"
                       "request_count,status,created_at,updated_at) VALUES ('b1','p1','project','','total',5,0,0,'active',"
                       "CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)"))
    db.migrate(eng)
    with eng.connect() as c:
        p = c.execute(text("select require_run_id, approval_ttl_s, key_daily_new_scopes from dow_projects")).mappings().one()
        b = c.execute(text("select spent_micros, child_count, extension_micros from dow_budgets")).mappings().one()
    assert not p["require_run_id"] and p["approval_ttl_s"] == 86400 and p["key_daily_new_scopes"] is None
    assert dict(b) == {"spent_micros": 5, "child_count": 0, "extension_micros": 0}
    _run(eng, lambda cfg: command.downgrade(cfg, "0003_budget_windows_and_keys"))
    db.migrate(eng)
    eng.dispose()


@pytest.mark.parametrize("url", URLS)
def test_release_rollback_one_revision_and_forward(url, tmp_path):
    """The documented rollback (`cli migrate-down --to 0010_twin_plans --yes`, then upgrade) on a migrated database."""
    eng = db.make_engine(f"sqlite:///{tmp_path}/r.db" if url == "sqlite" else url)
    db.migrate(eng)
    db.downgrade("0010_twin_plans", eng)
    with eng.connect() as c:
        assert c.execute(text("select version_num from alembic_version")).scalar() == "0010_twin_plans"
    db.migrate(eng)
    with eng.connect() as c:
        assert c.execute(text("select version_num from alembic_version")).scalar() == "0015_notifications"
    eng.dispose()
