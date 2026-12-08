"""End-to-end tests for the real LLM gateway: auth, pre-execution authorization, reservations,
reconciliation, streaming relay and mid-stream cutoff. The upstream is the in-process mock
provider (tools/mock_upstream.py), so no network calls and no spend."""
import json
import os
import threading
from datetime import timedelta

import httpx
import pytest

from app.gateway import config, db, metering
from app.gateway import router as gw_router
from app.gateway.ledger import Ledger, ledger, utcnow
from app.gateway.upstream import Upstream, set_upstream
from tools.mock_upstream import app as mock_app

MODEL = "gemini-2.5-flash"
ADMIN = "test-admin-token"


class CountingTransport(httpx.AsyncBaseTransport):
    def __init__(self, inner, fail_connect=False):
        self.inner, self.calls, self.fail_connect, self.bodies = inner, 0, fail_connect, []

    async def handle_async_request(self, request):
        self.calls += 1
        self.bodies.append(json.loads(request.content))
        if self.fail_connect:
            raise httpx.ConnectError("boom", request=request)
        return await self.inner.handle_async_request(request)


def _engine_urls():
    urls = ["sqlite"]
    if os.getenv("DOW_TEST_POSTGRES_URL"):
        urls.append(os.environ["DOW_TEST_POSTGRES_URL"])
    return urls


@pytest.fixture(params=_engine_urls())
def gw(request, tmp_path, monkeypatch):
    monkeypatch.setenv("DOW_ADMIN_TOKEN", ADMIN)
    monkeypatch.setenv("DOW_RESERVATION_TTL_S", "600")
    config.reset_settings()
    if request.param == "sqlite":
        engine = db.make_engine(f"sqlite:///{tmp_path}/gw.db")
    else:
        engine = db.make_engine(request.param)
        with engine.begin() as conn:
            for t in ("dow_notifications", "dow_notification_channels", "dow_lab_runs", "dow_operator_sessions", "dow_operators", "dow_request_events", "dow_run_predictions", "dow_audit_head", "dow_audit_events", "dow_approvals", "dow_requests", "dow_reservations", "dow_budgets", "dow_api_keys", "dow_projects", "alembic_version",
                      "policy_actions", "attack_events", "usage_events", "agents"):
                conn.exec_driver_sql(f"DROP TABLE IF EXISTS {t} CASCADE")
    db.migrate(engine)
    db.set_engine(engine)
    transport = CountingTransport(httpx.ASGITransport(app=mock_app))
    set_upstream(Upstream("http://mock/v1", "mock-key", 30, transport=transport))
    yield transport
    set_upstream(None)
    db.set_engine(None)
    engine.dispose()
    config.reset_settings()


def make_project(**kw):
    kw.setdefault("budget_micros", metering.micros(1.0))
    p = ledger.create_project("test", **kw)
    _, key = ledger.create_api_key(p["id"], "t")
    return p, key


def chat(client, key, content="hello", headers=None, **body):
    payload = {"model": MODEL, "messages": [{"role": "user", "content": content}], **body}
    return client.post("/v1/chat/completions", json=payload,
                       headers={"Authorization": f"Bearer {key}", **(headers or {})})


def project_budget(p):
    return next(b for b in ledger.list_budgets(p["id"]) if b["scope_type"] == "project" and b["period"] == "total")


def login_as(client, username, role, password="correct horse battery"):
    """Creates an operator (with the bootstrap admin token) and returns Bearer headers for its session."""
    r = client.post("/admin/operators", json={"username": username, "password": password, "role": role},
                    headers={"Authorization": f"Bearer {ADMIN}"})
    assert r.status_code == 200, r.text
    tok = client.post("/admin/login", json={"username": username, "password": password}).json()["token"]
    return {"Authorization": f"Bearer {tok}"}


def sse_events(text):
    return [line[6:] for line in text.split("\n") if line.startswith("data: ")]


