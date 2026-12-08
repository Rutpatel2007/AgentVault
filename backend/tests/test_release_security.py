"""Stage G security regression tests. Each test pins down a check from the release security review
(docs/security-review.md) that was not already covered elsewhere, so a regression fails CI. Mock provider only."""
import logging

import pytest

from app.gateway import metering
from app.gateway.ledger import ledger
from tests.test_gateway import ADMIN, chat, gw, login_as, make_project  # noqa: F401


def _routes():
    """(method, path) for every route, walking the routers FastAPI wraps on include_router."""
    from app.main import app
    out = set()

    def walk(routes, prefix=""):
        for r in routes:
            if hasattr(r, "original_router"):
                walk(r.original_router.routes, prefix + (getattr(r.original_router, "prefix", "") or ""))
            elif getattr(r, "path", None) is not None:
                path = r.path if r.path.startswith(prefix) else prefix + r.path
                for m in getattr(r, "methods", None) or ():
                    if m != "HEAD":
                        out.add((m, path))
    walk(app.routes)
    return sorted(out)


def _fill(path, project_id):
    return (path.replace("{project_id}", project_id).replace("{run_id:path}", "r1")
            .replace("{", "").replace("}", ""))


PUBLIC_ADMIN = {("POST", "/admin/login")}


def test_every_admin_route_requires_credentials(client, gw):
    p, _ = make_project()
    admin_routes = [(m, path) for m, path in _routes() if path.startswith("/admin") and (m, path) not in PUBLIC_ADMIN]
    assert len(admin_routes) > 20  # the enumeration really found the admin API
    for m, path in admin_routes:
        url = _fill(path, p["id"])
        for headers in ({}, {"Authorization": "Bearer dow_op_forged"}, {"Authorization": "Basic YWRtaW46YWRtaW4="},
                        {"Authorization": f"Bearer {ADMIN}x"}):
            r = client.request(m, url, json={}, headers=headers)
            assert r.status_code == 401, (m, path, headers, r.status_code, r.text[:200])
            assert "DOW_ADMIN_TOKEN" not in r.text


def test_every_mutating_admin_route_refuses_a_viewer(client, gw):
    p, _ = make_project()
    viewer = login_as(client, "audit-viewer", "viewer")
    # a viewer may end its own session and enrol its own second factor
    exempt = {("POST", "/admin/login"), ("POST", "/admin/logout"), ("POST", "/admin/mfa/setup"),
              ("POST", "/admin/mfa/enable")}
    for m, path in _routes():
        if not path.startswith("/admin") or m == "GET" or (m, path) in exempt:
            continue
        r = client.request(m, _fill(path, p["id"]), json={}, headers=viewer)
        assert r.status_code == 403, (m, path, r.status_code, r.text[:200])


def test_every_v1_route_requires_an_api_key(client, gw):
    v1 = [(m, path) for m, path in _routes() if path.startswith("/v1")]
    assert ("POST", "/v1/chat/completions") in v1
    for m, path in v1:
        for headers in ({}, {"Authorization": "Bearer dow_sk_forged"}, {"Authorization": f"Bearer {ADMIN}"}):
            r = client.request(m, _fill(path, "x"), json={}, headers=headers)
            assert r.status_code == 401, (m, path, headers, r.status_code)
    assert gw.calls == 0


