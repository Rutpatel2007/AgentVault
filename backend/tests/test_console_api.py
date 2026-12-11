"""Read-only admin endpoints added for the console (docs/frontend-backend-mapping.md, G1 to G5)."""
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.gateway import db as gwdb
from app.gateway import operators
from app.gateway.ledger import ledger
from tests.test_gateway import ADMIN, chat, gw, login_as, make_project  # noqa: F401 (fixture)

H = {"Authorization": f"Bearer {ADMIN}"}
PW = "correct horse battery"


def _client():
    from app.main import app
    return TestClient(app)


def _counts():
    with ledger.engine.connect() as conn:
        return {t: conn.execute(select(func.count()).select_from(getattr(gwdb, t))).scalar()
                for t in ("requests", "budgets", "reservations", "run_predictions", "api_keys")}


# ------------------------------------------------------------------ G1
def test_keys_list_never_returns_secret_or_hash(gw):
    c = _client()
    p, key = make_project()
    created = c.post(f"/admin/projects/{p['id']}/keys", headers=H, json={"name": "ci"}).json()
    c.delete(f"/admin/keys/{created['id']}", headers=H)
    r = c.get(f"/admin/projects/{p['id']}/keys", headers=H)
    assert r.status_code == 200
    keys = r.json()["keys"]
    assert {k["name"] for k in keys} == {"t", "ci"}
    assert {k["id"]: k["status"] for k in keys}[created["id"]] == "revoked"
    body = r.text
    assert key not in body and created["api_key"] not in body and "key_hash" not in body
    for row in ledger.engine.connect().execute(select(gwdb.api_keys.c.key_hash)).all():
        assert row[0] not in body
    assert c.get("/admin/projects/prj_missing/keys", headers=H).status_code == 404


def test_keys_list_needs_auth_and_respects_scope(gw):
    c = _client()
    mine, _ = make_project()
    other, _ = make_project()
    assert c.get(f"/admin/projects/{mine['id']}/keys").status_code == 401
    operators.create_operator("keyscope", PW, "viewer", "test", project_ids=[mine["id"]])
    h = {"Authorization": "Bearer " + c.post("/admin/login", json={"username": "keyscope", "password": PW}).json()["token"]}
    assert c.get(f"/admin/projects/{mine['id']}/keys", headers=h).status_code == 200
    assert c.get(f"/admin/projects/{other['id']}/keys", headers=h).status_code == 404


# ------------------------------------------------------------------ G2
def test_spend_matches_the_request_log(client, gw):
    p, key = make_project()
    for i in range(3):
        assert chat(client, key, "hi [mock:tokens=20]", max_tokens=50, headers={"X-DoW-Agent": f"a{i % 2}"}).status_code == 200
    r = chat(client, key, "x", model="no-such-model")  # unpriced: BLOCK
    assert r.status_code >= 400
    out = client.get("/admin/spend", headers=H, params={"project_id": p["id"], "bucket": "hour"}).json()
    rows = ledger.list_requests(p["id"], limit=100)
    t = out["totals"]
    assert t["requests"] == len(rows) == 4
    assert t["actions"]["BLOCK"] == 1 and t["forwarded"] == 3
    assert t["settled_micros"] == sum(r["actual_micros"] or 0 for r in rows)
    assert t["reserved_micros"] == sum(r["reserved_micros"] or 0 for r in rows if r["decision"] == "ALLOW")
    assert t["active_agents"] == 2
    assert sum(b["requests"] for b in out["series"]) == 4
    assert len(out["series"]) in (24, 25)


def test_spend_filters_and_limits(client, gw):
    p, key = make_project()
    lab = ledger.create_project("lab", provider_mode="mock")
    chat(client, key, "hi [mock:tokens=5]", max_tokens=20)
    out = client.get("/admin/spend", headers=H, params={"provider_mode": "mock"}).json()
    assert out["totals"]["requests"] == 0 and lab["id"]
    assert client.get("/admin/spend", headers=H, params={"provider_mode": "provider"}).json()["totals"]["requests"] == 1
    now = datetime.now(timezone.utc)
    assert client.get("/admin/spend", headers=H, params={
        "since": (now - timedelta(days=400)).isoformat(), "bucket": "hour"}).status_code == 400
    assert client.get("/admin/spend", headers=H, params={
        "since": now.isoformat(), "until": (now - timedelta(hours=1)).isoformat()}).status_code == 400
    assert client.get("/admin/spend").status_code == 401


def test_spend_scoped_operator_sees_only_its_projects(client, gw):
    mine, k1 = make_project()
    other, k2 = make_project()
    chat(client, k1, "a [mock:tokens=5]", max_tokens=20)
    chat(client, k2, "b [mock:tokens=5]", max_tokens=20)
    chat(client, k2, "c [mock:tokens=5]", max_tokens=20)
    operators.create_operator("spendscope", PW, "viewer", "test", project_ids=[mine["id"]])
    h = {"Authorization": "Bearer " + client.post("/admin/login", json={"username": "spendscope", "password": PW}).json()["token"]}
    assert client.get("/admin/spend", headers=h).json()["totals"]["requests"] == 1
    assert client.get("/admin/spend", headers=h, params={"project_id": other["id"]}).status_code == 404
    assert client.get("/admin/spend", headers=H).json()["totals"]["requests"] == 3


