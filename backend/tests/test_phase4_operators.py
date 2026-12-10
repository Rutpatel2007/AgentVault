"""Phase 4.4 tests: authenticated operator identity, roles, sessions and identity-bound audit records.
Runs on SQLite and, when DOW_TEST_POSTGRES_URL is set, on Postgres."""
from datetime import timedelta

from sqlalchemy import select, update

from app.gateway import metering, operators
from app.gateway.db import operator_sessions, operators as operators_table
from app.gateway.ledger import ledger, utcnow
from tests.test_gateway import ADMIN, chat, gw, login_as, make_project  # noqa: F401
from tests.test_phase3_enforcement import _approval_project

H = {"Authorization": f"Bearer {ADMIN}"}
PW = "correct horse battery"


def audit(p_id=None):
    if p_id:
        return ledger.list_audit(p_id)
    with ledger.engine.connect() as conn:
        from app.gateway.db import audit_events
        rows = conn.execute(select(audit_events).where(audit_events.c.project_id.is_(None))
                            .order_by(audit_events.c.created_at.desc())).mappings().all()
    return [dict(r) for r in rows]


def test_approved_extension_audit_record_names_the_authenticated_operator(client, gw):
    """Acceptance (4.4): the audit record of an approved extension shows the authenticated operator, the
    scope, the amount, the expiry and the time; a user without the role is refused."""
    p, key, one = _approval_project(client)
    chat(client, key, "[mock:tokens=100]", max_tokens=100)
    aid = chat(client, key, max_tokens=100).headers["X-DoW-Approval-Id"]
    viewer = login_as(client, "victor", "viewer")
    r = client.post(f"/admin/approvals/{aid}/approve", json={}, headers=viewer)
    assert r.status_code == 403 and ledger.get_approval(aid)["status"] == "pending"
    denied = audit()[0]
    assert denied["action"] == "auth.denied" and denied["actor"] == "victor" and denied["actor_role"] == "viewer"
    ops = login_as(client, "olivia", "operator")
    ok = client.post(f"/admin/approvals/{aid}/approve", json={"amount_usd": metering.usd(2 * one), "ttl_s": 600},
                     headers={**ops, "X-DoW-Actor": "someone-else"})
    assert ok.status_code == 200 and ok.json()["decided_by"] == "olivia" and ok.json()["decided_by_auth"] == "session"
    rec = next(e for e in ledger.list_audit(p["id"]) if e["action"] == "approval.approved")
    olivia = next(o for o in operators.list_operators() if o["username"] == "olivia")
    assert rec["actor"] == "olivia" and rec["actor_id"] == olivia["id"]
    assert rec["actor_role"] == "operator" and rec["auth_method"] == "session"
    d = rec["details"]
    assert d["scope"] == "project:" and d["granted_micros"] == 2 * one and d["grant_expires_at"] and rec["created_at"]


def test_role_matrix(client, gw):
    p, key = make_project()
    viewer, ops, adm = login_as(client, "vee", "viewer"), login_as(client, "opp", "operator"), login_as(client, "adm", "admin")
    pid = p["id"]
    # viewer: read only
    assert client.get(f"/admin/projects/{pid}/usage", headers=viewer).status_code == 200
    assert client.get(f"/admin/projects/{pid}/audit", headers=viewer).status_code == 200
    kill = {"scope_type": "project", "status": "killed"}
    assert client.put(f"/admin/projects/{pid}/budgets", json=kill, headers=viewer).status_code == 403
    assert client.post("/admin/reconcile", headers=viewer).status_code == 403
    # operator: kill switch yes, limits / projects / keys no
    assert client.put(f"/admin/projects/{pid}/budgets", json={"scope_type": "project", "limit_usd": 9}, headers=ops).status_code == 403
    assert client.post("/admin/projects", json={"name": "x"}, headers=ops).status_code == 403
    assert client.post(f"/admin/projects/{pid}/keys", json={}, headers=ops).status_code == 403
    assert client.get("/admin/operators", headers=ops).status_code == 403
    assert client.put(f"/admin/projects/{pid}/budgets", json=kill, headers=ops).json()["status"] == "killed"
    assert chat(client, key).status_code == 403
    k = client.post(f"/admin/projects/{pid}/keys", json={"name": "n"}, headers=adm).json()
    assert client.delete(f"/admin/keys/{k['id']}", headers=ops).status_code == 200
    assert client.post("/admin/reconcile", headers=ops).status_code == 200
    # admin: limits and policy
    assert client.put(f"/admin/projects/{pid}/budgets", json={"scope_type": "project", "limit_usd": 9}, headers=adm).status_code == 200
    assert client.patch(f"/admin/projects/{pid}", json={"warn_at_pct": 80}, headers=adm).status_code == 200
    acts = [(e["actor"], e["action"], e["actor_role"]) for e in ledger.list_audit(pid)]
    assert ("opp", "budget.killed", "operator") in acts and ("opp", "key.revoked", "operator") in acts
    assert ("adm", "project.updated", "admin") in acts


