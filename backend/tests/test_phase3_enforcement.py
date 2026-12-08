"""Phase 3 security tests: each one reproduces an audit finding (A1-A7) or checks a Phase 3 control
(graduated intervention, approval workflow, audit log, pricing attribution, reconciliation).
Runs on SQLite and, when DOW_TEST_POSTGRES_URL is set, on Postgres (real row-level concurrency)."""
import threading
from datetime import timedelta

import pytest
from sqlalchemy.exc import OperationalError

from app.gateway import config, metering
from app.gateway import firewall as fw_mod
from app.gateway import ledger as ledger_mod
from app.gateway import router as gw_router
from app.gateway.ledger import ledger, utcnow
from tests.test_gateway import ADMIN, MODEL, chat, gw, login_as, make_project, project_budget  # noqa: F401 (fixture)

H = {"Authorization": f"Bearer {ADMIN}"}


def _cost(inp, out, model=MODEL):
    return metering.cost_micros(model, inp, out)


@pytest.fixture
def clock(monkeypatch):
    c = {"now": utcnow().replace(hour=10, minute=0, second=5, microsecond=0)}
    monkeypatch.setattr(ledger_mod, "utcnow", lambda: c["now"])
    monkeypatch.setattr(fw_mod, "utcnow", lambda: c["now"])
    return c


