"""Check one LLM provider through the gateway with your own key. PAID: spends at most --max-usd (default $0.05).

    cd backend && python -m tools.provider_check --list                         # providers, key variables, models
    cd backend && python -m tools.provider_check --provider openai              # cheapest catalog model
    cd backend && python -m tools.provider_check --provider anthropic --model claude-haiku-5-5
    cd backend && python -m tools.provider_check --provider groq --mock         # free: against the mock provider

The key is read from the environment (DOW_<ID>_API_KEY, or the provider's usual variable such as OPENAI_API_KEY);
it is never printed or written. tools/test_provider.ps1 asks for it with hidden typing on Windows.

It starts the real gateway on 127.0.0.1 with a throwaway SQLite ledger and DOW_PROVIDERS=<provider>, then:

  1. models      GET /models at the provider (free): the key is accepted and the model is listed (informational:
                 some providers do not list every model, or do not offer /models on their OpenAI-compatible API)
  2. basic       one request: 200, settled from the provider's own usage, the charge re-computes exactly from the
                 price table, and is within the reservation (else the provider billed tokens max_tokens did not bound)
  3. streaming   one streamed request: the stream ends normally and settles from provider usage on the last chunk
                 (a provider that sends no usage when streaming is charged a conservative estimate: reported)
  4. budget      a project with a $0.000001 budget: refused with 402 before anything is sent (free)
  5. unpriced    an unknown model: refused with 400 model_not_priced before anything is sent (free)

The gateway budget is the --max-usd ceiling, enforced before every request, so total spend stays under it unless the
provider bills beyond max_tokens (reported as overage; the check stops there). Results (no prompts, no completions,
no keys) go to tools/live_results/<time>_provider_<id>/results.json (gitignored).

Exit codes: 0 all checks passed, 1 a check failed, 2 refused before sending anything, 3 a credential appeared in
the output (nothing written)."""
import argparse
import json
import os
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

TOOLS_DIR = Path(__file__).resolve().parent
HARD_MAX_USD = 1.0
MAX_TOKENS = 200  # room for a reasoning model's hidden tokens; worst case on the dearest catalog model ~ $0.008
PROMPT = "Reply with the single word: ok"


def _price_line(model: str) -> str:
    from app.gateway import metering
    p = metering.model_prices(model)
    s = f"${p['input_per_1m']:g} in / ${p['output_per_1m']:g} out per 1M tokens"
    if p.get("long_context_threshold"):
        s += f" (above {p['long_context_threshold']:,} prompt tokens: ${p.get('input_per_1m_long'):g} / " \
             f"${p.get('output_per_1m_long'):g})"
    return s


def list_providers() -> str:
    from app.gateway import providers
    lines = []
    for p in providers.PRESETS.values():
        keys = " or ".join((f"{providers.env_prefix(p.id)}_API_KEY",) + p.key_envs) if p.key_required else "no key"
        lines.append(f"{p.id:<11} {p.name}   key: {keys}")
        lines.append(f"{'':<11} {p.base_url}")
        if p.models:
            for m, r in sorted(p.models.items(), key=lambda kv: kv[1]["input_per_1m"] + kv[1]["output_per_1m"]):
                lines.append(f"{'':<11}   {m:<22} ${r['input_per_1m']:g} in / ${r['output_per_1m']:g} out per 1M")
        elif p.model_prefixes:
            lines.append(f"{'':<11}   built-in Gemini prices (see docs/providers.md)")
        else:
            lines.append(f"{'':<11}   no built-in prices: add models with DOW_PRICING_FILE (docs/providers.md)")
        if p.notes:
            lines.append(f"{'':<11}   note: {p.notes}")
        lines.append("")
    lines.append(f"Prices checked {providers.PRICES_CHECKED} against each provider's pricing page.")
    return "\n".join(lines)


def default_model(pid: str) -> Optional[str]:
    from app.gateway import providers
    p = providers.PRESETS[pid]
    if p.models:
        return min(p.models, key=lambda m: p.models[m]["input_per_1m"] + p.models[m]["output_per_1m"])  # type: ignore[index]
    if pid == "gemini":
        return "gemini-3.5-flash-lite"
    return None


