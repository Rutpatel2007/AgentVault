"""Gemini live validation harness. PAID: a live run spends real money (at most the configured ceiling).

    cd backend && python -m tools.live_validation                 # live: preflight, plan, confirmation, run
    cd backend && python -m tools.live_validation --dry-run       # preflight and plan only; no network at all
    cd backend && python -m tools.live_validation --mock          # free: the same harness against the mock provider

It never runs by itself: not in tests, not in CI. Steps, in order:

 1. Key check. GEMINI_API_KEY (or GEMINI_API_KEY_FILE, or DOW_UPSTREAM_API_KEY) must be set. Without a key the
    harness writes a "live validation pending" report and stops; nothing is sent anywhere. The key is never
    printed or written.
 2. Model check. The model (--model, else GEMINI_MODEL, else gemini-2.5-flash-lite) must have a gateway price, and
    the provider's GET /models (free, no tokens) must accept the key and list the model.
 3. Ceiling check. DOW_LIVE_MAX_USD (default $0.05, hard maximum $1). Gemini offers no hard per-request spending
    cap, and the OpenAI-compatible endpoint is not documented to bound hidden reasoning with max_tokens. So the
    harness assumes each request in flight could be billed up to the model's maximum thinking budget beyond its
    reservation (the RESIDUAL EXPOSURE), and gives the gateway a budget of ceiling - residual x requests in flight.
    The gateway reserves each request's worst case against that budget before sending it, and the harness stops
    at the first request billed above its reservation. Total spend therefore stays under the ceiling unless the
    provider bills beyond its own documented maximum thinking budget. If the ceiling cannot cover the residual
    exposure for the chosen model, the harness refuses to run.
 4. Plan. Every request it will send, its worst-case cost, the totals, the residual exposure, the output folder.
 5. Confirmation. Interactive: type "yes" to send paid requests, then "I accept" for the residual exposure.
    Non-interactive: --yes --accept-residual-exposure (DOW_LIVE_VALIDATION=1 is accepted in place of --yes).
 6. Requests. Safe scenarios by default; --reasoning and --stress add the higher-risk ones. Every request goes
    over real HTTP through a gateway started by the harness on 127.0.0.1, with its own throwaway SQLite ledger.
 7-10. Capture redacted provider metadata (response id, served model, usage, status; never prompts, completions
    or credentials), the gateway lifecycle events, the ledger records, and reconcile: pricing re-computation,
    provider usage vs settled usage, the ledger reconciliation report.
 11. Report: report.md and results.json.
 12. Evidence package: evidence.zip (the same format as `cli evidence-export`), verified after writing.

Output: tools/live_results/<UTC time>_live/ (gitignored, never commit it) or --out. --mock output is labelled
MOCK_PROVIDER and goes to tools/live_results_mock/: it tests the harness, it is not live evidence.

Exit codes: 0 completed (see the report for pass/fail per check), 1 a check failed, 2 refused before sending
anything (no key, bad model, ceiling, no confirmation), 3 a credential appeared in the output (nothing written).
"""
import argparse
import math
import json
import os
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

TOOLS_DIR = Path(__file__).resolve().parent
DEFAULT_MODEL = "gemini-2.5-flash-lite"
GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai"
HARD_MAX_USD = 1.0
MAX_PROVIDER_REQUESTS = 20  # across every scenario, opt-in ones included
# Largest thinking budget Google documents per model family (tokens). Unknown models get the 2.5/3.x maximum
# output length, so the residual exposure is never understated.
MAX_THINKING_TOKENS = {"gemini-2.5-flash-lite": 24576, "gemini-2.5-flash": 24576, "gemini-2.5-pro": 32768}
UNKNOWN_MODEL_MAX_TOKENS = 65536
CAN_DISABLE_THINKING = ("gemini-2.5-flash-lite", "gemini-2.5-flash")
THINK_PROMPT = ("A farmer has 17 sheep. All but 9 run away. Then he buys twice as many as remain and sells a third "
                "of the flock. How many sheep does he have? Think carefully, then answer with just the number.")
STRESS_CONCURRENCY = 4
PROVENANCE = {"live": "LIVE_PROVIDER", "mock": "MOCK_PROVIDER"}
RECORD_FIELDS = ("id", "status", "decision", "model", "provider_model", "provider_response_id", "execution_mode",
                 "stream", "run_id", "agent_id", "est_input_tokens", "max_output_tokens", "reserved_micros",
                 "input_tokens", "output_tokens", "actual_micros", "overage_micros", "usage_source", "uncertainty",
                 "provider_usage", "upstream_status", "intervention", "created_at", "completed_at")


# ----------------------------------------------------------------------------------------------- plan
@dataclass
class Req:
    body: Dict[str, Any]
    headers: Dict[str, str] = field(default_factory=dict)
    mock_marker: str = ""  # appended to the prompt on the mock provider only


@dataclass
class Scenario:
    name: str
    tier: str  # safe | reasoning | stress
    title: str
    checks: str
    requests: List[Req]
    reaches_provider: bool = True
    concurrent: int = 1


def _effort(model: str) -> Optional[str]:
    return "none" if model in CAN_DISABLE_THINKING else None


def _msg(text: str) -> List[Dict[str, str]]:
    return [{"role": "user", "content": text}]


