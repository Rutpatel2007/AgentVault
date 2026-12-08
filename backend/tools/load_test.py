"""Multi-replica load test: several gateway replicas share one Postgres; concurrent traffic must never overspend a
budget, and the firewall's own latency is measured.

    cd backend && python -m tools.load_test                    # build, 4 replicas, run, tear down
    cd backend && python -m tools.load_test --no-build --replicas 3 --requests 2000 --concurrency 64

It starts its own compose project (dow-loadtest, replicas on 127.0.0.1:18101...) in production mode with generated
secrets, and sends traffic only to mock-mode projects (the built-in mock provider: no provider key, no spend).

Part 1, budget race: one project whose total budget fits a few dozen worst-case reservations receives many times that
many requests at once, spread across every replica, with a simulated provider delay so reservations overlap. Checks:
spend never exceeds the limit, nothing stays reserved, every refused request was refused before the provider, the
ledger reconciles, and each replica's /metrics agrees with what was sent.

Part 2, overhead: a project with ample budget receives N requests at concurrency C across the replicas. Reports
throughput and the distribution of X-DoW-Overhead-Ms (receive to forward: authentication, policy, reservation) and of
end-to-end latency. Numbers are from this machine and the mock provider: they measure the gateway, not a provider.

Writes docs/reports/load-test-<UTC date>.md and .json (or --out). Exit 0 when every check passes."""
import argparse
import asyncio
import json
import os
import re
import secrets
import statistics
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "backend"))
from tools.acceptance import Acceptance  # noqa: E402

PROJECT = "dow-loadtest"
FIRST_PORT = 18101
MODEL = "gemini-2.5-flash-lite"


def dc(compose: List[str], env_file: str, *args: str) -> str:
    r = subprocess.run(compose + list(args), capture_output=True, text=True, cwd=REPO,
                       env={**os.environ, "DOW_ENV_FILE": env_file})
    if r.returncode != 0:
        raise RuntimeError(f"docker compose {' '.join(args)} failed: {r.stderr[-800:]}")
    return r.stdout


def pct(values: List[float], p: float) -> Optional[float]:
    if not values:
        return None
    s = sorted(values)
    return round(s[min(len(s) - 1, max(0, int(round(p / 100 * len(s) + 0.5)) - 1))], 2)


def dist(values: List[float]) -> Dict[str, Any]:
    return {"n": len(values), "p50": pct(values, 50), "p95": pct(values, 95), "p99": pct(values, 99),
            "max": round(max(values), 2) if values else None,
            "mean": round(statistics.fmean(values), 2) if values else None}


async def fire(bases: List[str], key: str, n: int, concurrency: int, content: str, max_tokens: int,
               run_prefix: Optional[str] = None) -> List[Dict[str, Any]]:
    sem = asyncio.Semaphore(concurrency)
    out: List[Dict[str, Any]] = []
    clients = [httpx.AsyncClient(base_url=b, timeout=60, limits=httpx.Limits(max_connections=concurrency))
               for b in bases]

    async def one(i: int) -> None:
        c = clients[i % len(clients)]
        headers = {"Authorization": f"Bearer {key}"}
        if run_prefix:
            headers["X-DoW-Run"] = f"{run_prefix}-{i}"
        body = {"model": MODEL, "max_tokens": max_tokens, "messages": [{"role": "user", "content": content}]}
        async with sem:
            t0 = time.perf_counter()
            try:
                r = await c.post("/v1/chat/completions", json=body, headers=headers)
                rec = {"i": i, "replica": i % len(clients), "status": r.status_code,
                       "ms": (time.perf_counter() - t0) * 1000, "action": r.headers.get("x-dow-action"),
                       "overhead_ms": r.headers.get("x-dow-overhead-ms"), "request_id": r.headers.get("x-dow-request-id")}
                if r.status_code != 200:
                    try:
                        rec["code"] = r.json()["error"]["code"]
                    except Exception:  # noqa: BLE001
                        rec["code"] = "unparsed"
            except httpx.HTTPError as exc:
                rec = {"i": i, "replica": i % len(clients), "status": None, "error": exc.__class__.__name__,
                       "ms": (time.perf_counter() - t0) * 1000}
            out.append(rec)
    t = time.perf_counter()
    await asyncio.gather(*(one(i) for i in range(n)))
    elapsed = time.perf_counter() - t
    for c in clients:
        await c.aclose()
    out.sort(key=lambda r: r["i"])
    out.append({"_elapsed_s": elapsed})
    return out


