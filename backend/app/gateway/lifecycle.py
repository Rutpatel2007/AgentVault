"""Startup/shutdown: validate configuration, configure logging, run migrations (when enabled), bootstrap the
first admin (when configured), then reconcile stale reservations on a timer."""
import asyncio
import logging
import time
from contextlib import asynccontextmanager

import anyio

from app.gateway import db
from app.gateway.config import get_settings, validate_settings
from app.gateway.ledger import ledger
from app.gateway import upstream as upstream_mod

logger = logging.getLogger("dow.gateway")


async def _reconcile_loop(interval_s: int) -> None:
    from app.gateway.health import STATE
    while True:
        try:
            n = await anyio.to_thread.run_sync(ledger.expire_stale)
            STATE["reconciler_last_ok"] = time.time()
            if n:
                logger.warning("Reconciler charged %d expired reservation(s) at their reserved amount", n)
        except Exception:
            logger.exception("Reconciler run failed (database unavailable?); retrying")
        await asyncio.sleep(interval_s)


async def _notify_loop(interval_s: int) -> None:
    from app.gateway import notify
    while True:
        try:
            await anyio.to_thread.run_sync(notify.dispatch_once)
        except Exception:
            logger.exception("Notification dispatch failed; retrying")
        await asyncio.sleep(interval_s)


def bootstrap_admin() -> bool:
    """Creates the first admin operator from DOW_BOOTSTRAP_ADMIN_USERNAME / _PASSWORD(_FILE), only if no operator
    exists yet. Idempotent; never changes an existing account. Returns True if one was created."""
    from sqlalchemy import func, select
    from app.gateway import operators
    from app.gateway.db import operators as operators_table
    s = get_settings()
    if not (s.bootstrap_admin_username and s.bootstrap_admin_password):
        return False
    with ledger.engine.connect() as conn:
        if conn.execute(select(func.count()).select_from(operators_table)).scalar():
            return False
    try:
        operators.create_operator(s.bootstrap_admin_username, s.bootstrap_admin_password, "admin",
                                  operators.Actor("system:bootstrap", "admin", "environment"))
    except Exception as exc:  # noqa: BLE001  (a concurrent replica may have created it)
        logger.warning("Admin bootstrap skipped: %s", exc.__class__.__name__)
        return False
    logger.warning("Created the first admin operator '%s' from DOW_BOOTSTRAP_ADMIN_*; remove the password from the "
                   "environment now", s.bootstrap_admin_username)
    return True


@asynccontextmanager
async def gateway_lifespan(app):
    from app import http_security
    settings = validate_settings()  # raises ConfigError (every problem listed) before anything starts
    http_security.configure_logging(settings)
    for w in settings.warnings:
        logger.warning("Configuration: %s", w)
    if settings.auto_migrate:
        await anyio.to_thread.run_sync(db.migrate)
    await anyio.to_thread.run_sync(bootstrap_admin)
    logger.info("Denial of Wallet started (environment=%s, upstream mode=%s, provider key %s)",
                settings.environment, settings.execution_mode,
                "configured" if settings.upstream_api_key else "NOT configured: mock-mode projects only")
    from app.gateway import providers
    added = providers.register_prices()
    for p in providers.describe():
        logger.info("Provider %s enabled (host %s, key %s)", p["id"], p["host"], p["key"])
    if added:
        logger.info("Added %d catalog prices for enabled providers (checked %s)", len(added), providers.PRICES_CHECKED)
    task = asyncio.create_task(_reconcile_loop(settings.reconcile_interval_s))
    notifier = asyncio.create_task(_notify_loop(settings.notify_interval_s))
    try:
        yield
    finally:
        task.cancel()
        notifier.cancel()
        await upstream_mod.aclose_all()
