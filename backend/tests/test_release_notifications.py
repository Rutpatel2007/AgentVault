"""Notifications: channels, outbox, collapsing of repeats, signed delivery, retries, destination checks. Mock provider;
delivery goes to an in-process transport (the suite cannot reach the network)."""
import hashlib
import hmac
import json

import httpx
import pytest

from app.gateway import metering, notify
from app.gateway.ledger import ledger
from tests.test_gateway import ADMIN, chat, gw, login_as, make_project  # noqa: F401

H = {"Authorization": f"Bearer {ADMIN}"}


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    notify._CACHE["at"] = 0.0
    monkeypatch.setattr(notify, "_destination_allowed", lambda url: True)


class Receiver:
    def __init__(self, status=200):
        self.status, self.got = status, []

    def client(self):
        def handler(req: httpx.Request):
            self.got.append(req)
            return httpx.Response(self.status)
        return httpx.Client(transport=httpx.MockTransport(handler))


def channel(client, **kw):
    body = {"name": "ops", "kind": "webhook", "url": "https://hooks.example.com/dow", **kw}
    r = client.post("/admin/notifications/channels", json=body, headers=H)
    assert r.status_code == 200, r.text
    return r.json()


def test_a_blocked_agent_notifies_once_per_window_with_a_valid_signature(client, gw):
    ch = channel(client)
    assert ch["signing_secret"] and "url" not in ch and ch["destination_host"] == "hooks.example.com"
    one = metering.cost_micros("gemini-2.5-flash", 40, 200) + 50
    _, key = make_project(budget_micros=one, allow_clamp=False)
    assert chat(client, key, max_tokens=200).status_code == 200
    for _ in range(20):  # a runaway loop hitting the limit
        assert chat(client, key, max_tokens=200).status_code in (402, 429)
    rx = Receiver()
    out = notify.dispatch_once(client=rx.client())
    assert out["delivered"] == 1 and len(rx.got) == 1  # twenty refusals, one alert
    req = rx.got[0]
    body = req.content
    assert req.headers["X-DoW-Event"] == "request.blocked"
    expect = "sha256=" + hmac.new(ch["signing_secret"].encode(), req.headers["X-DoW-Timestamp"].encode() + b"." + body,
                                  hashlib.sha256).hexdigest()
    assert hmac.compare_digest(req.headers["X-DoW-Signature"], expect)
    p = json.loads(body)
    assert p["type"] == "request.blocked" and p["details"]["code"] and p["details"]["request_id"]
    assert key not in body.decode()
    assert notify.dispatch_once(client=rx.client())["delivered"] == 0  # nothing left


def test_approval_requests_notify_slack_and_respect_event_filters(client, gw):
    channel(client, kind="slack", url="https://hooks.slack.com/services/T0/B0/xyz", events=["approval.requested"])
    one = metering.cost_micros("gemini-2.5-flash", 40, 200) + 50
    _, key = make_project(budget_micros=one, allow_clamp=False, approval_max_extension_micros=5 * one)
    chat(client, key, max_tokens=200)
    held = chat(client, key, max_tokens=200)
    assert held.status_code == 402
    rx = Receiver()
    notify.dispatch_once(client=rx.client())
    assert len(rx.got) == 1
    text = json.loads(rx.got[0].content)["text"]
    assert "Approval needed" in text and held.json()["error"]["dow"]["approval_id"] in text
    assert "X-DoW-Signature" not in rx.got[0].headers  # Slack webhooks are not signed; the URL is the secret


def test_project_channels_only_hear_their_project(client, gw):
    a, akey = make_project(budget_micros=0, allow_clamp=False)
    b, bkey = make_project(budget_micros=0, allow_clamp=False)
    channel(client, project_id=a["id"])
    chat(client, akey, max_tokens=10)
    chat(client, bkey, max_tokens=10)
    rx = Receiver()
    notify.dispatch_once(client=rx.client())
    assert [json.loads(r.content)["project"]["id"] for r in rx.got] == [a["id"]]


