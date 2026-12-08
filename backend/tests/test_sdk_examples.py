"""The Python SDK and its four examples, run end to end against the gateway (mock provider)."""
import importlib
import sys
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app.gateway import metering
from app.gateway.ledger import ledger
from tests.test_gateway import chat, gw, make_project  # noqa: F401 (fixture)

SDK = Path(__file__).resolve().parents[2] / "sdk" / "python"
sys.path.insert(0, str(SDK))
sys.path.insert(0, str(SDK / "examples"))
from dow_sdk import DoW, DoWError  # noqa: E402


class _ViaTestClient(httpx.BaseTransport):
    """Routes the SDK's httpx client into the in-process gateway app."""

    def __init__(self, tc):
        self.tc = tc

    def handle_request(self, request):
        r = self.tc.request(request.method, str(request.url), headers=dict(request.headers), content=request.read())
        return httpx.Response(r.status_code, headers=[(k, v) for k, v in r.headers.items()
                                                      if k.lower() not in ("content-encoding", "content-length")],
                              content=r.content)


@pytest.fixture
def dow_for():
    from app.main import app
    tc = TestClient(app)
    made = []

    def _make(key):
        d = DoW("http://testserver", key, transport=_ViaTestClient(tc))
        made.append(d)
        return d

    yield _make
    for d in made:
        d.close()


def _example(name):
    return importlib.import_module(name)


def test_simple_app(gw, dow_for):
    _, key = make_project()
    out = _example("simple_app").main(dow_for(key))
    assert out["text"] and out["decision"] in ("ALLOW", "WARN") and float(out["actual_usd"]) > 0
    assert out["refusal"]["code"] == "unsupported_parameter" and out["refusal"]["suggested_action"]


def test_multi_step_agent_is_stopped_by_its_twin_derived_run_limit(gw, dow_for):
    p, key = make_project(budget_micros=10**7)
    out = _example("multi_step_agent").main(dow_for(key), max_steps=60)
    assert out["stopped_by_gateway"]["code"] in ("request_limit_exceeded", "budget_exceeded")
    assert out["stopped_by_gateway"]["scope"]["type"] == "run"
    pred = ledger.list_run_predictions(p["id"])[0]
    assert pred["status"] == "completed" and pred["enforced"]
    assert out["steps_completed"] <= pred["run_request_limit"]


def test_research_agent_propagates_parent_runs_and_agents(gw, dow_for):
    p, key = make_project()
    out = _example("research_agent").main(dow_for(key))
    reqs = ledger.list_requests(p["id"])
    assert len(reqs) == 4
    children = [r for r in reqs if r["agent_id"] == "researcher"]
    assert {r["run_id"] for r in children} == set(out["child_runs"].values())
    assert all(r["parent_run_id"] == out["parent_run"] for r in children)
    assert {r["agent_id"] for r in reqs} == {"planner", "researcher", "writer"}


def test_tool_agent_sends_function_tools(gw, dow_for):
    _, key = make_project()
    out = _example("tool_agent").main(dow_for(key))
    assert out["answer"] and gw.bodies[-1]["tools"][0]["type"] == "function"


def test_ids_do_not_leak_outside_blocks(gw, dow_for):
    p, key = make_project()
    dow = dow_for(key)
    with dow.run("r-1"):
        dow.chat(model="gemini-2.5-flash", messages=[{"role": "user", "content": "a"}], max_tokens=5)
    dow.chat(model="gemini-2.5-flash", messages=[{"role": "user", "content": "b"}], max_tokens=5)
    reqs = sorted(ledger.list_requests(p["id"]), key=lambda r: r["created_at"])
    assert reqs[0]["run_id"] == "r-1" and reqs[1]["run_id"] is None


def test_structured_error_and_hold_wait_then_retry(gw, dow_for):
    one = metering.cost_micros("gemini-2.5-flash", 30, 100) + 10
    p, key = make_project(budget_micros=one, allow_clamp=False, approval_max_extension_micros=5 * one)
    dow = dow_for(key)
    call = lambda: dow.chat(model="gemini-2.5-flash", messages=[{"role": "user", "content": "[mock:tokens=100]"}],
                            max_tokens=100)
    call()
    with pytest.raises(DoWError) as exc:
        call()
    err = exc.value
    assert err.code == "approval_pending" and err.approval_id and err.scope["type"] == "project"
    assert err.policy["limit_usd"] == metering.usd(one)

    def operator_approves(_s):
        ledger.decide_approval(err.approval_id, "ops", True, amount_micros=2 * one)

    assert dow.call(call, sleep=operator_approves, poll_s=0)["choices"]

    with pytest.raises(DoWError):  # budget exhausted again: rejected approval re-raises the refusal
        def operator_rejects(_s):
            for a in ledger.list_approvals(p["id"], "pending"):
                ledger.decide_approval(a["id"], "ops", False)
        call()
        call()
        dow.call(call, sleep=operator_rejects, poll_s=0)
