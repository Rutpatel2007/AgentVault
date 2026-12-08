"""Phase 4.3 tests: provider-aware settlement, uncertainty records, the request lifecycle trace,
late reconciliation, and the Phase 4.1 audit findings F1-F3. All against the mock provider; they
say nothing about live Gemini behaviour (that is tools/live_validation.py).
Runs on SQLite and, when DOW_TEST_POSTGRES_URL is set, on Postgres."""
import json
import threading
from datetime import timedelta

import anyio
import httpx
import pytest

from app.gateway import config, metering
from app.gateway import router as gw_router
from app.gateway.firewall import RequestScope, authorize
from app.gateway.ledger import ledger, utcnow
from app.gateway.upstream import Upstream, set_upstream
from tests.test_gateway import ADMIN, MODEL, chat, gw, login_as, make_project, project_budget, sse_events  # noqa: F401

H = {"Authorization": f"Bearer {ADMIN}"}
FULL_TRACE = ["RECEIVED", "AUTHENTICATED", "POLICY_EVALUATED", "RESERVATION_CREATED", "PROVIDER_FORWARDED",
              "PROVIDER_RESPONSE", "USAGE_EXTRACTED", "SETTLEMENT"]


def stages(request_id):
    return [e["stage"] for e in ledger.list_request_events(request_id)]


def consistent(p):
    return ledger.reconciliation_report(p["id"])["consistent"]


# ------------------------------------------------------------------ lifecycle trace + evidence
def test_completed_request_has_full_ordered_trace_and_provider_evidence(client, gw):
    p, key = make_project()
    r = chat(client, key, "[mock:tokens=30] [mock:thinking=40]", max_tokens=100)
    rid = r.headers["X-DoW-Request-Id"]
    assert stages(rid) == FULL_TRACE
    ev = ledger.list_request_events(rid)
    assert [e["seq"] for e in ev] == list(range(1, len(ev) + 1))
    assert all(ev[i]["at"] <= ev[i + 1]["at"] for i in range(len(ev) - 1))
    req = ledger.get_request(rid)
    assert req["provider_response_id"] == r.json()["id"] and req["provider_model"] == MODEL
    assert req["execution_mode"] == "mock" and req["uncertainty"] is None
    assert req["provider_usage"]["hidden_tokens"] == 40 and req["output_tokens"] == 30 + 40
    settle = ev[-1]["data"]
    assert settle["ledger_status"] == "settled" and settle["actual_micros"] == req["actual_micros"]
    assert "mock-key" not in json.dumps([e["data"] for e in ev], default=str)


def test_blocked_request_trace_stops_at_policy(client, gw):
    p, key = make_project(allowed_models=["gemini-2.5-flash-lite"])
    r = chat(client, key)
    assert r.status_code == 403
    rid = ledger.list_requests(p["id"])[0]["id"]
    assert stages(rid) == ["RECEIVED", "AUTHENTICATED", "POLICY_EVALUATED", "BLOCKED"]
    assert gw.calls == 0


def test_streaming_trace_and_response_id(client, gw):
    p, key = make_project()
    r = chat(client, key, "[mock:tokens=20]", stream=True, max_tokens=100)
    rid = r.headers["X-DoW-Request-Id"]
    req = ledger.get_request(rid)
    assert req["status"] == "completed" and req["usage_source"] == "provider"
    assert req["provider_response_id"].startswith("chatcmpl-mock") and stages(rid) == FULL_TRACE
    assert gw.bodies[-1]["stream_options"]["include_usage"] is True


def test_admin_request_detail_returns_trace(client, gw):
    _, key = make_project()
    rid = chat(client, key).headers["X-DoW-Request-Id"]
    d = client.get(f"/admin/requests/{rid}", headers=H).json()
    assert [e["stage"] for e in d["trace"]] == FULL_TRACE and d["request"]["actual_usd"] > 0
    assert client.get("/admin/requests/req_nope", headers=H).status_code == 404
    assert client.get(f"/admin/requests/{rid}").status_code == 401


# ------------------------------------------------------------------ F2: truncated stream
def test_truncated_stream_is_incomplete_and_keeps_reservation(client, gw):
    p, key = make_project()
    r = chat(client, key, "[mock:tokens=200] [mock:truncate]", stream=True, max_tokens=400)
    events = sse_events(r.text)
    assert events[-1] == "[DONE]"
    assert json.loads(events[-2])["error"]["code"] == "upstream_stream_incomplete"
    req = ledger.get_request(r.headers["X-DoW-Request-Id"])
    assert req["status"] == "incomplete" and req["usage_source"] == "reserved"
    assert req["actual_micros"] == req["reserved_micros"]  # Phase 3 charged ~1% of it here (audit F2)
    assert req["uncertainty"]["reason"] == "stream_truncated" and req["uncertainty"]["basis"] == "reservation"
    assert req["uncertainty"]["delivered_output_tokens_est"] >= 100
    assert "STREAM_INCOMPLETE" in stages(req["id"]) and consistent(p)