def test_failed_deliveries_retry_with_backoff_then_give_up(client, gw):
    channel(client)
    _, key = make_project(budget_micros=0, allow_clamp=False)
    chat(client, key, max_tokens=10)
    rx = Receiver(status=500)
    assert notify.dispatch_once(client=rx.client())["retry"] == 1
    assert notify.dispatch_once(client=rx.client())["retry"] == 0  # not due yet (30 s backoff)
    row = notify.recent()[0]
    assert row["status"] == "pending" and row["attempts"] == 1 and row["last_error"] == "http_500"
    from sqlalchemy import update
    from app.gateway.db import notifications
    for _ in range(notify.MAX_ATTEMPTS):
        with ledger.engine.begin() as conn:
            conn.execute(update(notifications).values(next_attempt_at=notify.utcnow()))
        notify.dispatch_once(client=rx.client())
    row = notify.recent()[0]
    assert row["status"] == "failed" and row["attempts"] == notify.MAX_ATTEMPTS


def test_no_channels_means_no_rows_and_no_failures(client, gw):
    _, key = make_project(budget_micros=0, allow_clamp=False)
    assert chat(client, key, max_tokens=10).status_code in (402, 429)
    assert notify.recent() == []


def test_channel_admin_api_is_admin_only_and_validated(client, gw):
    viewer = login_as(client, "nviewer", "viewer")
    assert client.get("/admin/notifications/channels", headers=viewer).status_code == 403
    for bad in ({"kind": "email"}, {"url": "ftp://x.example.com"}, {"url": "https://u:p@x.example.com/"},
                {"events": ["nope"]}, {"project_id": "prj_missing"}):
        body = {"name": "x", "kind": "webhook", "url": "https://x.example.com/h", **bad}
        assert client.post("/admin/notifications/channels", json=body, headers=H).status_code in (400, 422), bad
    ch = channel(client)
    listed = client.get("/admin/notifications/channels", headers=H).json()["channels"]
    assert "url" not in listed[0] and "secret" not in listed[0] and "signing_secret" not in listed[0]
    r = client.patch(f"/admin/notifications/channels/{ch['id']}", json={"enabled": False}, headers=H)
    assert r.status_code == 200 and r.json()["enabled"] is False
    assert client.delete(f"/admin/notifications/channels/{ch['id']}", headers=H).status_code == 200
    assert client.delete(f"/admin/notifications/channels/{ch['id']}", headers=H).status_code == 404
    actions = [e["action"] for e in ledger.list_audit(None, 50)]
    assert {"notification_channel.created", "notification_channel.updated", "notification_channel.deleted"} <= set(actions)


@pytest.mark.parametrize("host,allowed", [("127.0.0.1", False), ("169.254.169.254", False), ("10.0.0.5", False),
                                          ("192.168.1.10", False), ("8.8.8.8", True)])
def test_private_destinations_are_refused_by_default(monkeypatch, host, allowed):
    monkeypatch.undo()  # the real check, not the fixture's stub
    assert notify._destination_allowed(f"https://{host}/hook") is allowed


def test_budget_warnings_notify(client, gw):
    channel(client, events=["budget.warning"])
    _, key = make_project(budget_micros=metering.micros(0.0001), warn_at_pct=1, allow_clamp=True)
    r = chat(client, key, max_tokens=10)
    assert r.status_code == 200 and "budget_warning" in r.headers.get("X-DoW-Warning", "")
    rx = Receiver()
    notify.dispatch_once(client=rx.client())
    assert [json.loads(x.content)["type"] for x in rx.got] == ["budget.warning"]


def test_retention_purge_counts_first_and_keeps_the_ledger(client, gw):
    from datetime import timedelta
    from sqlalchemy import func, select, update
    from app.gateway.db import request_events, requests
    _, key = make_project()
    assert chat(client, key, max_tokens=10).status_code == 200
    with ledger.engine.begin() as conn:
        conn.execute(update(request_events).values(at=notify.utcnow() - timedelta(days=40)))
        n_events = conn.execute(select(func.count()).select_from(request_events)).scalar()
        n_requests = conn.execute(select(func.count()).select_from(requests)).scalar()
    dry = ledger.purge(30, 30, "tester")
    assert dry["dry_run"] and dry["trace_events"] == n_events > 0
    with ledger.engine.connect() as conn:
        assert conn.execute(select(func.count()).select_from(request_events)).scalar() == n_events
    real = ledger.purge(30, 30, "tester", dry_run=False)
    with ledger.engine.connect() as conn:
        assert conn.execute(select(func.count()).select_from(request_events)).scalar() == 0
        assert conn.execute(select(func.count()).select_from(requests)).scalar() == n_requests
    assert real["trace_events"] == n_events
    assert ledger.list_audit(None, 5)[0]["action"] == "retention.purged"
    assert ledger.verify_audit_chain()["ok"]