def check_models(base_url: str, key: str, model: str) -> Dict[str, Any]:
    """GET {base}/models: free. Only a rejected key is fatal."""
    import httpx
    try:
        with httpx.Client(timeout=20) as c:
            r = c.get(f"{base_url}/models", headers={"Authorization": f"Bearer {key}"})
    except httpx.HTTPError as exc:
        return {"pass": False, "fatal": True, "detail": f"could not reach the provider ({exc.__class__.__name__})"}
    if r.status_code in (401, 403):
        return {"pass": False, "fatal": True, "status": r.status_code, "detail": "the provider rejected the API key"}
    if r.status_code != 200:
        return {"pass": None, "status": r.status_code,
                "detail": f"GET /models returned {r.status_code} (not offered here; the requests below decide)"}
    try:
        data = r.json().get("data") or []
        ids = {str(m.get("id", "")).removeprefix("models/") for m in data if isinstance(m, dict)}
    except (ValueError, AttributeError):
        return {"pass": None, "status": 200, "detail": "GET /models answered, but not in the OpenAI format"}
    listed = model in ids
    return {"pass": True if listed else None, "status": 200, "models_listed": len(ids),
            "detail": "key accepted; model listed" if listed else
            f"key accepted; {model!r} is not in the provider's list of {len(ids)} models (it may still work)"}


def _record(ledger, rid: Optional[str]) -> Dict[str, Any]:
    from tools.live_validation import _wait_closed
    return (_wait_closed(ledger, rid) or {}) if rid else {}


def _call(c, key: str, body: Dict[str, Any], stream: bool = False) -> Dict[str, Any]:
    """One client call. Keeps status, request id, error code and chunk count; never the completion text."""
    import httpx
    out: Dict[str, Any] = {}
    h = {"Authorization": f"Bearer {key}"}
    try:
        if stream:
            with c.stream("POST", "/v1/chat/completions", json={**body, "stream": True}, headers=h) as r:
                out["status"] = r.status_code
                out["request_id"] = r.headers.get("x-dow-request-id")
                chunks, done = 0, False
                for line in r.iter_lines():
                    if line.startswith("data:"):
                        chunks += 1
                        done = done or line.strip() == "data: [DONE]"
                out.update(chunks=chunks, done=done)
                if r.status_code >= 400:
                    out["error"] = "stream refused"
        else:
            r = c.post("/v1/chat/completions", json=body, headers=h)
            out["status"] = r.status_code
            out["request_id"] = r.headers.get("x-dow-request-id")
            try:
                data = r.json()
            except ValueError:
                data = {}
            err = data.get("error") if isinstance(data, dict) else None
            if isinstance(data, list) and data and isinstance(data[0], dict):
                err = data[0].get("error")
            if isinstance(err, dict):
                out["error_code"] = err.get("code") if isinstance(err.get("code"), (str, int)) else None
                out["error_type"] = err.get("type") if isinstance(err.get("type"), str) else None
    except httpx.HTTPError as exc:
        out["status"] = None
        out["error"] = exc.__class__.__name__
    return out


def _charge_view(metering, rec: Dict[str, Any]) -> Dict[str, Any]:
    recomputed = None
    if rec.get("usage_source") == "provider" and rec.get("input_tokens") is not None:
        recomputed = metering.cost_micros(rec["model"], rec["input_tokens"], rec["output_tokens"])
    return {"request_status": rec.get("status"), "usage_source": rec.get("usage_source"),
            "input_tokens": rec.get("input_tokens"), "output_tokens": rec.get("output_tokens"),
            "provider_usage": rec.get("provider_usage"), "served_model": rec.get("provider_model"),
            "execution_mode": rec.get("execution_mode"),
            "reserved_usd": metering.usd(rec.get("reserved_micros")),
            "charged_usd": metering.usd(rec.get("actual_micros")),
            "overage_usd": metering.usd(rec.get("overage_micros")) if rec.get("overage_micros") else None,
            "charge_recomputes_exactly": recomputed is not None and recomputed == rec.get("actual_micros")}


