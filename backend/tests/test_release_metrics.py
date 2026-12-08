"""Prometheus metrics endpoint: off by default, bearer-protected, bounded labels, no secrets or prompt content."""
import re

import pytest

from app.gateway import metering, metrics
from tests.test_gateway import chat, gw, make_project  # noqa: F401

TOKEN = "metrics-token-for-tests-0123456789"


@pytest.fixture
def scrape(client, monkeypatch):
    monkeypatch.setenv("DOW_METRICS_TOKEN", TOKEN)
    metrics.REGISTRY.reset()

    def _get():
        r = client.get("/metrics", headers={"Authorization": f"Bearer {TOKEN}"})
        assert r.status_code == 200, r.text
        assert r.headers["content-type"].startswith("text/plain; version=0.0.4")
        return r.text
    return _get


def value(text, name, **labels):
    for line in text.splitlines():
        if line.startswith("#") or not line.startswith(name):
            continue
        m = re.match(r"^([a-z_]+)(\{.*\})? (\S+)$", line)
        if not m or m.group(1) != name:
            continue
        got = dict(re.findall(r'(\w+)="([^"]*)"', m.group(2) or ""))
        if got == {k: str(v) for k, v in labels.items()}:
            return float(m.group(3))
    return None


def test_metrics_are_off_without_a_token(client, monkeypatch):
    monkeypatch.delenv("DOW_METRICS_TOKEN", raising=False)
    assert client.get("/metrics").status_code == 404


def test_metrics_require_the_token(client, monkeypatch):
    monkeypatch.setenv("DOW_METRICS_TOKEN", TOKEN)
    for h in ({}, {"Authorization": "Bearer wrong"}, {"Authorization": f"Bearer {TOKEN}x"}, {"Authorization": TOKEN}):
        r = client.get("/metrics", headers=h)
        assert r.status_code == 401
        assert TOKEN not in r.text


def test_decisions_settlements_and_latency_are_counted(client, gw, scrape):
    one = metering.cost_micros("gemini-2.5-flash", 40, 200) + 50
    _, key = make_project(budget_micros=one, allow_clamp=False)
    assert chat(client, key, max_tokens=200, content="PROMPT-CANARY-91c").status_code == 200
    blocked = chat(client, key, max_tokens=200)
    assert blocked.status_code in (402, 429)
    code = blocked.json()["error"]["code"]
    text = scrape()
    assert value(text, "dow_decisions_total", action="ALLOW", code="ok") == 1
    assert value(text, "dow_decisions_total", action=blocked.headers["X-DoW-Action"], code=code) == 1
    assert value(text, "dow_upstream_outcomes_total", outcome="ok") == 1
    assert value(text, "dow_settlements_total", status="completed", basis="provider") == 1
    assert value(text, "dow_charged_micro_usd_total") > 0
    assert value(text, "dow_gateway_overhead_seconds_count") == 1
    assert value(text, "dow_provider_latency_seconds_count", stream="false") == 1
    assert value(text, "dow_reservations_held") == 0
    assert value(text, "dow_ready") == 1
    assert value(text, "dow_audit_head_seq") is not None
    assert value(text, "dow_firewall_unavailable_total") == 0
    assert "PROMPT-CANARY" not in text and key not in text and key[8:] not in text


def test_provider_errors_are_counted_by_bounded_outcome(client, gw, scrape):
    _, key = make_project()
    chat(client, key, content="x [mock:error=503]", max_tokens=10)
    chat(client, key, content="x [mock:error=418]", max_tokens=10)
    text = scrape()
    assert value(text, "dow_upstream_outcomes_total", outcome="http_503") == 1
    assert value(text, "dow_upstream_outcomes_total", outcome="http_4xx") == 1
    assert value(text, "dow_settlements_total", status="upstream_error", basis="none") == 2


def test_every_sample_line_is_well_formed(client, gw, scrape):
    _, key = make_project()
    chat(client, key, max_tokens=10, stream=True)
    text = scrape()
    names = set(metrics.HELP)
    for line in text.splitlines():
        if line.startswith("# "):
            continue
        m = re.match(r'^([a-z_]+)(\{[a-z_]+="[^"]*"(,[a-z_]+="[^"]*")*\})? -?[0-9.e+-]+$', line)
        assert m, line
        base = re.sub(r"_(bucket|sum|count)$", "", m.group(1))
        assert m.group(1) in names or base in names, line


def test_a_reservation_is_released_when_the_request_log_cannot_be_written(client, gw, scrape, monkeypatch):
    from app.gateway.ledger import ledger
    p, key = make_project()
    real = ledger.log_request

    def failing(**kw):
        if kw.get("decision") == "ALLOW":
            raise RuntimeError("database went away")
        return real(**kw)
    monkeypatch.setattr(ledger, "log_request", failing)
    r = chat(client, key, max_tokens=10)
    assert r.status_code == 503 and r.json()["error"]["code"] == "firewall_unavailable"
    assert gw.calls == 0
    held = [b for b in ledger.list_budgets(p["id"]) if b["reserved_micros"]]
    assert held == []  # given back at once, not left for the reconciler to charge in full
    assert value(scrape(), "dow_firewall_unavailable_total") == 1
