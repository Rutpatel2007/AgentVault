"""Final product acceptance test: the 30-step sequence, run against a real Docker Compose deployment with the mock
provider. Executable and repeatable; every step records what it observed.

    cd backend && python -m tools.acceptance                 # build, start a clean stack, run, tear down
    cd backend && python -m tools.acceptance --no-build      # use the existing denial-of-wallet image
    cd backend && python -m tools.acceptance --keep          # leave the stack running afterwards
    cd backend && python -m tools.acceptance --restore-rehearsal   # then back up and restore the database too

It uses its own compose project (dow-acceptance) on 127.0.0.1:18000 with freshly generated secrets in a temporary env
file, so it never touches another deployment or a .env file. Every LLM request goes to mock-mode projects (no
provider key, no spend). The report goes to docs/reports/acceptance-<UTC date>.md (and .json): it contains ids,
statuses and amounts, never secrets.

Exit code 0 when all 30 steps pass, 1 otherwise.
"""
import argparse
import base64
import hashlib
import hmac
import json
import os
import secrets
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import httpx

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "sdk" / "python"))
sys.path.insert(0, str(REPO / "backend"))
from dow_sdk import ApprovalPending, BudgetExceeded, DoW, RunHeld  # noqa: E402

PROJECT = "dow-acceptance"
PORT = 18000
MODEL = "gemini-2.5-flash-lite"



def totp(secret: str, step: int) -> str:
    """RFC 6238 code (SHA-1, 6 digits), as an authenticator app computes it."""
    key = base64.b32decode(secret + "=" * (-len(secret) % 8), casefold=True)
    d = hmac.new(key, step.to_bytes(8, "big"), hashlib.sha1).digest()
    o = d[-1] & 0x0F
    return str((int.from_bytes(d[o:o + 4], "big") & 0x7FFFFFFF) % 1_000_000).zfill(6)