def test_an_api_key_cannot_read_another_projects_runs_plans_requests_or_approvals(client, gw):
    one = metering.cost_micros("gemini-2.5-flash", 40, 200) + 50
    p, key = make_project(budget_micros=one, allow_clamp=False, approval_max_extension_micros=5 * one)
    _, other = make_project()
    r = chat(client, key, headers={"X-DoW-Run": "secret-run"}, max_tokens=200)
    assert r.status_code == 200
    rid = r.headers["X-DoW-Request-Id"]
    client.post("/v1/dow/runs", json={"run_id": "secret-plan", "task": {"description": "x", "context_length": 500,
                                                                         "complexity_level": "simple"}},
                headers={"Authorization": f"Bearer {key}"})
    held = chat(client, key, max_tokens=200)
    assert held.status_code == 402
    approval_id = held.json()["error"]["dow"]["approval_id"]
    H = {"Authorization": f"Bearer {other}"}
    for url in (f"/v1/dow/requests/{rid}", "/v1/dow/runs/secret-run", "/v1/dow/run-plans/secret-plan",
                f"/v1/dow/approvals/{approval_id}"):
        r = client.get(url, headers=H)
        assert r.status_code == 404, (url, r.status_code, r.text[:200])
        assert "secret" not in r.text
    r = client.post("/v1/dow/runs/secret-plan/complete", headers=H)
    assert r.status_code == 404


def test_child_runs_cannot_escape_their_parent_or_reach_another_project(client, gw):
    p, key = make_project(run_child_limit=5)
    victim, vkey = make_project()
    assert chat(client, vkey, headers={"X-DoW-Run": "shared-name"}, max_tokens=10).status_code == 200
    v_before = {b["scope_key"]: b["spent_micros"] for b in ledger.list_budgets(victim["id"]) if b["scope_type"] == "run"}
    # naming another project's run as parent creates a NEW parent in the caller's project
    assert chat(client, key, headers={"X-DoW-Run": "c0", "X-DoW-Parent-Run": "shared-name"}, max_tokens=10).status_code == 200
    v_after = {b["scope_key"]: b["spent_micros"] for b in ledger.list_budgets(victim["id"]) if b["scope_type"] == "run"}
    assert v_after == v_before

    def runs():
        return {b["scope_key"]: b["spent_micros"] for b in ledger.list_budgets(p["id"]) if b["scope_type"] == "run"}
    chat(client, key, headers={"X-DoW-Run": "c1", "X-DoW-Parent-Run": "A"}, max_tokens=10)
    a1 = runs()["A"]
    # dropping the parent header does not detach the child: lineage is stored, not taken from the request
    assert chat(client, key, headers={"X-DoW-Run": "c1"}, max_tokens=10).status_code == 200
    a2 = runs()["A"]
    assert a2 > a1
    # a grandchild rolls up to the root
    assert chat(client, key, headers={"X-DoW-Run": "gc", "X-DoW-Parent-Run": "c1"}, max_tokens=10).status_code == 200
    assert runs()["A"] > a2
    # re-parenting, cycles and self-parenting are refused before the provider
    calls = gw.calls
    for hdr, code in (({"X-DoW-Run": "c1", "X-DoW-Parent-Run": "B"}, "run_parent_mismatch"),
                      ({"X-DoW-Run": "A", "X-DoW-Parent-Run": "c1"}, "run_parent_mismatch"),
                      ({"X-DoW-Run": "s", "X-DoW-Parent-Run": "s"}, "run_lineage_invalid"),
                      ({"X-DoW-Parent-Run": "A"}, "parent_without_run")):
        r = chat(client, key, headers=hdr, max_tokens=10)
        assert r.status_code == 400 and r.json()["error"]["code"] == code, (hdr, r.text[:200])
    assert gw.calls == calls


@pytest.mark.parametrize("value", ["yes", 1, "false", {"x": 1}])
def test_stream_must_be_a_json_boolean(client, gw, value):
    _, key = make_project()
    r = chat(client, key, stream=value, max_tokens=10)
    assert r.status_code == 400 and r.json()["error"]["code"] == "invalid_request"
    assert gw.calls == 0


def test_scope_ids_are_validated_before_storage(client, gw):
    _, key = make_project()
    for hdr in ({"X-DoW-Run": "a" * 129}, {"X-DoW-Run": "r x"}, {"X-DoW-Agent": "<script>"},
                {"X-DoW-Run": "ok", "X-DoW-Parent-Run": "p;drop"}):
        r = chat(client, key, headers=hdr, max_tokens=10)
        assert r.status_code == 400, hdr
    assert gw.calls == 0