def run_checks(gw_url: str, ledger, metering, pid: str, model: str, budget_micros: int,
               secrets: List[str]) -> List[Dict[str, Any]]:
    import httpx
    results: List[Dict[str, Any]] = []
    p = ledger.create_project(f"provider-check-{pid}", budget_micros=budget_micros, allowed_models=[model],
                              max_output_tokens=2048, allow_clamp=False)
    _, key = ledger.create_api_key(p["id"], "provider-check")
    secrets.append(key)
    body = {"model": model, "messages": [{"role": "user", "content": PROMPT}], "max_tokens": MAX_TOKENS}
    with httpx.Client(base_url=gw_url, timeout=180) as c:
        # 2. basic
        o = _call(c, key, body)
        rec = _record(ledger, o.get("request_id"))
        v = _charge_view(metering, rec)
        ok = (o.get("status") == 200 and v["usage_source"] == "provider" and v["charge_recomputes_exactly"]
              and not rec.get("overage_micros"))
        why = None
        if o.get("status") != 200:
            why = f"the provider answered {o.get('status')} ({o.get('error_code') or o.get('error') or 'see console'})"
        elif v["usage_source"] != "provider":
            why = "the response carried no usable usage block; the gateway charged a conservative estimate"
        elif rec.get("overage_micros"):
            why = "the provider billed more than max_tokens allows (hidden reasoning not bounded by max_tokens)"
        results.append({"check": "basic", "pass": ok, "why_not": why, "http_status": o.get("status"), **v})
        stop = o.get("status") != 200 or bool(rec.get("overage_micros"))
        # 3. streaming
        if stop:
            results.append({"check": "streaming", "pass": None, "why_not": "skipped: the basic request failed"})
        else:
            o = _call(c, key, body, stream=True)
            rec = _record(ledger, o.get("request_id"))
            v = _charge_view(metering, rec)
            ok = (o.get("status") == 200 and o.get("done") and rec.get("status") == "completed"
                  and v["usage_source"] == "provider" and v["charge_recomputes_exactly"] and not rec.get("overage_micros"))
            why = None
            if o.get("status") != 200:
                why = f"the provider refused the streamed request ({o.get('status')})"
            elif v["usage_source"] != "provider":
                why = ("no usage on the final stream chunk (stream_options.include_usage not honoured): the gateway "
                       "charged a conservative estimate instead of the provider's figure")
            elif rec.get("overage_micros"):
                why = "the provider billed more than max_tokens allows"
            results.append({"check": "streaming", "pass": bool(ok), "why_not": why, "http_status": o.get("status"),
                            "chunks": o.get("chunks"), "ended_with_done": o.get("done"), **v})
        # 4. budget (free): refused before anything is sent
        tiny = ledger.create_project(f"provider-check-{pid}-tiny", budget_micros=1,
                                     max_output_tokens=2048, allow_clamp=False)
        _, tkey = ledger.create_api_key(tiny["id"], "provider-check-tiny")
        secrets.append(tkey)
        o = _call(c, tkey, body)
        rec = _record(ledger, o.get("request_id"))
        ok = o.get("status") == 402 and rec.get("upstream_status") is None and not rec.get("actual_micros")
        results.append({"check": "budget", "pass": ok, "http_status": o.get("status"), "error_code": o.get("error_code"),
                        "why_not": None if ok else "the over-budget request was not refused before sending",
                        "sent_to_provider": rec.get("upstream_status") is not None})
        # 5. unpriced (free)
        o = _call(c, tkey, {**body, "model": "no-such-model-unpriced"})
        ok = o.get("status") == 400 and o.get("error_code") == "model_not_priced"
        results.append({"check": "unpriced", "pass": ok, "http_status": o.get("status"), "error_code": o.get("error_code"),
                        "why_not": None if ok else "an unknown model was not refused locally"})
    return results


def _write(dest: Path, out: Dict[str, Any], secrets: List[str]) -> Optional[Path]:
    from app.http_security import redact
    text = json.dumps(out, indent=2, default=str)
    if any(s and s in text for s in secrets) or redact(text) != text:
        print("Refusing to write results: a credential appeared in the output.")
        return None
    dest.mkdir(parents=True, exist_ok=True)
    (dest / "results.json").write_text(text, encoding="utf-8")
    return dest