def test_done_without_usage_estimates_only_when_reasoning_bounded(client, gw):
    p, key = make_project(reasoning_effort="none")
    r = chat(client, key, "[mock:tokens=40] [mock:no_usage]", stream=True, max_tokens=100)
    req = ledger.get_request(r.headers["X-DoW-Request-Id"])
    assert req["status"] == "completed" and req["usage_source"] == "estimated"
    assert req["uncertainty"]["basis"] == "estimate" and 0 < req["actual_micros"] < req["reserved_micros"]


def test_estimate_includes_reserved_reasoning_tokens(client, gw):
    # Delivered tokens are not the full billable usage: reserved reasoning is added to the estimate.
    p, key = make_project(reasoning_effort="low")
    r = chat(client, key, "[mock:tokens=40] [mock:no_usage]", max_tokens=100)
    req = ledger.get_request(r.headers["X-DoW-Request-Id"])
    assert req["usage_source"] == "estimated" and req["output_tokens"] >= 40 + 1024
    assert req["uncertainty"]["reasoning_reserve_tokens"] == 1024


# ------------------------------------------------------------------ F3: provider error mid-stream
class _FailingStream(httpx.AsyncByteStream):
    def __init__(self, first: bytes):
        self.first = first

    async def __aiter__(self):
        yield self.first
        raise httpx.ReadTimeout("provider stalled")

    async def aclose(self):
        pass


class _MidStreamFailure(httpx.AsyncBaseTransport):
    async def handle_async_request(self, request):
        chunk = {"id": "chatcmpl-fail1", "model": MODEL, "object": "chat.completion.chunk",
                 "choices": [{"index": 0, "delta": {"content": "tok " * 20}, "finish_reason": None}]}
        return httpx.Response(200, headers={"content-type": "text/event-stream"},
                              stream=_FailingStream(f"data: {json.dumps(chunk)}\n\n".encode()))


def test_provider_error_mid_stream_reaches_client_and_keeps_reservation(client, gw):
    p, key = make_project()
    set_upstream(Upstream("http://mock/v1", "mock-key", 30, transport=_MidStreamFailure()))
    r = chat(client, key, "hello", stream=True, max_tokens=300)
    events = sse_events(r.text)
    err = json.loads(events[-2])["error"]
    assert err["code"] == "upstream_stream_error" and "ReadTimeout" in err["message"] and events[-1] == "[DONE]"
    req = ledger.get_request(r.headers["X-DoW-Request-Id"])
    assert req["status"] == "upstream_error" and req["usage_source"] == "reserved"  # was "client_closed" (F3)
    assert req["actual_micros"] == req["reserved_micros"] and req["provider_response_id"] == "chatcmpl-fail1"
    assert req["uncertainty"]["reason"] == "provider_error_before_usage"
    trace = ledger.list_request_events(req["id"])
    assert any(e["stage"] == "PROVIDER_ERROR" and e["data"]["phase"] == "stream" for e in trace)
    assert project_budget(p)["reserved_micros"] == 0 and consistent(p)


def test_gateway_cut_off_charges_at_least_the_reservation(client, gw):
    p, key = make_project()
    r = chat(client, key, "[mock:runaway]", stream=True, max_tokens=100)
    req = ledger.get_request(r.headers["X-DoW-Request-Id"])
    assert req["status"] == "cut_off" and req["usage_source"] == "reserved"
    assert req["actual_micros"] >= req["reserved_micros"] and req["uncertainty"]["reason"] == "gateway_cut_off"
    assert "STREAM_CUT" in stages(req["id"]) and consistent(p)


# ------------------------------------------------------------------ expiry, late settlement, correction
def _authorize(key, content, max_tokens=200):
    body = {"model": MODEL, "stream": True, "max_tokens": max_tokens, "messages": [{"role": "user", "content": content}]}
    return body, authorize(ledger, ledger.authenticate(key), body, RequestScope(), True, execution_mode="mock")


def _relay_to_end(body, a):
    async def go():
        up = gw_router.get_upstream()
        resp = await up.send(up.build_chat_request(gw_router._forward_body(body, a, True)), stream=True)
        async for _ in gw_router._relay_stream(a, resp, body):
            pass
    anyio.run(go)


def test_late_settlement_after_expiry_corrects_the_charge(gw):
    p, key = make_project()
    body, a = _authorize(key, "[mock:tokens=30]")
    assert ledger.expire_stale(now=utcnow() + timedelta(hours=1)) == 1
    req = ledger.get_request(a.request_id)
    assert req["status"] == "expired" and req["uncertainty"]["reason"] == "reservation_expired_unsettled"
    assert project_budget(p)["spent_micros"] == a.reserved_micros
    _relay_to_end(body, a)  # the gateway was slow, not dead: provider usage arrives after expiry
    req = ledger.get_request(a.request_id)
    assert req["status"] == "completed" and req["usage_source"] == "provider"
    assert project_budget(p)["spent_micros"] == req["actual_micros"] < a.reserved_micros
    trace = ledger.list_request_events(a.request_id)
    assert [e["stage"] for e in trace].count("RECONCILIATION") == 1
    assert trace[-1]["data"]["ledger_status"] == "settled_late" and consistent(p)


