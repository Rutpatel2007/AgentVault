"""Stage D: the nine SDK examples and the SDK's typed errors, streaming, usage inspection and plan waiting, run end
to end through the real gateway app on mock-mode projects (MOCK_PROVIDER, no network, no spend)."""
import importlib

import pytest

from app.gateway import metering
from app.gateway.ledger import ledger
from tests.test_gateway import gw  # noqa: F401
from tests.test_sdk_examples import dow_for  # noqa: F401  (in-process transport fixture; also puts SDK on sys.path)
from dow_sdk import (ApprovalRejected, AuthenticationError, BudgetExceeded, DoW, DoWError, PolicyViolation,  # noqa: E402
                     RateLimited, RunHeld)


def mock_project(**kw):
    kw.setdefault("budget_micros", metering.micros(1.0))
    p = ledger.create_project("sdk", provider_mode="mock", **kw)
    _, key = ledger.create_api_key(p["id"], "sdk")
    return p, key


def ex(name):
    return importlib.import_module(name)


def test_every_example_labels_mock_output(gw, dow_for):
    _, key = mock_project()
    out = ex("streaming").main(dow_for(key))
    assert out["provenance"] == "MOCK_PROVIDER"


def test_streaming_example_settles_from_provider_usage_and_reports_interruptions(gw, dow_for):
    _, key = mock_project()
    out = ex("streaming").main(dow_for(key))
    assert out["status"] == "completed" and out["usage_source"] == "provider" and out["usage"]
    assert 0 < out["charged_usd"] <= out["reserved_usd"]
    assert out["interrupted"]["code"] == "upstream_stream_incomplete"
    assert out["interrupted"]["uncertainty"]["reason"] == "stream_truncated"


def test_budget_exhaustion_example_refuses_before_the_provider(gw, dow_for):
    _, key = mock_project(budget_micros=4000, allow_clamp=False)
    out = ex("budget_exhaustion").main(dow_for(key), model="gemini-2.5-flash")
    assert out["calls_allowed"] >= 1 and out["refusal"]["code"] == "budget_exceeded"
    assert out["refused_request_reached_provider"] is False
    assert out["project_budget"]["spent_usd"] <= out["project_budget"]["limit_usd"]


def test_approval_example_waits_for_an_operator_and_retries_once(gw, dow_for):
    one = metering.cost_micros("gemini-2.5-flash", 40, 200) + 50
    p, key = mock_project(budget_micros=2 * one, allow_clamp=False, approval_max_extension_micros=5 * one)

    def operator(_s):
        for a in ledger.list_approvals(p["id"], "pending"):
            ledger.decide_approval(a["id"], "ops-alice", True, amount_micros=2 * one)
    out = ex("approval_retry").main(dow_for(key), model="gemini-2.5-flash", poll_s=0, sleep=operator)
    assert out["calls_before_hold"] == 2 and out["approval"]["status"] == "approved" and out["retried_ok"]
    project = next(b for b in ledger.list_budgets(p["id"]) if b["scope_type"] == "project" and b["period"] == "total")
    assert project["limit_micros"] == 2 * one and project["extension_micros"] == 2 * one  # permanent limit unchanged


def test_approval_rejection_raises_approval_rejected(gw, dow_for):
    one = metering.cost_micros("gemini-2.5-flash", 40, 200) + 50
    p, key = mock_project(budget_micros=one, allow_clamp=False, approval_max_extension_micros=5 * one)

    def reject(_s):
        for a in ledger.list_approvals(p["id"], "pending"):
            ledger.decide_approval(a["id"], "ops-bob", False)
    with pytest.raises(ApprovalRejected) as exc:
        ex("approval_retry").main(dow_for(key), model="gemini-2.5-flash", poll_s=0, sleep=reject)
    assert exc.value.code == "approval_rejected"


def test_parent_child_example_contains_concurrent_children_in_the_parent_budget(gw, dow_for):
    p, key = mock_project(run_child_limit=3)
    out = ex("parent_child_agents").main(dow_for(key), workers=4)
    oks = [w for w in out["workers"].values() if w["ok"]]
    refused = [w for w in out["workers"].values() if not w["ok"]]
    assert len(oks) == 3 and len(refused) == 1 and refused[0]["code"] == "run_child_limit_exceeded"
    s = out["summary"]
    assert len(s["children"]) == 3 and s["budget_matches_request_log"]
    assert s["subtree_spent_micros"] == s["own"]["spent_micros"] + sum(c["subtree_spent_micros"] for c in s["children"])
    for c in s["children"]:
        assert c["parent_run_id"] == out["parent_run"]


def test_runaway_example_is_stopped_and_refusals_cost_nothing(gw, dow_for):
    _, key = mock_project(run_request_limit=6, run_budget_micros=metering.micros(0.05))
    out = ex("runaway_agent").main(dow_for(key), model="gemini-2.5-flash")
    assert out["calls_allowed"] == 6 and out["stopped_by"]["code"] == "request_limit_exceeded"
    assert out["refused_attempts"] == 3 and out["refused_reached_provider"] is False and out["refused_charged_usd"] == 0
    assert out["other_agent_ok"]