# ------------------------------------------------------------------ auth
def test_missing_or_bad_key_is_rejected_before_upstream(client, gw):
    make_project()
    assert client.post("/v1/chat/completions", json={"model": MODEL, "messages": []}).status_code == 401
    r = chat(client, "dow_sk_not-a-real-key")
    assert r.status_code == 401 and r.json()["error"]["code"] == "invalid_api_key"
    assert gw.calls == 0


def test_revoked_key_is_rejected(client, gw):
    p = ledger.create_project("t", budget_micros=10**6)
    row, key = ledger.create_api_key(p["id"])
    assert chat(client, key).status_code == 200
    ledger.revoke_api_key(row["id"])
    assert chat(client, key).status_code == 401


def test_upstream_not_configured_fails_closed(client, gw):
    _, key = make_project()
    set_upstream(Upstream("http://mock/v1", None))
    assert chat(client, key).status_code == 503


# ------------------------------------------------------------------ allow + reconcile
def test_allowed_request_is_forwarded_and_settled_at_actual_cost(client, gw):
    p, key = make_project()
    r = chat(client, key, "hello [mock:tokens=40]", max_tokens=100)
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["usage"]["completion_tokens"] == 40
    assert r.headers["X-DoW-Decision"] == "ALLOW"
    req = ledger.get_request(r.headers["X-DoW-Request-Id"])
    expected = metering.cost_micros(MODEL, data["usage"]["prompt_tokens"], 40)
    assert req["status"] == "completed" and req["usage_source"] == "provider"
    assert req["actual_micros"] == expected
    assert req["reserved_micros"] >= expected  # reservation was the worst case
    b = project_budget(p)
    assert b["spent_micros"] == expected and b["reserved_micros"] == 0


def test_missing_max_tokens_gets_policy_default_injected(client, gw):
    _, key = make_project(default_max_output_tokens=30)
    r = chat(client, key, "[mock:tokens=500]")
    assert r.status_code == 200
    assert gw.bodies[-1]["max_tokens"] == 30
    assert r.json()["usage"]["completion_tokens"] == 30
    assert "max_tokens_defaulted" in r.headers["X-DoW-Intervention"]


def test_max_tokens_above_policy_is_capped(client, gw):
    _, key = make_project(max_output_tokens=200, default_max_output_tokens=100)
    r = chat(client, key, max_tokens=100000)
    assert r.status_code == 200 and gw.bodies[-1]["max_tokens"] == 200
    assert "max_tokens_capped_by_policy" in r.headers["X-DoW-Intervention"]


def test_max_completion_tokens_parameter_is_respected(client, gw):
    _, key = make_project(max_output_tokens=200, default_max_output_tokens=100)
    assert chat(client, key, max_completion_tokens=5000).status_code == 200
    assert gw.bodies[-1]["max_completion_tokens"] == 200 and "max_tokens" not in gw.bodies[-1]


# ------------------------------------------------------------------ block
def test_budget_exceeded_blocks_before_provider_with_zero_spend(client, gw):
    p, key = make_project(budget_micros=5, allow_clamp=False)
    r = chat(client, key, max_tokens=1000)
    assert r.status_code == 402 and r.json()["error"]["code"] == "budget_exceeded"
    assert gw.calls == 0
    b = project_budget(p)
    assert b["spent_micros"] == 0 and b["reserved_micros"] == 0
    assert ledger.get_request(r.headers["X-DoW-Request-Id"])["decision"] == "BLOCK"


def test_graduated_clamp_shrinks_output_instead_of_blocking(client, gw):
    # Room for roughly 300 output tokens at 2.5 micro-USD... use the real price table:
    price = metering.model_prices(MODEL)
    budget = int(20 * price["input_per_1m"] + 300 * price["output_per_1m"]) + 1
    p, key = make_project(budget_micros=budget, min_output_tokens=16)
    r = chat(client, key, "hi [mock:tokens=5000]", max_tokens=4000)
    assert r.status_code == 200, r.text
    assert "max_tokens_clamped_to_budget" in r.headers["X-DoW-Intervention"]
    cap = int(r.headers["X-DoW-Max-Output-Tokens"])
    assert 16 <= cap < 4000 and gw.bodies[-1]["max_tokens"] == cap
    assert project_budget(p)["spent_micros"] <= budget


