"""Drives real traffic through a throwaway development gateway so the console has something to show.

Every request goes through the gateway's real OpenAI-compatible endpoint (/v1/chat/completions) with real project
keys; the gateway forwards allowed requests to tools/mock_upstream.py (a free, deterministic OpenAI-compatible
server), so budgets, reservations, refusals, approvals and the audit log are all produced by the real firewall.
Nothing is written to the database directly and no real provider is called. Never point this at a real deployment.

Usage (after seed-dev-gateway.sh started the gateway with the mock upstream, see demo-gateway.sh):
    python demo-traffic.py --minutes 8
"""
import argparse
import json
import random
import time
import urllib.error
import urllib.request

GW = "http://127.0.0.1:8765"
ADMIN = {"Authorization": "Bearer bootstrap-token-for-browser-test-0001", "Content-Type": "application/json"}


def call(method, path, body=None, headers=None):
    req = urllib.request.Request(GW + path, method=method, data=None if body is None else json.dumps(body).encode(),
                                 headers=headers or ADMIN)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"null")


def project(name, **policy):
    s, p = call("POST", "/admin/projects", {"name": name, **policy})
    assert s == 200, (s, p)
    s, k = call("POST", f"/admin/projects/{p['id']}/keys", {"name": f"{name.lower().replace(' ', '-')}-prod"})
    assert s == 200, (s, k)
    return p["id"], k["api_key"]


def chat(key, agent, run, model, tokens, parent=None, context_words=400):
    h = {"Authorization": f"Bearer {key}", "Content-Type": "application/json", "X-DoW-Agent": agent, "X-DoW-Run": run}
    if parent:
        h["X-DoW-Parent-Run"] = parent
    body = {"model": model, "max_tokens": tokens + 50,
            "messages": [{"role": "user", "content": ("context " * context_words) + f"[mock:tokens={tokens}]"}]}
    return call("POST", "/v1/chat/completions", body, h)[0]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--minutes", type=float, default=8)
    args = ap.parse_args()
    rnd = random.Random(7)

    support, k_support = project("Support Copilot Prod", budget_usd=25, warn_at_pct=80, key_requests_per_minute=90,
                                 agent_budget_usd=6, approval_max_extension_usd=5, reasoning_effort="low")
    research, k_research = project("Research Agents", budget_usd=4, warn_at_pct=75, run_budget_usd=0.6,
                                   run_request_limit=40, agent_budget_usd=1.2, approval_max_extension_usd=1,
                                   downgrade_models={"gemini-2.5-pro": "gemini-2.5-flash"}, reasoning_effort="low",
                                   run_child_limit=4)
    sales, k_sales = project("Sales Email Drafter", budget_usd=1.5, warn_at_pct=80, agent_budget_usd=0.08,
                             approval_max_extension_usd=0.5, reasoning_effort="none")

    # Digital Twin: register runs before they start (the twin predicts and selects a plan), then complete them.
    twin_runs = []
    for i, (desc, cx) in enumerate([
        ("Summarise this week's 40 support escalations and draft a root-cause note", "medium"),
        ("Research the top 5 vendors for SOC 2 automation and write a comparison table", "complex"),
        ("Classify 200 inbound tickets by product area", "simple"),
    ]):
        rid = f"planned-{i + 1}"
        h = {"Authorization": f"Bearer {k_research}", "Content-Type": "application/json"}
        call("POST", "/v1/dow/runs", {"run_id": rid, "task": {"description": desc, "complexity_level": cx}, "enforce": True}, h)
        twin_runs.append(rid)

    end = time.time() + args.minutes * 60
    tick = 0
    while time.time() < end:
        tick += 1
        phase = (tick % 40) / 40
        burst = 1 + int(3 * abs(phase - 0.5) * 2)  # varying load so the charts have a shape
        for _ in range(burst):
            # Support: steady traffic from three agents, mostly flash, sometimes pro
            agent = rnd.choice(["triage-bot", "reply-drafter", "kb-search"])
            chat(k_support, agent, f"ticket-{rnd.randint(1000, 1400)}", rnd.choice(["gemini-2.5-flash"] * 4 + ["gemini-2.5-pro"]),
                 rnd.randint(80, 600), context_words=rnd.randint(200, 1500))
        # Research: planned runs with sub-agents; pro requests get downgraded when they no longer fit
        rid = rnd.choice(twin_runs)
        chat(k_research, "planner", rid, "gemini-2.5-pro", rnd.randint(200, 900), context_words=rnd.randint(500, 3000))
        child = f"{rid}/web-{rnd.randint(1, 3)}"
        chat(k_research, "web-researcher", child, "gemini-2.5-flash", rnd.randint(100, 500), parent=rid, context_words=rnd.randint(500, 2500))
        # A runaway loop: the same run retries forever until its request cap stops it
        if tick % 3 == 0:
            for _ in range(4):
                chat(k_research, "crawler", "crawl-loop-17", "gemini-2.5-flash", 300, context_words=800)
        # Sales: one agent with a tiny budget gets HOLD (an approval request) once it runs out
        chat(k_sales, "email-writer", f"lead-{rnd.randint(1, 60)}", "gemini-2.5-flash", rnd.randint(150, 400), context_words=600)
        time.sleep(1.2)

    for rid in twin_runs[:2]:
        call("POST", f"/v1/dow/runs/{rid}/complete", {}, {"Authorization": f"Bearer {k_research}", "Content-Type": "application/json"})
    print("traffic done", {"support": support, "research": research, "sales": sales})


if __name__ == "__main__":
    main()