def build_scenarios(model: str) -> List[Scenario]:
    e = _effort(model)

    def b(text, max_tokens, **kw):
        body = {"model": model, "messages": _msg(text), "max_tokens": max_tokens, **kw}
        if e and "reasoning_effort" not in kw:
            body["reasoning_effort"] = e
        return {k: v for k, v in body.items() if v is not None}

    return [
        Scenario("basic_request", "safe", "Basic request",
                 "200; provider usage extracted; settled from provider usage at <= the reservation; response id and "
                 "served model recorded and equal to the provider's; pricing re-computes exactly",
                 [Req(b("Reply with the single word: ok", 16), mock_marker=" [mock:tokens=2]")]),
        Scenario("multiple_requests", "safe", "Multiple requests in one run",
                 "three sequential requests in one run, each settled from provider usage; the run budget equals the "
                 "sum of the three charges (run roll-up matches the request log)",
                 [Req(b(f"Reply with the number {i} only", 8), {"X-DoW-Run": "lv-multi", "X-DoW-Agent": "validator"},
                      " [mock:tokens=1]") for i in (1, 2, 3)]),
        Scenario("streaming", "safe", "Streaming",
                 "the stream ends normally; the gateway's include_usage injection yields provider usage on the final "
                 "chunk and the request settles from it",
                 [Req(b("Count from 1 to 5, separated by spaces.", 32, stream=True), mock_marker=" [mock:tokens=10]")]),
        Scenario("provider_error", "safe", "Provider error",
                 "an out-of-range temperature (5) is forwarded; the provider's 4xx is relayed to the client and the "
                 "reservation is released ($0 charged). If the provider accepts it, the error path is reported as not "
                 "observed",
                 [Req(b("Reply with: ok", 8, temperature=5))]),
        Scenario("timeout", "safe", "Timeout",
                 "the gateway's provider read timeout is set to 0.05 s for one request: 502 upstream timeout, and the "
                 "request is charged its full reservation because the provider may still bill it (outcome unknown)",
                 [Req(b("Reply with: ok", 16), mock_marker=" [mock:delay=1]")]),
        Scenario("client_disconnect", "safe", "Client disconnect mid-stream",
                 "the client closes the stream after the first chunk; the gateway closes the provider connection and "
                 "keeps the reservation unless provider usage arrived (the provider's bill cannot be observed)",
                 [Req(b("Write the numbers from 1 to 40 in words, one per line.", 64, stream=True),
                      mock_marker=" [mock:tokens=64] [mock:delay=0.05]")]),
        Scenario("local_refusal", "safe", "Unpriced tool refused locally",
                 "a provider search tool is refused by the gateway (400 unpriced_tool) and never reaches the provider",
                 [Req({"model": model, "messages": _msg("hi"), "tools": [{"type": "google_search"}]})],
                 reaches_provider=False),
        Scenario("reasoning_max_tokens", "reasoning", "max_tokens and hidden reasoning",
                 "whether max_tokens=64 bounds hidden reasoning on the OpenAI-compatible endpoint (no reasoning_effort)",
                 [Req({"model": model, "messages": _msg(THINK_PROMPT), "max_tokens": 64},
                      mock_marker=" [mock:tokens=5] [mock:thinking=300]")]),
        Scenario("reasoning_effort_low", "reasoning", "reasoning_effort=low",
                 "whether reasoning_effort=low holds hidden reasoning within the documented 1,024 tokens",
                 [Req({"model": model, "messages": _msg(THINK_PROMPT), "max_tokens": 64, "reasoning_effort": "low"},
                      mock_marker=" [mock:tokens=5] [mock:thinking=3000]")]),
        Scenario("reasoning_effort_none", "reasoning", "reasoning_effort=none",
                 "whether reasoning_effort=none switches hidden reasoning off on this model",
                 [Req({"model": model, "messages": _msg(THINK_PROMPT), "max_tokens": 64, "reasoning_effort": "none"},
                      mock_marker=" [mock:tokens=5] [mock:thinking=300]")]),
        Scenario("concurrent_reservations", "stress", "Concurrent requests against a tight run budget",
                 f"{STRESS_CONCURRENCY} concurrent requests in one run whose budget fits two worst cases: the "
                 "reservation lets at most two through, the others are refused before the provider, and the run "
                 "never spends above its budget",
                 [Req(b("Reply with: ok", 16), {"X-DoW-Run": "lv-stress"}, " [mock:tokens=2] [mock:delay=0.2]")
                  for _ in range(STRESS_CONCURRENCY)], concurrent=STRESS_CONCURRENCY),
    ]


def selected(scenarios: List[Scenario], reasoning: bool, stress: bool) -> List[Scenario]:
    return [s for s in scenarios if s.tier == "safe" or (s.tier == "reasoning" and reasoning)
            or (s.tier == "stress" and stress)]


# ----------------------------------------------------------------------------------------------- money
def worst_case_micros(body: Dict[str, Any]) -> int:
    """The gateway's reservation for this body: estimated input + capped output + reserved reasoning."""
    from app.gateway import metering
    from app.gateway.firewall import GEMINI_25_THINKING_BUDGET
    reasoning = GEMINI_25_THINKING_BUDGET.get(body.get("reasoning_effort") or "", 0)
    return metering.cost_micros(body["model"], metering.estimate_input_tokens(body) + 16,
                                int(body.get("max_tokens") or 0) + reasoning)


def residual_micros(model: str) -> int:
    """What one request could be billed beyond its reservation if the provider ignores max_tokens and
    reasoning_effort for hidden reasoning, up to the model's documented maximum thinking budget."""
    from app.gateway import metering
    return metering.cost_micros(model, 0, MAX_THINKING_TOKENS.get(model, UNKNOWN_MODEL_MAX_TOKENS))


# ----------------------------------------------------------------------------------------------- preflight
def _key() -> Optional[str]:
    from app.gateway.config import _secret
    return _secret("DOW_UPSTREAM_API_KEY") or _secret("GEMINI_API_KEY")


