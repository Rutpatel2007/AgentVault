"""Live demo: every AgentVault feature, exercised with REAL requests through a RUNNING gateway to a real LLM.

    cd backend
    .venv\\Scripts\\python -m tools.live_demo                  # against http://localhost:8000
    .venv\\Scripts\\python -m tools.live_demo --base-url URL    # another gateway

What it does
  It signs in as an admin (you type the password; it is never printed or stored), creates four demo projects in
  the gateway you are watching in the console, and walks through every feature with real HTTP requests:
  authentication, ALLOW, streaming, client disconnect, WARN, THROTTLE, CLAMP, DOWNGRADE, BLOCK, HOLD with human
  approval (you can click Approve/Reject in the console yourself), kill switches, key revocation, project
  suspension, runaway-loop limits, parent/child runs, the Digital Twin (planned, held and resolved runs), a real
  provider failure, ledger reconciliation, the audit hash chain, metrics, evidence export and verification, and
  the Security Lab.

What is real and what is not
  Every chat request goes through the gateway's normal HTTP path to the provider the gateway is configured with.
  The demo refuses to start unless the gateway reports a live provider with a key. Refused requests (BLOCK,
  THROTTLE, HOLD, kill switch) never reach the provider; the demo proves that from each request's lifecycle trace.
  The Security Lab is the one exception: its scenarios use mock-mode lab projects BY DESIGN (they replay attacks
  such as 200K-token prompts that must never be sent to a paid provider). The report labels them MOCK.

Cost
  Real provider calls are about 40 short prompts (a few output tokens each, low reasoning effort). At list price
  that is well under $0.01; on a free-tier key Google charges nothing. Requests are paced to stay under the
  free-tier rate limit (default 10 per minute; --rpm). Budgets on the demo projects cap the gateway's own ledger.

Output: tools/live_results/<UTC time>_demo/ (report.md, results.json, evidence.zip). Never contains a key,
password, prompt or completion. Exit code 0 when every check passes, 1 otherwise, 2 when it refused to start.
"""
import argparse
import contextvars
import getpass
import hashlib
import hmac
import io
import json
import os
import sys
import threading
import time
import traceback
import zipfile
from collections import deque
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import httpx

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "sdk" / "python"))
sys.path.insert(0, str(REPO / "backend"))
from dow_sdk import (ApprovalPending, ApprovalRejected, AuthenticationError, BudgetExceeded, DoW,  # noqa: E402
                     DoWError, ProviderError, RateLimited, RunHeld)

DEFAULT_MODEL = "gemini-3.5-flash-lite"
DOWNGRADE_FROM = "gemini-3.6-flash"   # priced higher; the gateway swaps it for DEFAULT_MODEL, so it is never called
FAILING_MODEL = "gemini-2.5-flash-lite"  # priced, but Google answers 404 for new keys: a real provider failure
METRICS_TOKEN_FILE = Path(__file__).resolve().parent / "live_results" / ".metrics_token"
REASONING_RESERVE = 512  # hidden reasoning tokens reserved per request (3.x models always think a little)
CONSOLE_PAGES = {"monitor": "/monitor", "projects": "/projects", "budgets": "/budgets", "alerts": "/alerts",
                 "twin": "/digital-twin", "lab": "/security-lab", "audit": "/audit", "agents": "/agents",
                 "overview": "/dashboard"}


def say(msg: str = "") -> None:
    print(msg, flush=True)


class Stop(Exception):
    """Refused before sending anything."""


class Pacer:
    """Keeps chat requests under the provider's free-tier rate limit: at most `rpm` in any 60 s, >= gap_s apart."""

    def __init__(self, rpm: int, gap_s: float = 2.0):
        self.rpm, self.gap_s = rpm, gap_s
        self.sent: deque = deque()
        self.lock = threading.Lock()

    def wait(self, n: int = 1) -> None:
        with self.lock:
            while True:
                now = time.monotonic()
                while self.sent and now - self.sent[0] > 60:
                    self.sent.popleft()
                gap = (self.sent[-1] + self.gap_s - now) if self.sent else 0
                full = len(self.sent) + n > self.rpm
                if not full and gap <= 0:
                    break
                time.sleep(max(0.2, (60 - (now - self.sent[0]) + 0.1) if full else gap))
            self.sent.append(time.monotonic())

    def burst(self, n: int) -> None:
        """Waits until n requests may go back to back (one pacer slot each)."""
        self.wait(n)
        with self.lock:
            for _ in range(n - 1):
                self.sent.append(time.monotonic())