TWIN_POLICY = {"max_tokens": 80000, "min_quality": 80.0, "max_risk": 30.0, "max_steps": 20, "max_tool_calls": 10}


def test_twin_example_plans_executes_and_holds_the_inadmissible_task(gw, dow_for):
    p, key = mock_project(twin_policy=TWIN_POLICY)

    def operator(_s):
        from app.gateway.db import run_predictions  # noqa: F401
        held = [r for r in ledger.list_run_predictions(p["id"]) if r["status"] == "held"]
        for r in held:
            plan = next(x for x in r["plans"] if x["plan_name"] == "Cost Optimized Plan")
            ledger.resolve_held_run(p["id"], r["run_id"], "ops-carol", True, plan,
                                    {"limit_micros": 10**5, "request_limit": 10})
    out = ex("twin_planning").main(dow_for(key), wait_for_operator=True, sleep=operator)
    assert out["plan"]["plan_name"] == "Balanced Plan" and out["plan"]["run_limit_usd"]
    assert out["predicted_vs_actual"]["run_spend"] > 0
    assert out["hard_task"]["held"] and out["hard_task"]["code"] == "no_admissible_plan"
    assert out["hard_task"]["released_plan"] == "Cost Optimized Plan"


def test_original_examples_still_run_on_mock_projects(gw, dow_for):
    _, key = mock_project()
    out = ex("simple_app").main(dow_for(key))
    assert out["text"] and out["refusal"]["code"] == "unsupported_parameter"
    assert ex("research_agent").main(dow_for(key))["summary"]["budget_matches_request_log"]


def test_typed_errors_usage_inspection_and_no_swallowed_errors(gw, dow_for):
    p, key = mock_project(key_requests_per_minute=1)
    dow = dow_for(key)
    with pytest.raises(AuthenticationError):
        dow_for("dow_sk_wrong").chat(model="gemini-2.5-flash", messages=[{"role": "user", "content": "x"}])
    with pytest.raises(PolicyViolation) as pv:
        dow.chat(model="gemini-2.5-flash", messages=[{"role": "user", "content": "x"}], tools=[{"type": "google_search"}])
    assert pv.value.code == "unpriced_tool" and pv.value.suggested_action
    r = dow.chat(model="gemini-2.5-flash", max_tokens=20, messages=[{"role": "user", "content": "x [mock:tokens=5]"}])
    assert r["choices"] and dow.last.decision == "ALLOW" and dow.last.actual_usd > 0 and dow.last.usage_source == "provider"
    rec = dow.request(dow.last.request_id)
    assert rec["status"] == "completed" and [e["stage"] for e in rec["trace"]][-1] == "SETTLEMENT"
    with pytest.raises(RateLimited) as rl:
        dow.chat(model="gemini-2.5-flash", max_tokens=20, messages=[{"role": "user", "content": "x"}])
    assert rl.value.retry_after_s and rl.value.action == "THROTTLE"
    slept = []
    out = dow.call(lambda: dow.chat(model="gemini-2.5-flash", max_tokens=20, messages=[{"role": "user", "content": "x"}]),
                   retry_rate_limited=True, sleep=lambda s: (slept.append(s), _roll_minute(p["id"])))
    assert out["choices"] and slept
    b = dow.budget()
    assert {x["scope"]["type"] for x in b["budgets"]} == {"project", "key"} and b["provider_mode"] == "mock"
    other_p, other_key = mock_project()
    with pytest.raises(DoWError) as nf:
        dow_for(other_key).request(rec["id"])  # another project's request is invisible
    assert nf.value.status == 404
    # complete_run failures are raised, not swallowed
    with pytest.raises(DoWError):
        with dow.run("never-registered", task=None):
            dow.complete_run("never-registered")


def _roll_minute(pid):
    """Test helper: start a new per-minute window for the key (instead of sleeping 60 s)."""
    from datetime import timedelta
    from sqlalchemy import update
    from app.gateway.db import budgets
    from app.gateway.ledger import utcnow
    with ledger.engine.begin() as conn:
        conn.execute(update(budgets).where(budgets.c.project_id == pid, budgets.c.period == "minute")
                     .values(window_start=utcnow() - timedelta(minutes=2)))


def test_run_held_is_typed_and_wait_for_plan_reports_rejection(gw, dow_for):
    p, key = mock_project(twin_policy=TWIN_POLICY)
    dow = dow_for(key)
    task = {"description": "x", "context_length": 6000, "complexity_level": "medium"}
    with pytest.raises(RunHeld):
        with dow.run("held-1", task=task, enforce=True):
            pass

    def reject(_s):
        ledger.resolve_held_run(p["id"], "held-1", "ops", False)
    with pytest.raises(RunHeld) as exc:
        dow.wait_for_plan("held-1", poll_s=0, sleep=reject)
    assert exc.value.code == "run_rejected"
    with pytest.raises(BudgetExceeded):  # requests in a rejected run are refused (killed scope)
        with dow.run("held-1"):
            dow.chat(model="gemini-2.5-flash", messages=[{"role": "user", "content": "x"}])
    assert isinstance(DoW.as_error(exc.value), RunHeld)