def provider_error(body: Any) -> Dict[str, Any]:
    """error_code and error_status from an error body. Gemini's OpenAI-compatible layer wraps its error in a list
    ([{"error": {...}}]), which the gateway relays unchanged. The message is never recorded: it can echo request data."""
    if isinstance(body, list):
        body = body[0] if body else {}
    err = body.get("error") if isinstance(body, dict) else None
    if not isinstance(err, dict):
        return {"error_code": None, "error_status": None}
    return {"error_code": err.get("code"), "error_status": err.get("status")}


def check_models(base_url: str, key: str, model: str, transport=None) -> Dict[str, Any]:
    """GET {base}/models: free (no tokens). Confirms the key is accepted and the model is served."""
    import httpx
    try:
        with httpx.Client(timeout=20, transport=transport) as c:
            r = c.get(f"{base_url}/models", headers={"Authorization": f"Bearer {key}"})
    except httpx.HTTPError as exc:
        return {"ok": False, "fatal": False, "detail": f"could not reach the provider: {exc.__class__.__name__}"}
    if r.status_code in (401, 403) or (r.status_code == 400 and "key" in r.text.lower()):
        return {"ok": False, "fatal": True, "status": r.status_code, "detail": "the provider rejected the API key"}
    if r.status_code != 200:
        return {"ok": False, "fatal": False, "status": r.status_code, "detail": "GET /models did not succeed"}
    ids = {str(m.get("id", "")).removeprefix("models/") for m in (r.json().get("data") or [])}
    if model not in ids:
        return {"ok": False, "fatal": True, "status": 200, "detail": f"the provider does not list model {model!r}",
                "models_listed": len(ids)}
    return {"ok": True, "status": 200, "detail": f"key accepted; {model} listed", "models_listed": len(ids)}


def plan_text(model, provenance, ceiling, budget, residual, in_flight, scen, out_dir) -> str:
    from app.gateway import metering
    lines = [f"Gemini live validation plan ({provenance})", "",
             f"  model                 {model}",
             f"  spending ceiling      ${ceiling:.4f}   (DOW_LIVE_MAX_USD)",
             f"  residual exposure     ${metering.usd(residual):.6f} per request in flight "
             f"({MAX_THINKING_TOKENS.get(model, UNKNOWN_MODEL_MAX_TOKENS):,} hidden reasoning tokens), "
             f"x{in_flight} in flight",
             f"  gateway budget        ${metering.usd(budget):.6f}   (ceiling - residual exposure; enforced before "
             f"every request)", "", "  scenario                     tier       requests  worst case"]
    total = 0
    for s in scen:
        w = sum(worst_case_micros(r.body) for r in s.requests) if s.reaches_provider else 0
        total += w
        lines.append(f"  {s.name:<28} {s.tier:<10} {len(s.requests):>8}  ${metering.usd(w):.6f}")
        lines.append(f"      checks: {s.checks}")
    lines += [f"  {'total':<28} {'':<10} {sum(len(s.requests) for s in scen):>8}  ${metering.usd(total):.6f}", "",
              f"  results               {out_dir}",
              "  Not run (opt-in):     " + (", ".join(sorted({s.tier for s in build_scenarios(model)} -
                                                          {s.tier for s in scen})) or "none")]
    return "\n".join(lines)


def confirm(args, provenance: str, residual: int, interactive: bool) -> Optional[str]:
    """None when confirmed, else why not."""
    from app.gateway import metering
    if provenance != "LIVE_PROVIDER":
        return None
    yes = args.yes or os.getenv("DOW_LIVE_VALIDATION") == "1"
    if not yes and interactive:
        yes = input("\nSend these PAID requests to the provider? Type yes: ").strip() == "yes"
    if not yes:
        return "no confirmation for paid requests (type yes, or pass --yes)"
    accept = args.accept_residual_exposure
    if not accept and interactive:
        print(f"\nResidual exposure: Gemini has no hard per-request spending cap. If it bills hidden reasoning that "
              f"max_tokens/reasoning_effort did not bound, one request can cost up to "
              f"${metering.usd(residual):.6f} more than its reservation. The harness budgets for this and stops at "
              f"the first overage.")
        accept = input("Type I accept to continue: ").strip() == "I accept"
    if not accept:
        return "residual exposure not accepted (type I accept, or pass --accept-residual-exposure)"
    return None


# ----------------------------------------------------------------------------------------------- gateway
class Served:
    """An ASGI app served by uvicorn on 127.0.0.1 (ephemeral port) in a background thread of this process."""

    def __init__(self, app):
        import uvicorn
        self.server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, lifespan="off",
                                                    log_level="warning", access_log=False))
        self.thread = threading.Thread(target=self.server.run, daemon=True)

    def __enter__(self):
        self.thread.start()
        for _ in range(200):
            if self.server.started:
                break
            time.sleep(0.05)
        port = self.server.servers[0].sockets[0].getsockname()[1]
        self.url = f"http://127.0.0.1:{port}"
        return self

    def __exit__(self, *exc):
        self.server.should_exit = True
        self.thread.join(timeout=10)


def Gateway(tmp: str) -> Served:
    """The real gateway app with a throwaway SQLite ledger in `tmp`."""
    from app.gateway import db
    engine = db.make_engine(f"sqlite:///{tmp}/live.db")
    db.migrate(engine)
    db.set_engine(engine)
    from app.main import create_app
    return Served(create_app())


# ----------------------------------------------------------------------------------------------- run
def _wait_closed(ledger, rid: str, timeout_s: float = 15) -> Optional[Dict[str, Any]]:
    """Waits until the gateway has settled the request (it does so after the client went away)."""
    rec = None
    for _ in range(int(timeout_s / 0.1)):
        rec = ledger.get_request(rid)
        if rec and rec["status"] != "in_flight":
            return rec
        time.sleep(0.1)
    return rec


