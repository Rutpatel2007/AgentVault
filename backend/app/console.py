"""Serves the AgentVault console (the React app in /frontend, built to frontend/dist) from the gateway itself.

Same origin as the admin API, so the browser needs no CORS and the operator's token never crosses origins.
Only the console's own routes return index.html; /admin, /v1, /health, /metrics, /lab and /docs are untouched.
If the console has not been built (no index.html), nothing is mounted and / keeps redirecting to /lab.

The console's CSP allows scripts only from this origin (no inline scripts, no eval). Inline style attributes are
allowed because the UI libraries position menus and charts with them; that does not allow script execution."""
import os
from pathlib import Path
from fastapi import FastAPI
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

DEFAULT_DIR = Path(__file__).resolve().parents[2] / "frontend" / "dist"

# Keep in step with frontend/src/app/router.tsx.
CONSOLE_ROUTES = ("login", "setup-2fa", "dashboard", "monitor", "projects", "agents", "budgets", "digital-twin",
                  "security-lab", "audit", "alerts", "settings")

CONSOLE_CSP = ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self'; "
               "font-src 'self'; connect-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; "
               "form-action 'self'")


def console_dir() -> Path:
    return Path(os.getenv("DOW_CONSOLE_DIR") or DEFAULT_DIR)


def mount(app: FastAPI) -> bool:
    """Adds the console's routes. Returns False (and adds nothing) when the console is not built."""
    root = console_dir()
    index = root / "index.html"
    if not index.is_file():
        return False
    assets = root / "assets"
    if assets.is_dir():
        app.mount("/assets", StaticFiles(directory=str(assets)), name="console-assets")

    def page() -> FileResponse:
        # index.html must not be cached (it names the current hashed bundles); the bundles themselves can be.
        return FileResponse(str(index), media_type="text/html",
                            headers={"Cache-Control": "no-store", "Content-Security-Policy": CONSOLE_CSP})

    # Exact paths only: no catch-all, so retired legacy API paths (e.g. /dashboard/summary) still answer 404.
    for name in CONSOLE_ROUTES:
        app.add_api_route(f"/{name}", page, methods=["GET"], include_in_schema=False)

    @app.get("/", include_in_schema=False)
    def root_redirect():
        return RedirectResponse("/dashboard", status_code=307)
    return True
