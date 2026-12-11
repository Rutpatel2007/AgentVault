"""Liveness and readiness.

  GET /health        liveness: the process answers (no dependencies checked). For restart decisions.
  GET /health/ready  readiness: the database answers, the schema is at the migration head, and the reconciler
                     loop has run recently. 503 otherwise, so a load balancer stops sending traffic to an
                     instance that would block every request (fail closed). No secrets, versions of
                     dependencies or connection strings are returned."""
import time

import anyio
from fastapi import APIRouter
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app.gateway import GATEWAY_VERSION, db
from app.gateway.config import get_settings

router = APIRouter(tags=["health"])

STATE = {"reconciler_last_ok": None, "started_at": time.time()}


@router.get("/health")
def health():
    return {"status": "ok", "service": "denial-of-wallet", "version": GATEWAY_VERSION}


def _expected_head() -> str:
    from alembic.config import Config
    from alembic.script import ScriptDirectory
    cfg = Config(str(db.BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(db.BACKEND_DIR / "migrations"))
    return ScriptDirectory.from_config(cfg).get_current_head()


def check_ready() -> dict:
    s = get_settings()
    checks = {}
    try:
        with db.get_engine().connect() as conn:
            conn.execute(text("SELECT 1"))
            current = conn.execute(text("SELECT version_num FROM alembic_version")).scalar()
        head = _expected_head()
        checks["database"] = "ok"
        checks["schema"] = "ok" if current == head else f"at {current}, expected {head} (run migrations)"
    except Exception as exc:  # noqa: BLE001  (class name only: messages can carry connection details)
        checks["database"] = f"unavailable ({exc.__class__.__name__})"
        checks["schema"] = "unknown"
    last = STATE["reconciler_last_ok"]
    grace = max(3 * s.reconcile_interval_s, 30)
    if last is None:
        checks["reconciler"] = "starting" if time.time() - STATE["started_at"] < grace else "not running"
    else:
        checks["reconciler"] = "ok" if time.time() - last < grace else "stalled"
    checks["provider"] = "configured" if s.upstream_api_key else "not configured (mock-mode projects only)"
    from app.gateway import providers
    for p in providers.describe():
        checks[f"provider:{p['id']}"] = "configured" if p["key"] == "configured" else "no key"
    ok = checks["database"] == "ok" and checks["schema"] == "ok" and checks["reconciler"] in ("ok", "starting")
    return {"ok": ok, "checks": checks, "environment": s.environment, "execution_mode": s.execution_mode}


@router.get("/health/ready")
async def ready():
    out = await anyio.to_thread.run_sync(check_ready)
    return JSONResponse(status_code=200 if out["ok"] else 503,
                        content={"status": "ready" if out["ok"] else "not_ready", **{k: v for k, v in out.items() if k != "ok"}})