def run_scenarios(gw: Gateway, key: str, scen: List[Scenario], mock: bool, upstream_factory: Callable,
                  ledger, metering) -> List[Dict[str, Any]]:
    import httpx
    from app.gateway.upstream import set_upstream
    results: List[Dict[str, Any]] = []
    sent = [0]
    stop = [None]
    H = {"Authorization": f"Bearer {key}"}

    def prepare(r: Req) -> Dict[str, Any]:
        body = json.loads(json.dumps(r.body))
        if mock and r.mock_marker:
            body["messages"][-1]["content"] += r.mock_marker
        return body

    def send(c: httpx.Client, r: Req, stream=False, close_after_first=False) -> Dict[str, Any]:
        body = prepare(r)
        sent[0] += 1
        out: Dict[str, Any] = {}
        try:
            if stream:
                with c.stream("POST", "/v1/chat/completions", json=body, headers={**H, **r.headers}) as resp:
                    out["status"] = resp.status_code
                    out["request_id"] = resp.headers.get("X-DoW-Request-Id")
                    out["action"] = resp.headers.get("X-DoW-Action")
                    chunks, ids, error_event = 0, set(), None
                    for line in resp.iter_lines():
                        if not line.startswith("data: ") or line == "data: [DONE]":
                            continue
                        d = json.loads(line[6:])
                        if "error" in d:
                            error_event = d["error"].get("code")
                            continue
                        chunks += 1
                        if d.get("id"):
                            ids.add(d["id"])
                        if close_after_first:
                            break
                    out.update(chunks=chunks, response_ids=sorted(ids), stream_error=error_event)
            else:
                resp = c.post("/v1/chat/completions", json=body, headers={**H, **r.headers})
                out["status"] = resp.status_code
                out["request_id"] = resp.headers.get("X-DoW-Request-Id")
                out["action"] = resp.headers.get("X-DoW-Action")
                j = resp.json() if resp.headers.get("content-type", "").startswith("application/json") else {}
                if resp.status_code != 200:
                    out.update(provider_error(j))
                    j = {}
                if resp.status_code == 200:
                    out["response_id"] = j.get("id")
                    out["response_model"] = j.get("model")
                    out["usage"] = j.get("usage")
                    out["content_chars"] = len(((j.get("choices") or [{}])[0].get("message") or {}).get("content") or "")
        except httpx.HTTPError as exc:  # never record the exception text: it can carry request data
            out["client_error"] = exc.__class__.__name__
        rid = out.get("request_id")
        rec = _wait_closed(ledger, rid) if rid else None
        out["record"] = rec
        if rec and rec.get("overage_micros"):
            stop[0] = f"request {rid} was billed ${metering.usd(rec['overage_micros']):.6f} above its reservation"
        return out

    with httpx.Client(base_url=gw.url, timeout=60) as c:
        for s in scen:
            if stop[0]:
                results.append({"scenario": s.name, "tier": s.tier, "skipped": f"stopped: {stop[0]}"})
                continue
            if s.reaches_provider and sent[0] + len(s.requests) > MAX_PROVIDER_REQUESTS:
                results.append({"scenario": s.name, "tier": s.tier, "skipped": "request cap reached"})
                continue
            res = {"scenario": s.name, "tier": s.tier, "title": s.title, "checks": s.checks}
            try:
                res.update(SCENARIO_RUNNERS[s.name](s, c, send, ledger, metering, upstream_factory, set_upstream))
            except Exception as exc:  # noqa: BLE001
                res.update({"pass": False, "error": exc.__class__.__name__})
            results.append(res)
    return results


def _rec(o):
    return o.get("record") or {}


def _usd(metering, micros):
    return None if micros is None else metering.usd(micros)


def _run_basic(s, c, send, ledger, metering, *_):
    o = send(c, s.requests[0])
    r = _rec(o)
    recomputed = (metering.cost_micros(r["model"], r["input_tokens"], r["output_tokens"])
                  if r.get("usage_source") == "provider" else None)
    ok = (o.get("status") == 200 and r.get("usage_source") == "provider" and not r.get("overage_micros")
          and r.get("actual_micros") is not None and r["actual_micros"] <= r["reserved_micros"]
          and bool(r.get("provider_response_id")) and r.get("provider_response_id") == o.get("response_id")
          and recomputed == r.get("actual_micros"))
    return {"pass": ok, "requests": [o], "observed": {
        "http_status": o.get("status"), "provider_error_status": o.get("error_status"),
        "usage_in_response": o.get("usage"), "usage_source": r.get("usage_source"),
        "reserved_usd": _usd(metering, r.get("reserved_micros")), "charged_usd": _usd(metering, r.get("actual_micros")),
        "provider_response_id_matches": r.get("provider_response_id") == o.get("response_id"),
        "served_model": r.get("provider_model"), "pricing_recomputed_matches": recomputed == r.get("actual_micros")}}


def _run_multiple(s, c, send, ledger, metering, *_):
    outs = [send(c, r) for r in s.requests]
    recs = [_rec(o) for o in outs]
    pid = recs[0].get("project_id") if recs and recs[0] else None
    tree = ledger.run_tree(pid, "lv-multi") if pid else None
    total = sum(r.get("actual_micros") or 0 for r in recs)
    ok = (all(o.get("status") == 200 for o in outs) and all(r.get("usage_source") == "provider" for r in recs)
          and bool(tree) and tree["budget_matches_request_log"] and tree["subtree_spent_micros"] == total)
    return {"pass": ok, "requests": outs, "observed": {
        "statuses": [o.get("status") for o in outs], "charges_usd": [_usd(metering, r.get("actual_micros")) for r in recs],
        "run_spent_usd": _usd(metering, tree and tree["subtree_spent_micros"]),
        "run_budget_matches_request_log": bool(tree and tree["budget_matches_request_log"])}}