def test_clamp_below_minimum_blocks(client, gw):
    _, key = make_project(budget_micros=3, min_output_tokens=64)
    r = chat(client, key, max_tokens=4000)
    assert r.status_code == 402 and gw.calls == 0


def test_model_allowlist_and_unpriced_models_fail_closed(client, gw):
    _, key = make_project(allowed_models=[MODEL])
    r = chat(client, key, model="gemini-3.1-pro")
    assert r.status_code == 403 and r.json()["error"]["code"] == "model_not_allowed"
    _, key2 = make_project()
    r = chat(client, key2, model="some-unpriced-model")
    assert r.status_code == 400 and r.json()["error"]["code"] == "model_not_priced"
    assert gw.calls == 0


def test_run_request_limit_stops_a_loop(client, gw):
    _, key = make_project(run_request_limit=3)
    hdr = {"X-DoW-Run": "run-loop"}
    codes = [chat(client, key, headers=hdr, max_tokens=10).status_code for _ in range(5)]
    assert codes == [200, 200, 200, 429, 429]
    assert gw.calls == 3
    # A different run is unaffected.
    assert chat(client, key, headers={"X-DoW-Run": "run-other"}, max_tokens=10).status_code == 200


def test_agent_budgets_are_independent_branches(client, gw):
    price = metering.model_prices(MODEL)
    per_agent = int(30 * price["input_per_1m"] + 100 * price["output_per_1m"]) + 1
    p, key = make_project(agent_budget_micros=per_agent, allow_clamp=False)
    research = {"X-DoW-Agent": "research", "X-DoW-Run": "r1", "X-DoW-Parent-Run": "root"}
    writer = {"X-DoW-Agent": "writer", "X-DoW-Run": "r2", "X-DoW-Parent-Run": "root"}
    assert chat(client, key, "[mock:tokens=100]", headers=research, max_tokens=100).status_code == 200
    assert chat(client, key, "[mock:tokens=100]", headers=research, max_tokens=100).status_code == 402
    assert chat(client, key, "[mock:tokens=100]", headers=writer, max_tokens=100).status_code == 200
    run = next(b for b in ledger.list_budgets(p["id"]) if b["scope_key"] == "r1")
    assert run["parent_key"] == "root"


def test_killed_budget_blocks_new_requests(client, gw):
    p, key = make_project()
    ledger.set_budget(p["id"], "agent", "rogue", status="killed")
    r = chat(client, key, headers={"X-DoW-Agent": "rogue"})
    assert r.status_code == 403 and r.json()["error"]["code"] == "budget_killed"
    assert gw.calls == 0


# ------------------------------------------------------------------ upstream failures
def test_upstream_error_releases_reservation(client, gw):
    p, key = make_project()
    r = chat(client, key, "[mock:error=500]", headers={"X-DoW-Run": "r"})
    assert r.status_code == 500
    b = project_budget(p)
    assert b["spent_micros"] == 0 and b["reserved_micros"] == 0 and b["request_count"] == 0
    assert ledger.get_request(r.headers["X-DoW-Request-Id"])["status"] == "upstream_error"


def test_unreachable_upstream_releases_reservation(client, gw):
    p, key = make_project()
    gw.fail_connect = True
    r = chat(client, key)
    assert r.status_code == 502 and r.json()["error"]["code"] == "upstream_unreachable"
    b = project_budget(p)
    assert b["spent_micros"] == 0 and b["reserved_micros"] == 0


def test_missing_provider_usage_is_estimated(client, gw):
    # Phase 4.3: an estimate is used only when hidden reasoning is bounded (here: reasoning switched off).
    p, key = make_project(reasoning_effort="none")
    r = chat(client, key, "[mock:no_usage] [mock:tokens=20]", max_tokens=50)
    req = ledger.get_request(r.headers["X-DoW-Request-Id"])
    assert req["usage_source"] == "estimated" and req["output_tokens"] >= 20
    assert project_budget(p)["spent_micros"] == req["actual_micros"] > 0
    assert req["uncertainty"]["reason"] == "no_provider_usage" and req["uncertainty"]["basis"] == "estimate"


