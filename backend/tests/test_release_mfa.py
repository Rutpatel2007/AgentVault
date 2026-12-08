"""Operator second factor (TOTP) and the bootstrap token switching itself off."""
from fastapi.testclient import TestClient

from app.gateway import config, operators
from tests.test_gateway import ADMIN, gw  # noqa: F401 (fixture)

PW = "correct horse battery"
BOOT = {"Authorization": f"Bearer {ADMIN}"}


def _client():
    from app.main import app
    return TestClient(app)


def _login(c, user, totp=None):
    return c.post("/admin/login", json={"username": user, "password": PW, **({"totp": totp} if totp else {})})


def _enrol(c, user, monkeypatch, at=1_000_000.0):
    monkeypatch.setattr(operators, "_now_s", lambda: at)
    tok = _login(c, user).json()["token"]
    h = {"Authorization": f"Bearer {tok}"}
    secret = c.post("/admin/mfa/setup", headers=h).json()["secret"]
    code = operators.totp_code(secret, int(at // 30))
    assert c.post("/admin/mfa/enable", headers=h, json={"code": code}).json()["mfa_enabled"]
    return secret


def test_rfc6238_reference_vector():
    # RFC 6238 appendix B, SHA-1, T=59 s: 94287082 (8 digits) -> last 6 digits
    import base64
    secret = base64.b32encode(b"12345678901234567890").decode()
    assert operators.totp_code(secret, 59 // 30) == "287082"


def test_login_needs_a_valid_unreplayed_code_once_enrolled(gw, monkeypatch):
    c = _client()
    operators.create_operator("alice", PW, "operator", "test")
    secret = _enrol(c, "alice", monkeypatch)
    assert _login(c, "alice").json()["detail"]["code"] == "mfa_required"
    assert _login(c, "alice", "000000").status_code == 401
    t = 1_000_000.0 + 60
    monkeypatch.setattr(operators, "_now_s", lambda: t)
    good = operators.totp_code(secret, int(t // 30))
    r = _login(c, "alice", good)
    assert r.status_code == 200 and r.json()["role"] == "operator"
    assert _login(c, "alice", good).status_code == 401  # replay


def test_required_mfa_limits_unenrolled_sessions_to_setup(gw, monkeypatch):
    monkeypatch.setenv("DOW_REQUIRE_MFA", "1")
    config.reset_settings()
    c = _client()
    operators.create_operator("bob", PW, "admin", "test")
    r = _login(c, "bob")
    assert r.json()["role"] == operators.MFA_SETUP_ROLE
    h = {"Authorization": f"Bearer {r.json()['token']}"}
    assert c.get("/admin/operators", headers=h).status_code == 403
    _enrol(c, "bob", monkeypatch)
    assert c.get("/admin/operators", headers=h).status_code == 200  # enrolled: full role


def test_admin_can_reset_a_second_factor(gw, monkeypatch):
    c = _client()
    o = operators.create_operator("carol", PW, "viewer", "test")
    _enrol(c, "carol", monkeypatch)
    r = c.patch(f"/admin/operators/{o['id']}", headers=BOOT, json={"mfa_reset": True})
    assert r.status_code == 200 and r.json()["totp_enabled"] is False
    assert "totp_secret" not in r.json()
    assert _login(c, "carol").status_code == 200


def test_bootstrap_token_stops_once_an_admin_exists_when_configured(gw, monkeypatch):
    monkeypatch.setenv("DOW_ADMIN_TOKEN_AFTER_SETUP", "0")
    config.reset_settings()
    c = _client()
    assert c.get("/admin/me", headers=BOOT).status_code == 200
    operators.create_operator("dave", PW, "admin", "test")
    assert c.get("/admin/me", headers=BOOT).status_code == 401