def _run_streaming(s, c, send, ledger, metering, *_):
    o = send(c, s.requests[0], stream=True)
    r = _rec(o)
    ok = (o.get("status") == 200 and r.get("status") == "completed" and r.get("usage_source") == "provider"
          and o.get("chunks", 0) > 0 and not o.get("stream_error") and bool(r.get("provider_response_id")))
    return {"pass": ok, "requests": [o], "observed": {
        "chunks": o.get("chunks"), "stream_error": o.get("stream_error"), "request_status": r.get("status"),
        "usage_source": r.get("usage_source"), "provider_usage": r.get("provider_usage"),
        "response_id_recorded": bool(r.get("provider_response_id")),
        "response_id_matches_stream": r.get("provider_response_id") in (o.get("response_ids") or [])}}


def _run_provider_error(s, c, send, ledger, metering, *_):
    o = send(c, s.requests[0])
    r = _rec(o)
    status = o.get("status")
    if status == 200:
        return {"pass": None, "requests": [o], "observed": {
            "http_status": 200, "note": "the provider accepted temperature=5; the provider-error path was not observed",
            "charged_usd": _usd(metering, r.get("actual_micros"))}}
    ok = status is not None and 400 <= status < 500 and (r.get("actual_micros") or 0) == 0 \
        and r.get("upstream_status") == status
    return {"pass": ok, "requests": [o], "observed": {
        "http_status": status, "error_code": o.get("error_code"), "upstream_status": r.get("upstream_status"),
        "request_status": r.get("status"), "charged_usd": _usd(metering, r.get("actual_micros") or 0)}}


def _run_timeout(s, c, send, ledger, metering, upstream_factory, set_upstream):
    set_upstream(upstream_factory(0.05))
    try:
        o = send(c, s.requests[0])
    finally:
        set_upstream(upstream_factory(None))
    r = _rec(o)
    ok = o.get("status") == 502 and (r.get("actual_micros") or 0) >= (r.get("reserved_micros") or 1) \
        and bool(r.get("uncertainty"))
    return {"pass": ok, "requests": [o], "observed": {
        "http_status": o.get("status"), "error_code": o.get("error_code"), "request_status": r.get("status"),
        "reserved_usd": _usd(metering, r.get("reserved_micros")), "charged_usd": _usd(metering, r.get("actual_micros")),
        "uncertainty": (r.get("uncertainty") or {}).get("reason")}}


def _run_disconnect(s, c, send, ledger, metering, *_):
    o = send(c, s.requests[0], stream=True, close_after_first=True)
    r = _rec(o)
    ok = r.get("status") in ("client_closed", "completed") and (
        r.get("usage_source") == "provider" or (r.get("actual_micros") or 0) >= (r.get("reserved_micros") or 1))
    return {"pass": ok, "requests": [o], "observed": {
        "request_status": r.get("status"), "usage_source": r.get("usage_source"),
        "reserved_usd": _usd(metering, r.get("reserved_micros")), "charged_usd": _usd(metering, r.get("actual_micros")),
        "uncertainty": (r.get("uncertainty") or {}).get("reason")}}


def _run_local_refusal(s, c, send, ledger, metering, *_):
    o = send(c, s.requests[0])
    r = _rec(o)
    trace = [e["stage"] for e in ledger.list_request_events(o["request_id"])] if o.get("request_id") else []
    ok = o.get("status") == 400 and o.get("error_code") == "unpriced_tool" and "PROVIDER_FORWARDED" not in trace
    return {"pass": ok, "requests": [o], "observed": {
        "http_status": o.get("status"), "error_code": o.get("error_code"), "provider_forwarded": "PROVIDER_FORWARDED" in trace,
        "charged_usd": _usd(metering, r.get("actual_micros") or 0)}}


def _hidden(rec) -> Optional[int]:
    pu = (rec or {}).get("provider_usage") or {}
    v = pu.get("hidden_tokens", pu.get("reasoning_tokens"))
    return None if v is None else int(v)


def _reasoning(bound):
    def run(s, c, send, ledger, metering, *_):
        o = send(c, s.requests[0])
        r = _rec(o)
        hidden = _hidden(r)
        return {"pass": None if hidden is None else hidden <= bound, "requests": [o], "observed": {
            "http_status": o.get("status"), "hidden_reasoning_tokens": hidden, "bound_tested": bound,
            "provider_usage": r.get("provider_usage"), "reserved_usd": _usd(metering, r.get("reserved_micros")),
            "overage_usd": _usd(metering, r.get("overage_micros") or 0)}}
    return run


def _run_stress(s, c, send, ledger, metering, *_):
    from concurrent.futures import ThreadPoolExecutor
    pid = None
    one = worst_case_micros(s.requests[0].body)
    # the run's budget fits two worst cases: created by the first reservation's scope with this limit
    outs = []
    import httpx
    with ThreadPoolExecutor(max_workers=s.concurrent) as pool:
        def go(r):
            with httpx.Client(base_url=str(c.base_url), timeout=60) as cc:
                return send(cc, r)
        outs = list(pool.map(go, s.requests))
    recs = [_rec(o) for o in outs]
    pid = next((r.get("project_id") for r in recs if r), None)
    row = ledger.run_row(pid, "lv-stress") if pid else None
    allowed = [o for o in outs if o.get("status") == 200]
    refused = [o for o in outs if o.get("status") in (402, 429)]
    ok = bool(row) and row["spent_micros"] <= (row["limit_micros"] or 0) and len(allowed) <= 2 and \
        len(allowed) + len(refused) == len(outs) and all(not (_rec(o).get("provider_response_id")) for o in refused)
    return {"pass": ok, "requests": outs, "observed": {
        "statuses": [o.get("status") for o in outs], "worst_case_per_request_usd": metering.usd(one),
        "run_limit_usd": _usd(metering, row and row["limit_micros"]), "run_spent_usd": _usd(metering, row and row["spent_micros"])}}