def test_missing_usage_with_unbounded_reasoning_keeps_full_reservation(client, gw):
    # gemini-2.5-flash thinks by default; without a reasoning bound the visible output says nothing about
    # the bill, so the delivered tokens are not treated as the billable usage.
    p, key = make_project()
    r = chat(client, key, "[mock:no_usage] [mock:tokens=20]", max_tokens=50)
    req = ledger.get_request(r.headers["X-DoW-Request-Id"])
    assert req["usage_source"] == "reserved" and req["actual_micros"] == req["reserved_micros"]
    assert req["uncertainty"]["basis"] == "reservation" and req["uncertainty"]["hidden_reasoning_unbounded"]
    assert r.headers["X-DoW-Usage-Source"] == "reserved"


# ------------------------------------------------------------------ streaming
def test_streaming_relays_and_settles_from_provider_usage(client, gw):
    p, key = make_project()
    r = chat(client, key, "[mock:tokens=23]", stream=True, max_tokens=100)
    assert r.status_code == 200
    events = sse_events(r.text)
    assert events[-1] == "[DONE]"
    chunks = [json.loads(e) for e in events[:-1]]
    text = "".join(c["choices"][0]["delta"].get("content", "") for c in chunks if c["choices"])
    assert text == "tok " * 23
    assert all(c["choices"] for c in chunks)  # usage-only chunk hidden: client did not ask for it
    assert gw.bodies[-1]["stream_options"]["include_usage"] is True
    req = ledger.get_request(r.headers["X-DoW-Request-Id"])
    assert req["status"] == "completed" and req["usage_source"] == "provider" and req["output_tokens"] == 23
    assert project_budget(p)["reserved_micros"] == 0


def test_streaming_passes_usage_when_client_asks(client, gw):
    _, key = make_project()
    r = chat(client, key, stream=True, stream_options={"include_usage": True})
    chunks = [json.loads(e) for e in sse_events(r.text)[:-1]]
    assert any(c.get("usage") for c in chunks)


def test_streaming_cuts_off_runaway_upstream(client, gw):
    p, key = make_project()
    r = chat(client, key, "[mock:runaway]", stream=True, max_tokens=100)
    events = sse_events(r.text)
    assert events[-1] == "[DONE]"
    err = json.loads(events[-2])
    assert err["error"]["code"] == "stream_cut_off"
    chunks = [json.loads(e) for e in events[:-2]]
    relayed = sum(len(c["choices"][0]["delta"].get("content", "")) for c in chunks if c["choices"])
    assert relayed // 4 <= 100 * gw_router.OVERRUN_FACTOR + gw_router.OVERRUN_SLACK_TOKENS
    req = ledger.get_request(r.headers["X-DoW-Request-Id"])
    assert req["status"] == "cut_off" and "ignored max_tokens" in req["reasons"][-1]["message"]
    b = project_budget(p)
    assert b["reserved_micros"] == 0 and b["spent_micros"] == req["actual_micros"] > 0


def test_kill_switch_cuts_off_an_active_stream(client, gw, monkeypatch):
    p, key = make_project()
    monkeypatch.setattr(gw_router, "KILL_CHECK_INTERVAL_S", 0.0)
    real = ledger.scope_alive

    def kill_then_check(project_id, budget_ids):
        ledger.set_budget(p["id"], "run", "live", status="killed")  # operator hits the kill switch
        return real(project_id, budget_ids)

    monkeypatch.setattr(ledger, "scope_alive", kill_then_check)
    r = chat(client, key, "[mock:tokens=500]", stream=True, max_tokens=1000, headers={"X-DoW-Run": "live"})
    events = sse_events(r.text)
    err = json.loads(events[-2])
    assert err["error"]["code"] == "stream_cut_off" and "Kill switch" in err["error"]["message"]
    req = ledger.get_request(r.headers["X-DoW-Request-Id"])
    assert req["status"] == "cut_off" and req["output_tokens"] < 500


