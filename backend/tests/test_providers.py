"""Several LLM providers at once (DOW_PROVIDERS): presets, catalog prices, routing by model, per-provider keys and
output-cap parameter, no cross-provider downgrade, and the provider check tool against the mock provider. No test
reaches a real provider: every provider upstream is the in-process mock."""
import httpx
import pytest

from app.gateway import config, metering, providers
from app.gateway.upstream import Upstream, get_provider_upstream, set_provider_upstream, upstream_for
from tests.test_gateway import MODEL, CountingTransport, gw, make_project  # noqa: F401 (fixture)
from tools.mock_upstream import app as mock_app

OPENAI_KEY = "sk-test-openai-never-printed-000000"
ANTHROPIC_KEY = "sk-ant-test-never-printed-000000"


@pytest.fixture
def multi(monkeypatch, gw):  # noqa: F811
    for k in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "DOW_OPENAI_API_KEY", "DOW_ANTHROPIC_API_KEY",
              "DOW_OPENAI_BASE_URL", "DOW_ANTHROPIC_BASE_URL"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("DOW_PROVIDERS", "openai,anthropic")
    monkeypatch.setenv("OPENAI_API_KEY", OPENAI_KEY)
    monkeypatch.setenv("ANTHROPIC_API_KEY", ANTHROPIC_KEY)
    config.reset_settings()
    providers.register_prices()
    t = {pid: CountingTransport(httpx.ASGITransport(app=mock_app)) for pid in ("openai", "anthropic")}
    for pid, tr in t.items():
        p = providers.PRESETS[pid]
        set_provider_upstream(pid, Upstream(p.base_url, providers.key_for(p), 30, transport=tr, provider=pid,
                                            output_cap_param=p.output_cap_param))
    yield t
    for pid in t:
        set_provider_upstream(pid, None)
    providers.unregister_prices()
    config.reset_settings()


def _chat(client, key, model, **body):
    return client.post("/v1/chat/completions", headers={"Authorization": f"Bearer {key}"},
                       json={"model": model, "messages": [{"role": "user", "content": "hi"}], **body})


def test_without_dow_providers_nothing_changes(monkeypatch):
    monkeypatch.delenv("DOW_PROVIDERS", raising=False)
    assert providers.register_prices() == {}
    with pytest.raises(metering.UnpricedModel):
        metering.model_prices("gpt-5-nano")
    assert providers.routed_provider("gpt-5-nano") is None and providers.routed_provider(MODEL) is None
    assert upstream_for({"provider_mode": "provider"}, "gpt-5-nano").provider is None


def test_catalog_prices_are_added_for_enabled_providers_only(multi):
    assert metering.model_prices("gpt-5-nano")["input_per_1m"] == 0.05
    assert metering.model_prices("claude-haiku-5-5")["long_context_threshold"] == 100_000
    with pytest.raises(metering.UnpricedModel):
        metering.model_prices("deepseek-flash")  # deepseek not enabled
    assert providers.routed_provider("gpt-5-nano") == "openai"
    assert providers.routed_provider("claude-sonnet-5-5") == "anthropic"
    assert providers.routed_provider(MODEL) is None  # gemini models keep the default upstream


def test_a_pricing_file_entry_wins_over_the_catalog(monkeypatch):
    monkeypatch.setenv("DOW_PROVIDERS", "openai")
    table = metering.ProviderPricingConfig.LLM_PRICING
    table["gpt-5-mini"] = {"input_per_1m": 9.0, "output_per_1m": 9.0}  # as if loaded from DOW_PRICING_FILE
    try:
        providers.register_prices()
        assert metering.model_prices("gpt-5-mini")["input_per_1m"] == 9.0
        assert providers.routed_provider("gpt-5-mini") == "openai"  # still served by OpenAI (catalog model)
    finally:
        table.pop("gpt-5-mini", None)
        providers.unregister_prices()


def test_requests_go_to_the_provider_of_their_model(client, multi, gw):  # noqa: F811
    _, key = make_project()
    r = _chat(client, key, "gpt-5-nano", max_tokens=40)
    assert r.status_code == 200, r.text
    r = _chat(client, key, "claude-haiku-5-5", max_tokens=40)
    assert r.status_code == 200, r.text
    r = _chat(client, key, MODEL, max_tokens=40)
    assert r.status_code == 200, r.text
    assert [b["model"] for b in multi["openai"].bodies] == ["gpt-5-nano"]
    assert [b["model"] for b in multi["anthropic"].bodies] == ["claude-haiku-5-5"]
    assert [b["model"] for b in gw.bodies] == [MODEL]
    # OpenAI's reasoning models accept only max_completion_tokens; the cap is translated, never dropped.
    sent = multi["openai"].bodies[0]
    assert sent["max_completion_tokens"] == 40 and "max_tokens" not in sent
    assert multi["anthropic"].bodies[0]["max_tokens"] == 40


def test_each_provider_gets_its_own_key(multi):
    assert get_provider_upstream("openai")._headers()["Authorization"] == f"Bearer {OPENAI_KEY}"
    assert get_provider_upstream("anthropic")._headers()["Authorization"] == f"Bearer {ANTHROPIC_KEY}"