SCENARIO_RUNNERS = {"basic_request": _run_basic, "multiple_requests": _run_multiple, "streaming": _run_streaming,
                    "provider_error": _run_provider_error, "timeout": _run_timeout, "client_disconnect": _run_disconnect,
                    "local_refusal": _run_local_refusal, "reasoning_max_tokens": _reasoning(64),
                    "reasoning_effort_low": _reasoning(1024), "reasoning_effort_none": _reasoning(0),
                    "concurrent_reservations": _run_stress}


# ----------------------------------------------------------------------------------------------- report
def report_md(out: Dict[str, Any]) -> str:
    L = ["# Gemini live validation report", "",
         f"- Generated: {out['generated']}", f"- Provenance: **{out['provenance']}**"
         + (f" (target: {out['target']})" if out.get("target") else ""), f"- Status: **{out['status']}**",
         f"- Model: `{out.get('model')}`", f"- Gateway: {out.get('gateway', {}).get('version')} "
         f"(commit {out.get('gateway', {}).get('commit')})"]
    if out["provenance"] == "NONE":
        L += ["", "> **No live validation was performed.** " + out["note"]]
    elif out["provenance"] != "LIVE_PROVIDER":
        L += ["", "> **Not live evidence.** " + out["note"]]
    L += ["", "## Preflight", ""] + [f"- {k}: {v}" for k, v in out["preflight"].items()]
    if out.get("plan"):
        L += ["", "## Plan", "", "```", out["plan"], "```"]
    if out.get("results"):
        L += ["", "## Results", "", "| Scenario | Tier | Result | Observed |", "|---|---|---|---|"]
        for r in out["results"]:
            res = r.get("skipped") and f"skipped ({r['skipped']})" or {True: "pass", False: "FAIL", None: "not observed"}[r.get("pass")]
            obs = json.dumps(r.get("observed") or {"error": r.get("error")}, default=str).replace("|", "/")
            L.append(f"| {r['scenario']} | {r['tier']} | {res} | `{obs}` |")
        L += ["", "## Spend", "", f"- Ceiling: ${out['ceiling_usd']:.4f}; gateway budget ${out['gateway_budget_usd']:.6f}",
              f"- Spent (ledger): ${out['spent_usd']:.6f} over {out['provider_requests_sent']} requests",
              f"- Spend above reservations: ${out['overage_usd']:.6f}"]
        rc = out["reconciliation"]
        L += ["", "## Reconciliation", "", f"- Ledger consistent: {rc['consistent']}",
              f"- Pricing re-computation: {sum(p['match'] for p in out['pricing_checks'])}/{len(out['pricing_checks'])} match",
              f"- Provider usage vs settled usage: {sum(u['match'] for u in out['usage_checks'])}/{len(out['usage_checks'])} match",
              f"- Uncertain charges: {len(out['uncertain_charges'])}",
              "", "## Evidence", "", "- `results.json`: records, traces, provider metadata (no prompts, completions or credentials)",
              f"- `evidence.zip`: manifest SHA-256 `{out.get('evidence', {}).get('manifest_sha256')}`, verified: "
              f"{out.get('evidence', {}).get('verified')}"]
    L += ["", "## Limits of this run", ""] + [f"- {u}" for u in out["limits"]]
    return "\n".join(L) + "\n"


LIMITS = ["One sample per check: a pass shows the behaviour occurred once, not that it always holds.",
          "Charges are re-computed from the gateway's price table, not compared with the provider's bill. Match "
          "provider_response_id against the provider's billing export to close that gap.",
          "Hidden reasoning is read from completion_tokens_details.reasoning_tokens when present, else total_tokens - "
          "prompt_tokens - completion_tokens (Gemini's OpenAI-compatible layer)."]


def write_outputs(dest: Path, out: Dict[str, Any], secrets: List[str], package: Optional[bytes] = None) -> Optional[Path]:
    from app.http_security import redact
    text = json.dumps(out, indent=2, default=str)
    md = report_md(out)
    if any(s and (s in text or s in md) for s in secrets) or redact(text) != text:
        print("Refusing to write results: a credential appeared in the output.")
        return None
    dest.mkdir(parents=True, exist_ok=True)
    (dest / "results.json").write_text(text)
    (dest / "report.md").write_text(md)
    if package is not None:
        (dest / "evidence.zip").write_bytes(package)
    return dest


