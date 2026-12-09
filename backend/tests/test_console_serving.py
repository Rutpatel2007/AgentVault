"""The AgentVault console is served by the gateway: its routes return index.html with a strict CSP, its assets are
static files, and nothing it adds shadows the API, the Lab or health routes."""
from fastapi.testclient import TestClient

from tests.test_gateway import gw  # noqa: F401
from tests.test_release_hardening import fresh_app

INDEX = '<!doctype html><html><head><script type="module" src="/assets/app.js"></script></head><body></body></html>'


def _console(tmp_path):
    d = tmp_path / "dist"
    (d / "assets").mkdir(parents=True)
    (d / "index.html").write_text(INDEX)
    (d / "assets" / "app.js").write_text("console.log('x')")
    return d


def test_console_routes_serve_index_with_strict_csp(monkeypatch, gw, tmp_path):
    c = TestClient(fresh_app(monkeypatch, DOW_CONSOLE_DIR=str(_console(tmp_path))))
    for path in ("/login", "/dashboard", "/monitor", "/projects", "/settings", "/digital-twin"):
        r = c.get(path)
        assert r.status_code == 200, path
        assert r.text == INDEX
        csp = r.headers["content-security-policy"]
        assert "script-src 'self';" in csp and "unsafe-inline' ;" not in csp
        assert "'unsafe-eval'" not in csp and "frame-ancestors 'none'" in csp
        assert "script-src 'self' 'unsafe-inline'" not in csp
        assert r.headers["cache-control"] == "no-store"
    assert c.get("/assets/app.js").text == "console.log('x')"
    r = c.get("/", follow_redirects=False)
    assert r.status_code == 307 and r.headers["location"] == "/dashboard"


def test_console_does_not_shadow_api_or_lab(monkeypatch, gw, tmp_path):
    c = TestClient(fresh_app(monkeypatch, DOW_CONSOLE_DIR=str(_console(tmp_path)), DOW_ADMIN_TOKEN="t0k"))
    assert c.get("/admin/projects").status_code == 401
    assert c.get("/admin/projects", headers={"Authorization": "Bearer t0k"}).status_code == 200
    assert c.get("/health").json()["status"] == "ok"
    lab = c.get("/lab")
    assert lab.status_code == 200 and "Security Lab" in lab.text
    assert c.get("/not-a-console-route").status_code == 404
    # retired legacy API paths under console names stay 404, not the console page
    assert c.get("/dashboard/summary").status_code == 404 and c.get("/digital-twin/simulate").status_code == 404
    assert c.get("/assets/../index.html").status_code == 404 or c.get("/assets/../index.html").text != INDEX


def test_without_a_build_the_gateway_behaves_as_before(monkeypatch, gw, tmp_path):
    c = TestClient(fresh_app(monkeypatch, DOW_CONSOLE_DIR=str(tmp_path / "missing")))
    assert c.get("/dashboard").status_code == 404
    assert c.get("/", follow_redirects=False).headers["location"] == "/lab"