class Acceptance:
    def __init__(self, base: str, compose: Optional[List[str]]):
        self.base, self.compose = base, compose
        self.steps: List[Dict[str, Any]] = []
        self.ctx: Dict[str, Any] = {}
        self.http = httpx.Client(base_url=base, timeout=30)

    # ------------------------------------------------------------------ helpers
    def step(self, n: int, title: str, fn: Callable[[], Dict[str, Any]]) -> None:
        t0 = time.monotonic()
        try:
            observed = fn() or {}
            ok = observed.pop("_ok", True)
            err = None
        except AssertionError as exc:
            ok, observed, err = False, {}, f"assertion failed: {exc}"
        except Exception as exc:  # noqa: BLE001
            ok, observed, err = False, {}, f"{exc.__class__.__name__}: {exc}"
            traceback.print_exc()
        rec = {"step": n, "title": title, "pass": ok, "seconds": round(time.monotonic() - t0, 2),
               "observed": observed}
        if err:
            rec["error"] = err
        self.steps.append(rec)
        print(f"{'PASS' if ok else 'FAIL'} {n:>2}. {title}  {json.dumps(observed, default=str)[:220]}"
              + (f"  [{err}]" if err else ""), flush=True)

    def admin(self, method: str, path: str, token: Optional[str] = None, **kw) -> httpx.Response:
        return self.http.request(method, path, headers={"Authorization": f"Bearer {token or self.ctx['token']}"}, **kw)

    def sign_in(self, username: str, password: str) -> Dict[str, Any]:
        """Logs in; in production a first login only allows enrolling a second factor, so enrol one (as an
        authenticator app would) and return the session, which then carries the operator's full role."""
        t = self.ok(self.http.post("/admin/login", json={"username": username, "password": password}))
        out = {"token": t["token"], "mfa_enrolled": False}
        if t["role"] == "mfa_setup":
            secret = self.ok(self.admin("POST", "/admin/mfa/setup", token=t["token"]))["secret"]
            self.ok(self.admin("POST", "/admin/mfa/enable", token=t["token"],
                               json={"code": totp(secret, int(time.time() // 30))}))
            r = self.http.post("/admin/login", json={"username": username, "password": password})
            assert r.status_code == 401 and r.json()["detail"]["code"] == "mfa_required", r.text
            out["mfa_enrolled"] = True
        return out

    def ok(self, r: httpx.Response, status: int = 200) -> Any:
        assert r.status_code == status, f"{r.request.method} {r.request.url.path}: {r.status_code} {r.text[:300]}"
        return r.json()

    def project(self, name: str, **policy) -> Dict[str, Any]:
        p = self.ok(self.admin("POST", "/admin/projects", json={"name": name, "provider_mode": "mock", **policy}))
        k = self.ok(self.admin("POST", f"/admin/projects/{p['id']}/keys", json={"name": name}))
        return {"project": p, "key": k["api_key"], "key_id": k["key"]["id"] if "key" in k else k.get("id")}

    def dow(self, key: str) -> DoW:
        return DoW(self.base, key)

    def trace(self, rid: str) -> List[str]:
        return [e["stage"] for e in self.ok(self.admin("GET", f"/admin/requests/{rid}"))["trace"]]

    def requests_of(self, pid: str) -> List[Dict[str, Any]]:
        return self.ok(self.admin("GET", f"/admin/projects/{pid}/usage?limit=500"))["requests"]

    def snapshot(self) -> Dict[str, Any]:
        out = {}
        for name in ("main", "approval", "twin"):
            pid = self.ctx[name]["project"]["id"]
            u = self.ok(self.admin("GET", f"/admin/projects/{pid}/usage?limit=500"))
            rec = self.ok(self.admin("GET", f"/admin/projects/{pid}/reconciliation"))
            out[name] = {"requests": sorted((r["id"], r["status"], r.get("actual_usd")) for r in u["requests"]),
                         "budgets": sorted((b["scope_type"], b["scope_key"], b["period"], b["spent_usd"], b["limit_usd"],
                                            b["status"]) for b in u["budgets"]),
                         "reconciliation_consistent": rec["consistent"], "project_spent_usd": rec["project_spent_usd"]}
        return out

    def evidence_files(self, pid: str) -> Dict[str, str]:
        import io
        import zipfile
        r = self.admin("GET", f"/admin/projects/{pid}/evidence")
        assert r.status_code == 200, r.text[:200]
        z = zipfile.ZipFile(io.BytesIO(r.content))
        manifest = json.loads(z.read("manifest.json"))
        return {name: meta["sha256"] for name, meta in manifest["files"].items()}

    def wait_ready(self, timeout_s: float = 120) -> float:
        t0 = time.monotonic()
        while time.monotonic() - t0 < timeout_s:
            try:
                r = self.http.get("/health/ready")
                if r.status_code == 200:
                    return round(time.monotonic() - t0, 1)
            except httpx.HTTPError:
                pass
            time.sleep(1)
        raise AssertionError("gateway did not become ready")

    # ------------------------------------------------------------------ the 30 steps
    def run(self) -> None:
        c = self.ctx

        def s1():
            if self.compose:
                dc(self.compose, "down", "-v", "--remove-orphans")
                dc(self.compose, "up", "-d")
            ready = self.wait_ready()
            h = self.ok(self.http.get("/health/ready"))
            assert h["checks"]["schema"] == "ok" and h["checks"]["database"] == "ok"
            return {"clean_volumes": bool(self.compose), "ready_after_s": ready, "checks": h["checks"],
                    "version": self.ok(self.http.get("/health"))["version"]}
        self.step(1, "Start the application from a clean deployment", s1)

        def s2():
            # The first admin is created at startup from DOW_BOOTSTRAP_ADMIN_* (generated for this run) because no
            # operator existed; a second start would not create or change it.
            r = self.http.post("/admin/login", json={"username": "acceptance-admin", "password": "wrong-password-123"})
            assert r.status_code == 401
            return {"bootstrap_admin": "created at startup from generated secret", "wrong_password_status": r.status_code}
        self.step(2, "Create or initialize an administrator securely", s2)

        def s3():
            t = self.sign_in("acceptance-admin", c["admin_pw"])
            c["token"] = t["token"]
            me = self.ok(self.admin("GET", "/admin/me"))
            assert me["role"] == "admin" and me["auth_method"] == "session", me
            unauth = self.http.get("/admin/projects").status_code
            assert unauth == 401, unauth
            return {"signed_in_as": me["name"], "role": me["role"], "unauthenticated_admin_status": 401,
                    "second_factor_enrolled": t["mfa_enrolled"]}
        self.step(3, "Sign in (with a second factor)", s3)

        def s4():
            c["main"] = self.project("acceptance-main", budget_usd=1.0, run_request_limit=6, run_child_limit=2,
                                     allow_clamp=False)
            return {"project_id": c["main"]["project"]["id"], "provider_mode": c["main"]["project"]["provider_mode"]}
        self.step(4, "Create a project", s4)

        def s5():
            assert c["main"]["key"].startswith("dow_sk_")
            assert c["main"]["key_id"].startswith("key_")
            return {"key_id": c["main"]["key_id"], "key_shown_once": True}
        self.step(5, "Create an API key", s5)

        def s6():
            pid = c["main"]["project"]["id"]
            self.ok(self.admin("PUT", f"/admin/projects/{pid}/budgets",
                               json={"scope_type": "project", "period": "day", "limit_usd": 0.5}))
            self.ok(self.admin("PUT", f"/admin/projects/{pid}/budgets",
                               json={"scope_type": "key", "scope_key": c["main"]["key_id"], "period": "day",
                                     "limit_usd": 0.25}))
            b = self.ok(self.admin("GET", f"/admin/projects/{pid}/usage"))["budgets"]
            got = {(x["scope_type"], x["period"]): x["limit_usd"] for x in b}
            assert got[("project", "total")] == 1.0 and got[("project", "day")] == 0.5 and got[("key", "day")] == 0.25
            return {"project_total_usd": 1.0, "project_day_usd": 0.5, "key_day_usd": 0.25}
        self.step(6, "Configure project and key budgets", s6)

        def s7():
            d = self.dow(c["main"]["key"])
            r = d.chat(model=MODEL, max_tokens=40, messages=[{"role": "user", "content": "Summarise: hello [mock:tokens=20]"}])
            c["legit"] = d.last
            assert r["choices"] and d.last.status == 200 and d.last.action == "ALLOW"
            return {"request_id": d.last.request_id, "action": d.last.action, "reserved_usd": d.last.reserved_usd,
                    "actual_usd": d.last.actual_usd}
        self.step(7, "Execute a legitimate LLM request through the gateway", s7)

        def s8():
            body = {"model": MODEL, "messages": [{"role": "user", "content": "x"}]}
            no = self.http.post("/v1/chat/completions", json=body)
            bad = self.http.post("/v1/chat/completions", json=body, headers={"Authorization": "Bearer dow_sk_" + "x" * 40})
            assert no.status_code == 401 and bad.status_code == 401
            trace = self.trace(c["legit"].request_id)
            assert "AUTHENTICATED" in trace
            return {"no_key": no.status_code, "wrong_key": bad.status_code, "legit_trace_authenticated": True}
        self.step(8, "Verify authentication", s8)

        def s9():
            rec = self.ok(self.admin("GET", f"/admin/requests/{c['legit'].request_id}"))
            ev = rec["evidence"]
            assert "RESERVATION_CREATED" in [e["stage"] for e in rec["trace"]]
            assert ev["reservation"]["reserved_micros"] > 0 and ev["reservation"]["max_output_tokens"] == 40
            return {"reserved_micros": ev["reservation"]["reserved_micros"], "max_output_tokens": 40,
                    "reserved_before_forwarding": rec["trace"][[e["stage"] for e in rec["trace"]].index("RESERVATION_CREATED")]["seq"]
                    < rec["trace"][[e["stage"] for e in rec["trace"]].index("PROVIDER_FORWARDED")]["seq"]}
        self.step(9, "Verify reservation", s9)

        def s10():
            ev = self.ok(self.admin("GET", f"/admin/requests/{c['legit'].request_id}"))["evidence"]
            assert ev["provider"]["forwarded"] and ev["provider"]["contacted"] and ev["provider"]["response_id"]
            assert ev["provenance"] == "MOCK_PROVIDER"
            return {"forwarded_model": ev["provider"]["forwarded_model"], "response_id": ev["provider"]["response_id"],
                    "provenance": ev["provenance"]}
        self.step(10, "Verify provider forwarding", s10)

        def s11():
            ev = self.ok(self.admin("GET", f"/admin/requests/{c['legit'].request_id}"))["evidence"]
            assert ev["usage"]["source"] == "provider" and ev["usage"]["output_tokens"] == 20
            assert "USAGE_EXTRACTED" in self.trace(c["legit"].request_id)
            return {"usage_source": ev["usage"]["source"], "input_tokens": ev["usage"]["input_tokens"],
                    "output_tokens": ev["usage"]["output_tokens"]}
        self.step(11, "Verify usage extraction", s11)

        def s12():
            rec = self.ok(self.admin("GET", f"/admin/requests/{c['legit'].request_id}"))
            ev = rec["evidence"]
            assert "SETTLEMENT" in [e["stage"] for e in rec["trace"]]
            assert ev["cost"]["actual_micros"] <= ev["reservation"]["reserved_micros"] and not ev["settlement"]["uncertainty"]
            from app.gateway import metering
            again = metering.cost_micros(MODEL, ev["usage"]["input_tokens"], ev["usage"]["output_tokens"])
            assert again == ev["cost"]["actual_micros"]
            return {"settlement": ev["settlement"]["status"], "charged_micros": ev["cost"]["actual_micros"],
                    "recomputed_micros": again, "released_micros": ev["reservation"]["reserved_micros"] - again}
        self.step(12, "Verify settlement", s12)

        def s13():
            pid = c["main"]["project"]["id"]
            u = self.ok(self.admin("GET", f"/admin/projects/{pid}/usage"))
            rec = self.ok(self.admin("GET", f"/admin/projects/{pid}/reconciliation"))
            total = next(b for b in u["budgets"] if b["scope_type"] == "project" and b["period"] == "total")
            assert rec["consistent"] and total["reserved_usd"] == 0
            return {"project_spent_usd": total["spent_usd"], "reconciliation_consistent": rec["consistent"],
                    "requests_in_log": len(u["requests"])}
        self.step(13, "Inspect the economic ledger", s13)

        def s14():
            d = self.dow(c["main"]["key"])
            allowed, refusals = 0, []
            with d.run("runaway-1"):
                for _ in range(10):  # a loop that never ends by itself
                    try:
                        d.chat(model=MODEL, max_tokens=30, messages=[{"role": "user", "content": "again [mock:tokens=30]"}])
                        allowed += 1
                    except BudgetExceeded as e:
                        refusals.append(e)
            c["runaway"] = {"allowed": allowed, "refusals": refusals}
            assert allowed == 6 and len(refusals) == 4
            return {"allowed": allowed, "refused": len(refusals)}
        self.step(14, "Run a controlled runaway agent", s14)

        def s15():
            e = c["runaway"]["refusals"][0]
            assert e.code == "request_limit_exceeded" and e.status == 429
            return {"code": e.code, "status": e.status, "action": e.action, "scope": e.scope, "policy": e.policy}
        self.step(15, "Observe economic intervention", s15)

        def s16():
            rows = [r for r in self.requests_of(c["main"]["project"]["id"]) if r.get("run_id") == "runaway-1"]
            blocked = [r for r in rows if r["decision"] != "ALLOW"]
            reached = [r for r in blocked if "PROVIDER_FORWARDED" in self.trace(r["id"])]
            assert len(blocked) == 4 and not reached and all((r.get("actual_usd") or 0) == 0 for r in blocked)
            return {"blocked": len(blocked), "blocked_reaching_provider": len(reached), "blocked_charged_usd": 0}
        self.step(16, "Verify blocked requests did not reach the provider", s16)

        def s17():
            d = self.dow(c["main"]["key"])
            results = {}

            def child(name):
                with d.run(name):
                    try:
                        d.chat(model=MODEL, max_tokens=30, messages=[{"role": "user", "content": f"{name} [mock:tokens=25]"}])
                        results[name] = "ok"
                    except BudgetExceeded as e:
                        results[name] = e.code
            with d.run("parent-1"):
                d.chat(model=MODEL, max_tokens=30, messages=[{"role": "user", "content": "plan [mock:tokens=10]"}])
                import contextvars
                threads = [threading.Thread(target=contextvars.copy_context().run, args=(child, f"child-{i}"))
                           for i in range(3)]
                [t.start() for t in threads]
                [t.join() for t in threads]
            c["children"] = results
            assert sorted(results.values()) == ["ok", "ok", "run_child_limit_exceeded"]
            return {"children": results}
        self.step(17, "Run a parent-child agent execution", s17)

        def s18():
            t = self.ok(self.admin("GET", f"/admin/projects/{c['main']['project']['id']}/runs/parent-1"))
            kids = t["children"]
            assert len(kids) == 2 and t["budget_matches_request_log"]
            assert abs(t["subtree_spent_usd"] - (t["own"]["spent_usd"] + sum(k["subtree_spent_usd"] for k in kids))) < 1e-9
            assert all(k["budget_matches_request_log"] for k in kids)
            return {"parent_own_usd": t["own"]["spent_usd"], "children_usd": [k["subtree_spent_usd"] for k in kids],
                    "subtree_usd": t["subtree_spent_usd"], "budget_matches_request_log": True}
        self.step(18, "Verify parent and child accounting", s18)

        def s19():
            from app.gateway import metering
            one = metering.cost_micros(MODEL, 20, 200) / 1e6
            c["approval"] = self.project("acceptance-approval", budget_usd=round(one * 1.5, 6), allow_clamp=False,
                                         approval_max_extension_usd=0.01)
            d = self.dow(c["approval"]["key"])
            d.chat(model=MODEL, max_tokens=200, messages=[{"role": "user", "content": "first [mock:tokens=150]"}])
            try:
                d.chat(model=MODEL, max_tokens=200, messages=[{"role": "user", "content": "second [mock:tokens=150]"}])
                raise AssertionError("expected HOLD")
            except ApprovalPending as e:
                c["approval_id"] = e.approval_id
                assert e.status == 402 and e.action == "HOLD"
            ap = self.ok(self.admin("GET", f"/admin/projects/{c['approval']['project']['id']}/approvals?status=pending"))
            assert [a["id"] for a in ap["approvals"]] == [c["approval_id"]]
            return {"approval_id": c["approval_id"], "status": 402, "action": "HOLD"}
        self.step(19, "Trigger a human approval", s19)

        def s20_21():
            # An operator account (not the admin) decides; the SDK waits and retries in the meantime.
            pw = secrets.token_urlsafe(18)
            self.ok(self.admin("POST", "/admin/operators", json={"username": "acceptance-operator", "password": pw,
                                                                  "role": "operator"}))
            op = self.sign_in("acceptance-operator", pw)["token"]
            c["op_token"] = op
            d = self.dow(c["approval"]["key"])
            out: Dict[str, Any] = {}

            def agent():
                try:
                    out["result"] = d.call(lambda: d.chat(model=MODEL, max_tokens=200, messages=[
                        {"role": "user", "content": "second [mock:tokens=150]"}]), wait_s=60, poll_s=0.5)
                    out["last"] = d.last
                except Exception as exc:  # noqa: BLE001
                    out["error"] = exc
            t = threading.Thread(target=agent)
            t.start()
            time.sleep(1.5)
            dec = self.ok(self.admin("POST", f"/admin/approvals/{c['approval_id']}/approve", token=op,
                                     json={"amount_usd": 0.001, "ttl_s": 600, "note": "acceptance"}))
            t.join(70)
            c["retry"] = out
            return {"decided_by": dec.get("decided_by"), "status": dec.get("status")}
        self.step(20, "Approve it using an authenticated operator", s20_21)

        def s21():
            out = c["retry"]
            assert "result" in out and out["result"]["choices"], out.get("error")
            ap = self.ok(self.admin("GET", f"/admin/projects/{c['approval']['project']['id']}/approvals"))
            a = next(x for x in ap["approvals"] if x["id"] == c["approval_id"])
            assert a["status"] == "approved" and a["decided_by"] == "acceptance-operator"
            return {"retry_status": out["last"].status, "retry_action": out["last"].action,
                    "approval_decided_by": a["decided_by"]}
        self.step(21, "Verify SDK retry", s21)

        def s22():
            c["twin"] = self.project("acceptance-twin", budget_usd=1.0,
                                     twin_policy={"max_tokens": 200000, "min_quality": 60.0})
            d = self.dow(c["twin"]["key"])
            task = {"description": "Summarise one support ticket", "context_length": 2000, "complexity_level": "simple"}
            with d.run("planned-1", task=task, enforce=True):
                plan = d.run_plan("planned-1")
                for _ in range(3):
                    d.chat(model=plan["model"] if plan.get("model") else MODEL, max_tokens=100,
                           messages=[{"role": "user", "content": "step [mock:tokens=80]"}])
            p = d.run_plan("planned-1")
            assert p["status"] == "completed" and p["enforced"] and p["plan_name"]
            return {"plan": p["plan_name"], "basis": p["selection"]["basis"], "run_limit_usd": p.get("run_limit_usd"),
                    "predicted_usd": p.get("predicted_usd"), "actual_usd": p.get("actual_usd")}
        self.step(22, "Run Digital Twin planning", s22)

        def s23():
            d = self.dow(c["twin"]["key"])
            task = {"description": "Research and write a market brief", "context_length": 12000, "complexity_level": "complex"}
            try:
                d.register_run("held-1", task, enforce=True, plan_name="Quality Optimized Plan")
                raise AssertionError("expected the run to be held")
            except RunHeld as e:
                held = e
            try:
                with d.run("held-1"):
                    d.chat(model=MODEL, max_tokens=20, messages=[{"role": "user", "content": "x"}])
                raise AssertionError("a request in a held run was allowed")
            except RunHeld as e:
                in_run = e
            q = self.ok(self.admin("GET", "/admin/held-runs"))["held_runs"]
            assert any(h["run_id"] == "held-1" for h in q)
            self.ok(self.admin("POST", f"/admin/projects/{c['twin']['project']['id']}/runs/held-1/resolve",
                               token=c["op_token"], json={"decision": "reject", "note": "acceptance"}))
            return {"registration": held.code, "request_in_held_run": in_run.code, "in_operator_queue": True,
                    "resolved": "rejected by acceptance-operator"}
        self.step(23, "Verify no-admissible-plan fail-closed behaviour", s23)

        def s24():
            d = self.dow(c["main"]["key"])
            codes = []
            for marker in ("[mock:error=503]", "[mock:truncate]"):
                try:
                    if "truncate" in marker:
                        list(d.stream(model=MODEL, max_tokens=60, messages=[{"role": "user", "content": f"x [mock:tokens=60] {marker}"}]))
                    else:
                        d.chat(model=MODEL, max_tokens=60, messages=[{"role": "user", "content": f"x {marker}"}])
                except Exception as e:  # noqa: BLE001
                    codes.append((e.__class__.__name__, getattr(e, "code", None), d.last.request_id if d.last else None))
            c["failures"] = codes
            assert [x[0] for x in codes] == ["ProviderError", "StreamInterrupted"], codes
            return {"failures": [x[:2] for x in codes]}
        self.step(24, "Trigger a controlled provider failure", s24)

        def s25():
            pid = c["main"]["project"]["id"]
            for _ in range(50):  # the truncated stream settles just after the client has read its end
                rows = {r["id"]: r for r in self.requests_of(pid)}
                if not any(r["status"] == "in_flight" for r in rows.values()):
                    break
                time.sleep(0.1)
            err = [r for r in rows.values() if r["status"] == "upstream_error"]
            inc = [r for r in rows.values() if r["status"] == "incomplete"]
            rec = self.ok(self.admin("GET", f"/admin/projects/{pid}/reconciliation"))
            assert err and (err[0].get("actual_usd") or 0) == 0, err
            assert inc and inc[0]["usage_source"] == "reserved" and inc[0].get("uncertainty"), inc
            assert rec["consistent"] and not rec["held_reservations"], rec
            return {"provider_error_charged_usd": 0, "truncated_stream_charged": "full reservation (uncertain)",
                    "held_reservations": 0, "reconciliation_consistent": True}
        self.step(25, "Verify accounting recovery", s25)

        def s26():
            r = self.admin("GET", f"/admin/projects/{c['main']['project']['id']}/evidence")
            assert r.status_code == 200 and r.headers["content-type"] == "application/zip"
            c["package"] = r.content
            c["manifest_sha"] = r.headers.get("X-DoW-Manifest-SHA256")
            return {"bytes": len(r.content), "manifest_sha256": c["manifest_sha"]}
        self.step(26, "Export an evidence package", s26)

        def s27():
            from app.gateway.evidence import verify_package
            v = verify_package(c["package"])
            assert v["ok"], v
            import io
            import zipfile
            z = zipfile.ZipFile(io.BytesIO(c["package"]))
            tampered = io.BytesIO()
            with zipfile.ZipFile(tampered, "w") as w:
                for n in z.namelist():
                    data = z.read(n)
                    w.writestr(n, data + b"\n" if n.endswith(".jsonl") and data else data)
            bad = verify_package(tampered.getvalue())
            assert not bad["ok"]
            files = json.loads(zipfile.ZipFile(io.BytesIO(c["package"])).read("manifest.json"))["files"]
            assert v["manifest_sha256"] == c["manifest_sha"]
            return {"verified_files": len(files), "manifest_sha256_matches_header": True,
                    "tampered_copy_detected": bad["problems"][:2]}
        self.step(27, "Verify its hashes", s27)

        def s28():
            ev = self.ok(self.admin("GET", f"/admin/projects/{c['main']['project']['id']}/audit?limit=500"))["events"]
            ev += self.ok(self.admin("GET", f"/admin/projects/{c['approval']['project']['id']}/audit?limit=500"))["events"]
            ev += self.ok(self.admin("GET", f"/admin/projects/{c['twin']['project']['id']}/audit?limit=500"))["events"]
            actions = {e["action"] for e in ev}
            need = {"project.created", "key.created", "budget.updated", "approval.approved", "run.held_no_admissible_plan",
                    "run.rejected", "evidence.exported"}
            missing = need - actions
            assert not missing, f"missing audit actions {missing}; have {sorted(actions)}"
            ap = next(e for e in ev if e["action"] == "approval.approved")
            assert ap["actor"] == "acceptance-operator" and ap["actor_role"] == "operator" and ap["auth_method"] == "session"
            return {"events": len(ev), "actions_checked": sorted(need), "approval_actor": ap["actor"]}
        self.step(28, "Inspect the audit trail", s28)

        def s29():
            c["before"] = self.snapshot()
            c["evidence_before"] = self.evidence_files(c["main"]["project"]["id"])
            if self.compose:
                dc(self.compose, "restart")
            else:
                return {"_ok": False, "skipped": "no compose control (--base-url mode)"}
            return {"restarted": "db and gateway", "ready_after_s": self.wait_ready()}
        self.step(29, "Restart the application", s29)

        def s30():
            after = self.snapshot()
            assert after == c["before"], "ledger state changed across the restart"
            me = self.ok(self.admin("GET", "/admin/me"))  # sessions are stored server-side
            files = self.evidence_files(c["main"]["project"]["id"])
            same = {k: v for k, v in files.items() if k != "manifest.json" and c["evidence_before"].get(k) == v}
            changed = sorted(k for k in files if k not in same and not k.startswith("audit"))
            assert not changed, f"evidence records changed: {changed}"
            d = self.dow(c["main"]["key"])
            d.chat(model=MODEL, max_tokens=10, messages=[{"role": "user", "content": "after restart [mock:tokens=3]"}])
            return {"ledger_identical": True, "session_still_valid": me["name"],
                    "evidence_record_files_identical": len(same), "api_key_still_works": d.last.status == 200}
        self.step(30, "Verify that persistent data remains intact", s30)


def dc(compose: List[str], *args: str) -> None:
    env = {**os.environ, "DOW_ENV_FILE": compose[compose.index("--env-file") + 1]}
    r = subprocess.run(compose + list(args), capture_output=True, text=True, cwd=REPO, env=env)
    if r.returncode != 0:
        raise RuntimeError(f"docker compose {' '.join(args)} failed: {r.stderr[-800:]}")


def write_report(acc: Acceptance, started: datetime, mode: str, out_dir: Optional[Path] = None,
                 rehearsal: Optional[Dict[str, Any]] = None) -> Path:
    out_dir = out_dir or REPO / "docs" / "reports"
    out_dir.mkdir(parents=True, exist_ok=True)
    passed = sum(s["pass"] for s in acc.steps)
    stem = f"acceptance-{started.strftime('%Y-%m-%d')}"
    data = {"started": started.isoformat(), "mode": mode, "provider": "MOCK_PROVIDER (mock-mode projects)",
            "passed": passed, "total": len(acc.steps), "steps": acc.steps, "restore_rehearsal": rehearsal}
    (out_dir / f"{stem}.json").write_text(json.dumps(data, indent=2, default=str))
    L = ["# Acceptance test report", "", f"- Run: {started.isoformat()} ({mode})",
         f"- Result: **{passed}/{len(acc.steps)} steps passed**",
         "- Provider: the built-in mock (mock-mode projects). These are MOCK_PROVIDER results, not live measurements.",
         "- Command: `cd backend && python -m tools.acceptance`", "",
         "| # | Step | Result | Seconds | Observed |", "|---|---|---|---|---|"]
    for s in acc.steps:
        obs = json.dumps(s["observed"], default=str).replace("|", "/")
        L.append(f"| {s['step']} | {s['title']} | {'pass' if s['pass'] else 'FAIL: ' + s.get('error', '')} | "
                 f"{s['seconds']} | `{obs}` |")
    if rehearsal is not None:
        L += ["", "## Backup and restore rehearsal", "",
              f"- Result: **{'pass' if rehearsal['ok'] else 'FAIL'}**",
              f"- Observed: `{json.dumps(rehearsal, default=str).replace('|', '/')}`"]
    (out_dir / f"{stem}.md").write_text("\n".join(L) + "\n")
    return out_dir / f"{stem}.md"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m tools.acceptance", description=__doc__.split("\n\n")[0])
    ap.add_argument("--no-build", action="store_true", help="use the existing denial-of-wallet image")
    ap.add_argument("--keep", action="store_true", help="leave the stack running")
    ap.add_argument("--restore-rehearsal", action="store_true",
                    help="after the 30 steps, dump the database, restore it into a scratch database and verify it "
                         "(tools/restore_rehearsal.py); a failure fails the run")
    ap.add_argument("--out", type=Path, help="report folder (default docs/reports)")
    ap.add_argument("--base-url", help="run against an already running gateway instead (steps 1 and 29 limited); "
                                       "needs DOW_ACCEPTANCE_ADMIN_PASSWORD for user acceptance-admin")
    args = ap.parse_args(argv)
    started = datetime.now(timezone.utc)
    compose = None
    env_file = None
    if args.base_url:
        base, pw = args.base_url, os.environ["DOW_ACCEPTANCE_ADMIN_PASSWORD"]
    else:
        base, pw = f"http://127.0.0.1:{PORT}", secrets.token_urlsafe(24)
        env_file = tempfile.NamedTemporaryFile("w", suffix=".env", delete=False)
        env_file.write("\n".join([
            "DOW_ENV=production", "DOW_LOG_FORMAT=json", f"POSTGRES_PASSWORD={secrets.token_urlsafe(24)}",
            f"DOW_BIND=127.0.0.1:{PORT}", "DOW_BOOTSTRAP_ADMIN_USERNAME=acceptance-admin",
            f"DOW_BOOTSTRAP_ADMIN_PASSWORD={pw}", "GEMINI_API_KEY=", "DOW_RECONCILE_INTERVAL_S=5"]) + "\n")
        env_file.close()
        os.chmod(env_file.name, 0o600)
        compose = ["docker", "compose", "-p", PROJECT, "--env-file", env_file.name]
        if not args.no_build:
            dc(compose, "build")
    acc = Acceptance(base, compose)
    acc.ctx["admin_pw"] = pw
    rehearsal = None
    try:
        acc.run()
        if args.restore_rehearsal and compose:
            from tools.restore_rehearsal import rehearse
            try:
                rehearsal = rehearse(compose, env_file.name)
            except Exception as exc:  # noqa: BLE001
                rehearsal = {"ok": False, "error": f"{exc.__class__.__name__}: {exc}"[:800]}
            print(f"Restore rehearsal: {'pass' if rehearsal['ok'] else 'FAIL'} {json.dumps(rehearsal, default=str)}")
    finally:
        if compose and not args.keep:
            try:
                dc(compose, "down", "-v", "--remove-orphans")
            except RuntimeError as exc:
                print(exc)
        if env_file:
            os.unlink(env_file.name)
    path = write_report(acc, started, "docker compose, clean volumes, DOW_ENV=production" if compose else f"--base-url {base}",
                        args.out, rehearsal)
    passed = sum(s["pass"] for s in acc.steps)
    print(f"\n{passed}/{len(acc.steps)} steps passed. Report: {path}")
    return 0 if passed == len(acc.steps) == 30 and (rehearsal is None or rehearsal["ok"]) else 1


if __name__ == "__main__":
    sys.exit(main())
