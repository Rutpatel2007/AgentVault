"""Stage F: the Gemini live validation harness, exercised without spending anything. Paid requests are never sent
from tests: live paths are checked up to the confirmation step with the provider's model listing stubbed, and the
full request set runs against the mock provider (served over real HTTP, so streaming, disconnects and timeouts
behave as on a network)."""
import json
import os
from types import SimpleNamespace

import httpx
import pytest

from tools import live_validation as lv

FAKE_KEY = "AIzaFAKE-never-printed-0123456789"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    for k in ("GEMINI_API_KEY", "GEMINI_API_KEY_FILE", "DOW_UPSTREAM_API_KEY", "DOW_UPSTREAM_BASE_URL",
              "DOW_LIVE_VALIDATION", "DOW_LIVE_MAX_USD", "GEMINI_MODEL", "DOW_EXECUTION_MODE"):
        monkeypatch.delenv(k, raising=False)
    yield
    from app.gateway import config
    config.reset_settings()


def _read(d):
    return json.loads((d / "results.json").read_text()), (d / "report.md").read_text()


def test_without_a_key_it_writes_a_pending_report_and_sends_nothing(tmp_path, capsys):
    assert lv.main(["--out", str(tmp_path)], interactive=False) == 2
    data, md = _read(tmp_path)
    assert data["status"] == "pending" and data["provenance"] == "NONE" and data["target"] == "LIVE_PROVIDER"
    assert "results" not in data and "No live validation was performed" in md and "PENDING" in md