def test_client_supplied_budget_or_project_headers_change_nothing(client, gw):
    p, key = make_project(budget_micros=metering.micros(0.001))
    other, _ = make_project()
    r = chat(client, key, headers={"X-DoW-Budget": "1000000", "X-DoW-Project": other["id"], "X-DoW-Limit": "0"},
             max_tokens=10)
    assert r.status_code == 200
    req = ledger.get_request(r.headers["X-DoW-Request-Id"])
    assert req["project_id"] == p["id"]
    proj = next(b for b in ledger.list_budgets(p["id"]) if b["scope_type"] == "project" and b["period"] == "total")
    assert proj["limit_micros"] == metering.micros(0.001)


def test_an_approval_cannot_be_decided_twice(client, gw):
    one = metering.cost_micros("gemini-2.5-flash", 40, 200) + 50
    p, key = make_project(budget_micros=one, allow_clamp=False, approval_max_extension_micros=5 * one)
    chat(client, key, max_tokens=200)
    held = chat(client, key, max_tokens=200)
    approval_id = held.json()["error"]["dow"]["approval_id"]
    op = login_as(client, "approver", "operator")
    assert client.post(f"/admin/approvals/{approval_id}/approve", json={"amount_usd": 0.001}, headers=op).status_code == 200
    for verb in ("approve", "reject"):
        r = client.post(f"/admin/approvals/{approval_id}/{verb}", json={}, headers=op)
        assert r.status_code == 409, (verb, r.text)
    proj = next(b for b in ledger.list_budgets(p["id"]) if b["scope_type"] == "project" and b["period"] == "total")
    assert proj["extension_micros"] == metering.micros(0.001)  # granted once


def test_no_credentials_or_prompt_content_reach_the_logs(client, gw, caplog):
    secret_prompt = "PROMPT-CANARY-7f3a"
    with caplog.at_level(logging.DEBUG):
        _, key = make_project()
        chat(client, key, content=secret_prompt, max_tokens=10)
        chat(client, key + "tampered", content=secret_prompt, max_tokens=10)
        chat(client, key, content=secret_prompt, max_tokens=10, stream=True)
        chat(client, key, content=secret_prompt + " [mock:error=500]", max_tokens=10)  # an error path that logs
        login_as(client, "logcheck", "operator", password="correct horse battery staple")
        client.post("/admin/login", json={"username": "logcheck", "password": "wrong horse battery staple"})
        tok = client.post("/admin/login", json={"username": "logcheck",
                                                  "password": "correct horse battery staple"}).json()["token"]
        client.get("/admin/projects", headers={"Authorization": f"Bearer {tok}"})
    assert any(r.name.startswith("dow") for r in caplog.records)  # the gateway's own error log was captured
    # Raw records, before the stdout handler's redaction filter: nothing sensitive is even passed to the logger.
    text = caplog.text + "".join(str(r.args) for r in caplog.records)
    for needle in (key, key[8:], tok, tok[7:], ADMIN, "correct horse battery staple", "wrong horse battery staple",
                   secret_prompt, "mock-key"):
        assert needle not in text, needle


def test_stored_credentials_are_hashes_only(client, gw):
    from sqlalchemy import select
    from app.gateway.db import api_keys, operator_sessions, operators
    _, key = make_project()
    login_as(client, "hashcheck", "viewer", password="correct horse battery staple")
    tok = client.post("/admin/login", json={"username": "hashcheck",
                                              "password": "correct horse battery staple"}).json()["token"]
    with ledger.engine.connect() as conn:
        dump = " ".join(str(dict(r)) for t in (api_keys, operator_sessions, operators)
                        for r in conn.execute(select(t)).mappings())
    for needle in (key, key[8:], tok, tok[7:], "correct horse battery staple"):
        assert needle not in dump


def test_the_suite_cannot_reach_the_network():
    import socket
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        with pytest.raises(RuntimeError, match="must not reach the network"):
            s.connect(("142.250.0.1", 443))  # any public address, e.g. a provider endpoint
    finally:
        s.close()
