"""Stage B/C hardening: no unauthenticated side route to the provider, startup configuration validation,
production defaults (docs off, security headers, body limits, login rate limit, opaque 500s), readiness,
log redaction and the first-admin bootstrap."""
import logging

import pytest
from fastapi.testclient import TestClient

from app.gateway import config, db
from tests.test_gateway import gw  # noqa: F401


def fresh_app(monkeypatch, **env):
    for k in ("DOW_ENABLE_LEGACY_API", "DOW_ENV", "DOW_LOGIN_RATE_PER_MIN", "DATABASE_URL", "DOW_ADMIN_TOKEN",
              "DOW_ALLOWED_ORIGINS", "DOW_ENABLE_API_DOCS", "DOW_CONSOLE_DIR", "DOW_TRUST_PROXY_HEADERS",
              "DOW_TRUSTED_PROXY_HOPS"):
        monkeypatch.delenv(k, raising=False)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    config.reset_settings()
    from app.main import create_app
    return create_app()


def test_legacy_api_and_its_direct_gemini_route_are_off_by_default(monkeypatch, gw, tmp_path):
    c = TestClient(fresh_app(monkeypatch, DOW_CONSOLE_DIR=str(tmp_path / "no-console")))  # console not built
    for path in ("/agents/a1/ai-analysis", "/agents/", "/events/", "/dashboard/summary", "/digital-twin/simulate"):
        assert c.get(path).status_code in (404, 405), path
    r = c.get("/", follow_redirects=False)
    assert r.status_code == 307 and r.headers["location"] == "/lab"


def test_the_only_forwarding_route_is_the_gateway(monkeypatch, gw):
    """Every route that can reach the upstream provider goes through authorize(); enumerate the app's routes."""
    app = fresh_app(monkeypatch)

    def walk(routes, prefix=""):
        for r in routes:
            if hasattr(r, "original_router"):  # FastAPI wraps included routers
                yield from walk(r.original_router.routes, prefix + (getattr(r.original_router, "prefix", "") or ""))
            elif getattr(r, "path", None) is not None:
                yield prefix + r.path if not r.path.startswith(prefix) else r.path
    paths = set(walk(app.routes))
    assert "/admin/login" in paths and "/health/ready" in paths
    provider_routes = [p for p in paths if p.startswith("/v1/") and "chat" in p]
    assert provider_routes == ["/v1/chat/completions"]
    # The console's pages (/dashboard, /digital-twin, ...) are HTML routes with exact paths, not the legacy API.
    from app.console import CONSOLE_ROUTES
    pages = {f"/{n}" for n in CONSOLE_ROUTES}
    assert not any(p.startswith(("/agents", "/events", "/usage", "/digital-twin", "/dashboard")) for p in paths - pages)


@pytest.mark.parametrize("env,needle", [
    ({"DOW_ENV": "production"}, "DATABASE_URL is required"),
    ({"DOW_ENV": "production", "DATABASE_URL": "sqlite:///x.db"}, "use PostgreSQL in production"),
    ({"DOW_ENV": "production", "DATABASE_URL": "postgresql://u:p@h/d", "DOW_ADMIN_TOKEN": "short"}, "at least 32"),
    ({"DOW_ENV": "production", "DATABASE_URL": "postgresql://u:p@h/d", "DOW_ENABLE_LEGACY_API": "1"}, "legacy"),
    ({"DOW_RESERVATION_TTL_S": "ten"}, "not an integer"),
    ({"DOW_ALLOWED_ORIGINS": "*"}, "explicit origins"),
    ({"DOW_ENV": "staging"}, "DOW_ENV must be one of"),
    ({"DOW_BOOTSTRAP_ADMIN_USERNAME": "root"}, "Set both"),
    ({"DOW_UPSTREAM_BASE_URL": "ftp://x"}, "not an http(s) URL"),
])
def test_invalid_configuration_fails_at_startup_with_a_useful_message(monkeypatch, env, needle):
    for k in ("DATABASE_URL", "DOW_ENV", "DOW_ADMIN_TOKEN", "DOW_ENABLE_LEGACY_API"):
        monkeypatch.delenv(k, raising=False)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    config.reset_settings()
    with pytest.raises(config.ConfigError) as exc:
        config.validate_settings()
    assert needle in str(exc.value)
    config.reset_settings()


