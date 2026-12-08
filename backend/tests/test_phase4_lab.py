"""Phase 4.7 tests: the Live Security Lab runs real requests through the gateway against mock-mode lab
projects, never reaches the configured provider, and every summary is read back from the ledger."""
import time
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from app.gateway import lab
from app.gateway.firewall import RequestScope, authorize
from app.gateway.ledger import ledger, utcnow
from tests.test_gateway import ADMIN, MODEL, chat, gw, login_as, make_project  # noqa: F401

H = {"Authorization": f"Bearer {ADMIN}"}

EXPECTED_CODES = {
    "run_id_rotation": "scope_limit_exceeded", "missing_ids": "run_id_required",
    "retry_storm": "request_limit_exceeded", "context_bomb": "budget_exceeded",
    "model_escalation": "model_not_allowed", "multi_agent_amplification": "run_child_limit_exceeded",
    "unpriced_tool": "unpriced_tool", "compromised_key": "budget_exceeded", "concurrent_amplification": "budget_exceeded",
}


def run(client, name, headers=H, **body):
    r = client.post(f"/admin/lab/scenarios/{name}/run", json={"wait": True, **body}, headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


@pytest.mark.parametrize("name", [s.name for s in lab.ATTACKS])
def test_attack_scenarios_issue_real_requests_and_are_contained(client, gw, name):
    out = run(client, name)
    assert out["status"] == "completed", out["error"]
    s = out["summary"]
    prot = s["protected"]
    assert prot["requests"] > 0 and prot["reconciliation_consistent"] and prot["held_reservations"] == 0
    assert ledger.get_project(out["protected_project_id"])["provider_mode"] == "mock"
    assert gw.calls == 0  # the configured (non-lab) provider was never called
    codes = set(prot["reason_codes"])
    if name in EXPECTED_CODES:
        assert EXPECTED_CODES[name] in codes, codes
    if s["unprotected"]:
        assert s["unprotected"]["requests"] >= prot["requests"] - 1
        assert s["spend_prevented_micros"] > 0 and s["unprotected"]["spent_micros"] > prot["spent_micros"]
    else:
        assert prot["provider_contacted"] == 0 and "spend_prevented_note" in s
    if name == "compromised_key":
        assert prot["by_key"]["main"]["allowed"] == prot["by_key"]["main"]["requests"]  # legit key unaffected
        assert any(x.get("status") == 401 for x in out["log"] if x.get("key") == "leaked")  # after revocation
    if name == "concurrent_amplification":
        p = ledger.get_project(out["protected_project_id"])
        b = next(b for b in ledger.list_budgets(p["id"]) if b["scope_type"] == "project")
        assert b["spent_micros"] <= b["limit_micros"]
    if name == "output_flood":
        assert all(r["max_output_tokens"] <= 1024 for r in ledger.list_requests(out["protected_project_id"]))
    if name == "overthink":
        reqs = ledger.list_requests(out["protected_project_id"])
        assert all((r["provider_usage"] or {}).get("hidden_tokens", 0) <= 1024 for r in reqs)


@pytest.mark.parametrize("name", [s.name for s in lab.INTERVENTIONS])
def test_each_graduated_action_has_its_real_effect(client, gw, name):
    out = run(client, name)
    assert out["status"] == "completed", out["error"]
    check = out["summary"]["check"]
    assert check["effect_verified"], check
    if name != "action_allow":
        assert check["reason"] and check["reason"]["code"] and check["reason"]["action"]


def test_failure_recovery_checks(client, gw):
    out = run(client, "failure_recovery")
    assert out["status"] == "completed", out["error"]
    checks = out["summary"]["checks"]
    executed = [c for c in checks if c["ok"] is not None]
    assert len(executed) == 9 and all(c["ok"] for c in executed), [c for c in executed if not c["ok"]]
    skipped = [c for c in checks if c["ok"] is None]
    assert skipped and "not_executed" in skipped[0]
    assert out["summary"]["protected"]["reconciliation_consistent"]


def test_lab_time_travel_never_touches_other_projects(gw):
    p, key = make_project()
    a = authorize(ledger, ledger.authenticate(key), {"model": MODEL, "messages": [{"role": "user", "content": "x"}]},
                  RequestScope(), False)
    lp, lkeys, _ = lab._lab_project("t", {"budget_micros": 10**6}, ("main",))
    assert ledger.expire_stale(now=utcnow() + timedelta(hours=1), project_id=lp["id"]) == 0
    assert ledger.get_reservation(a.reservation_id)["status"] == "held"


def test_provider_mode_is_immutable(client, gw):
    lp, _, _ = lab._lab_project("t", {"budget_micros": 10**6}, ("main",))
    ledger.update_project(lp["id"], provider_mode="provider")
    assert ledger.get_project(lp["id"])["provider_mode"] == "mock"
    p = client.post("/admin/projects", json={"name": "prod"}, headers=H).json()
    client.patch(f"/admin/projects/{p['id']}", json={"provider_mode": "mock"}, headers=H)
    assert ledger.get_project(p["id"])["provider_mode"] == "provider"


def test_lab_permissions_and_live_guards(client, gw, monkeypatch):
    viewer = login_as(client, "viv", "viewer")
    ops = login_as(client, "opal", "operator")
    assert client.get("/admin/lab/scenarios", headers=viewer).status_code == 200
    assert client.post("/admin/lab/scenarios/retry_storm/run", json={"wait": True}, headers=viewer).status_code == 403
    assert client.post("/admin/lab/scenarios/nope/run", json={}, headers=ops).status_code == 404
    assert client.post("/admin/lab/scenarios/retry_storm/run", json={"live": True}, headers=H).status_code == 400
    live = {"live": True, "confirm_paid": True, "max_usd": 0.01}
    assert client.post("/admin/lab/scenarios/runaway_research_agent/run", json=live, headers=ops).status_code == 403
    r = client.post("/admin/lab/scenarios/runaway_research_agent/run", json=live, headers=H)
    assert r.status_code == 409 and "DOW_LAB_ALLOW_LIVE" in r.json()["detail"]
    monkeypatch.setenv("DOW_LAB_ALLOW_LIVE", "1")
    r = client.post("/admin/lab/scenarios/runaway_research_agent/run", json=live, headers=H)
    assert r.status_code == 409 and "not a live provider" in r.json()["detail"]  # the test upstream is the mock
    assert client.post("/admin/lab/scenarios/runaway_research_agent/run", json={**live, "max_usd": 0.5},
                       headers=H).status_code == 422
    assert gw.calls == 0


def _wait_status(tc, run_id, want, timeout=60):
    deadline = time.time() + timeout
    while time.time() < deadline:
        r = tc.get(f"/admin/lab/runs/{run_id}", headers=H).json()
        if r["status"] in want:
            return r
        time.sleep(0.2)
    raise AssertionError(f"lab run stuck in {r['status']}: {r.get('error')}")


def test_sdk_hold_poll_and_retry_after_operator_approval(gw):
    from app.main import app
    with TestClient(app) as tc:
        ops = login_as(tc, "olga", "operator")
        r = tc.post("/admin/lab/scenarios/approval_retry/run", json={}, headers=ops).json()
        w = _wait_status(tc, r["id"], {"waiting_approval", "failed", "completed"})
        assert w["status"] == "waiting_approval", w
        aid = w["summary"]["approval_id"]
        pending = tc.get("/admin/approvals", headers=ops).json()["approvals"]
        assert any(a["id"] == aid for a in pending)
        assert tc.post(f"/admin/approvals/{aid}/approve", json={"ttl_s": 600}, headers=ops).status_code == 200
        done = _wait_status(tc, r["id"], {"completed", "failed"})
    assert done["status"] == "completed", done["error"]
    ap = done["summary"]["approval"]
    assert ap["approval_status"] == "approved" and ap["decided_by"] == "olga" and ap["retry"] == "succeeded"
    assert done["log"][-1]["retried_after_approval"] is True


def test_runaway_research_agent_mock_end_to_end(gw):
    from app.main import app
    with TestClient(app) as tc:
        adm = login_as(tc, "ada", "admin")
        r = tc.post("/admin/lab/scenarios/runaway_research_agent/run", json={}, headers=adm).json()
        w = _wait_status(tc, r["id"], {"waiting_approval", "failed", "completed"})
        assert w["status"] == "waiting_approval", w
        tc.post(f"/admin/approvals/{w['summary']['approval_id']}/approve", json={}, headers=adm)
        done = _wait_status(tc, r["id"], {"completed", "failed"})
    assert done["status"] == "completed", done["error"]
    steps = {s["step"]: s for s in done["summary"]["steps"]}
    assert sorted(steps) == list(range(1, 16))
    assert steps[3]["execution_mode"] == "mock" and steps[4]["usage_source"] == "provider"
    assert steps[5]["predicted_usd"] > 0 and steps[6]["calls"] == 3
    assert steps[8]["code"] in ("request_limit_exceeded", "budget_exceeded") and steps[7]["allowed_steps"] < 60
    assert steps[9]["status"] == 200 and steps[11]["decided_by"] == "ada" and steps[12]["status"] == 200
    assert steps[13]["reconciliation_consistent"] and len(steps[15]["manifest_sha256"]) == 64
    assert gw.calls == 0


def test_lab_page_is_static_and_reads_only_the_admin_api(client, gw):
    r = client.get("/lab")
    assert r.status_code == 200 and "frame-ancestors 'none'" in r.headers["content-security-policy"]
    html = r.text
    assert "/admin/monitor" in html and "/admin/lab/scenarios" in html and "/admin/approvals" in html
    assert "localStorage" not in html  # the token lives in sessionStorage only
    # no metric is baked into the page: every dollar figure is rendered from an API response
    import re
    assert not re.search(r"\$\d", re.sub(r"\$\{", "", html))
    assert client.get("/admin/monitor").status_code == 401