def _run_threads(n, fn):
    barrier, out, lock = threading.Barrier(n), [], threading.Lock()

    def worker(i):
        barrier.wait()
        r = fn(i)
        with lock:
            out.append(r)

    ts = [threading.Thread(target=worker, args=(i,)) for i in range(n)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    return out


# ------------------------------------------------------------------ A1: unpriced parameters (Critical)
@pytest.mark.parametrize("extra", [
    {"tools": [{"type": "google_search"}]},
    {"tools": [{"googleSearch": {}}]},
    {"modalities": ["text", "audio"], "audio": {"voice": "alloy", "format": "wav"}},
    {"extra_body": {"google": {"thinking_config": {"thinking_budget": 24576}}}},
    {"google": {"cached_content": "cachedContents/abc"}},
    {"service_tier": "priority"},
    {"web_search_options": {}},
    {"stream_options": {"include_usage": True, "something": 1}},
])
def test_unpriced_parameters_and_tools_are_refused_before_the_provider(client, gw, extra):
    _, key = make_project()
    r = chat(client, key, **extra)
    assert r.status_code == 400, r.text
    err = r.json()["error"]
    assert err["code"] in ("unsupported_parameter", "unpriced_tool")
    assert err["dow"]["suggested_action"] and err["dow"]["request_id"]
    assert gw.calls == 0


def test_audio_and_file_inputs_are_refused(client, gw):
    _, key = make_project()
    content = [{"type": "text", "text": "hi"}, {"type": "input_audio", "input_audio": {"data": "AAAA", "format": "wav"}}]
    r = client.post("/v1/chat/completions", json={"model": MODEL, "messages": [{"role": "user", "content": content}]},
                    headers={"Authorization": f"Bearer {key}"})
    assert r.status_code == 400 and r.json()["error"]["code"] == "unpriced_content" and gw.calls == 0


def test_function_tools_and_standard_params_still_work(client, gw):
    _, key = make_project()
    tools = [{"type": "function", "function": {"name": "lookup", "parameters": {"type": "object", "properties": {}}}}]
    r = chat(client, key, tools=tools, tool_choice="auto", temperature=0.2, top_p=0.9, seed=1, max_tokens=20)
    assert r.status_code == 200, r.text
    assert gw.bodies[-1]["tools"] == tools


def test_error_bodies_never_contain_the_api_key(client, gw):
    _, key = make_project(budget_micros=1, allow_clamp=False)
    r = chat(client, key)
    assert r.status_code == 402 and key not in r.text and key[7:20] not in r.text


# ------------------------------------------------------------------ A2/A3: scope ids
@pytest.mark.parametrize("hdr", [{"X-DoW-Run": "x" * 129}, {"X-DoW-Agent": "a b"}, {"X-DoW-Parent-Run": "p;drop"}])
def test_malformed_scope_ids_are_refused(client, gw, hdr):
    _, key = make_project()
    r = chat(client, key, headers=hdr)
    assert r.status_code == 400 and r.json()["error"]["code"] == "invalid_scope_id" and gw.calls == 0


def test_run_id_rotation_is_capped_per_key_per_day(client, gw, clock):
    p, key = make_project(run_request_limit=2, key_daily_new_scopes=5)
    for i in range(5):
        assert chat(client, key, max_tokens=5, headers={"X-DoW-Run": f"run-{i}"}).status_code == 200
    r = chat(client, key, max_tokens=5, headers={"X-DoW-Run": "run-5"})
    assert r.status_code == 429 and r.json()["error"]["code"] == "scope_limit_exceeded"
    assert r.json()["error"]["dow"]["observed"]["new_scopes_today"] == 5
    # Re-using an existing run is not a new scope; its own request cap still applies.
    assert chat(client, key, max_tokens=5, headers={"X-DoW-Run": "run-0"}).status_code == 200
    assert chat(client, key, max_tokens=5, headers={"X-DoW-Run": "run-0"}).status_code == 429
    runs = [b for b in ledger.list_budgets(p["id"]) if b["scope_type"] == "run"]
    assert len(runs) == 5  # the refused id never got a budget row
    clock["now"] += timedelta(days=1)
    assert chat(client, key, max_tokens=5, headers={"X-DoW-Run": "run-5"}).status_code == 200


def test_new_agent_ids_count_against_the_same_cap(client, gw):
    _, key = make_project(key_daily_new_scopes=2)
    assert chat(client, key, max_tokens=5, headers={"X-DoW-Agent": "a1", "X-DoW-Run": "r1"}).status_code == 200
    assert chat(client, key, max_tokens=5, headers={"X-DoW-Agent": "a2"}).status_code == 429


def test_concurrent_new_scope_claims_never_exceed_the_cap(gw):
    p = ledger.create_project("t", budget_micros=10**6, key_daily_new_scopes=5)
    row, _ = ledger.create_api_key(p["id"])
    results = _run_threads(20, lambda i: ledger.claim_new_scope(p, row["id"], "run", f"run-{i}")[0])
    assert results.count(True) == 5
    assert len([b for b in ledger.list_budgets(p["id"]) if b["scope_type"] == "run"]) == 5


def test_concurrent_requests_for_the_same_new_run_create_one_scope(gw):
    p = ledger.create_project("t", budget_micros=10**6, key_daily_new_scopes=1)
    row, _ = ledger.create_api_key(p["id"])
    results = _run_threads(10, lambda i: ledger.claim_new_scope(p, row["id"], "run", "same-run")[0])
    assert all(results)
    key_day = next(b for b in ledger.list_budgets(p["id"]) if b["scope_type"] == "key" and b["period"] == "day")
    assert key_day["child_count"] == 1


def test_require_run_id(client, gw):
    _, key = make_project(require_run_id=True)
    r = chat(client, key)
    assert r.status_code == 400 and r.json()["error"]["code"] == "run_id_required"
    assert chat(client, key, headers={"X-DoW-Run": "r1"}).status_code == 200


# ------------------------------------------------------------------ concurrency across scopes and windows
def test_concurrent_reservations_across_keys_agents_and_runs_never_overspend(gw):
    p = ledger.create_project("t", budget_micros=1000, agent_budget_micros=600, run_budget_micros=10**6)
    keys = [ledger.create_api_key(p["id"])[0]["id"] for _ in range(3)]

    def attempt(i):
        rows = (ledger.scope_budgets(p, "project", "") + ledger.scope_budgets(p, "key", keys[i % 3])
                + ledger.scope_budgets(p, "agent", f"agent-{i % 2}") + ledger.scope_budgets(p, "run", f"run-{i}"))
        return ledger.reserve(p["id"], f"req_{i}", rows, 100, ttl_s=60).ok

    results = _run_threads(30, attempt)
    assert results.count(True) == 10
    budgets = ledger.list_budgets(p["id"])
    assert project_budget(p)["reserved_micros"] == 1000
    for b in budgets:
        if b["scope_type"] == "agent":
            assert b["reserved_micros"] <= 600


def test_concurrent_reservations_at_the_daily_window_boundary(gw, clock):
    clock["now"] = clock["now"].replace(hour=23, minute=59, second=59)
    p = ledger.create_project("t", budget_micros=10**6, daily_budget_micros=1000)
    rows = ledger.scope_budgets(p, "project", "")
    assert all(ledger.reserve(p["id"], f"y{i}", rows, 200, ttl_s=600).ok for i in range(5))
    assert not ledger.reserve(p["id"], "y5", rows, 200, ttl_s=600).ok
    for r in ledger.list_budgets(p["id"]):
        pass
    # Settle yesterday's reservations, then cross midnight with 20 concurrent requests.
    from sqlalchemy import select
    from app.gateway.db import reservations
    with ledger.engine.connect() as conn:
        ids = conn.execute(select(reservations.c.id).where(reservations.c.project_id == p["id"])).scalars().all()
    for rid in ids:
        ledger.settle(rid, 200)
    clock["now"] += timedelta(seconds=2)
    results = _run_threads(20, lambda i: ledger.reserve(p["id"], f"t{i}", ledger.scope_budgets(p, "project", ""), 200,
                                                        ttl_s=600).ok)
    assert results.count(True) == 5  # the window rolled exactly once; no double reset
    day = next(b for b in ledger.list_budgets(p["id"]) if b["period"] == "day")
    assert day["reserved_micros"] == 1000


# ------------------------------------------------------------------ A5-A7 and the fail-closed matrix
def test_db_down_at_authentication_is_503_not_500(client, gw, monkeypatch):
    _, key = make_project()

    def boom(*a, **k):
        raise OperationalError("SELECT 1", {}, Exception("connection refused"))

    monkeypatch.setattr(ledger, "authenticate", boom)
    r = chat(client, key)
    assert r.status_code == 503 and r.json()["error"]["code"] == "firewall_unavailable" and gw.calls == 0


def test_db_down_at_authorization_blocks(client, gw, monkeypatch):
    _, key = make_project()
    monkeypatch.setattr(ledger, "reserve", lambda *a, **k: (_ for _ in ()).throw(OperationalError("x", {}, Exception())))
    r = chat(client, key)
    assert r.status_code == 503 and gw.calls == 0


def test_pricing_failure_blocks(client, gw, monkeypatch):
    _, key = make_project()
    monkeypatch.setattr(metering, "cost_micros", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("bad table")))
    r = chat(client, key)
    assert r.status_code == 503 and gw.calls == 0