def scrape(base: str, token: str) -> Dict[str, float]:
    r = httpx.get(f"{base}/metrics", headers={"Authorization": f"Bearer {token}"}, timeout=10)
    r.raise_for_status()
    vals: Dict[str, float] = {}
    for line in r.text.splitlines():
        m = re.match(r"^(dow_decisions_total|dow_upstream_outcomes_total|dow_firewall_unavailable_total)"
                     r"(\{[^}]*\})? (\S+)$", line)
        if m:
            vals[m.group(1)] = vals.get(m.group(1), 0) + float(m.group(3))
    return vals


def run(args) -> Dict[str, Any]:
    env_file = tempfile.NamedTemporaryFile("w", suffix=".env", delete=False)
    overlay = tempfile.NamedTemporaryFile("w", suffix=".yml", delete=False)
    pw, mtoken = secrets.token_urlsafe(24), secrets.token_urlsafe(32)
    last_port = FIRST_PORT + args.replicas - 1
    env_file.write("\n".join([
        "DOW_ENV=production", "DOW_LOG_FORMAT=json", "DOW_LOG_LEVEL=WARNING",
        f"POSTGRES_PASSWORD={secrets.token_urlsafe(24)}",
        "DOW_BOOTSTRAP_ADMIN_USERNAME=loadtest-admin", f"DOW_BOOTSTRAP_ADMIN_PASSWORD={pw}", "GEMINI_API_KEY=",
        f"DOW_METRICS_TOKEN={mtoken}", "DOW_RECONCILE_INTERVAL_S=5"]) + "\n")
    env_file.close()
    overlay.write("services:\n  gateway:\n    ports: !override\n"
                  f"      - \"127.0.0.1:{FIRST_PORT}-{last_port}:8000\"\n")
    overlay.close()
    compose = ["docker", "compose", "-p", PROJECT, "--env-file", env_file.name, "-f", str(REPO / "docker-compose.yml"),
               "-f", overlay.name]
    bases = [f"http://127.0.0.1:{p}" for p in range(FIRST_PORT, last_port + 1)]
    result: Dict[str, Any] = {"replicas": args.replicas, "checks": {}}
    try:
        if not args.no_build:
            dc(compose, env_file.name, "build")
        dc(compose, env_file.name, "down", "-v", "--remove-orphans")
        dc(compose, env_file.name, "up", "-d", "--scale", f"gateway={args.replicas}")
        deadline = time.time() + 180
        for b in bases:
            while True:
                try:
                    if httpx.get(f"{b}/health/ready", timeout=3).status_code == 200:
                        break
                except httpx.HTTPError:
                    pass
                if time.time() > deadline:
                    raise RuntimeError(f"{b} not ready")
                time.sleep(1)
        acc = Acceptance(bases[0], None)
        acc.ctx["token"] = acc.sign_in("loadtest-admin", pw)["token"]

        # ---------------------------------------------------------------- part 1: budget race
        probe = acc.project("loadtest-probe", budget_usd=1.0, allow_clamp=False)
        r = httpx.post(f"{bases[0]}/v1/chat/completions", headers={"Authorization": f"Bearer {probe['key']}"},
                       json={"model": MODEL, "max_tokens": 200,
                             "messages": [{"role": "user", "content": "race [mock:tokens=200]"}]}, timeout=30)
        reserve_usd = float(r.headers["x-dow-reserved-usd"])
        fits = args.race_fits
        limit_usd = round(reserve_usd * fits + reserve_usd / 2, 6)
        race = acc.project("loadtest-race", budget_usd=limit_usd, allow_clamp=False)
        n_race = fits * args.race_factor
        rows = asyncio.run(fire(bases, race["key"], n_race, min(n_race, 256),
                                f"race [mock:tokens=200] [mock:delay={args.provider_delay}]", 200))
        rows.pop()
        allowed = [x for x in rows if x["status"] == 200]
        refused = [x for x in rows if x["status"] != 200]
        pid = race["project"]["id"]
        time.sleep(1)
        rec = acc.ok(acc.admin("GET", f"/admin/projects/{pid}/reconciliation"))
        usage = acc.ok(acc.admin("GET", f"/admin/projects/{pid}/usage?limit=1000"))
        total = next(b for b in usage["budgets"] if b["scope_type"] == "project" and b["period"] == "total")
        forwarded_refused = 0
        for x in refused[:50]:  # sample: each needs a trace lookup
            if x.get("request_id"):
                stages = [e["stage"] for e in acc.ok(acc.admin("GET", f"/admin/requests/{x['request_id']}"))["trace"]]
                forwarded_refused += "PROVIDER_FORWARDED" in stages
        per_replica_allowed = {i: sum(1 for x in allowed if x["replica"] == i) for i in range(args.replicas)}
        result["race"] = {
            "requests": n_race,
            "reserve_per_request_usd": reserve_usd, "limit_usd": limit_usd, "fits_worst_case": fits,
            "allowed": len(allowed), "refused": len(refused),
            "refusal_codes": sorted({x.get("code") for x in refused if x.get("code")}),
            "transport_errors": sum(1 for x in rows if x["status"] is None),
            "spent_usd": total["spent_usd"], "reserved_usd_after": total["reserved_usd"],
            "reconciliation_consistent": rec["consistent"], "allowed_per_replica": per_replica_allowed,
            "refused_sampled_for_forwarding": min(len(refused), 50), "refused_that_reached_provider": forwarded_refused,
        }
        result["checks"].update({
            "race_spend_within_limit": total["spent_usd"] <= limit_usd + 1e-9,
            "race_nothing_left_reserved": total["reserved_usd"] == 0,
            "race_ledger_reconciles": bool(rec["consistent"]),
            "race_refused_never_forwarded": forwarded_refused == 0,
            "race_some_refused": len(refused) > 0,
            "race_no_transport_errors": result["race"]["transport_errors"] == 0,
        })

        # ---------------------------------------------------------------- part 2: overhead
        perf = acc.project("loadtest-perf", budget_usd=1000.0, allow_clamp=False)
        warm = asyncio.run(fire(bases, perf["key"], 50, 10, "warm [mock:tokens=20]", 20))
        warm.pop()
        seq = asyncio.run(fire(bases[:1], perf["key"], args.sequential, 1, "seq [mock:tokens=20]", 20))
        seq_elapsed = seq.pop()["_elapsed_s"]
        result["sequential"] = {
            "requests": args.sequential, "ok": sum(1 for x in seq if x["status"] == 200),
            "elapsed_s": round(seq_elapsed, 2),
            "overhead_ms": dist([float(x["overhead_ms"]) for x in seq if x.get("overhead_ms") is not None]),
            "end_to_end_ms": dist([x["ms"] for x in seq if x["status"] == 200])}
        rows = asyncio.run(fire(bases, perf["key"], args.requests, args.concurrency, "perf [mock:tokens=20]", 20))
        elapsed = rows.pop()["_elapsed_s"]
        ok = [x for x in rows if x["status"] == 200]
        result["overhead"] = {
            "requests": args.requests, "concurrency": args.concurrency, "ok": len(ok),
            "errors": len(rows) - len(ok), "elapsed_s": round(elapsed, 2),
            "throughput_rps": round(len(ok) / elapsed, 1),
            "overhead_ms": dist([float(x["overhead_ms"]) for x in ok if x.get("overhead_ms") is not None]),
            "end_to_end_ms": dist([x["ms"] for x in ok]),
        }
        result["checks"]["overhead_all_ok"] = len(ok) == args.requests
        result["checks"]["sequential_all_ok"] = result["sequential"]["ok"] == args.sequential

        # ---------------------------------------------------------------- metrics agree with traffic
        sent = 1 + n_race + 50 + args.sequential + args.requests
        scraped = [scrape(b, mtoken) for b in bases]
        decisions = sum(s.get("dow_decisions_total", 0) + s.get("dow_firewall_unavailable_total", 0) for s in scraped)
        result["metrics"] = {"replicas_scraped": len(scraped), "decisions_counted": decisions, "requests_sent": sent,
                             "per_replica_decisions": [s.get("dow_decisions_total", 0) for s in scraped]}
        result["checks"]["metrics_count_every_decision"] = decisions == sent
        result["checks"]["metrics_unauthenticated_refused"] = httpx.get(f"{bases[0]}/metrics").status_code == 401
    finally:
        if not args.keep:
            try:
                dc(compose, env_file.name, "down", "-v", "--remove-orphans")
            except RuntimeError as exc:
                print(exc)
        os.unlink(env_file.name)
        os.unlink(overlay.name)
    result["ok"] = bool(result["checks"]) and all(result["checks"].values())
    return result