def test_streaming_block_returns_json_error_not_stream(client, gw):
    _, key = make_project(budget_micros=1, allow_clamp=False)
    r = chat(client, key, stream=True)
    assert r.status_code == 402 and r.json()["error"]["type"] == "dow_firewall"


# ------------------------------------------------------------------ ledger internals
def test_expired_reservation_is_charged_in_full_then_corrected_on_late_settle(gw):
    p = ledger.create_project("t", budget_micros=10**6)
    b = ledger.ensure_budget(p, "project", "")
    res = ledger.reserve(p["id"], "req_x", [b], 500, ttl_s=1)
    assert ledger.expire_stale(now=utcnow() + timedelta(seconds=5)) == 1
    assert project_budget(p)["spent_micros"] == 500 and project_budget(p)["reserved_micros"] == 0
    out = ledger.settle(res.reservation_id, 120)
    assert out["status"] == "settled_late" and out["correction_micros"] == -380
    assert project_budget(p)["spent_micros"] == 120
    assert ledger.settle(res.reservation_id, 120).get("duplicate")  # idempotent


def test_concurrent_reservations_never_overspend(gw):
    p = ledger.create_project("t", budget_micros=1000)
    b = ledger.ensure_budget(p, "project", "")
    results, barrier = [], threading.Barrier(20)

    def worker(i):
        barrier.wait()
        results.append(ledger.reserve(p["id"], f"req_{i}", [b], 200, ttl_s=60).ok)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results.count(True) == 5
    assert project_budget(p)["reserved_micros"] == 1000


def test_settle_rejects_negative_and_unknown(gw):
    with pytest.raises(KeyError):
        ledger.settle("rsv_missing", 1)
    with pytest.raises(ValueError):
        ledger.settle("rsv_missing", -1)


# ------------------------------------------------------------------ admin API
def test_admin_api_requires_token_and_manages_projects(client, gw, monkeypatch):
    assert client.post("/admin/projects", json={"name": "x"}).status_code == 401
    h = {"Authorization": f"Bearer {ADMIN}"}
    p = client.post("/admin/projects", json={"name": "acme", "budget_usd": 2.5, "run_request_limit": 10}, headers=h).json()
    k = client.post(f"/admin/projects/{p['id']}/keys", json={"name": "ci"}, headers=h).json()
    assert k["api_key"].startswith("dow_sk_") and "key_hash" not in k
    assert chat(client, k["api_key"], max_tokens=10).status_code == 200
    usage = client.get(f"/admin/projects/{p['id']}/usage", headers=h).json()
    proj = next(b for b in usage["budgets"] if b["scope_type"] == "project" and b["period"] == "total")
    assert proj["limit_usd"] == 2.5 and proj["spent_usd"] > 0 and len(usage["requests"]) == 1
    killed = client.put(f"/admin/projects/{p['id']}/budgets", json={"scope_type": "project", "status": "killed"}, headers=h)
    assert killed.json()["status"] == "killed"
    assert chat(client, k["api_key"]).status_code == 403
    monkeypatch.delenv("DOW_ADMIN_TOKEN")
    config.reset_settings()
    # The bootstrap token stops working when it is unset; the refusal is a plain 401 that does not reveal the
    # configuration (it used to be a 503 "token disabled").
    r = client.post("/admin/projects", json={"name": "x"}, headers=h)
    assert r.status_code == 401 and "DOW_ADMIN_TOKEN" not in r.text
    assert client.post("/admin/projects", json={"name": "x"}).status_code == 401


def test_models_endpoint_lists_allowed_priced_models(client, gw):
    _, key = make_project(allowed_models=[MODEL, "unpriced-x"])
    r = client.get("/v1/models", headers={"Authorization": f"Bearer {key}"})
    assert [m["id"] for m in r.json()["data"]] == [MODEL]


# ------------------------------------------------------------------ hardening from real incidents
# Stolen-key incidents are about the rate of loss (The Register, 2026-03-03: ~$180/month normal spend
# became $82,314 in 48h; METR 2026: "no way ... to put a spending limit on keys"). OverThink
# (arXiv 2502.02542): hidden reasoning tokens inflated 13-46x.
def _cost(inp, out):
    return metering.cost_micros(MODEL, inp, out)