def test_application_starts_in_mock_mode_without_a_gemini_key(monkeypatch, tmp_path):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("DOW_UPSTREAM_API_KEY", raising=False)
    app = fresh_app(monkeypatch, DATABASE_URL=f"sqlite:///{tmp_path}/start.db", DOW_ENV="development")
    db.set_engine(None)
    try:
        with TestClient(app) as c:  # runs the lifespan: validation, migrations, reconciler
            r = c.get("/health/ready")
            assert r.status_code == 200, r.text
            assert r.json()["checks"]["provider"].startswith("not configured")
    finally:
        db.set_engine(None)
        config.reset_settings()


def test_production_defaults_docs_off_and_security_headers(monkeypatch, gw):
    c = TestClient(fresh_app(monkeypatch, DOW_ENV="production", DATABASE_URL="postgresql://u:p@h/d"))
    assert c.get("/docs").status_code == 404 and c.get("/openapi.json").status_code == 404
    r = c.get("/health")
    for h in ("x-content-type-options", "x-frame-options", "referrer-policy", "content-security-policy",
              "strict-transport-security", "x-request-id"):
        assert h in r.headers, h
    lab = c.get("/lab")
    assert "script-src 'self' 'unsafe-inline'" in lab.headers["content-security-policy"]  # the page's own CSP kept
    unauth = c.get("/admin/projects")
    assert unauth.status_code in (401, 503) and unauth.headers["cache-control"] == "no-store"


def test_cors_only_for_configured_origins(monkeypatch, gw):
    c = TestClient(fresh_app(monkeypatch, DOW_ALLOWED_ORIGINS="https://console.example.com"))
    ok = c.options("/v1/models", headers={"Origin": "https://console.example.com", "Access-Control-Request-Method": "GET"})
    assert ok.headers.get("access-control-allow-origin") == "https://console.example.com"
    bad = c.options("/v1/models", headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "GET"})
    assert "access-control-allow-origin" not in bad.headers
    c2 = TestClient(fresh_app(monkeypatch))
    none = c2.get("/health", headers={"Origin": "https://console.example.com"})
    assert "access-control-allow-origin" not in none.headers


def test_admin_body_limit_and_login_rate_limit(monkeypatch, gw):
    from app.http_security import login_limiter
    login_limiter.reset()
    c = TestClient(fresh_app(monkeypatch, DOW_LOGIN_RATE_PER_MIN="3"))
    big = c.post("/admin/login", content=b"{" + b" " * 2_000_000 + b"}", headers={"Content-Type": "application/json"})
    assert big.status_code == 413
    codes = [c.post("/admin/login", json={"username": "nobody", "password": "x" * 12}).status_code for _ in range(5)]
    assert codes[:3] == [401, 401, 401] and codes[3:] == [429, 429]
    login_limiter.reset()


def test_client_address_is_taken_from_the_right_of_x_forwarded_for():
    from app.http_security import client_from_forwarded_for as cf
    assert cf("203.0.113.7", 1) == "203.0.113.7"
    assert cf("1.1.1.1, 203.0.113.7", 1) == "203.0.113.7"          # the client prepended a fake address
    assert cf("1.1.1.1, 203.0.113.7, 10.0.0.2", 2) == "203.0.113.7"  # two proxies append
    assert cf("203.0.113.7", 3) == "203.0.113.7" and cf(" , ", 1) == "unknown"