def write_report(result: Dict[str, Any], started: datetime, out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = f"load-test-{started.strftime('%Y-%m-%d')}"
    (out_dir / f"{stem}.json").write_text(json.dumps({"started": started.isoformat(), **result}, indent=2))
    race, perf = result.get("race", {}), result.get("overhead", {})
    L = ["# Multi-replica load test", "", f"- Run: {started.isoformat()}",
         f"- Result: **{'pass' if result['ok'] else 'FAIL'}**",
         f"- Deployment: docker compose, {result['replicas']} gateway replicas, one Postgres 16, DOW_ENV=production",
         "- Provider: the built-in mock (mock-mode projects). MOCK_PROVIDER numbers measure the gateway, not a provider.",
         "- Command: `cd backend && python -m tools.load_test`", "", "## Checks", ""]
    L += [f"- {'pass' if v else 'FAIL'}: {k}" for k, v in result["checks"].items()]
    if race:
        L += ["", "## Budget race", "",
              f"{race['requests']} simultaneous requests, spread across {result['replicas']} replicas, against a "
              f"budget of ${race['limit_usd']:.6f} (room for {race['fits_worst_case']} worst-case reservations of "
              f"${race['reserve_per_request_usd']:.6f}).", "",
              f"- Allowed {race['allowed']}, refused {race['refused']} ({', '.join(race['refusal_codes'])})",
              f"- Spent ${race['spent_usd']:.6f} of ${race['limit_usd']:.6f}; reserved afterwards ${race['reserved_usd_after']}",
              f"- Allowed per replica: {race['allowed_per_replica']}",
              f"- Refused requests that reached the provider: {race['refused_that_reached_provider']} of "
              f"{race['refused_sampled_for_forwarding']} sampled",
              f"- Ledger reconciliation consistent: {race['reconciliation_consistent']}"]
    if perf:
        sq = result["sequential"]
        o, e = perf["overhead_ms"], perf["end_to_end_ms"]
        L += ["", "## Overhead", "",
              f"One at a time ({sq['requests']} requests to one replica, no contention):", "",
              "| | p50 | p95 | p99 | max | mean |", "|---|---|---|---|---|---|",
              f"| Gateway overhead (ms) | {sq['overhead_ms']['p50']} | {sq['overhead_ms']['p95']} | "
              f"{sq['overhead_ms']['p99']} | {sq['overhead_ms']['max']} | {sq['overhead_ms']['mean']} |",
              f"| End to end, mock provider (ms) | {sq['end_to_end_ms']['p50']} | {sq['end_to_end_ms']['p95']} | "
              f"{sq['end_to_end_ms']['p99']} | {sq['end_to_end_ms']['max']} | {sq['end_to_end_ms']['mean']} |", "",
              "Under load:", "",
              f"{perf['requests']} requests at concurrency {perf['concurrency']}: {perf['ok']} ok, "
              f"{perf['throughput_rps']} requests/s in {perf['elapsed_s']} s.", "",
              "| | p50 | p95 | p99 | max | mean |", "|---|---|---|---|---|---|",
              f"| Gateway overhead (ms) | {o['p50']} | {o['p95']} | {o['p99']} | {o['max']} | {o['mean']} |",
              f"| End to end, mock provider (ms) | {e['p50']} | {e['p95']} | {e['p99']} | {e['max']} | {e['mean']} |"]
    if "metrics" in result:
        m = result["metrics"]
        L += ["", "## Metrics", "", f"Decisions counted by /metrics across {m['replicas_scraped']} replicas: "
              f"{m['decisions_counted']:.0f} of {m['requests_sent']} requests sent (per replica {m['per_replica_decisions']})."]
    (out_dir / f"{stem}.md").write_text("\n".join(L) + "\n")
    return out_dir / f"{stem}.md"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m tools.load_test", description=__doc__.split("\n\n")[0])
    ap.add_argument("--no-build", action="store_true")
    ap.add_argument("--keep", action="store_true", help="leave the stack running")
    ap.add_argument("--replicas", type=int, default=4)
    ap.add_argument("--requests", type=int, default=2000, help="part 2 request count")
    ap.add_argument("--concurrency", type=int, default=32, help="part 2 concurrency")
    ap.add_argument("--sequential", type=int, default=200, help="part 2 requests sent one at a time first")
    ap.add_argument("--race-fits", type=int, default=25, help="worst-case reservations the race budget holds")
    ap.add_argument("--race-factor", type=int, default=8, help="race requests = fits x factor")
    ap.add_argument("--provider-delay", type=float, default=0.3, help="mock provider delay in the race (s)")
    ap.add_argument("--out", type=Path, default=REPO / "docs" / "reports")
    args = ap.parse_args(argv)
    started = datetime.now(timezone.utc)
    result = run(args)
    path = write_report(result, started, args.out)
    print(json.dumps(result, indent=2))
    print(f"\nLoad test {'passed' if result['ok'] else 'FAILED'}. Report: {path}")
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