def test_login_failures_lock_the_account_and_are_audited(client, gw):
    login_as(client, "lou", "operator")
    for _ in range(operators.MAX_FAILED_LOGINS):
        assert client.post("/admin/login", json={"username": "lou", "password": "wrong password!"}).status_code == 401
    r = client.post("/admin/login", json={"username": "lou", "password": PW})
    assert r.status_code == 429  # locked even with the right password
    assert client.post("/admin/login", json={"username": "nobody", "password": PW}).status_code == 401
    assert sum(1 for e in audit() if e["action"] == "operator.login_failed") == operators.MAX_FAILED_LOGINS
    with ledger.engine.begin() as conn:
        conn.execute(update(operators_table).where(operators_table.c.username == "lou")
                     .values(locked_until=utcnow() - timedelta(seconds=1)))
    assert client.post("/admin/login", json={"username": "lou", "password": PW}).status_code == 200


def test_secrets_are_stored_hashed(client, gw):
    hdr = login_as(client, "hash", "viewer")
    token = hdr["Authorization"][7:]
    with ledger.engine.connect() as conn:
        o = conn.execute(select(operators_table).where(operators_table.c.username == "hash")).mappings().first()
        s = conn.execute(select(operator_sessions)).mappings().all()
    assert o["password_hash"].startswith("scrypt$") and PW not in o["password_hash"]
    assert all(token not in r["token_hash"] for r in s) and len(s[0]["token_hash"]) == 64
    assert "password_hash" not in client.get("/admin/operators", headers=H).json()["operators"][0]


def test_sessions_end_on_logout_expiry_disable_and_password_reset(client, gw):
    a = login_as(client, "sam", "viewer")
    assert client.get("/admin/me", headers=a).json() == {"name": "sam", "role": "viewer", "auth_method": "session",
                                                          "operator_id": client.get("/admin/me", headers=a).json()["operator_id"],
                                                          "project_ids": None}
    assert client.post("/admin/logout", headers=a).status_code == 200
    assert client.get("/admin/me", headers=a).status_code == 401
    b = {"Authorization": "Bearer " + client.post("/admin/login", json={"username": "sam", "password": PW}).json()["token"]}
    with ledger.engine.begin() as conn:
        conn.execute(update(operator_sessions).values(expires_at=utcnow() - timedelta(seconds=1)))
    assert client.get("/admin/me", headers=b).status_code == 401
    c = {"Authorization": "Bearer " + client.post("/admin/login", json={"username": "sam", "password": PW}).json()["token"]}
    sam = client.get("/admin/me", headers=c).json()["operator_id"]
    assert client.patch(f"/admin/operators/{sam}", json={"role": "operator"}, headers=H).status_code == 200
    assert client.get("/admin/me", headers=c).json()["role"] == "operator"  # role change applies at once
    assert client.patch(f"/admin/operators/{sam}", json={"password": "another long secret"}, headers=H).status_code == 200
    assert client.get("/admin/me", headers=c).status_code == 401  # password reset ends sessions
    d = {"Authorization": "Bearer " + client.post("/admin/login", json={"username": "sam", "password": "another long secret"}).json()["token"]}
    assert client.patch(f"/admin/operators/{sam}", json={"disabled": True}, headers=H).status_code == 200
    assert client.get("/admin/me", headers=d).status_code == 401
    assert client.post("/admin/login", json={"username": "sam", "password": "another long secret"}).status_code == 401
    assert client.get("/admin/me", headers={"Authorization": "Bearer dow_op_forged"}).status_code == 401


def test_operator_account_rules(client, gw):
    assert client.post("/admin/operators", json={"username": "short", "password": "x" * 5, "role": "viewer"},
                       headers=H).status_code == 400
    assert client.post("/admin/operators", json={"username": "bootstrap-admin", "password": PW, "role": "admin"},
                       headers=H).status_code == 400
    assert client.post("/admin/operators", json={"username": "dup", "password": PW, "role": "viewer"}, headers=H).status_code == 200
    assert client.post("/admin/operators", json={"username": "dup", "password": PW, "role": "viewer"}, headers=H).status_code == 409
    me = login_as(client, "root1", "admin")
    my_id = client.get("/admin/me", headers=me).json()["operator_id"]
    assert client.patch(f"/admin/operators/{my_id}", json={"role": "viewer"}, headers=me).status_code == 400
    assert client.patch(f"/admin/operators/{my_id}", json={"disabled": True}, headers=me).status_code == 400


def test_bootstrap_token_is_recorded_as_bootstrap_not_as_a_person(client, gw):
    p = client.post("/admin/projects", json={"name": "b"}, headers={**H, "X-DoW-Actor": "ceo"}).json()
    e = ledger.list_audit(p["id"])[0]
    assert e["actor"] == "bootstrap-admin" and e["auth_method"] == "bootstrap_token" and e["actor_id"] is None
    assert client.post("/admin/logout", headers=H).status_code == 400


def test_cli_creates_operator_and_audits_as_local_cli(gw, monkeypatch, capsys):
    from app.gateway import cli
    monkeypatch.setenv("DOW_NEW_OPERATOR_PASSWORD", PW)
    assert cli.main(["create-operator", "--username", "first", "--role", "admin", "--actor", "deployer"]) == 0
    assert "password_hash" not in capsys.readouterr().out
    e = next(x for x in audit() if x["action"] == "operator.created")
    assert e["actor"] == "cli:deployer" and e["auth_method"] == "local_cli"
    token, info = operators.login("first", PW)
    assert info["role"] == "admin" and operators.authenticate_session(token).can("admin")
