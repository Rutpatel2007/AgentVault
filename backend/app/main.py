"""Denial of Wallet application: the OpenAI-compatible gateway (/v1), the admin API (/admin), the Security Lab
(/lab), the AgentVault console (/dashboard and the other console routes, see app/console.py) and health endpoints,
in one process.

The legacy hackathon dashboard API (/agents, /events, /usage, /digital-twin, /dashboard and the twin_engine pages)
is NOT mounted unless DOW_ENABLE_LEGACY_API=1 (refused in production): it is unauthenticated, and one of its
routes called Gemini directly with the server's key, outside the economic firewall."""
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse

from app.gateway import GATEWAY_VERSION
from app.gateway.config import get_settings
from app.gateway.lifecycle import gateway_lifespan
from app import http_security

TRIAL_DIR = Path(__file__).resolve().parents[2] / "twin_engine"
STATIC_DIR = TRIAL_DIR / "static"
LAB_PAGE = Path(__file__).resolve().parent / "gateway" / "static" / "lab.html"
LAB_CSP = ("default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
           "img-src 'self' blob: data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")


def create_app() -> FastAPI:
    s = get_settings()
    docs = s.enable_api_docs
    app = FastAPI(
        title="Denial of Wallet",
        description="Runtime economic firewall for LLM applications and autonomous agents",
        version=GATEWAY_VERSION,
        lifespan=gateway_lifespan,
        docs_url="/docs" if docs else None, redoc_url="/redoc" if docs else None,
        openapi_url="/openapi.json" if docs else None,
    )
    http_security.install(app, s)

    from app.gateway.router import router as gateway_router
    from app.gateway.admin import router as gateway_admin_router
    from app.gateway.console_api import router as console_api_router
    from app.gateway.health import router as health_router
    from app.gateway.metrics import router as metrics_router
    app.include_router(gateway_router)
    app.include_router(gateway_admin_router)
    app.include_router(console_api_router)
    app.include_router(health_router)
    app.include_router(metrics_router)

    @app.get("/lab", include_in_schema=False)
    def read_security_lab():
        """The Security Lab: a static page; every value on it comes from the authenticated /admin API."""
        return FileResponse(str(LAB_PAGE), media_type="text/html",
                            headers={"Cache-Control": "no-store", "Content-Security-Policy": LAB_CSP})

    if s.enable_legacy_api:
        _mount_legacy(app)
    else:
        from app import console
        if not console.mount(app):  # the AgentVault console, when it has been built (frontend/dist)
            @app.get("/", include_in_schema=False)
            def root():
                return RedirectResponse("/lab", status_code=307)

    return app


def _mount_legacy(app: FastAPI) -> None:
    """The Phase-0 hackathon dashboard and its in-memory/Supabase API. Development only."""
    from fastapi.staticfiles import StaticFiles
    from app.api.agents import router as agents_router
    from app.api.events import router as events_router
    from app.api.usage import router as usage_router
    from app.api.attacks import router as attacks_router
    from app.api.risk import router as risk_router
    from app.api.digital_twin import router as digital_twin_router
    from app.api.policy import router as policy_router
    from app.api.simulation import router as simulation_router
    from app.api.dashboard import router as dashboard_router
    from app.db.supabase import supabase

    for r in (agents_router, events_router, usage_router, attacks_router, risk_router, digital_twin_router,
              policy_router, simulation_router, dashboard_router):
        app.include_router(r, prefix="", tags=["legacy (development only)"])
    if STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/", include_in_schema=False)
    def read_root():
        index_path = TRIAL_DIR / "index.html"
        if index_path.exists():
            return FileResponse(str(index_path))
        return {"status": "ok", "service": "denial-of-wallet"}

    @app.get("/app", include_in_schema=False)
    @app.get("/app/{full_path:path}", include_in_schema=False)
    def read_app_control_plane(full_path: Optional[str] = None):
        app_path = TRIAL_DIR / "app.html"
        if app_path.exists():
            return FileResponse(str(app_path))
        raise HTTPException(status_code=404, detail="app.html control plane not found")

    @app.get("/wallet.png", include_in_schema=False)
    def get_wallet_image():
        wallet_path = TRIAL_DIR / "wallet.png"
        if wallet_path.exists():
            return FileResponse(str(wallet_path), media_type="image/png")
        raise HTTPException(status_code=404, detail="wallet.png asset not found")

    @app.get("/health/supabase", include_in_schema=False)
    def supabase_health_check():
        try:
            supabase.table("agents").select("id").limit(1).execute()
        except Exception:  # noqa: BLE001
            return JSONResponse(status_code=503, content={"status": "unavailable", "supabase": False})
        return {"status": "ok", "supabase": True}


app = create_app()