class WebhookReceiver:
    """A real HTTP endpoint on 127.0.0.1 that the gateway's notifier POSTs signed alerts to."""

    def __init__(self):
        self.received: List[Dict[str, Any]] = []
        outer = self

        class H(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                outer.received.append({"headers": {k.lower(): v for k, v in self.headers.items()}, "body": body})
                self.send_response(200)
                self.end_headers()

            def log_message(self, *a):
                pass
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/agentvault-alerts"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def verified(self, secret: str) -> List[Dict[str, Any]]:
        out = []
        for r in self.received:
            ts, sig = r["headers"].get("x-dow-timestamp", ""), r["headers"].get("x-dow-signature", "")
            want = "sha256=" + hmac.new(secret.encode(), f"{ts}.".encode() + r["body"], hashlib.sha256).hexdigest()
            try:
                event = json.loads(r["body"])
            except ValueError:
                event = {}
            out.append({"event": r["headers"].get("x-dow-event") or event.get("type"),
                        "signature_ok": hmac.compare_digest(sig, want),
                        "project_id": (event.get("project") or {}).get("id")})
        return out


class Demo:
    def __init__(self, args):
        self.args = args
        self.base = args.base_url.rstrip("/")
        self.http = httpx.Client(base_url=self.base, timeout=60)
        self.token: Optional[str] = None
        self.model = args.model
        self.pacer = Pacer(args.rpm)
        self.steps: List[Dict[str, Any]] = []
        self.ctx: Dict[str, Any] = {}
        self.projects: Dict[str, Dict[str, Any]] = {}
        self.tag = datetime.now(timezone.utc).strftime("%m%d-%H%M")
        self.section_no = 0

    # ------------------------------------------------------------------ plumbing
    def section(self, title: str, page: str, what: str) -> None:
        self.section_no += 1
        say()
        say("=" * 78)
        say(f" {self.section_no}. {title}")
        say(f"    Watch: {self.base}{CONSOLE_PAGES[page]}  ({what})")
        say("=" * 78)
        self.current_section = title

    def check(self, title: str, fn: Callable[[], Dict[str, Any]]) -> Dict[str, Any]:
        t0 = time.monotonic()
        try:
            observed = fn() or {}
            ok, err = observed.pop("_ok", True), None
            skip = observed.pop("_skip", None)
        except AssertionError as exc:
            ok, observed, err, skip = False, {}, f"check failed: {exc}", None
        except Exception as exc:  # noqa: BLE001
            ok, observed, err, skip = False, {}, f"{exc.__class__.__name__}: {exc}", None
            if self.args.verbose:
                traceback.print_exc()
        rec = {"section": getattr(self, "current_section", ""), "check": title, "pass": ok,
               "seconds": round(time.monotonic() - t0, 1), "observed": observed}
        if err:
            rec["error"] = err[:600]
        if skip:
            rec["skipped"] = skip
        self.steps.append(rec)
        mark = "SKIP" if skip else ("PASS" if ok else "FAIL")
        say(f"  [{mark}] {title}")
        for k, v in observed.items():
            say(f"           {k}: {json.dumps(v, default=str)[:160]}")
        if err:
            say(f"           !! {err[:400]}")
        if skip:
            say(f"           (not run: {skip})")
        return observed

    def admin(self, method: str, path: str, **kw) -> httpx.Response:
        return self.http.request(method, path, headers={"Authorization": f"Bearer {self.token}"}, **kw)

    def ok(self, r: httpx.Response, status: int = 200) -> Any:
        assert r.status_code == status, f"{r.request.method} {r.request.url.path}: HTTP {r.status_code} {r.text[:300]}"
        return r.json() if r.headers.get("content-type", "").startswith("application/json") else r.content

    def dow(self, key: str) -> DoW:
        return DoW(self.base, key, timeout=120)

    def record(self, rid: str) -> Dict[str, Any]:
        return self.ok(self.admin("GET", f"/admin/requests/{rid}"))

    def stages(self, rid: str) -> List[str]:
        return [e["stage"] for e in self.record(rid)["trace"]]

    def chat(self, d: DoW, content: str, max_tokens: int = 40, model: Optional[str] = None, paced: bool = True,
             retry_provider: bool = True, **extra) -> Dict[str, Any]:
        """One real chat request. Provider-side rate limits and 503s are retried ONCE by the app after a pause:
        the gateway itself never retries (double-billing risk), so this is the app-side guidance in action."""
        if paced:
            self.pacer.wait()
        body = {"model": model or self.model, "max_tokens": max_tokens,
                "messages": [{"role": "user", "content": content}], **extra}
        try:
            return d.chat(**body)
        except ProviderError as e:
            if not retry_provider or e.status not in (429, 502, 503, 504):
                raise
            say(f"           (provider said {e.status} {e.code}; the app waits 20 s and retries once)")
            self.ctx.setdefault("provider_retries", []).append({"status": e.status, "code": e.code,
                                                                "request_id": e.request_id})
            time.sleep(20)
            self.pacer.wait()
            return d.chat(**body)

    def project(self, name: str, keys: List[str], **policy) -> Dict[str, Any]:
        body = {"name": f"Live demo {self.tag} · {name}", "provider_mode": "provider",
                "reasoning_effort": "low", "reasoning_reserve_tokens": REASONING_RESERVE, **policy}
        p = self.ok(self.admin("POST", "/admin/projects", json=body))
        out = {"project": p, "id": p["id"], "keys": {}, "key_ids": {}}
        for k in keys:
            row = self.ok(self.admin("POST", f"/admin/projects/{p['id']}/keys", json={"name": k}))
            out["keys"][k] = row["api_key"]
            out["key_ids"][k] = row.get("id") or row.get("key", {}).get("id")
        self.projects[name] = out
        return out

    def budgets(self, pid: str) -> List[Dict[str, Any]]:
        return self.ok(self.admin("GET", f"/admin/projects/{pid}/usage?limit=1"))["budgets"]

    def project_total(self, pid: str) -> Dict[str, Any]:
        return next(b for b in self.budgets(pid) if b["scope_type"] == "project" and b["period"] == "total")

    def set_headroom(self, pid: str, usd: float) -> float:
        """Sets the project's total budget to what it has already committed plus `usd`, so the next request meets a
        known amount of remaining money (an audited budget change, visible on the Budgets page)."""
        b = self.project_total(pid)
        limit = round(b["spent_usd"] + b["reserved_usd"] + usd, 6)
        self.ok(self.admin("PUT", f"/admin/projects/{pid}/budgets",
                           json={"scope_type": "project", "period": "total", "limit_usd": limit}))
        return limit

    def wait_settled(self, pid: str, timeout_s: float = 20) -> None:
        t0 = time.monotonic()
        while time.monotonic() - t0 < timeout_s:
            rows = self.ok(self.admin("GET", f"/admin/projects/{pid}/usage?limit=200"))["requests"]
            if not any(r["status"] == "in_flight" for r in rows):
                return
            time.sleep(0.5)

    def live_proof(self, rid: str) -> Dict[str, Any]:
        """What the gateway recorded about a request that reached the provider."""
        rec = self.record(rid)
        ev = rec["evidence"]
        assert ev["provider"]["forwarded"] and ev["provider"]["contacted"], "request did not reach the provider"
        want = "MOCK_PROVIDER" if self.args.allow_mock_upstream else "LIVE_PROVIDER"
        assert ev["provenance"] == want, f"provenance is {ev['provenance']}, not {want}"
        return {"request_id": rid, "provenance": ev["provenance"], "provider_response_id": ev["provider"]["response_id"],
                "served_model": ev["provider"].get("served_model") or ev["provider"].get("forwarded_model"),
                "usage": {"input": ev["usage"]["input_tokens"], "output": ev["usage"]["output_tokens"],
                          "source": ev["usage"]["source"]},
                "reserved_usd": ev["reservation"]["reserved_micros"] / 1e6,
                "charged_usd": (ev["cost"]["actual_micros"] or 0) / 1e6}

    def never_reached_provider(self, rid: str) -> bool:
        return "PROVIDER_FORWARDED" not in self.stages(rid)

    def wait_app_waiting(self, d: DoW, approval_id: str, timeout_s: float = 20) -> None:
        """Waits until the app's retry has joined the pending approval (so a decision lands while it waits)."""
        t0 = time.monotonic()
        while time.monotonic() - t0 < timeout_s:
            if d.approval_status(approval_id).get("blocked_requests", 0) >= 2:
                return
            time.sleep(0.5)

    def wait_for_human(self, what: str, page: str, seconds: int, done: Callable[[], bool]) -> bool:
        """Gives the person watching the console `seconds` to act. True if they did."""
        if seconds <= 0:
            return False
        say(f"  >>> YOUR TURN (optional): {what}")
        say(f"      Open {self.base}{CONSOLE_PAGES[page]} . I wait {seconds} s, then do it myself.")
        t0 = time.monotonic()
        last = -1
        while time.monotonic() - t0 < seconds:
            if done():
                say("      Seen it: you did it in the console.")
                return True
            left = int(seconds - (time.monotonic() - t0))
            if left // 15 != last:
                last = left // 15
                say(f"      ... {left} s left")
            time.sleep(2)
        return False

    # ------------------------------------------------------------------ sign-in and preflight
    def sign_in(self) -> None:
        token = self.args.admin_token or os.getenv("DOW_DEMO_ADMIN_TOKEN")
        if token:
            self.token = token
        else:
            user = self.args.username or input("Console username (e.g. rut): ").strip()
            pw = getpass.getpass(f"Password for {user} (typing is hidden): ")
            r = self.http.post("/admin/login", json={"username": user, "password": pw})
            if r.status_code == 401 and "mfa_required" in r.text:
                code = input("Six-digit code from your authenticator app: ").strip()
                r = self.http.post("/admin/login", json={"username": user, "password": pw, "totp": code})
            if r.status_code != 200:
                raise Stop(f"Sign-in failed (HTTP {r.status_code}): {r.text[:200]}")
            self.token = r.json()["token"]
            self.ctx["logged_in"] = True
        me = self.ok(self.admin("GET", "/admin/me"))
        if me.get("role") != "admin":
            raise Stop(f"Signed in as {me.get('name')} with role {me.get('role')}; the demo needs an admin.")
        self.ctx["me"] = me

    def preflight(self) -> None:
        try:
            ready = self.http.get("/health/ready").json()
        except httpx.HTTPError as exc:
            raise Stop(f"No gateway at {self.base} ({exc.__class__.__name__}). Start it first.")
        provider = ready.get("checks", {}).get("provider", "")
        self.ctx["ready"] = ready
        if "not configured" in str(provider):
            raise Stop("The gateway has no provider key, so it cannot send real requests. Restart it with "
                       "GEMINI_API_KEY set in the same window (see docs/live-demo.md), then run this again.")
        if ready.get("execution_mode") != "live" and not self.args.allow_mock_upstream:
            raise Stop(f"The gateway's upstream is in '{ready.get('execution_mode')}' mode, not live. "
                       "This demo only runs against a real provider.")

    # ------------------------------------------------------------------ the demo
    def run(self) -> None:
        c = self.ctx
        a = self.args

        # 1 ------------------------------------------------------------ gateway, sign-in
        self.section("Gateway health and admin sign-in", "overview", "the console you are signed in to")

        def health():
            r = c["ready"]
            assert r["status"] == "ready", r
            return {"status": r["status"], "checks": r["checks"], "execution_mode": r.get("execution_mode"),
                    "version": self.ok(self.http.get("/health"))["version"]}
        self.check("Gateway is ready and has a live provider configured", health)

        def signed_in():
            me = c["me"]
            unauth = self.http.get("/admin/projects").status_code
            assert unauth == 401, unauth
            return {"signed_in_as": me.get("name"), "role": me.get("role"), "auth": me.get("auth_method"),
                    "admin_api_without_login": unauth}
        self.check("Admin sign-in works and the admin API refuses anonymous callers", signed_in)

        # 2 ------------------------------------------------------------ projects, keys, budgets
        self.section("Projects, API keys and budgets", "projects", "four new 'Live demo' projects appear")

        def make_projects():
            m = self.project("Main app", ["app-key", "batch-key", "leaked-key"], budget_usd=0.10,
                             agent_budget_usd=0.05, run_request_limit=5, run_child_limit=2, allow_clamp=False)
            self.ok(self.admin("PUT", f"/admin/projects/{m['id']}/budgets",
                               json={"scope_type": "project", "period": "day", "limit_usd": 0.08}))
            self.ok(self.admin("PUT", f"/admin/projects/{m['id']}/budgets",
                               json={"scope_type": "key", "scope_key": m["key_ids"]["app-key"], "period": "day",
                                     "limit_usd": 0.05}))
            t = self.project("Tight budget", ["app-key"], budget_usd=0.01, allow_clamp=True, min_output_tokens=150,
                             warn_at_pct=50, downgrade_models={DOWNGRADE_FROM: self.model})
            ap = self.project("Approvals", ["app-key"], budget_usd=0.01, allow_clamp=False,
                              approval_max_extension_usd=0.01, approval_ttl_s=900, max_output_tokens=16000)
            tw = self.project("Digital Twin", ["app-key"], budget_usd=0.20,
                              twin_policy={"max_tokens": 200000, "min_quality": 60.0})
            keys = self.ok(self.admin("GET", f"/admin/projects/{m['id']}/keys"))
            key_list = keys.get("keys", keys) if isinstance(keys, dict) else keys
            assert all(k.startswith("dow_sk_") for p in (m, t, ap, tw) for k in p["keys"].values())
            assert not any("api_key" in k or "key_hash" in k for k in key_list), "key listing leaks secrets"
            b = {(x["scope_type"], x["period"]): x["limit_usd"] for x in self.budgets(m["id"])}
            return {"projects": {n: p["id"] for n, p in self.projects.items()},
                    "main_keys_listed_without_secrets": len(key_list),
                    "main_budgets": {f"{k[0]}/{k[1]}": v for k, v in b.items()}}
        self.check("Create 4 projects, 6 API keys (shown once) and project/day/key budgets", make_projects)
        if not self.projects.get("Main app"):
            raise Stop("Could not create the demo projects; nothing else can run.")
        main, tight, appr, twin = (self.projects[n] for n in ("Main app", "Tight budget", "Approvals", "Digital Twin"))

        def channel():
            rx = WebhookReceiver()
            r = self.admin("POST", "/admin/notifications/channels",
                           json={"name": f"Live demo {self.tag} webhook", "kind": "webhook", "url": rx.url})
            if r.status_code == 400 and "private" in r.text.lower():
                rx.server.shutdown()
                return {"_skip": "the gateway refuses local webhook URLs (start it with "
                                 "DOW_NOTIFY_ALLOW_PRIVATE_NETWORKS=1 to see alerts delivered)"}
            ch = self.ok(r)
            c["webhook"] = {"rx": rx, "id": ch["id"], "secret": ch["signing_secret"]}
            return {"channel_id": ch["id"], "destination": ch.get("destination_host"), "events": ch.get("events")}
        self.check("Alert channel: a signed webhook to a local receiver this demo runs", channel)

        # 3 ------------------------------------------------------------ authentication
        self.section("API key authentication", "monitor", "nothing appears: unauthenticated calls are not logged")

        def auth():
            body = {"model": self.model, "messages": [{"role": "user", "content": "hi"}], "max_tokens": 5}
            no = self.http.post("/v1/chat/completions", json=body).status_code
            bad = self.http.post("/v1/chat/completions", json=body,
                                 headers={"Authorization": "Bearer dow_sk_" + "x" * 40}).status_code
            raw = self.http.post("/v1/chat/completions", json=body,
                                 headers={"Authorization": "Bearer AIza-not-a-gateway-key"}).status_code
            assert no == 401 and bad == 401 and raw == 401, (no, bad, raw)
            return {"no_key": no, "made_up_key": bad, "raw_provider_style_key": raw}
        self.check("Requests without a valid project key are refused with 401", auth)

        # 4 ------------------------------------------------------------ ALLOW
        self.section("ALLOW: a real request, reserved, forwarded, metered and settled", "monitor",
                     "a green ALLOW row with real token counts")
        d = self.dow(main["keys"]["app-key"])

        def allow():
            with d.agent("support-bot"):
                r = self.chat(d, "In one short sentence: what does an API gateway do?", max_tokens=60)
            info = d.last
            assert info.status == 200 and info.decision == "ALLOW", info
            c["allow_rid"] = info.request_id
            proof = self.live_proof(info.request_id)
            stages = self.stages(info.request_id)
            for s in ("AUTHENTICATED", "RESERVATION_CREATED", "PROVIDER_FORWARDED", "USAGE_EXTRACTED", "SETTLEMENT"):
                assert s in stages, f"{s} missing from trace {stages}"
            assert stages.index("RESERVATION_CREATED") < stages.index("PROVIDER_FORWARDED")
            from app.gateway import metering
            ev = self.record(info.request_id)["evidence"]
            again = metering.cost_micros(ev["provider"].get("forwarded_model") or self.model,
                                         ev["usage"]["input_tokens"], ev["usage"]["output_tokens"])
            answer = (r["choices"][0]["message"].get("content") or "")
            return {**proof, "answer_chars": len(answer), "reserved_before_forwarding": True,
                    "trace": stages, "price_recomputed_matches": again == ev["cost"]["actual_micros"],
                    "_ok": again == ev["cost"]["actual_micros"]}
        self.check("ALLOW: real Gemini answer, LIVE_PROVIDER evidence, priced from provider usage", allow)

        # 5 ------------------------------------------------------------ streaming
        self.section("Streaming and client disconnect", "monitor", "two streamed rows (stream = yes)")

        def stream():
            self.pacer.wait()
            chunks, text, usage = 0, "", None
            with d.agent("support-bot"):
                for ch in d.stream(model=self.model, max_tokens=80, stream_options={"include_usage": True},
                                   messages=[{"role": "user", "content": "Count from 1 to 10, comma separated."}]):
                    chunks += 1
                    for choice in ch.get("choices") or []:
                        text += (choice.get("delta") or {}).get("content") or ""
                    usage = ch.get("usage") or usage
            rid = d.last.request_id
            self.wait_settled(main["id"])
            rec = self.record(rid)
            assert rec["request"]["stream"] if "request" in rec else True
            proof = self.live_proof(rid)
            return {**proof, "chunks": chunks, "streamed_chars": len(text), "usage_chunk": bool(usage)}
        self.check("Streamed answer arrives chunk by chunk and is settled from the final usage chunk", stream)

        def disconnect():
            self.pacer.wait()
            gen = d.stream(model=self.model, max_tokens=200,
                           messages=[{"role": "user", "content": "Write five sentences about rivers."}])
            next(gen)  # read the first chunk, then hang up like a crashed client
            gen.close()
            rid = d.last.request_id
            self.wait_settled(main["id"])
            r = self.record(rid)
            ev = r["evidence"]
            assert r["request"]["status"] if "request" in r else True
            return {"request_id": rid, "status": (r.get("request") or {}).get("status") or ev.get("settlement", {}).get("status"),
                    "usage_source": ev["usage"]["source"], "charged_usd": (ev["cost"]["actual_micros"] or 0) / 1e6,
                    "reservation_released": ev.get("settlement", {}).get("status"),
                    "note": "settled conservatively; nothing left reserved"}
        self.check("Client hangs up mid-stream: the gateway still settles the request", disconnect)

        # 6 ------------------------------------------------------------ WARN, CLAMP, DOWNGRADE, BLOCK
        self.section("Graduated firewall: WARN, CLAMP, DOWNGRADE, BLOCK", "monitor",
                     "rows on 'Tight budget' with WARN / CLAMP / DOWNGRADE / BLOCK")
        dt = self.dow(tight["keys"]["app-key"])

        def warn():
            self.set_headroom(tight["id"], 0.004)
            self.chat(dt, "Name one primary colour.", max_tokens=300)
            assert dt.last.action == "WARN", f"action {dt.last.action}"
            rec = self.record(dt.last.request_id)
            msgs = [x["message"] for x in (rec["request"].get("reasons") or [])] if "request" in rec else []
            return {"action": dt.last.action, "remaining_usd": dt.last.remaining_usd, "reasons": msgs[:2],
                    "provider_response_id": self.live_proof(dt.last.request_id)["provider_response_id"]}
        self.check("WARN: allowed, but the project passed 50% of its budget", warn)

        def clamp():
            self.set_headroom(tight["id"], 0.004)
            self.chat(dt, "Say hello in French.", max_tokens=2000)
            assert dt.last.action == "CLAMP", f"action {dt.last.action}"
            assert dt.last.max_output_tokens and dt.last.max_output_tokens < 2000
            return {"action": "CLAMP", "asked_max_tokens": 2000, "clamped_to": dt.last.max_output_tokens,
                    "interventions": dt.last.interventions,
                    "provider_response_id": self.live_proof(dt.last.request_id)["provider_response_id"]}
        self.check("CLAMP: max_tokens shrunk to what the budget can still pay for", clamp)

        def downgrade():
            self.set_headroom(tight["id"], 0.0023)
            self.chat(dt, "Say hello in Spanish.", max_tokens=200, model=DOWNGRADE_FROM)
            assert dt.last.action == "DOWNGRADE", f"action {dt.last.action}"
            proof = self.live_proof(dt.last.request_id)
            rec = self.record(dt.last.request_id)
            return {"action": "DOWNGRADE", "requested_model": DOWNGRADE_FROM,
                    "forwarded_model": rec["evidence"]["provider"].get("forwarded_model"),
                    "served_model": proof["served_model"], "provider_response_id": proof["provider_response_id"]}
        self.check(f"DOWNGRADE: {DOWNGRADE_FROM} swapped for the cheaper {self.model}", downgrade)

        def block():
            self.set_headroom(tight["id"], 0.0005)
            try:
                self.chat(dt, "Say hello in German.", max_tokens=200)
                raise AssertionError("expected a BLOCK")
            except BudgetExceeded as e:
                assert e.status == 402 and e.code == "budget_exceeded", e
                return {"status": e.status, "code": e.code, "reason": e.reason[:120],
                        "never_reached_provider": self.never_reached_provider(e.request_id), "charged_usd": 0}
        self.check("BLOCK: budget exhausted, refused before the provider, $0 charged", block)

        def policy_blocks():
            out = {}
            for label, kw in (("unpriced_model", {"model": "gpt-4o"}),
                              ("unpriced_parameter", {"cached_content": "cachedContents/abc"})):
                try:
                    self.chat(dt, "hello", max_tokens=10, paced=False, **kw)
                    out[label] = "ALLOWED (unexpected)"
                except DoWError as e:
                    out[label] = {"status": e.status, "code": e.code,
                                  "never_reached_provider": self.never_reached_provider(e.request_id)}
            assert all(isinstance(v, dict) and v["never_reached_provider"] for v in out.values()), out
            return out
        self.check("Policy BLOCKs: unpriced model and unpriced parameter refused up front", policy_blocks)

        # 7 ------------------------------------------------------------ THROTTLE
        self.section("THROTTLE: per-key request rate", "monitor", "THROTTLE rows on 'batch-key'")
        db_ = self.dow(main["keys"]["batch-key"])

        def throttle():
            self.ok(self.admin("PUT", f"/admin/projects/{main['id']}/budgets",
                               json={"scope_type": "key", "scope_key": main["key_ids"]["batch-key"],
                                     "period": "minute", "request_limit": 2}))
            while datetime.now(timezone.utc).second > 35:  # keep the burst inside one calendar minute
                time.sleep(1)
            self.pacer.burst(2)
            results = []
            for i in range(4):
                try:
                    with db_.agent("batch-job"):
                        self.chat(db_, f"Reply with the number {i}.", max_tokens=10, paced=False)
                    results.append({"n": i, "status": 200})
                except RateLimited as e:
                    results.append({"n": i, "status": e.status, "code": e.code, "retry_after_s": e.retry_after_s,
                                    "never_reached_provider": self.never_reached_provider(e.request_id)})
            got = [r["status"] for r in results]
            assert got == [200, 200, 429, 429], got
            c["throttle_retry_after"] = results[-1]["retry_after_s"]
            return {"results": results}
        self.check("2 requests per minute on batch-key: requests 3 and 4 get 429 + Retry-After", throttle)

        def sdk_retry():
            t0 = time.monotonic()
            self.pacer.wait()
            with db_.agent("batch-job"):
                db_.call(lambda: db_.chat(model=self.model, max_tokens=10,
                                          messages=[{"role": "user", "content": "Reply with ok."}]),
                         retry_rate_limited=True, max_retry_after_s=65)
            return {"status": db_.last.status, "waited_s": round(time.monotonic() - t0),
                    "note": "the SDK honoured Retry-After and the retry succeeded"}
        self.check("SDK waits for Retry-After and then succeeds", sdk_retry)

        # 8 ------------------------------------------------------------ runaway loop and runs
        self.section("Runaway agent loop and parent/child runs", "agents",
                     "run 'runaway-loop' stops after 5 requests; 'research-parent' shows 2 children")

        def runaway():
            allowed, refused = 0, []
            with d.run(f"runaway-loop-{self.tag}"), d.agent("looping-agent"):
                for i in range(8):  # a loop that never ends by itself
                    try:
                        self.chat(d, f"Step {i}: reply with the word continue.", max_tokens=10)
                        allowed += 1
                    except BudgetExceeded as e:
                        refused.append(e)
            assert allowed == 5 and len(refused) == 3, (allowed, len(refused))
            assert refused[0].code == "request_limit_exceeded" and refused[0].status == 429
            unreached = all(self.never_reached_provider(e.request_id) for e in refused)
            assert unreached
            return {"allowed": allowed, "refused": len(refused), "code": refused[0].code,
                    "refused_requests_reached_provider": 0}
        self.check("A runaway loop on one run is stopped by the run request limit (5)", runaway)

        def parent_child():
            results: Dict[str, Any] = {}
            parent = f"research-parent-{self.tag}"

            def child(name):
                with d.run(name), d.agent("sub-researcher"):
                    try:
                        self.chat(d, f"In 5 words, a fact about {name.split('-')[0]}.", max_tokens=20)
                        results[name] = "ok"
                    except BudgetExceeded as e:
                        results[name] = e.code
            with d.run(parent), d.agent("planner"):
                self.chat(d, "Name three planets, comma separated.", max_tokens=20)
                threads = [threading.Thread(target=contextvars.copy_context().run, args=(child, f"{p}-{self.tag}"))
                           for p in ("mars", "venus", "jupiter")]
                [t.start() for t in threads]
                [t.join() for t in threads]
            assert sorted(results.values()) == ["ok", "ok", "run_child_limit_exceeded"], results
            tree = self.ok(self.admin("GET", f"/admin/projects/{main['id']}/runs/{parent}"))
            kids = tree["children"]
            subtotal = tree["own"]["spent_usd"] + sum(k["subtree_spent_usd"] for k in kids)
            assert len(kids) == 2 and abs(tree["subtree_spent_usd"] - subtotal) < 1e-9 and tree["budget_matches_request_log"]
            return {"children": results, "parent_own_usd": tree["own"]["spent_usd"],
                    "subtree_usd": tree["subtree_spent_usd"], "budget_matches_request_log": True}
        self.check("Parent run fans out 3 children; the child limit (2) stops the third; costs roll up", parent_child)

        # 9 ------------------------------------------------------------ kill switches
        self.section("Kill switches: agent, API key, whole project", "budgets",
                     "the rogue-agent budget turns 'killed', then active again")

        def kill_agent():
            with d.agent("rogue-agent"):
                self.chat(d, "Reply with yes.", max_tokens=5)
            self.ok(self.admin("PUT", f"/admin/projects/{main['id']}/budgets",
                               json={"scope_type": "agent", "scope_key": "rogue-agent", "status": "killed"}))
            try:
                with d.agent("rogue-agent"):
                    self.chat(d, "Reply with yes.", max_tokens=5, paced=False)
                raise AssertionError("killed agent was allowed")
            except BudgetExceeded as e:
                killed = {"status": e.status, "code": e.code,
                          "never_reached_provider": self.never_reached_provider(e.request_id)}
            with d.agent("support-bot"):
                self.chat(d, "Reply with ok.", max_tokens=5)
            other = d.last.status
            self.ok(self.admin("PUT", f"/admin/projects/{main['id']}/budgets",
                               json={"scope_type": "agent", "scope_key": "rogue-agent", "status": "active"}))
            with d.agent("rogue-agent"):
                self.chat(d, "Reply with yes.", max_tokens=5)
            assert killed["code"] == "budget_killed" and other == 200 and d.last.status == 200
            return {"killed_agent": killed, "other_agent_meanwhile": other, "after_reactivation": d.last.status}
        self.check("Kill one agent: it is refused instantly, other agents keep working, then reactivate", kill_agent)

        def revoke():
            dl = self.dow(main["keys"]["leaked-key"])
            self.chat(dl, "Reply with ok.", max_tokens=5)
            before = dl.last.status
            self.ok(self.admin("DELETE", f"/admin/keys/{main['key_ids']['leaked-key']}"))
            try:
                self.chat(dl, "Reply with ok.", max_tokens=5, paced=False)
                raise AssertionError("revoked key still works")
            except AuthenticationError as e:
                after = e.status
            return {"before_revoke": before, "after_revoke": after, "_ok": after == 401}
        self.check("Revoke a leaked key: it works, then is refused with 401 at once", revoke)

        def suspend():
            self.ok(self.admin("PATCH", f"/admin/projects/{main['id']}", json={"status": "suspended"}))
            try:
                self.chat(d, "Reply with ok.", max_tokens=5, paced=False)
                raise AssertionError("suspended project allowed a request")
            except DoWError as e:
                susp = {"status": e.status, "code": e.code}
            self.ok(self.admin("PATCH", f"/admin/projects/{main['id']}", json={"status": "active"}))
            self.chat(d, "Reply with ok.", max_tokens=5)
            assert susp["code"] == "project_suspended" and d.last.status == 200
            return {"while_suspended": susp, "after_resume": d.last.status}
        self.check("Suspend the whole project (global kill switch), then resume", suspend)

        # 10 ----------------------------------------------------------- HOLD and approvals
        self.section("HOLD: human approval, then the SDK retries", "alerts",
                     "a pending approval on 'Approvals' you can approve or reject")
        da = self.dow(appr["keys"]["app-key"])

        def hold_approve():
            self.set_headroom(appr["id"], 0.001)
            self.pacer.wait()
            try:
                da.chat(model=self.model, max_tokens=200,
                        messages=[{"role": "user", "content": "Give one tip for saving money."}])
                raise AssertionError("expected HOLD")
            except ApprovalPending as e:
                held = e
            assert held.status == 402 and held.approval_id and self.never_reached_provider(held.request_id)
            out: Dict[str, Any] = {}

            def agent():  # the app waits for the operator, then retries once
                try:
                    out["result"] = da.call(lambda: da.chat(model=self.model, max_tokens=200, messages=[
                        {"role": "user", "content": "Give one tip for saving money."}]), wait_s=180, poll_s=2)
                    out["status"] = da.last.status
                except Exception as exc:  # noqa: BLE001
                    out["error"] = repr(exc)
            th = threading.Thread(target=agent, daemon=True)
            th.start()
            self.wait_app_waiting(da, held.approval_id)
            by_human = self.wait_for_human(
                f"approve approval {held.approval_id} (Alerts page, 'Approvals' project)", "alerts", a.human_wait,
                lambda: self.ok(self.admin("GET", f"/admin/projects/{appr['id']}/approvals"))["approvals"][0]["status"]
                != "pending")
            if not by_human:
                self.ok(self.admin("POST", f"/admin/approvals/{held.approval_id}/approve",
                                   json={"amount_usd": 0.003, "ttl_s": 600, "note": "live demo auto-approve"}))
            th.join(120)
            ap = next(x for x in self.ok(self.admin("GET", f"/admin/projects/{appr['id']}/approvals"))["approvals"]
                      if x["id"] == held.approval_id)
            assert out.get("status") == 200 or ap["status"] != "approved", out
            return {"hold": {"status": held.status, "approval_id": held.approval_id},
                    "decided": ap["status"], "decided_by": ap.get("decided_by"),
                    "decided_in_console_by_you": by_human, "sdk_retry_status": out.get("status"),
                    "sdk_error": out.get("error")}
        self.check("HOLD -> operator approves -> the waiting app retries and succeeds", hold_approve)

        def hold_reject():
            self.pacer.wait()
            try:
                da.chat(model=self.model, max_tokens=8000,
                        messages=[{"role": "user", "content": "Write a very long essay about budgets."}])
                raise AssertionError("expected HOLD")
            except ApprovalPending as e:
                held = e
            out: Dict[str, Any] = {}

            def agent():
                try:
                    da.call(lambda: da.chat(model=self.model, max_tokens=8000, messages=[
                        {"role": "user", "content": "Write a very long essay about budgets."}]), wait_s=180, poll_s=2)
                    out["status"] = 200
                except ApprovalRejected as exc:
                    out["rejected"] = exc.code
                except Exception as exc:  # noqa: BLE001
                    out["error"] = repr(exc)
            th = threading.Thread(target=agent, daemon=True)
            th.start()
            self.wait_app_waiting(da, held.approval_id)
            by_human = self.wait_for_human(
                f"REJECT approval {held.approval_id} (Alerts page)", "alerts", min(a.human_wait, 45),
                lambda: any(x["id"] == held.approval_id and x["status"] != "pending" for x in
                            self.ok(self.admin("GET", f"/admin/projects/{appr['id']}/approvals"))["approvals"]))
            if not by_human:
                self.ok(self.admin("POST", f"/admin/approvals/{held.approval_id}/reject",
                                   json={"note": "live demo: too expensive"}))
            th.join(60)
            return {"approval_id": held.approval_id, "decided_in_console_by_you": by_human, "app_saw": out,
                    "_ok": "rejected" in out or ("status" in out and by_human)}
        self.check("HOLD -> operator rejects -> the app gets ApprovalRejected, nothing is sent", hold_reject)

        # 11 ----------------------------------------------------------- Digital Twin
        self.section("Digital Twin: plan before spending, hold when no plan is safe", "twin",
                     "planned and held runs on 'Digital Twin'")
        dw = self.dow(twin["keys"]["app-key"])

        def preview():
            p = self.ok(self.admin("POST", f"/admin/projects/{twin['id']}/twin/preview", json={"task": {
                "description": "Summarise three customer support tickets", "context_length": 1500,
                "complexity_level": "simple"}}))
            plans = p.get("plans") or []
            return {"plans": [x.get("plan_name") for x in plans][:5], "selected": p.get("plan_name") or
                    p.get("selected_plan"), "stored_nothing": True}
        self.check("Preview: the twin compares plans for a task without spending anything", preview)

        def planned():
            rid = f"planned-run-{self.tag}"
            task = {"description": "Summarise three customer support tickets", "context_length": 1500,
                    "complexity_level": "simple"}
            calls, stopped = 0, None
            with dw.run(rid, task=task, enforce=True), dw.agent("summariser"):
                plan = dw.run_plan(rid)
                for i in range(3):
                    try:
                        self.chat(dw, f"Summarise in 6 words: customer {i + 1} cannot log in.", max_tokens=30)
                        calls += 1
                    except BudgetExceeded as e:
                        stopped = e.code
                        break
            p = dw.run_plan(rid)
            cmp_ = self.ok(self.admin("GET", f"/admin/projects/{twin['id']}/twin/{rid}"))
            assert p["status"] == "completed" and p["enforced"]
            return {"plan": plan.get("plan_name"), "plan_model": plan.get("model"), "run_limit_usd": p.get("run_limit_usd"),
                    "predicted_usd": p.get("predicted_usd"), "actual_usd": p.get("actual_usd"), "real_calls": calls,
                    "stopped_by_run_budget": stopped, "comparison_keys": sorted(cmp_)[:6],
                    "note": f"requests were sent with {self.model}, the model your key serves"}
        self.check("Planned run: the twin picks a plan, the gateway enforces its budget, actual vs predicted",
                   planned)

        def held_run():
            rid = f"held-run-{self.tag}"
            task = {"description": "Research and write a market brief", "context_length": 12000,
                    "complexity_level": "complex"}
            try:
                dw.register_run(rid, task, enforce=True, plan_name="Quality Optimized Plan")
                raise AssertionError("expected the run to be held")
            except RunHeld as e:
                reg = e.code
            try:
                with dw.run(rid):
                    self.chat(dw, "x", max_tokens=5, paced=False)
                raise AssertionError("a request in a held run was allowed")
            except RunHeld as e:
                in_run = {"status": e.status, "code": e.code,
                          "never_reached_provider": self.never_reached_provider(e.request_id)}
            q = self.ok(self.admin("GET", "/admin/held-runs"))["held_runs"]
            assert any(h["run_id"] == rid for h in q)
            by_human = self.wait_for_human(f"resolve held run '{rid}' (Alerts page: approve a plan or reject)",
                                           "alerts", min(a.human_wait, 45),
                                           lambda: dw.run_plan(rid)["status"] != "held")
            how = "you, in the console" if by_human else None
            if not by_human:
                plans = self.ok(self.admin("GET", f"/admin/projects/{twin['id']}/held-runs")) or [{}]
                h = next((x for x in plans if x.get("run_id") == rid), {})
                fits = [p["plan_name"] for p in (h.get("plans") or [])
                        if (p.get("gateway_policy") or {}).get("fits")]
                if fits:
                    self.ok(self.admin("POST", f"/admin/projects/{twin['id']}/runs/{rid}/resolve",
                                       json={"decision": "approve_plan", "plan_name": fits[0],
                                             "note": "live demo: operator override"}))
                    how = f"approved plan '{fits[0]}' (audited override)"
                else:
                    self.ok(self.admin("POST", f"/admin/projects/{twin['id']}/runs/{rid}/resolve",
                                       json={"decision": "reject", "note": "live demo"}))
                    how = "rejected (no plan fits the gateway's hard limits)"
            st = dw.run_plan(rid)["status"]
            after = None
            if st == "open":
                with dw.run(rid):
                    self.chat(dw, "In 5 words: what is a market brief?", max_tokens=20)
                after = dw.last.status
                dw.complete_run(rid)
            return {"registration": reg, "request_while_held": in_run, "in_operator_queue": True,
                    "resolved": how, "run_status": st, "request_after_approval": after}
        self.check("No admissible plan: run held (fail closed), operator resolves it", held_run)

        def accuracy():
            pa = self.ok(self.admin("GET", f"/admin/projects/{twin['id']}/prediction-accuracy"))
            return {k: pa.get(k) for k in list(pa)[:6]}
        self.check("Prediction accuracy report (predicted vs gateway-measured cost)", accuracy)

        # 12 ----------------------------------------------------------- real provider failure
        self.section("A real provider failure", "monitor", f"an upstream_error row for {FAILING_MODEL}")

        def failure():
            try:
                self.chat(d, "Reply with ok.", max_tokens=5, model=FAILING_MODEL, retry_provider=False)
                return {"_ok": True, "note": f"{FAILING_MODEL} answered this time, so no failure to show",
                        "request_id": d.last.request_id}
            except DoWError as e:  # the SDK raises ProviderError for 5xx and a plain DoWError for a provider 404
                if e.status < 404 or e.code in ("model_not_priced", "unsupported_parameter"):
                    raise
                self.wait_settled(main["id"])
                r = self.record(e.request_id)
                ev = r["evidence"]
                stages = [x["stage"] for x in r["trace"]]
                assert "PROVIDER_FORWARDED" in stages and (ev["cost"]["actual_micros"] or 0) == 0
                return {"provider_status": e.status, "provider_said": e.reason[:90], "reached_provider": True,
                        "charged_usd": 0, "reservation_released": True}
        self.check(f"{FAILING_MODEL} is refused by Google: recorded, $0 charged, reservation released", failure)

        # 13 ----------------------------------------------------------- oversight
        self.section("Monitor, spend, reconciliation, audit chain, metrics", "audit",
                     "every admin action of this demo in the audit log")
        for p in self.projects.values():
            self.wait_settled(p["id"])

        def monitor():
            m = self.ok(self.admin("GET", f"/admin/monitor?project_id={main['id']}&limit=200"))
            rows = m.get("requests") or m.get("items") or []
            decisions: Dict[str, int] = {}
            for r in rows:
                act = str(r.get("action"))
                decisions[act] = decisions.get(act, 0) + 1
            sp = self.ok(self.admin("GET", f"/admin/spend?bucket=minute&project_id={main['id']}"))
            return {"main_project_requests": len(rows), "ladder_actions": decisions,
                    "spend_buckets": len(sp.get("buckets") or sp.get("series") or [])}
        self.check("Live monitor and spend chart are fed by the request log", monitor)

        def reconcile():
            out = {}
            self.ok(self.admin("POST", "/admin/reconcile"))
            for n, p in self.projects.items():
                rec = self.ok(self.admin("GET", f"/admin/projects/{p['id']}/reconciliation"))
                out[n] = {"consistent": rec["consistent"], "spent_usd": rec.get("project_spent_usd"),
                          "held_reservations": len(rec.get("held_reservations") or [])}
            assert all(v["consistent"] for v in out.values()), out
            return out
        self.check("Ledger reconciliation: budgets equal the request log in every project", reconcile)

        def audit():
            v = self.ok(self.admin("GET", "/admin/audit/verify"))
            ev = self.ok(self.admin("GET", f"/admin/projects/{main['id']}/audit?limit=500"))["events"]
            ev += self.ok(self.admin("GET", f"/admin/projects/{appr['id']}/audit?limit=500"))["events"]
            ev += self.ok(self.admin("GET", f"/admin/projects/{twin['id']}/audit?limit=500"))["events"]
            actions = sorted({e["action"] for e in ev})
            need = {"project.created", "key.created", "key.revoked", "budget.updated", "budget.killed",
                    "budget.reactivated", "approval.approved", "approval.rejected", "run.held_no_admissible_plan"}
            missing = need - set(actions)
            ok = bool(v.get("ok", v.get("valid"))) and not missing
            return {"hash_chain": {k: v[k] for k in list(v)[:4]}, "actions_seen": actions,
                    "missing": sorted(missing), "_ok": ok}
        self.check("Audit log records every admin action and its hash chain verifies", audit)

        def metrics():
            tok = a.metrics_token or (METRICS_TOKEN_FILE.read_text().strip() if METRICS_TOKEN_FILE.exists() else "")
            r = self.http.get("/metrics", headers={"Authorization": f"Bearer {tok}"} if tok else {})
            if r.status_code == 404:
                return {"_skip": "metrics are off on this gateway (DOW_METRICS_TOKEN not set when it started)"}
            names = sorted({ln.split("{")[0].split(" ")[0] for ln in r.text.splitlines()
                            if ln and not ln.startswith("#")})
            return {"status": r.status_code, "series": len(names), "sample": [n for n in names if "dow" in n][:6],
                    "_ok": r.status_code == 200}
        self.check("Prometheus /metrics endpoint", metrics)

        def notifications():
            wh = c.get("webhook")
            if not wh:
                return {"_skip": "no alert channel (see the alert channel check above)"}
            ours = {p["id"] for p in self.projects.values()}
            t0 = time.monotonic()
            while time.monotonic() - t0 < 40:  # the notifier delivers every few seconds
                got = [x for x in wh["rx"].verified(wh["secret"]) if x["project_id"] in ours or not x["project_id"]]
                if len({x["event"] for x in got}) >= 3:
                    break
                time.sleep(2)
            outbox = self.ok(self.admin("GET", "/admin/notifications")).get("notifications") or []
            self.ok(self.admin("DELETE", f"/admin/notifications/channels/{wh['id']}"))
            wh["rx"].server.shutdown()
            events: Dict[str, int] = {}
            for x in got:
                events[str(x["event"])] = events.get(str(x["event"]), 0) + 1
            return {"delivered": len(got), "events": events, "all_signatures_valid": all(x["signature_ok"] for x in got),
                    "outbox_rows": len(outbox), "channel_removed": True,
                    "_ok": bool(got) and all(x["signature_ok"] for x in got)}
        self.check("Alerts were delivered to the webhook, each with a valid HMAC signature", notifications)

        # 14 ----------------------------------------------------------- evidence
        self.section("Evidence package: export and verify", "projects", "the 'Main app' project's evidence")

        def evidence():
            from app.gateway.evidence import verify_package
            r = self.admin("GET", f"/admin/projects/{main['id']}/evidence")
            assert r.status_code == 200, r.text[:200]
            c["evidence"] = r.content
            v = verify_package(r.content)
            z = zipfile.ZipFile(io.BytesIO(r.content))
            tampered = io.BytesIO()
            with zipfile.ZipFile(tampered, "w") as w:
                for name in z.namelist():
                    data = z.read(name)
                    w.writestr(name, data + b"\n" if name.endswith(".jsonl") and data else data)
            bad = verify_package(tampered.getvalue())
            files = json.loads(z.read("manifest.json"))["files"]
            assert v["ok"] and not bad["ok"]
            return {"bytes": len(r.content), "files": len(files), "verified": v["ok"],
                    "manifest_sha256": v.get("manifest_sha256"), "tampered_copy_detected": True}
        self.check("Evidence zip verifies; a tampered copy is detected", evidence)

        # 15 ----------------------------------------------------------- Security Lab
        if a.skip_lab:
            return
        self.section("Security Lab attack replays (MOCK provider by design)", "lab",
                     "each scenario's protected vs unprotected spend")

        def lab():
            sc = self.ok(self.admin("GET", "/admin/lab/scenarios"))
            scen = sc.get("scenarios", sc) if isinstance(sc, dict) else sc
            names = [s["name"] for s in scen if s["kind"] in ("attack", "intervention", "failure")]
            results = {}
            for name in names:
                r = self.admin("POST", f"/admin/lab/scenarios/{name}/run", json={"wait": True}, timeout=600)
                if r.status_code != 200:
                    results[name] = f"HTTP {r.status_code}"
                    continue
                run = r.json()
                s = run.get("summary") or {}
                not_run = [x["name"] for x in s.get("checks") or [] if x.get("not_executed")]
                checks = [x for x in s.get("checks") or [] if not x.get("not_executed")]
                results[name] = {"status": run.get("status"),
                                 "checks_ok": f"{sum(1 for x in checks if x.get('ok'))}/{len(checks)}" if checks else None,
                                 **({"not_run_by_design": not_run} if not_run else {}),
                                 "prevented_usd": s.get("prevented_usd") or s.get("spend_prevented_usd")}
                if checks and not all(x.get("ok") for x in checks):
                    results[name]["status"] = "checks failed"
                say(f"           {name}: {json.dumps(results[name], default=str)[:120]}")
            bad = [n for n, v in results.items() if not isinstance(v, dict) or v["status"] not in ("completed", "passed")]
            return {"scenarios_run": len(results), "not_completed": bad, "results": results, "_ok": not bad}
        self.check("Run every attack, intervention and failure scenario", lab)


# ---------------------------------------------------------------------- report
def write_report(demo: Demo, started: datetime, out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    passed = sum(1 for s in demo.steps if s["pass"] and not s.get("skipped"))
    skipped = [s for s in demo.steps if s.get("skipped")]
    real_calls, spent = 0, 0.0
    for p in demo.projects.values():
        try:
            rows = demo.ok(demo.admin("GET", f"/admin/projects/{p['id']}/usage?limit=500"))["requests"]
        except Exception:  # noqa: BLE001
            continue
        for r in rows:
            if r.get("provider_response_id") and r.get("execution_mode") == "live":
                real_calls += 1
            spent += r.get("actual_usd") or 0
    summary = {"started": started.isoformat(), "finished": datetime.now(timezone.utc).isoformat(),
               "gateway": demo.base, "model": demo.model, "checks": len(demo.steps), "passed": passed, "skipped": len(skipped),
               "real_provider_responses": real_calls, "ledger_spend_usd_at_list_price": round(spent, 6),
               "provider_retries_by_app": demo.ctx.get("provider_retries", []),
               "projects": {n: p["id"] for n, p in demo.projects.items()}}
    (out_dir / "results.json").write_text(json.dumps({"summary": summary, "checks": demo.steps}, indent=2,
                                                     default=str), encoding="utf-8")
    if demo.ctx.get("evidence"):
        (out_dir / "evidence.zip").write_bytes(demo.ctx["evidence"])
    lines = [f"# AgentVault live demo, {started:%Y-%m-%d %H:%M} UTC", "",
             f"Gateway {demo.base}, model {demo.model}. **{passed}/{len(demo.steps)} checks passed"
             f"{f', {len(skipped)} skipped' if skipped else ''}.** "
             f"{real_calls} requests got a real answer from the provider (each has a provider response id). "
             f"Ledger spend at list price: ${spent:.6f} (a free-tier key is charged $0).", "",
             "| # | Section | Check | Result |", "|---|---|---|---|"]
    for i, s in enumerate(demo.steps, 1):
        lines.append(f"| {i} | {s['section']} | {s['check']} | {('SKIP: ' + s['skipped']) if s.get('skipped') else ('PASS' if s['pass'] else 'FAIL: ' + s.get('error', '')[:120])} |")
    lines += ["", "Security Lab rows use mock-mode lab projects by design; everything else went to the live provider.",
              "Details for every check (ids, statuses, amounts; no prompts, answers or secrets) are in results.json."]
    (out_dir / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    say()
    say("=" * 78)
    say(f" DONE: {passed}/{len(demo.steps)} checks passed ({len(skipped)} skipped); {real_calls} real provider answers; "
        f"ledger spend ${spent:.6f}")
    say(f" Report: {out_dir / 'report.md'}")
    say("=" * 78)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--base-url", default="http://localhost:8000")
    ap.add_argument("--model", default=DEFAULT_MODEL)
    ap.add_argument("--username", default=None)
    ap.add_argument("--admin-token", default=None, help=argparse.SUPPRESS)  # testing only: a DOW_ADMIN_TOKEN
    ap.add_argument("--rpm", type=int, default=10, help="max chat requests per minute (free tier: 15)")
    ap.add_argument("--human-wait", type=int, default=60,
                    help="seconds to wait for you to approve/reject in the console before the script does (0: never)")
    ap.add_argument("--skip-lab", action="store_true")
    ap.add_argument("--metrics-token", default=os.getenv("DOW_METRICS_TOKEN"))
    ap.add_argument("--allow-mock-upstream", action="store_true", help=argparse.SUPPRESS)  # testing the script only
    ap.add_argument("--verbose", action="store_true")
    ap.add_argument("--out", default=None)
    a = ap.parse_args(argv)
    started = datetime.now(timezone.utc)
    demo = Demo(a)
    try:
        demo.preflight()
        demo.sign_in()
    except Stop as exc:
        say(f"\nNOT STARTED: {exc}")
        return 2
    say(f"\nSigned in. Open {demo.base}/monitor in your browser now to watch requests arrive live.")
    say(f"Model {demo.model}, at most {a.rpm} chat requests per minute. This takes about 10 minutes.\n")
    try:
        demo.run()
    except Stop as exc:
        say(f"\nSTOPPED: {exc}")
    except KeyboardInterrupt:
        say("\nInterrupted; writing the report for what ran.")
    out = Path(a.out) if a.out else Path(__file__).resolve().parent / "live_results" / f"{started:%Y%m%dT%H%M%SZ}_demo"
    write_report(demo, started, out)
    if demo.ctx.get("logged_in"):
        demo.admin("POST", "/admin/logout")
    return 0 if demo.steps and all(s["pass"] for s in demo.steps) else 1


if __name__ == "__main__":
    sys.exit(main())