def test_settlement_failure_leaves_reservation_held_then_charged_in_full(client, gw, monkeypatch):
    p, key = make_project()
    monkeypatch.setattr(ledger, "settle", lambda *a, **k: (_ for _ in ()).throw(OperationalError("x", {}, Exception())))
    r = chat(client, key, "[mock:tokens=5]", max_tokens=100)
    assert r.status_code == 200  # the provider already answered; the response is not withheld
    monkeypatch.undo()
    req = ledger.get_request(r.headers["X-DoW-Request-Id"])
    assert req["status"] == "in_flight"
    assert ledger.expire_stale(now=utcnow() + timedelta(hours=1)) == 1
    req = ledger.get_request(r.headers["X-DoW-Request-Id"])
    assert req["status"] == "expired" and req["actual_micros"] == req["reserved_micros"]
    assert project_budget(p)["spent_micros"] == req["reserved_micros"]


def test_corrupted_usage_is_treated_as_missing_and_settles(client, gw):
    p, key = make_project()
    r = chat(client, key, "hi [mock:tokens=10] [mock:bad_usage]", max_tokens=50)
    assert r.status_code == 200
    req = ledger.get_request(r.headers["X-DoW-Request-Id"])
    # Phase 4.3: corrupted usage is not authoritative; with unbounded reasoning the reservation is kept.
    assert req["status"] == "completed" and req["usage_source"] == "reserved" and req["actual_micros"] > 0
    assert "invalid" in req["uncertainty"]["detail"] and req["provider_usage"]["prompt_tokens"] == -5
    assert project_budget(p)["reserved_micros"] == 0