# ------------------------------------------------------------------ G3
def test_monitor_filters_and_incremental_polling(client, gw):
    p, key = make_project()
    chat(client, key, "a [mock:tokens=5]", max_tokens=20, headers={"X-DoW-Agent": "alpha"})
    first = client.get("/admin/monitor", headers=H, params={"project_id": p["id"]}).json()
    assert first["server_time"] and first["requests"][0]["action"] in ("ALLOW", "WARN")  # WARN: model thinks by default
    mark = first["server_time"]
    chat(client, key, "b [mock:tokens=5]", max_tokens=20, headers={"X-DoW-Agent": "beta"})
    chat(client, key, "c", model="no-such-model")
    newer = client.get("/admin/monitor", headers=H, params={"project_id": p["id"], "since": mark}).json()["requests"]
    assert len(newer) == 2
    only_beta = client.get("/admin/monitor", headers=H, params={"agent_id": "beta"}).json()["requests"]
    assert [r["scope"]["agent_id"] for r in only_beta] == ["beta"]
    blocked = client.get("/admin/monitor", headers=H, params={"decision": "BLOCK"}).json()["requests"]
    assert len(blocked) == 1 and blocked[0]["action"] == "BLOCK"
    oldest = newer[-1]["created_at"]
    back = client.get("/admin/monitor", headers=H, params={"project_id": p["id"], "before": oldest}).json()["requests"]
    assert all(r["created_at"] < oldest for r in back) and len(back) >= 1
    assert client.get("/admin/monitor", headers=H, params={"decision": "nope"}).status_code == 422


def test_enforcement_action_from_stored_fields():
    from app.gateway.console_api import enforcement_action
    assert enforcement_action("ALLOW", None) == "ALLOW"
    assert enforcement_action("ALLOW", [{"action": "WARN"}, {"action": "CLAMP"}]) == "CLAMP"
    assert enforcement_action("ALLOW", [{"action": "DOWNGRADE"}]) == "DOWNGRADE"
    assert enforcement_action("BLOCK", [{"action": "THROTTLE"}]) == "THROTTLE"
    assert enforcement_action("BLOCK", [{"action": "BLOCK"}]) == "BLOCK"
    assert enforcement_action("HOLD", [{"action": "HOLD"}]) == "HOLD"


# ------------------------------------------------------------------ G4
def test_global_audit_is_admin_only_and_includes_events_without_project(client, gw):
    p, _ = make_project()
    viewer = login_as(client, "auditviewer", "viewer")
    client.put(f"/admin/projects/{p['id']}/budgets", headers=H, json={"scope_type": "project", "limit_usd": 2})
    assert client.get("/admin/audit", headers=viewer).status_code == 403
    allev = client.get("/admin/audit", headers=H, params={"limit": 1000}).json()["events"]
    actions = {e["action"] for e in allev}
    assert "operator.created" in actions or "operator.login" in actions
    sys_only = client.get("/admin/audit", headers=H, params={"no_project": True}).json()["events"]
    assert sys_only and all(e["project_id"] is None for e in sys_only)
    budget = client.get("/admin/audit", headers=H, params={"action": "budget."}).json()["events"]
    assert budget and all(e["action"].startswith("budget.") for e in budget)
    seqs = [e["seq"] for e in allev]
    assert seqs == sorted(seqs, reverse=True)
    page = client.get("/admin/audit", headers=H, params={"limit": 1}).json()
    assert page["next_before_seq"] == page["events"][0]["seq"]
    nxt = client.get("/admin/audit", headers=H, params={"limit": 1, "before_seq": page["next_before_seq"]}).json()
    assert nxt["events"][0]["seq"] < page["events"][0]["seq"]


def test_project_audit_filters(client, gw):
    p, _ = make_project()
    client.put(f"/admin/projects/{p['id']}/budgets", headers=H, json={"scope_type": "project", "limit_usd": 2})
    client.patch(f"/admin/projects/{p['id']}", headers=H, json={"warn_at_pct": 80})
    r = client.get(f"/admin/projects/{p['id']}/audit", headers=H, params={"action": "project.updated"}).json()
    assert [e["action"] for e in r["events"]] == ["project.updated"]
    assert all(e["project_id"] == p["id"] for e in
               client.get(f"/admin/projects/{p['id']}/audit", headers=H).json()["events"])


# ------------------------------------------------------------------ G5
def test_twin_preview_stores_nothing_and_matches_registration(client, gw):
    p, key = make_project()
    task = {"description": "Summarise ten support tickets", "context_length": 2000, "complexity_level": "medium"}
    before = _counts()
    r = client.post(f"/admin/projects/{p['id']}/twin/preview", headers=H, json={"task": task})
    assert r.status_code == 200, r.text
    out = r.json()
    assert _counts() == before
    assert out["stored"] is False and out["provenance"] == "SIMULATED"
    assert len(out["plans"]) == 3
    reg = client.post("/v1/dow/runs", headers={"Authorization": f"Bearer {key}"},
                      json={"run_id": "preview-check", "task": task})
    assert reg.status_code == 200, reg.text
    assert reg.json()["plan_name"] == out["selected_plan"]
    assert [x["plan_name"] for x in reg.json()["plans"]] == [x["plan_name"] for x in out["plans"]]


def test_twin_preview_permissions_and_validation(client, gw):
    p, _ = make_project()
    viewer = login_as(client, "twinviewer", "viewer")
    body = {"task": {"description": "x"}}
    assert client.post(f"/admin/projects/{p['id']}/twin/preview", headers=viewer, json=body).status_code == 403
    assert client.post("/admin/projects/prj_missing/twin/preview", headers=H, json=body).status_code == 404
    assert client.post(f"/admin/projects/{p['id']}/twin/preview", headers=H,
                       json={"task": {"description": "x", "complexity_level": "huge"}}).status_code == 422
    assert client.post(f"/admin/projects/{p['id']}/twin/preview", headers=H,
                       json={"task": {"description": "x"}, "plan_name": "Nope"}).status_code == 400