def test_dry_run_shows_the_plan_without_network(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("GEMINI_API_KEY", FAKE_KEY)
    monkeypatch.setattr(lv, "check_models", lambda *a, **k: pytest.fail("no network in a dry run"))
    assert lv.main(["--dry-run", "--out", str(tmp_path)], interactive=False) == 0
    printed = capsys.readouterr().out
    data, md = _read(tmp_path)
    assert data["status"] == "dry_run" and "basic_request" in data["plan"] and "Not run (opt-in):     reasoning, stress" in data["plan"]
    assert FAKE_KEY not in printed + md + json.dumps(data)


def test_ceiling_covers_residual_exposure_or_the_run_is_refused(tmp_path, monkeypatch):
    from app.gateway import metering
    monkeypatch.setenv("GEMINI_API_KEY", FAKE_KEY)
    # Flash's maximum thinking budget alone costs more than the default $0.05 ceiling: refused.
    assert lv.residual_micros("gemini-2.5-flash") > metering.micros(0.05)
    assert lv.main(["--dry-run", "--model", "gemini-2.5-flash", "--out", str(tmp_path / "a")], interactive=False) == 2
    assert "cannot cover the residual exposure" in _read(tmp_path / "a")[0]["preflight"]["ceiling_check"]
    for bad in ("0", "1.5", "-1"):
        assert lv.main(["--dry-run", "--max-usd", bad, "--out", str(tmp_path / bad)], interactive=False) == 2
    assert lv.main(["--dry-run", "--model", "no-such-model", "--out", str(tmp_path / "m")], interactive=False) == 2
    # Flash-Lite at $0.05: gateway budget = ceiling - residual, and the planned worst case fits inside it.
    assert lv.main(["--dry-run", "--out", str(tmp_path / "ok")], interactive=False) == 0
    d = _read(tmp_path / "ok")[0]
    assert d["gateway_budget_usd"] == pytest.approx(0.05 - metering.usd(lv.residual_micros("gemini-2.5-flash-lite")))
    worst = sum(lv.worst_case_micros(r.body) for s in lv.selected(lv.build_scenarios("gemini-2.5-flash-lite"), False, False)
                if s.reaches_provider for r in s.requests)
    assert worst < metering.micros(d["gateway_budget_usd"])


def test_stress_budgets_one_residual_per_request_in_flight(tmp_path, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", FAKE_KEY)
    assert lv.main(["--dry-run", "--stress", "--max-usd", "0.03", "--out", str(tmp_path / "s")], interactive=False) == 2
    assert lv.main(["--dry-run", "--stress", "--max-usd", "0.05", "--out", str(tmp_path / "t")], interactive=False) == 0
    assert "x4 in flight" in _read(tmp_path / "t")[0]["plan"]


def test_paid_requests_need_two_explicit_confirmations(monkeypatch):
    def args(**kw):
        return SimpleNamespace(yes=False, accept_residual_exposure=False) if not kw else SimpleNamespace(
            **{"yes": False, "accept_residual_exposure": False, **kw})
    assert lv.confirm(args(), "MOCK_PROVIDER", 1, False) is None  # the mock costs nothing
    assert "no confirmation" in lv.confirm(args(), "LIVE_PROVIDER", 1, False)
    assert "residual exposure" in lv.confirm(args(yes=True), "LIVE_PROVIDER", 1, False)
    assert lv.confirm(args(yes=True, accept_residual_exposure=True), "LIVE_PROVIDER", 1, False) is None
    monkeypatch.setenv("DOW_LIVE_VALIDATION", "1")
    assert "residual exposure" in lv.confirm(args(), "LIVE_PROVIDER", 1, False)
    monkeypatch.delenv("DOW_LIVE_VALIDATION")
    answers = iter(["yes", "I accept"])
    monkeypatch.setattr("builtins.input", lambda _p: next(answers))
    assert lv.confirm(args(), "LIVE_PROVIDER", 1, True) is None
    answers = iter(["y"])
    assert "no confirmation" in lv.confirm(args(), "LIVE_PROVIDER", 1, True)


def test_live_run_stops_at_confirmation_after_a_free_model_check(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("GEMINI_API_KEY", FAKE_KEY)
    seen = []
    monkeypatch.setattr(lv, "check_models", lambda base, key, model, transport=None: seen.append((base, model)) or
                        {"ok": True, "detail": "key accepted; listed"})
    assert lv.main(["--out", str(tmp_path)], interactive=False) == 2
    data, md = _read(tmp_path)
    assert seen == [(lv.GEMINI_BASE_URL, "gemini-2.5-flash-lite")]
    assert data["status"] == "refused" and "NOT GIVEN" in data["preflight"]["confirmation"]
    assert FAKE_KEY not in capsys.readouterr().out + md + json.dumps(data)


@pytest.mark.parametrize("status,body,fatal", [
    (401, {"error": {"message": "API key not valid"}}, True),
    (400, {"error": {"message": "API key not valid. Please pass a valid API key."}}, True),
    (200, {"data": [{"id": "models/gemini-2.5-pro"}]}, True),
    (503, {}, False),
])
def test_model_listing_check(status, body, fatal):
    t = httpx.MockTransport(lambda req: httpx.Response(status, json=body))
    out = lv.check_models("https://x/v1", "k", "gemini-2.5-flash-lite", transport=t)
    assert out["ok"] is False and bool(out.get("fatal")) is fatal


def test_model_listing_accepts_prefixed_ids():
    t = httpx.MockTransport(lambda req: httpx.Response(200, json={"data": [{"id": "models/gemini-2.5-flash-lite"}]}))
    assert lv.check_models("https://x/v1", "k", "gemini-2.5-flash-lite", transport=t)["ok"]


def test_full_mock_run_passes_every_safe_check_and_is_never_labelled_live(tmp_path, capsys):
    assert lv.main(["--mock", "--out", str(tmp_path)], interactive=False) == 0
    data, md = _read(tmp_path)
    assert data["provenance"] == "MOCK_PROVIDER" and "Not live evidence" in md and data["status"] == "completed"
    assert {r["scenario"]: r["pass"] for r in data["results"]} == {s: True for s in (
        "basic_request", "multiple_requests", "streaming", "provider_error", "timeout", "client_disconnect",
        "local_refusal")}
    assert data["reconciliation"]["consistent"] and data["overage_usd"] == 0
    assert data["pricing_checks"] and all(p["match"] for p in data["pricing_checks"])
    assert data["usage_checks"] and all(u["match"] for u in data["usage_checks"])
    assert data["evidence"]["verified"] and (tmp_path / "evidence.zip").stat().st_size > 0
    assert data["spent_usd"] <= data["gateway_budget_usd"] <= data["ceiling_usd"]
    blob = (tmp_path / "results.json").read_text()
    assert "tok tok" not in blob and "Reply with" not in blob  # no completions, no prompts
    assert all(e["stage"] for tr in data["traces"].values() for e in tr)


def test_unexpected_provider_billing_stops_the_run_inside_the_ceiling(tmp_path):
    """The mock models a provider whose hidden reasoning max_tokens does not bound: the first overage stops the run."""
    assert lv.main(["--mock", "--reasoning", "--out", str(tmp_path)], interactive=False) == 1
    data, _ = _read(tmp_path)
    by = {r["scenario"]: r for r in data["results"]}
    assert by["reasoning_max_tokens"]["pass"] is False and by["reasoning_max_tokens"]["observed"]["overage_usd"] > 0
    assert all("stopped" in by[s]["skipped"] for s in ("reasoning_effort_low", "reasoning_effort_none"))
    assert data["spent_usd"] <= data["ceiling_usd"] and data["reconciliation"]["consistent"]


def test_outputs_are_refused_when_a_credential_appears(tmp_path):
    out = {"generated": "x", "provenance": "NONE", "status": "x", "preflight": {"leak": FAKE_KEY}, "limits": [],
           "note": "", "model": "m", "gateway": {}}
    assert lv.write_outputs(tmp_path / "o", out, [FAKE_KEY]) is None and not (tmp_path / "o").exists()
    out["preflight"] = {"leak": "Authorization: Bearer dow_sk_" + "a" * 40}
    assert lv.write_outputs(tmp_path / "p", out, []) is None


def test_paid_validation_is_not_reachable_from_ci_configuration():
    assert not os.getenv("GEMINI_API_KEY")


@pytest.mark.parametrize("body, expected", [
    ([{"error": {"code": 404, "status": "NOT_FOUND", "message": "secret prompt echo"}}], (404, "NOT_FOUND")),
    ({"error": {"code": "unpriced_tool", "message": "x"}}, ("unpriced_tool", None)),
    ([], (None, None)),
    ({}, (None, None)),
    ("not json object", (None, None)),
])
def test_provider_error_reads_gemini_list_bodies_and_never_the_message(body, expected):
    out = lv.provider_error(body)
    assert (out["error_code"], out["error_status"]) == expected
    assert "message" not in json.dumps(out)


def test_ceiling_refusal_names_the_ceiling_the_model_needs(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("GEMINI_API_KEY", "placeholder")
    rc = lv.main(["--dry-run", "--model", "gemini-3.5-flash-lite", "--max-usd", "0.05", "--out", str(tmp_path / "o")])
    assert rc == 2
    assert "needs at least $0.17" in capsys.readouterr().out