def test_crash_before_settlement_is_recovered_by_reconciler_with_trace(gw):
    p, key = make_project()
    _, a = _authorize(key, "x")  # authorized, then the process "dies": nothing settles it
    assert stages(a.request_id)[-1] == "RESERVATION_CREATED"
    assert ledger.expire_stale(now=utcnow() + timedelta(hours=1)) == 1
    assert ledger.expire_stale(now=utcnow() + timedelta(hours=2)) == 0  # idempotent
    assert stages(a.request_id)[-1] == "RECONCILIATION" and consistent(p)


def test_operator_correction_applies_delta_and_is_audited(client, gw):
    p, key = make_project()
    r = chat(client, key, "[mock:tokens=200] [mock:truncate]", stream=True, max_tokens=400)
    rid = r.headers["X-DoW-Request-Id"]
    held = ledger.get_request(rid)["actual_micros"]
    body = {"input_tokens": 10, "output_tokens": 120, "source": "provider_billing_export:test", "note": "matched"}
    assert client.post(f"/admin/requests/{rid}/correct", json=body).status_code == 401
    assert client.post(f"/admin/requests/{rid}/correct", json=body,
                       headers=login_as(client, "ops1", "operator")).status_code == 403  # admin only
    out = client.post(f"/admin/requests/{rid}/correct", json=body, headers=login_as(client, "alice", "admin")).json()
    expected = metering.cost_micros(MODEL, 10, 120)
    assert metering.micros(out["actual_usd"]) == expected and out["delta_micros"] == expected - held
    req = ledger.get_request(rid)
    assert req["usage_source"] == "corrected" and req["uncertainty"]["resolved"]["by"] == "alice"
    assert req["uncertainty"]["reason"] == "stream_truncated"  # the original reason is kept
    assert project_budget(p)["spent_micros"] == expected and consistent(p)
    assert stages(rid)[-1] == "RECONCILIATION"
    audit = ledger.list_audit(p["id"])
    assert audit[0]["action"] == "request.correct" and audit[0]["actor"] == "alice"


def test_correction_refused_for_requests_that_never_reached_the_provider(client, gw):
    p, key = make_project(allowed_models=["gemini-2.5-flash-lite"])
    chat(client, key)
    rid = ledger.list_requests(p["id"])[0]["id"]
    r = client.post(f"/admin/requests/{rid}/correct", json={"actual_usd": 1.0, "source": "x"}, headers=H)
    assert r.status_code == 409
    p2, key2 = make_project()
    gw.fail_connect = True  # released: never reached the provider
    rid2 = chat(client, key2).headers["X-DoW-Request-Id"]
    assert client.post(f"/admin/requests/{rid2}/correct", json={"actual_usd": 1.0, "source": "x"},
                       headers=H).status_code == 409
    assert client.post(f"/admin/requests/{rid2}/correct", json={"source": "x"}, headers=H).status_code == 422


def test_concurrent_mixed_outcomes_reconcile(client, gw):
    p, key = make_project(budget_micros=metering.micros(5.0))
    prompts = ["[mock:tokens=30]", "[mock:tokens=200] [mock:truncate]", "[mock:tokens=30] [mock:no_usage]",
               "[mock:runaway]"]
    errors = []

    def worker(i):
        try:
            chat(client, key, prompts[i % len(prompts)], stream=bool(i % 2) or i % 4 == 1, max_tokens=100)
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(16)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert not errors
    rep = ledger.reconciliation_report(p["id"])
    assert rep["consistent"] and rep["held_reservations"] == 0
    rows = ledger.list_requests(p["id"])
    assert len(rows) == 16 and all(r["status"] != "in_flight" for r in rows)
    assert all(r["uncertainty"] for r in rows if r["usage_source"] != "provider")


# ------------------------------------------------------------------ F1 + provenance config
def test_run_registration_body_is_size_limited(client, gw):
    _, key = make_project()
    big = {"run_id": "r1", "task": {"description": "x" * 70_000}}
    r = client.post("/v1/dow/runs", json=big, headers={"Authorization": f"Bearer {key}"})
    assert r.status_code == 413  # was 200 in Phase 3 (audit F1)
    r = client.post("/v1/dow/runs", content=b"[1]", headers={"Authorization": f"Bearer {key}"})
    assert r.status_code == 400


@pytest.mark.parametrize("url,override,mode", [
    ("https://generativelanguage.googleapis.com/v1beta/openai", None, "live"),
    ("http://localhost:9000/v1", None, "unverified"),
    ("http://localhost:9000/v1", "mock", "mock"),
])
def test_execution_mode_labels(url, override, mode):
    assert config.execution_mode_for(url, override) == mode


def test_execution_mode_rejects_unknown_label():
    with pytest.raises(ValueError):
        config.execution_mode_for("http://x", "production")
    with pytest.raises(ValueError):
        Upstream("http://x", "k", mode="real")