def test_spoofed_x_forwarded_for_does_not_bypass_the_login_rate_limit(monkeypatch, gw):
    from app.http_security import login_limiter
    login_limiter.reset()
    c = TestClient(fresh_app(monkeypatch, DOW_LOGIN_RATE_PER_MIN="3", DOW_TRUST_PROXY_HEADERS="1"))
    codes = [c.post("/admin/login", json={"username": f"nobody{i}", "password": "x" * 12},
                    headers={"X-Forwarded-For": f"198.51.100.{i}, 203.0.113.7"}).status_code for i in range(5)]
    assert codes[:3] == [401, 401, 401] and codes[3:] == [429, 429]
    other = c.post("/admin/login", json={"username": "nobody", "password": "x" * 12},
                   headers={"X-Forwarded-For": "198.51.100.1, 203.0.113.8"})
    assert other.status_code == 401  # a different real client has its own budget
    login_limiter.reset()


def test_trusted_proxy_hops_must_be_positive(monkeypatch):
    monkeypatch.setenv("DOW_TRUSTED_PROXY_HOPS", "0")
    config.reset_settings()
    assert any("DOW_TRUSTED_PROXY_HOPS" in e for e in config.get_settings().errors)
    monkeypatch.delenv("DOW_TRUSTED_PROXY_HOPS")
    config.reset_settings()


def test_unhandled_errors_are_opaque(monkeypatch, gw):
    app = fresh_app(monkeypatch)

    @app.get("/boom")
    def boom():
        raise RuntimeError("db password is hunter2 dow_sk_SECRETSECRET")
    r = TestClient(app, raise_server_exceptions=False).get("/boom")
    assert r.status_code == 500 and r.json()["error"]["code"] == "internal_error"
    assert "hunter2" not in r.text and "dow_sk_" not in r.text and r.json()["error"]["request_id"]


def test_readiness_fails_closed_when_the_database_is_down(monkeypatch, gw):
    c = TestClient(fresh_app(monkeypatch))
    assert c.get("/health/ready").json()["checks"]["database"] == "ok"
    db.set_engine(db.make_engine("postgresql://nobody:x@127.0.0.1:1/none"))
    r = c.get("/health/ready")
    assert r.status_code == 503 and r.json()["checks"]["database"].startswith("unavailable")
    assert "nobody" not in r.text and "127.0.0.1" not in r.text


def test_logs_redact_credentials(caplog):
    from app.http_security import RedactingFilter, redact
    s = ("key dow_sk_AbCdEf123456 session dow_op_zzzzzzzzzzzz gemini AIzaSyA1234567890abcdefghijklmnop "
         "auth Bearer abc.def.ghi12345 db postgresql://dow:pa55word@db:5432/dow")
    out = redact(s)
    for secret in ("AbCdEf123456", "zzzzzzzzzzzz", "SyA1234567890", "abc.def.ghi12345", "pa55word"):
        assert secret not in out
    lg = logging.getLogger("dow.test.redact")
    lg.addFilter(RedactingFilter())
    with caplog.at_level(logging.INFO, logger="dow.test.redact"):
        lg.info("upstream said %s", "dow_sk_AbCdEf123456")
    assert "AbCdEf123456" not in caplog.text


def test_first_admin_bootstrap_is_once_only(monkeypatch, gw):
    from app.gateway import lifecycle, operators
    monkeypatch.setenv("DOW_BOOTSTRAP_ADMIN_USERNAME", "root-admin")
    monkeypatch.setenv("DOW_BOOTSTRAP_ADMIN_PASSWORD", "a-long-bootstrap-pass")
    config.reset_settings()
    assert lifecycle.bootstrap_admin() is True
    assert lifecycle.bootstrap_admin() is False  # an operator exists: never touched again
    ops = operators.list_operators()
    assert [o["username"] for o in ops] == ["root-admin"] and ops[0]["role"] == "admin"
    assert "password_hash" not in ops[0]
    config.reset_settings()
