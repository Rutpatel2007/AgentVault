"""Operators scoped to projects act only inside them and cannot learn what lies outside."""
from fastapi.testclient import TestClient

from app.gateway import operators
from tests.test_gateway import ADMIN, chat, gw, make_project  # noqa: F401 (fixture)

PW = "correct horse battery"
BOOT = {"Authorization": f"Bearer {ADMIN}"}


def _client():
    from app.main import app
    return TestClient(app)


def _session(c, user):
    return {"Authorization": f"Bearer {c.post('/admin/login', json={'username': user, 'password': PW}).json()['token']}"}


def test_scoped_operator_sees_only_its_projects(gw):
    c = _client()
    mine, _ = make_project()
    other, _ = make_project()
    operators.create_operator("scoped", PW, "admin", "test", project_ids=[mine["id"]])
    h = _session(c, "scoped")
    assert c.get(f"/admin/projects/{mine['id']}/usage", headers=h).status_code == 200
    assert c.get(f"/admin/projects/{other['id']}/usage", headers=h).status_code == 404
    assert c.get(f"/admin/projects/{other['id']}/audit", headers=h).status_code == 404
    assert [p["id"] for p in c.get("/admin/projects", headers=h).json()["projects"]] == [mine["id"]]
    # objects owned by another project are refused too, without revealing they exist
    from app.gateway.ledger import ledger
    row, _ = ledger.create_api_key(other["id"], "other")
    assert c.delete(f"/admin/keys/{row['id']}", headers=h).status_code == 404
    assert c.delete("/admin/keys/key_does_not_exist", headers=h).status_code == 404
    # anything spanning projects is refused
    assert c.get("/admin/operators", headers=h).status_code == 404
    assert c.get("/admin/monitor", headers=h).status_code == 404
    assert c.post("/admin/projects", headers=h, json={"name": "x", "budget_usd": 1}).status_code == 404


def test_scope_can_be_changed_and_removed_by_an_admin(gw):
    c = _client()
    a, _ = make_project()
    b, _ = make_project()
    o = operators.create_operator("mover", PW, "viewer", "test", project_ids=[a["id"]])
    r = c.patch(f"/admin/operators/{o['id']}", headers=BOOT, json={"project_ids": [b["id"]]})
    assert r.status_code == 200 and r.json()["project_ids"] == [b["id"]]
    h = _session(c, "mover")
    assert c.get(f"/admin/projects/{a['id']}/usage", headers=h).status_code == 404
    assert c.get(f"/admin/projects/{b['id']}/usage", headers=h).status_code == 200
    c.patch(f"/admin/operators/{o['id']}", headers=BOOT, json={"project_ids": None})
    assert c.get(f"/admin/projects/{a['id']}/usage", headers=h).status_code == 200
    # an unrelated change leaves the scope alone
    c.patch(f"/admin/operators/{o['id']}", headers=BOOT, json={"project_ids": [a["id"]]})
    r = c.patch(f"/admin/operators/{o['id']}", headers=BOOT, json={"role": "operator"})
    assert r.json()["project_ids"] == [a["id"]]


def test_unknown_project_in_scope_is_rejected(gw):
    c = _client()
    r = c.post("/admin/operators", headers=BOOT,
               json={"username": "ghost", "password": PW, "role": "viewer", "project_ids": ["prj_nope"]})
    assert r.status_code == 404