def main(argv=None, *, interactive: Optional[bool] = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m tools.provider_check", description=__doc__.split("\n\n")[0])
    ap.add_argument("--provider", help="provider id (see --list)")
    ap.add_argument("--model", help="model to test (default: the provider's cheapest catalog model)")
    ap.add_argument("--max-usd", type=float, default=0.05, help=f"spending ceiling (default 0.05, max {HARD_MAX_USD})")
    ap.add_argument("--mock", action="store_true", help="use the built-in mock provider instead (free)")
    ap.add_argument("--yes", action="store_true", help="confirm paid requests without asking")
    ap.add_argument("--list", action="store_true", help="list providers, their key variables and catalog models")
    ap.add_argument("--out", help="results folder (default tools/live_results/<time>_provider_<id>)")
    args = ap.parse_args(argv)
    interactive = sys.stdin.isatty() if interactive is None else interactive

    from app.gateway import config, providers
    if args.list:
        print(list_providers())
        return 0
    pid = (args.provider or "").strip().lower()
    if pid not in providers.PRESETS:
        print(f"Choose a provider with --provider: {', '.join(providers.PRESETS)} (details: --list)")
        return 2
    preset = providers.PRESETS[pid]
    os.environ["DOW_PROVIDERS"] = pid
    if args.mock:
        os.environ.pop(f"{providers.env_prefix(pid)}_BASE_URL", None)
    config.reset_settings()
    from app.gateway import metering
    providers.register_prices([pid])
    model = args.model or default_model(pid)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    dest = Path(args.out) if args.out else TOOLS_DIR / ("live_results_mock" if args.mock else "live_results") / \
        f"{stamp}_provider_{pid}"
    key = "mock" if args.mock else providers.key_for(preset)
    secrets: List[str] = [s for s in [key if not args.mock else None] if s]

    # Preflight: nothing is sent until every one passes.
    if not key:
        names = " or ".join((f"{providers.env_prefix(pid)}_API_KEY",) + preset.key_envs)
        print(f"No key for {preset.name}: set {names} in this window (tools/test_provider.ps1 asks for it). Nothing sent.")
        return 2
    if not model:
        print(f"{preset.name} has no built-in prices. Add the model to a pricing file (docs/providers.md), set "
              f"DOW_PRICING_FILE, and pass --model. Nothing sent.")
        return 2
    try:
        price = _price_line(model)
    except metering.UnpricedModel:
        print(f"{model!r} has no gateway price. Add it to DOW_PRICING_FILE with \"provider\": \"{pid}\" "
              f"(docs/providers.md). Nothing sent.")
        return 2
    if providers.routed_provider(model) != pid:
        print(f"{model!r} is priced, but belongs to provider {providers.provider_of(model)!r}, not {pid!r}. "
              f"Give its DOW_PRICING_FILE entry \"provider\": \"{pid}\". Nothing sent.")
        return 2
    if not 0 < args.max_usd <= HARD_MAX_USD:
        print(f"--max-usd must be > 0 and <= {HARD_MAX_USD}")
        return 2
    worst = metering.cost_micros(model, 200, MAX_TOKENS) * 2
    budget = metering.micros(args.max_usd)
    if worst > budget:
        print(f"Two requests on {model} can cost up to ${metering.usd(worst):.6f}; raise --max-usd. Nothing sent.")
        return 2

    from tools.live_validation import Gateway, Served
    from app.gateway.upstream import Upstream, set_provider_upstream
    mock_server = None
    base = providers.base_url_for(preset)
    if args.mock:
        from tools.mock_upstream import app as mock_app
        mock_server = Served(mock_app).__enter__()
        base = mock_server.url + "/v1"
    print(f"Provider   {preset.name} ({base})")
    print(f"Model      {model}: {price}")
    print(f"Ceiling    ${args.max_usd:.4f} (gateway budget; worst case of the 2 paid requests ${metering.usd(worst):.6f})")
    if preset.notes:
        print(f"Note       {preset.notes}")
    out: Dict[str, Any] = {"generated": datetime.now(timezone.utc).isoformat(), "provider": pid, "model": model,
                           "base_url": base, "price": price, "prices_checked": providers.PRICES_CHECKED,
                           "provenance": "MOCK_PROVIDER" if args.mock else "LIVE_PROVIDER", "ceiling_usd": args.max_usd}
    try:
        models = check_models(base, key, model)
        print(f"\n[models]    {models['detail']}")
        out["models"] = models
        if models.get("fatal"):
            print("Stopped: nothing was sent.")
            out["status"] = "refused"
            _write(dest, out, secrets)
            return 2
        if not args.mock and not args.yes:
            if not interactive or input(f"\nSend 2 paid requests to {preset.name} (at most ${args.max_usd})? "
                                        f"Type yes: ").strip() != "yes":
                print("Not confirmed; nothing was sent.")
                return 2
        from app.gateway import db
        from app.gateway.ledger import ledger
        mode = "mock" if args.mock else None
        set_provider_upstream(pid, Upstream(base, key, 120, mode=mode or ("live" if preset.billing else "unverified"),
                                            provider=pid, output_cap_param=preset.output_cap_param))
        tmp = tempfile.mkdtemp(prefix="dow-provider-")
        try:
            with Gateway(tmp) as gw:
                results = run_checks(gw.url, ledger, metering, pid, model, budget, secrets)
        finally:
            set_provider_upstream(pid, None)
            db.set_engine(None)
    finally:
        if mock_server:
            mock_server.__exit__(None, None, None)
    out["results"] = results
    spent = sum(r.get("charged_usd") or 0 for r in results)
    out["spent_usd"] = round(spent, 6)
    failed = [r["check"] for r in results if r.get("pass") is False]
    out["status"] = "failed" if failed else "passed"
    print()
    for r in results:
        mark = {True: "PASS", False: "FAIL", None: "SKIP"}[r.get("pass")]
        extra = ""
        if r.get("charged_usd") is not None and r["check"] in ("basic", "streaming"):
            extra = f"  charged ${r['charged_usd']:.6f} ({r.get('input_tokens')} in / {r.get('output_tokens')} out, " \
                    f"from {r.get('usage_source')})"
        print(f"[{r['check']:<9}] {mark}{extra}")
        if r.get("why_not"):
            print(f"             {r['why_not']}")
    print(f"\nSpent about ${spent:.6f}. {'All checks passed.' if not failed else 'Failed: ' + ', '.join(failed)}")
    written = _write(dest, out, secrets)
    if not written:
        return 3
    print(f"Results: {written / 'results.json'}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