# ----------------------------------------------------------------------------------------------- main
def main(argv=None, *, interactive: Optional[bool] = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m tools.live_validation", description=__doc__.split("\n\n")[0])
    ap.add_argument("--model", default=os.getenv("GEMINI_MODEL") or DEFAULT_MODEL)
    ap.add_argument("--mock", action="store_true", help="run against the built-in mock provider (free; tests the harness)")
    ap.add_argument("--dry-run", action="store_true", help="preflight and plan only; no network, no requests")
    ap.add_argument("--reasoning", action="store_true", help="also run the reasoning scenarios (higher risk)")
    ap.add_argument("--stress", action="store_true", help="also run the concurrency scenario (higher risk)")
    ap.add_argument("--yes", action="store_true", help="confirm paid requests (non-interactive)")
    ap.add_argument("--accept-residual-exposure", action="store_true", help="accept the residual exposure (non-interactive)")
    ap.add_argument("--max-usd", type=float, help="spending ceiling (default DOW_LIVE_MAX_USD or 0.05)")
    ap.add_argument("--out", help="output folder (default tools/live_results/<time>_live, gitignored; in Docker use "
                                  "a writable path such as /tmp/lv)")
    args = ap.parse_args(argv)
    interactive = sys.stdin.isatty() if interactive is None else interactive

    os.environ.setdefault("DOW_UPSTREAM_BASE_URL", GEMINI_BASE_URL)
    from app.gateway import config, metering
    from app.gateway.evidence import gateway_identity
    config.reset_settings()
    now = datetime.now(timezone.utc)
    stamp = now.strftime("%Y%m%dT%H%M%SZ")
    key = None if args.mock else _key()
    base_url = config.get_settings().upstream_base_url
    provenance = "MOCK_PROVIDER" if args.mock else PROVENANCE.get(config.get_settings().execution_mode, "UNVERIFIED")
    secrets = [s for s in (key, os.getenv("GEMINI_API_KEY"), os.getenv("DOW_UPSTREAM_API_KEY")) if s]
    pre: Dict[str, Any] = {}
    out: Dict[str, Any] = {"generated": now.isoformat(), "provenance": provenance, "model": args.model,
                           "gateway": gateway_identity(), "preflight": pre, "limits": LIMITS,
                           "note": ("Live provider results." if provenance == "LIVE_PROVIDER" else
                                    "This run used the mock provider; it tests the harness, not Gemini.")}

    def finish(status: str, code: int, dest: Optional[Path] = None) -> int:
        out["status"] = status
        out["target"], out["provenance"] = out["provenance"], "NONE"  # nothing was sent to any provider
        out["note"] = out["note"] if status == "pending" else f"No request was sent ({status})."
        if dest is None:
            dest = Path(args.out) if args.out else (TOOLS_DIR / "live_results" / f"{stamp}_{status}")
        written = write_outputs(dest, out, secrets)
        if written:
            print(f"\n{status}: report written to {written / 'report.md'}")
        return code if written else 3

    # 1. key
    if args.mock:
        pre["key"] = "not needed (mock provider)"
    elif not key:
        pre["key"] = "MISSING: set GEMINI_API_KEY (Project settings or .env); nothing was sent"
        out["note"] = "Live validation is PENDING: no Gemini API key is configured. No request was sent."
        print("Live validation pending: no GEMINI_API_KEY / DOW_UPSTREAM_API_KEY configured. Nothing was sent.")
        return finish("pending", 2)
    else:
        pre["key"] = "configured (value never shown)"
    if provenance == "UNVERIFIED":
        pre["upstream"] = f"REFUSED: {base_url} is not a known live provider host"
        print(pre["upstream"])
        return finish("refused", 2)
    # 2. model
    try:
        metering.model_prices(args.model)
        pre["model_priced"] = f"{args.model}: {metering.model_prices(args.model)} per 1M tokens " \
                              f"(price table {metering.pricing_version()}, checked {metering.PRICE_SOURCE_DATE})"
    except metering.UnpricedModel:
        pre["model_priced"] = f"REFUSED: {args.model} has no gateway price"
        print(pre["model_priced"])
        return finish("refused", 2)
    # 3. ceiling and residual exposure
    ceiling = args.max_usd if args.max_usd is not None else float(os.getenv("DOW_LIVE_MAX_USD") or 0.05)
    if not 0 < ceiling <= HARD_MAX_USD:
        pre["ceiling"] = f"REFUSED: the ceiling must be > 0 and <= ${HARD_MAX_USD} (got {ceiling})"
        print(pre["ceiling"])
        return finish("refused", 2)
    scen = selected(build_scenarios(args.model), args.reasoning, args.stress)
    in_flight = max(s.concurrent for s in scen)
    residual = residual_micros(args.model)
    budget = metering.micros(ceiling) - residual * in_flight
    worst = sum(worst_case_micros(r.body) for s in scen if s.reaches_provider for r in s.requests)
    pre["ceiling"] = f"${ceiling:.4f}"
    pre["residual_exposure"] = f"${metering.usd(residual):.6f} per request in flight (x{in_flight})"
    pre["gateway_budget"] = f"${metering.usd(max(budget, 0)):.6f}"
    pre["planned_worst_case"] = f"${metering.usd(worst):.6f}"
    out.update(ceiling_usd=ceiling, gateway_budget_usd=metering.usd(max(budget, 0)))
    if budget <= 0 or worst > budget:
        pre["ceiling_check"] = ("REFUSED: the ceiling cannot cover the residual exposure plus the planned requests for "
                                f"{args.model}. It needs at least "
                                f"${math.ceil(metering.usd(residual * in_flight + worst) * 100) / 100:.2f} "
                                f"(--max-usd or DOW_LIVE_MAX_USD), or use {DEFAULT_MODEL}.")
        print(pre["ceiling_check"])
        return finish("refused", 2)
    pre["ceiling_check"] = "ok: planned worst case + residual exposure fit the ceiling"
    dest = (Path(args.out) if args.out else TOOLS_DIR / "live_results" / f"{stamp}_live"
            if provenance == "LIVE_PROVIDER" else TOOLS_DIR / "live_results_mock" / f"{stamp}_mock")
    # 4. plan
    plan = plan_text(args.model, provenance, ceiling, budget, residual, in_flight, scen, dest)
    out["plan"] = plan
    print(plan)
    if args.dry_run:
        pre["models_endpoint"] = "not checked (--dry-run)"
        return finish("dry_run", 0, Path(args.out) if args.out else None)

    from app.gateway.upstream import Upstream, set_upstream
    mock_server = None
    if args.mock:
        # The mock runs as a real HTTP server, so streaming, disconnects and read timeouts behave as on a network.
        from tools.mock_upstream import app as mock_app
        mock_server = Served(mock_app).__enter__()
        mock_base = mock_server.url + "/v1"
        models = check_models(mock_base, "mock", args.model)

        def upstream_factory(timeout):
            return Upstream(mock_base, "mock", timeout or 30, mode="mock")
    else:
        models = check_models(base_url, key, args.model)

        def upstream_factory(timeout):
            s = config.get_settings()
            return Upstream(base_url, key, timeout or s.upstream_timeout_s, mode=s.execution_mode)
    pre["models_endpoint"] = models["detail"]
    if not models["ok"] and models.get("fatal"):
        print("Refused: " + models["detail"])
        if mock_server:
            mock_server.__exit__(None, None, None)
        return finish("refused", 2)
    # 5. confirmation
    why = confirm(args, provenance, residual, interactive)
    if why:
        pre["confirmation"] = f"NOT GIVEN: {why}"
        print("Refused: " + why)
        return finish("refused", 2)
    pre["confirmation"] = "given" if provenance == "LIVE_PROVIDER" else "not needed (mock provider)"

    # 6-10. run
    from app.gateway import db, evidence
    from app.gateway.ledger import ledger
    tmp = tempfile.mkdtemp(prefix="dow-live-")
    set_upstream(upstream_factory(None))
    try:
        with Gateway(tmp) as gw:
            p = ledger.create_project("live-validation", budget_micros=budget, allowed_models=[args.model],
                                      max_output_tokens=2048, allow_clamp=False)
            stress = next((s for s in scen if s.name == "concurrent_reservations"), None)
            if stress:  # the run budget fits two worst cases
                ledger.set_budget(p["id"], "run", "lv-stress", limit_micros=2 * worst_case_micros(stress.requests[0].body))
            _, dow_key = ledger.create_api_key(p["id"], "live-validation")
            secrets.append(dow_key)
            results = run_scenarios(gw, dow_key, scen, args.mock, upstream_factory, ledger, metering)
            out.update(_collect(p["id"], results, ledger, metering))
            pkg = evidence.build_package(p["id"], exported_by="live-validation")
            ver = evidence.verify_package(pkg["zip"])
            out["evidence"] = {"manifest_sha256": pkg["manifest_sha256"], "verified": bool(ver.get("ok")),
                               "files": len(pkg["manifest"].get("files", []))}
    finally:
        set_upstream(None)
        db.set_engine(None)
        if mock_server:
            mock_server.__exit__(None, None, None)
    out["results"] = [{k: v for k, v in r.items() if k != "requests"} | {"requests": [_req_view(q) for q in r.get("requests", [])]}
                      for r in results]
    failed = [r["scenario"] for r in results if r.get("pass") is False]
    status = "completed_with_failures" if failed else "completed"
    out["status"] = status
    written = write_outputs(dest, out, secrets, pkg["zip"])
    if not written:
        return 3
    print(report_md(out))
    print(f"Wrote {written}/report.md, results.json and evidence.zip")
    return 1 if failed else 0


def _req_view(o: Dict[str, Any]) -> Dict[str, Any]:
    """What is kept of one client call: no prompt, no completion text."""
    return {k: v for k, v in o.items() if k != "record"}


def _collect(pid, results, ledger, metering) -> Dict[str, Any]:
    rids = [q["request_id"] for r in results for q in r.get("requests", []) if q.get("request_id")]
    records, traces, pricing, usage, uncertain = [], {}, [], [], []
    for rid in rids:
        rec = ledger.get_request(rid)
        records.append({k: rec.get(k) for k in RECORD_FIELDS} | {"pricing_version": (rec.get("pricing") or {}).get("version")})
        traces[rid] = [{"seq": e["seq"], "stage": e["stage"], "at": e["at"], "data": e["data"]}
                       for e in ledger.list_request_events(rid)]
        if rec["usage_source"] == "provider":
            again = metering.cost_micros(rec["model"], rec["input_tokens"], rec["output_tokens"])
            pricing.append({"request_id": rid, "charged_micros": rec["actual_micros"], "recomputed_micros": again,
                            "rates": rec.get("pricing"), "match": again == rec["actual_micros"]})
            pu = rec.get("provider_usage") or {}
            billed_out = max(int(pu.get("completion_tokens") or 0),
                             int(pu.get("total_tokens") or 0) - int(pu.get("prompt_tokens") or 0))
            usage.append({"request_id": rid, "provider_prompt_tokens": pu.get("prompt_tokens"),
                          "settled_input_tokens": rec["input_tokens"], "provider_billable_output": billed_out,
                          "settled_output_tokens": rec["output_tokens"],
                          "match": pu.get("prompt_tokens") == rec["input_tokens"] and billed_out == rec["output_tokens"]})
        if rec.get("uncertainty"):
            uncertain.append({"request_id": rid, **rec["uncertainty"]})
    recon = ledger.reconciliation_report(pid)
    total = next(b for b in ledger.list_budgets(pid) if b["scope_type"] == "project" and b["period"] == "total")
    return {"provider_requests_sent": sum(1 for tr in traces.values() if any(e["stage"] == "PROVIDER_FORWARDED" for e in tr)),
            "spent_usd": metering.usd(total["spent_micros"]), "overage_usd": metering.usd(recon["overage_micros"] or 0),
            "pricing_version": metering.pricing_version(), "price_source_date": metering.PRICE_SOURCE_DATE,
            "ledger_records": records, "traces": traces, "pricing_checks": pricing, "usage_checks": usage,
            "uncertain_charges": uncertain,
            "reconciliation": {"consistent": recon["consistent"], "project_spent_micros": recon["project_spent_micros"],
                               "reservations_charged_micros": recon["reservations_charged_micros"],
                               "held_reservations": recon["held_reservations"], "overage_micros": recon["overage_micros"],
                               "estimated_usage_requests": recon["estimated_usage_requests"]}}


if __name__ == "__main__":
    sys.exit(main())