@pytest.mark.parametrize("usage", [
    {"prompt_tokens": -1, "completion_tokens": 5}, {"prompt_tokens": "10", "completion_tokens": 5},
    {"prompt_tokens": True, "completion_tokens": 5}, {"prompt_tokens": float("nan"), "completion_tokens": 5},
    {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": -3}, {"prompt_tokens": 10},
])
def test_usage_sanitizer(usage):
    assert gw_router._usage_tokens(usage) is None


def test_oversized_body_is_refused_before_parsing(client, gw, monkeypatch):
    _, key = make_project()
    monkeypatch.setenv("DOW_MAX_BODY_BYTES", "2000")
    config.reset_settings()
    r = chat(client, key, "x" * 5000)
    assert r.status_code == 413 and r.json()["error"]["code"] == "request_too_large" and gw.calls == 0
    assert chat(client, key, "small").status_code == 200


def test_provider_timeout_after_send_is_charged_as_worst_case(client, gw, monkeypatch):
    import httpx
    p, key = make_project()

    async def timeout(*a, **k):
        raise httpx.ReadTimeout("slow")

    monkeypatch.setattr(gw_router.get_upstream(), "send", timeout)
    r = chat(client, key, max_tokens=100)
    assert r.status_code == 502
    req = ledger.get_request(r.headers["X-DoW-Request-Id"])
    assert req["status"] == "upstream_error" and req["actual_micros"] == req["reserved_micros"]


def test_duplicate_settlement_is_a_no_op(gw):
    p = ledger.create_project("t", budget_micros=10**6)
    rows = ledger.scope_budgets(p, "project", "")
    res = ledger.reserve(p["id"], "r", rows, 500, ttl_s=60)
    ledger.settle(res.reservation_id, 300)
    out = _run_threads(5, lambda i: ledger.settle(res.reservation_id, 300))
    assert all(o.get("duplicate") for o in out)
    assert project_budget(p)["spent_micros"] == 300


# ------------------------------------------------------------------ graduated intervention
def test_throttle_per_key_rate(client, gw, clock):
    _, key = make_project(key_requests_per_minute=3)
    codes = [chat(client, key, max_tokens=5).status_code for _ in range(4)]
    assert codes == [200, 200, 200, 429]
    r = chat(client, key, max_tokens=5)
    assert r.json()["error"]["code"] == "rate_limited" and r.headers["X-DoW-Action"] == "THROTTLE"
    assert 1 <= int(r.headers["Retry-After"]) <= 61
    clock["now"] += timedelta(minutes=1)
    assert chat(client, key, max_tokens=5).status_code == 200


def test_downgrade_to_a_cheaper_model_is_opt_in(client, gw):
    pro, flash = "gemini-2.5-pro", "gemini-2.5-flash"
    budget = _cost(30, 1000, flash) + 50  # fits flash at 1000 tokens, not pro
    _, key = make_project(budget_micros=budget, allow_clamp=False, downgrade_models={pro: flash})
    r = client.post("/v1/chat/completions", json={"model": pro, "messages": [{"role": "user", "content": "hi"}],
                                                   "max_tokens": 1000}, headers={"Authorization": f"Bearer {key}"})
    assert r.status_code == 200, r.text
    assert r.headers["X-DoW-Action"] == "DOWNGRADE" and gw.bodies[-1]["model"] == flash
    _, key2 = make_project(budget_micros=budget, allow_clamp=False)
    r2 = client.post("/v1/chat/completions", json={"model": pro, "messages": [{"role": "user", "content": "hi"}],
                                                    "max_tokens": 1000}, headers={"Authorization": f"Bearer {key2}"})
    assert r2.status_code == 402  # without opt-in, no silent model change


def test_warn_threshold(client, gw):
    _, key = make_project(budget_micros=_cost(30, 100) * 3, warn_at_pct=50)
    first = chat(client, key, "[mock:tokens=100]", max_tokens=100)
    assert "budget_warning" not in first.headers.get("X-DoW-Warning", "") and first.headers["X-DoW-Action"] == "ALLOW"
    second = chat(client, key, "[mock:tokens=100]", max_tokens=100)
    assert second.status_code == 200 and second.headers["X-DoW-Action"] == "WARN"
    assert "budget_warning" in second.headers["X-DoW-Warning"]


def test_structured_reasons_are_logged(client, gw):
    _, key = make_project(budget_micros=1, allow_clamp=False)
    r = chat(client, key)
    req = ledger.get_request(r.headers["X-DoW-Request-Id"])
    d = req["reasons"][0]
    assert {"code", "message", "action", "trigger", "scope", "observed", "policy", "by", "at"} <= set(d)
    assert d["action"] == "BLOCK" and d["by"] == "automated" and d["scope"]["type"] == "project"
    assert d["policy"]["limit_usd"] == metering.usd(1)
    dow = r.json()["error"]["dow"]
    assert dow["scope"]["type"] == "project" and dow["policy"]["limit_usd"] is not None


# ------------------------------------------------------------------ OverThink: reasoning policy
def test_reasoning_policy_is_enforced_and_reserved(client, gw):
    _, key = make_project(reasoning_effort="low")
    r = chat(client, key, "hi [mock:tokens=10] [mock:thinking=5000]", max_tokens=100)
    assert r.status_code == 200
    assert gw.bodies[-1]["reasoning_effort"] == "low"
    req = ledger.get_request(r.headers["X-DoW-Request-Id"])
    assert req["reserved_micros"] >= _cost(req["est_input_tokens"], 100 + 1024)
    assert req["output_tokens"] == 10 + 1024 and not req["overage_micros"]  # (mock models the documented budget)
    r = chat(client, key, reasoning_effort="high")
    assert r.status_code == 400 and r.json()["error"]["code"] == "reasoning_above_policy" and gw.calls == 1
    assert chat(client, key, reasoning_effort="none", max_tokens=5).status_code == 200


def test_reasoning_cannot_be_disabled_on_pro_so_low_is_reserved(client, gw):
    _, key = make_project(reasoning_effort="none")
    r = client.post("/v1/chat/completions", json={"model": "gemini-2.5-pro", "max_tokens": 10,
                                                   "messages": [{"role": "user", "content": "hi"}]},
                    headers={"Authorization": f"Bearer {key}"})
    assert r.status_code == 200 and gw.bodies[-1]["reasoning_effort"] == "low"
    assert "reasoning_effort_raised_to_low" in r.headers["X-DoW-Intervention"]


def test_unreserved_reasoning_is_flagged(client, gw):
    _, key = make_project()
    r = chat(client, key, max_tokens=5)
    assert "reasoning_not_reserved" in r.headers.get("X-DoW-Warning", "")


# ------------------------------------------------------------------ HOLD: approval workflow
def _approval_project(client, **kw):
    one = _cost(30, 100) + 10
    p, key = make_project(budget_micros=one, allow_clamp=False, approval_max_extension_micros=5 * one,
                          agent_budget_micros=10 * one, **kw)
    return p, key, one


def test_exhausted_budget_raises_one_deduplicated_approval(client, gw):
    p, key, _ = _approval_project(client)
    assert chat(client, key, "[mock:tokens=100]", max_tokens=100).status_code == 200
    r1 = chat(client, key, max_tokens=100)
    r2 = chat(client, key, max_tokens=100)
    assert r1.status_code == 402 and r1.json()["error"]["code"] == "approval_pending"
    assert r1.headers["X-DoW-Decision"] == "HOLD"
    aid = r1.headers["X-DoW-Approval-Id"]
    assert r2.headers["X-DoW-Approval-Id"] == aid
    a = ledger.get_approval(aid)
    assert a["status"] == "pending" and a["blocked_requests"] == 2
    poll = client.get(f"/v1/dow/approvals/{aid}", headers={"Authorization": f"Bearer {key}"})
    assert poll.status_code == 200 and poll.json()["status"] == "pending"
    _, other = make_project()
    assert client.get(f"/v1/dow/approvals/{aid}", headers={"Authorization": f"Bearer {other}"}).status_code == 404


def test_approval_requires_actor_respects_hard_max_and_extends_only_one_budget(client, gw):
    p, key, one = _approval_project(client)
    chat(client, key, "[mock:tokens=100]", max_tokens=100, headers={"X-DoW-Agent": "a1"})
    aid = chat(client, key, max_tokens=100).headers["X-DoW-Approval-Id"]
    before = {b["id"]: b for b in ledger.list_budgets(p["id"])}
    # Phase 4.4: the actor is the authenticated operator; an unauthenticated or viewer caller is refused.
    assert client.post(f"/admin/approvals/{aid}/approve", json={}).status_code == 401
    assert client.post(f"/admin/approvals/{aid}/approve", json={}, headers=login_as(client, "vic", "viewer")).status_code == 403
    hdr = {**login_as(client, "alice", "operator"), "X-DoW-Actor": "mallory"}  # asserted names are ignored
    over = client.post(f"/admin/approvals/{aid}/approve", json={"amount_usd": metering.usd(6 * one)}, headers=hdr)
    assert over.status_code == 400 and over.json()["detail"]["code"] == "above_hard_max"
    ok = client.post(f"/admin/approvals/{aid}/approve", json={"amount_usd": metering.usd(2 * one), "note": "launch"},
                     headers=hdr)
    assert ok.status_code == 200 and ok.json()["status"] == "approved" and ok.json()["decided_by"] == "alice"
    after = {b["id"]: b for b in ledger.list_budgets(p["id"])}
    changed = [bid for bid in after if after[bid]["extension_micros"] != before[bid]["extension_micros"]]
    assert changed == [project_budget(p)["id"]]  # only the refusing budget row
    assert chat(client, key, "[mock:tokens=100]", max_tokens=100).status_code == 200
    again = client.post(f"/admin/approvals/{aid}/approve", json={}, headers=hdr)
    assert again.status_code == 409  # one-shot
    actions = [e["action"] for e in client.get(f"/admin/projects/{p['id']}/audit", headers=H).json()["events"]]
    assert "approval.requested" in actions and "approval.approved" in actions


def test_extension_expires_and_cannot_be_reused(client, gw, clock):
    p, key, one = _approval_project(client)
    chat(client, key, "[mock:tokens=100]", max_tokens=100)
    aid = chat(client, key, max_tokens=100).headers["X-DoW-Approval-Id"]
    ledger.decide_approval(aid, "bob", True, amount_micros=3 * one, ttl_s=60)
    assert chat(client, key, "[mock:tokens=100]", max_tokens=100).status_code == 200
    clock["now"] += timedelta(seconds=61)
    r = chat(client, key, max_tokens=100)
    assert r.status_code == 402 and r.headers["X-DoW-Approval-Id"] != aid  # a NEW approval, not the old grant
    assert Ledger_active(project_budget(p)) == 0


def Ledger_active(b):
    return ledger_mod.Ledger.active_extension(b)


def test_expired_pending_approval_cannot_be_approved(client, gw, clock):
    p, key, one = _approval_project(client, approval_ttl_s=300)
    chat(client, key, "[mock:tokens=100]", max_tokens=100)
    aid = chat(client, key, max_tokens=100).headers["X-DoW-Approval-Id"]
    clock["now"] += timedelta(seconds=301)
    with pytest.raises(ledger_mod.ApprovalError) as exc:
        ledger.decide_approval(aid, "carol", True)
    assert exc.value.code == "expired" and ledger.get_approval(aid)["status"] == "expired"


def test_daily_extension_ends_with_the_window(client, gw, clock):
    one = _cost(30, 100) + 10
    p, key = make_project(budget_micros=10**6, daily_budget_micros=one, allow_clamp=False,
                          approval_max_extension_micros=5 * one)
    chat(client, key, "[mock:tokens=100]", max_tokens=100)
    aid = chat(client, key, max_tokens=100).headers["X-DoW-Approval-Id"]
    a = ledger.decide_approval(aid, "dave", True, ttl_s=7 * 86400)
    grant = a["grant_expires_at"]
    grant = grant if grant.tzinfo else grant.replace(tzinfo=clock["now"].tzinfo)
    assert grant <= (clock["now"] + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)


def test_reject_and_concurrent_decisions(client, gw):
    p, key, one = _approval_project(client)
    chat(client, key, "[mock:tokens=100]", max_tokens=100)
    aid = chat(client, key, max_tokens=100).headers["X-DoW-Approval-Id"]

    def decide(i):
        try:
            ledger.decide_approval(aid, f"op{i}", i % 2 == 0, amount_micros=one)
            return "ok"
        except ledger_mod.ApprovalError as e:
            return e.code

    results = _run_threads(8, decide)
    assert results.count("ok") == 1
    assert ledger.get_approval(aid)["status"] in ("approved", "rejected")


def test_no_approval_workflow_means_plain_block(client, gw):
    _, key = make_project(budget_micros=1, allow_clamp=False)
    r = chat(client, key)
    assert r.json()["error"]["code"] == "budget_exceeded" and "X-DoW-Approval-Id" not in r.headers


# ------------------------------------------------------------------ accounting: pricing, audit, reconciliation
def test_pricing_version_and_rates_are_stored_per_request(client, gw):
    _, key = make_project()
    r = chat(client, key, "[mock:tokens=10]", max_tokens=20)
    pr = ledger.get_request(r.headers["X-DoW-Request-Id"])["pricing"]
    assert pr["version"] == metering.pricing_version() and pr["model"] == MODEL
    assert pr["input_per_1m"] == 0.30 and pr["output_per_1m"] == 2.50 and pr["tier"] == "standard"


def test_reconciliation_report_is_consistent(client, gw):
    p, key = make_project()
    chat(client, key, "[mock:tokens=10]", max_tokens=20)
    chat(client, key, "[mock:error=500]", max_tokens=20)
    chat(client, key, "[mock:tokens=10] [mock:no_usage]", max_tokens=20)
    chat(client, key, "[mock:tokens=30]", stream=True, max_tokens=50)
    rep = client.get(f"/admin/projects/{p['id']}/reconciliation", headers=H).json()
    assert rep["consistent"] is True and rep["held_reservations"] == 0 and rep["held_past_expiry"] == 0
    assert rep["estimated_usage_requests"] == 1 and rep["pricing_versions"] == [metering.pricing_version()]
    assert rep["project_spent_usd"] == metering.usd(project_budget(p)["spent_micros"])


def test_admin_changes_are_audited_with_the_actor(client, gw):
    erin = login_as(client, "erin", "admin")
    p = client.post("/admin/projects", json={"name": "a", "budget_usd": 1, "key_daily_new_scopes": 3,
                                              "approval_max_extension_usd": 0.5}, headers={**erin, "X-DoW-Actor": "x"}).json()
    assert p["key_daily_new_scopes"] == 3 and p["approval_max_extension_usd"] == 0.5
    client.put(f"/admin/projects/{p['id']}/budgets", json={"scope_type": "project", "status": "killed"}, headers=erin)
    ev = client.get(f"/admin/projects/{p['id']}/audit", headers=H).json()["events"]
    assert [(e["actor"], e["action"]) for e in ev][:2] == [("erin", "budget.killed"), ("erin", "project.created")]
    assert ev[0]["actor_role"] == "admin" and ev[0]["auth_method"] == "session" and ev[0]["actor_id"]
    bad = client.patch(f"/admin/projects/{p['id']}", json={"warn_at_pct": 0}, headers=H)
    assert bad.status_code == 422


# ------------------------------------------------------------------ Digital Twin linked to real runs
def test_twin_prediction_sets_run_limits_and_records_actual(client, gw):
    p, key = make_project(budget_micros=10**7)
    auth = {"Authorization": f"Bearer {key}"}
    task = {"description": "Summarise three docs", "context_length": 2000, "complexity_level": "medium"}
    r = client.post("/v1/dow/runs", json={"run_id": "run-twin-1", "task": task, "enforce": True, "margin": 1.0}, headers=auth)
    assert r.status_code == 200, r.text
    reg = r.json()
    assert reg["enforced"] and reg["run_request_limit"] >= reg["expected_llm_calls"]
    run_row = next(b for b in ledger.list_budgets(p["id"]) if b["scope_type"] == "run")
    assert run_row["limit_micros"] == metering.micros(reg["run_limit_usd"])
    assert run_row["request_limit"] == reg["run_request_limit"]
    # duplicate registration is refused
    assert client.post("/v1/dow/runs", json={"run_id": "run-twin-1", "task": task}, headers=auth).status_code == 400
    for _ in range(3):
        assert chat(client, key, "[mock:tokens=20]", max_tokens=50, headers={"X-DoW-Run": "run-twin-1"}).status_code == 200
    done = client.post("/v1/dow/runs/run-twin-1/complete", headers=auth).json()
    assert done["status"] == "completed" and done["actual_requests"] == 3 and done["actual_usd"] > 0
    acc = client.get(f"/admin/projects/{p['id']}/prediction-accuracy", headers=H).json()
    assert acc["completed_runs"] == 1 and acc["sufficient_data"] is False and acc["note"]
    assert acc["underestimation_rate"] == 0.0  # 3 tiny calls cost less than the plan


def test_twin_limit_stops_a_run_that_far_exceeds_its_plan(client, gw):
    _, key = make_project(budget_micros=10**7, max_output_tokens=8000)
    auth = {"Authorization": f"Bearer {key}"}
    reg = client.post("/v1/dow/runs", json={"run_id": "loop-run", "enforce": True, "margin": 1.0,
                                             "task": {"description": "x", "complexity_level": "simple", "context_length": 100}},
                      headers=auth).json()
    codes = [chat(client, key, "[mock:tokens=50]", max_tokens=60, headers={"X-DoW-Run": "loop-run"}).status_code
             for _ in range(reg["run_request_limit"] + 3)]
    assert codes.count(200) == reg["run_request_limit"] and codes[-1] == 429


def test_accuracy_metrics_are_computed_not_assumed():
    from app.gateway.twin_link import accuracy
    rows = [{"status": "completed", "predicted_micros": 100, "lower_micros": 100, "upper_micros": 150, "actual_micros": a}
            for a in (50, 100, 120, 200)] + [{"status": "open", "predicted_micros": 1, "lower_micros": 1,
                                              "upper_micros": 1, "actual_micros": None}]
    a = accuracy(rows)
    assert a["completed_runs"] == 4 and a["sufficient_data"] is False
    # APE: 50/50=1.0, 0, 20/120, 100/200 -> mean 0.41667
    assert a["mape_pct"] == pytest.approx(41.67, abs=0.01)
    assert a["underestimation_rate"] == 0.5 and a["range_coverage"] == 0.5
    assert a["actual_over_predicted"]["max"] == 2.0


def test_client_disconnect_without_usage_is_charged_in_full(gw):
    import anyio
    from app.gateway.firewall import RequestScope, authorize
    p, key = make_project()
    body = {"model": MODEL, "stream": True, "max_tokens": 400,
            "messages": [{"role": "user", "content": "[mock:tokens=400] [mock:delay=0.01]"}]}
    a = authorize(ledger, ledger.authenticate(key), body, RequestScope(), True)

    async def go():
        up = gw_router.get_upstream()
        resp = await up.send(up.build_chat_request(gw_router._forward_body(body, a, True)), stream=True)
        gen = gw_router._relay_stream(a, resp, body)
        await gen.__anext__()
        await gen.aclose()  # what Starlette does when the client goes away

    anyio.run(go)
    req = ledger.get_request(a.request_id)
    assert req["status"] == "client_closed" and req["usage_source"] == "reserved"
    assert req["actual_micros"] == req["reserved_micros"] and project_budget(p)["reserved_micros"] == 0