def test_charges_use_the_providers_price(client, multi):
    _, key = make_project()
    r = _chat(client, key, "claude-sonnet-5-5", max_tokens=40, messages=[{"role": "user", "content": "x [mock:tokens=30]"}])
    assert r.status_code == 200, r.text
    u = r.json()["usage"]
    from app.gateway.ledger import ledger
    rec = ledger.get_request(r.headers["X-DoW-Request-Id"])
    assert rec["actual_micros"] == metering.cost_micros("claude-sonnet-5-5", u["prompt_tokens"], u["completion_tokens"])
    assert rec["pricing"]["input_per_1m"] == 2.0 and rec["pricing"]["output_per_1m"] == 10.0


def test_enabled_provider_without_a_key_fails_closed(client, gw, monkeypatch):  # noqa: F811
    monkeypatch.setenv("DOW_PROVIDERS", "groq")
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.delenv("DOW_GROQ_API_KEY", raising=False)
    config.reset_settings()
    assert any("groq is enabled but has no key" in w for w in config.get_settings().warnings)
    providers.register_prices()
    set_provider_upstream("groq", None)
    try:
        _, key = make_project()
        r = _chat(client, key, "openai/gpt-oss-20b", max_tokens=20)
        assert r.status_code == 503 and r.json()["error"]["code"] == "upstream_not_configured"
        assert "groq" in r.json()["error"]["message"] and gw.calls == 0
        r = _chat(client, key, "no-such-model", max_tokens=20)  # unpriced: the firewall's refusal, not a 503
        assert r.status_code == 400 and r.json()["error"]["code"] == "model_not_priced"
    finally:
        set_provider_upstream("groq", None)
        providers.unregister_prices()
        config.reset_settings()


def test_unknown_provider_and_plain_http_are_config_errors(monkeypatch):
    monkeypatch.setenv("DOW_PROVIDERS", "openai,nope")
    monkeypatch.setenv("DOW_OPENAI_BASE_URL", "http://api.openai.com/v1")
    config.reset_settings()
    errs = config.get_settings().errors
    assert any("unknown provider 'nope'" in e for e in errs) and any("over https" in e for e in errs)
    config.reset_settings()


def test_preset_hosts_are_labelled_live(monkeypatch):
    assert config.execution_mode_for("https://api.anthropic.com/v1") == "live"
    assert config.execution_mode_for("https://api.groq.com/openai/v1") == "live"
    assert config.execution_mode_for("http://localhost:11434/v1") == "unverified"  # ollama: no bill


def test_a_downgrade_never_crosses_providers(client, multi):
    pricey, cheap = "gpt-6.2-sol", "claude-haiku-5-5"
    budget = metering.cost_micros(cheap, 30, 1000) + 50  # fits the cheap model only
    _, key = make_project(budget_micros=budget, allow_clamp=False, downgrade_models={pricey: cheap})
    r = _chat(client, key, pricey, max_tokens=1000)
    assert r.status_code == 402 and not multi["anthropic"].bodies and not multi["openai"].bodies
    _, key2 = make_project(budget_micros=metering.cost_micros("gpt-5-nano", 30, 1000) + 50, allow_clamp=False,
                           downgrade_models={pricey: "gpt-5-nano"})
    r = _chat(client, key2, pricey, max_tokens=1000)
    assert r.status_code == 200 and r.headers["X-DoW-Action"] == "DOWNGRADE"
    assert multi["openai"].bodies[-1]["model"] == "gpt-5-nano"


def test_models_endpoint_lists_enabled_provider_models(client, multi):
    _, key = make_project()
    ids = {m["id"] for m in client.get("/v1/models", headers={"Authorization": f"Bearer {key}"}).json()["data"]}
    assert {"gpt-5-nano", "claude-opus-5-5", MODEL} <= ids and "deepseek-flash" not in ids


def test_health_reports_providers_without_keys(client, multi):
    checks = client.get("/health/ready").json()["checks"]
    assert checks["provider:openai"] == "configured" and checks["provider:anthropic"] == "configured"
    assert OPENAI_KEY not in str(checks)


# ---------------------------------------------------------------- provider check tool
def test_provider_check_without_a_key_sends_nothing(monkeypatch, capsys, tmp_path):
    from tools import provider_check
    for k in ("OPENAI_API_KEY", "DOW_OPENAI_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    try:
        assert provider_check.main(["--provider", "openai", "--out", str(tmp_path)], interactive=False) == 2
        assert "No key for OpenAI" in capsys.readouterr().out
    finally:
        providers.unregister_prices()
        monkeypatch.delenv("DOW_PROVIDERS", raising=False)
        config.reset_settings()


def test_provider_check_passes_against_the_mock(monkeypatch, capsys, tmp_path):
    import json
    from tools import provider_check
    try:
        assert provider_check.main(["--provider", "anthropic", "--mock", "--out", str(tmp_path)],
                                   interactive=False) == 0, capsys.readouterr().out
        data = json.loads((tmp_path / "results.json").read_text())
        assert data["status"] == "passed" and data["model"] == "claude-haiku-5-5"
        assert [r["check"] for r in data["results"]] == ["basic", "streaming", "budget", "unpriced"]
        assert all(r["pass"] for r in data["results"])
        assert data["results"][0]["usage_source"] == "provider" and data["results"][0]["charge_recomputes_exactly"]
    finally:
        providers.unregister_prices()
        monkeypatch.delenv("DOW_PROVIDERS", raising=False)
        config.reset_settings()


def test_provider_list_names_every_preset(capsys):
    from tools import provider_check
    assert provider_check.main(["--list"]) == 0
    out = capsys.readouterr().out
    for pid in providers.PRESETS:
        assert pid in out