def test_daily_window_caps_the_rate_and_resets_next_day(client, gw, monkeypatch):
    from app.gateway import ledger as ledger_mod
    clock = {"now": utcnow().replace(hour=10, minute=0)}
    monkeypatch.setattr(ledger_mod, "utcnow", lambda: clock["now"])
    one_call = _cost(20, 100) + 5
    p, key = make_project(budget_micros=10 * one_call, daily_budget_micros=2 * one_call, allow_clamp=False)
    codes = [chat(client, key, "[mock:tokens=100]", max_tokens=100).status_code for _ in range(4)]
    assert codes[:2] == [200, 200] and codes[2:] == [402, 402]
    assert "Daily budget for project" in chat(client, key, max_tokens=100).json()["error"]["message"]
    clock["now"] = clock["now"] + timedelta(days=1)
    assert chat(client, key, "[mock:tokens=100]", max_tokens=100).status_code == 200
    total = next(b for b in ledger.list_budgets(p["id"]) if b["scope_type"] == "project" and b["period"] == "total")
    assert total["spent_micros"] >= 3 * _cost(1, 100)  # lifetime budget keeps counting across days


def test_per_key_daily_budget_contains_a_leaked_key(client, gw):
    one_call = _cost(20, 100) + 5
    p = ledger.create_project("t", budget_micros=10**6, key_daily_budget_micros=one_call, allow_clamp=False)
    _, leaked = ledger.create_api_key(p["id"], "leaked")
    _, healthy = ledger.create_api_key(p["id"], "prod")
    assert chat(client, leaked, "[mock:tokens=100]", max_tokens=100).status_code == 200
    r = chat(client, leaked, "[mock:tokens=100]", max_tokens=100)
    assert r.status_code == 402 and "Daily budget for key" in r.json()["error"]["message"]
    assert chat(client, healthy, "[mock:tokens=100]", max_tokens=100).status_code == 200


def test_killing_one_key_leaves_other_keys_working(client, gw):
    p = ledger.create_project("t", budget_micros=10**6)
    leaked_row, leaked = ledger.create_api_key(p["id"], "leaked")
    _, healthy = ledger.create_api_key(p["id"], "prod")
    ledger.set_budget(p["id"], "key", leaked_row["id"], status="killed")
    assert chat(client, leaked).status_code == 403
    assert chat(client, healthy).status_code == 200


def test_hidden_reasoning_tokens_are_billed(client, gw):
    p, key = make_project()
    r = chat(client, key, "[mock:tokens=10] [mock:thinking=300]", max_tokens=50)
    usage = r.json()["usage"]
    assert usage["completion_tokens"] == 10  # what Gemini's OpenAI layer reports
    req = ledger.get_request(r.headers["X-DoW-Request-Id"])
    assert req["output_tokens"] == 310
    assert req["actual_micros"] == metering.cost_micros(MODEL, usage["prompt_tokens"], 310)
    # 310 output tokens exceed the 50-token reservation: the overage is recorded, and charged in full.
    assert req["overage_micros"] and req["overage_micros"] > 0
    assert project_budget(p)["spent_micros"] == req["actual_micros"]


def test_hidden_reasoning_tokens_are_billed_when_streaming(client, gw):
    _, key = make_project()
    r = chat(client, key, "[mock:tokens=10] [mock:thinking=200]", stream=True, max_tokens=500)
    req = ledger.get_request(r.headers["X-DoW-Request-Id"])
    assert req["output_tokens"] == 210 and not req["overage_micros"]


def test_long_context_prompts_use_the_higher_price_tier():
    assert metering.cost_micros("gemini-2.5-pro", 200_000, 0) == 250_000  # $1.25 / 1M
    assert metering.cost_micros("gemini-2.5-pro", 200_001, 0) == 500_003  # $2.50 / 1M above 200k
    assert metering.cost_micros("gemini-2.5-pro", 300_000, 1000) == 750_000 + 15_000
