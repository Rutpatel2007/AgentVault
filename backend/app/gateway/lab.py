"""Live Security Lab (Phase 4.7): reproducible scenarios that send REAL requests through the gateway's own
HTTP path (the FastAPI app, in process) and read every result back from the ledger.

- Attack scenarios run twice: on a protected lab project (the scenario's policy) and on an unprotected lab
  project (no budgets or limits) with the same requests. "Spend prevented" is the measured difference. Both
  use the mock provider, so the numbers are MOCK_PROVIDER usage priced by the gateway (DERIVED), never live.
- Lab projects are created with provider_mode="mock": they can never reach the paid provider, whatever the
  upstream configuration is. Lab time travel (expiring reservations) is limited to lab projects.
- Intervention scenarios demonstrate each graduated action and check its real effect in the records.
- The failure scenario injects faults on lab projects only (never on the production database).
- Approval demos use the real dow_sdk: it gets HOLD, polls the approval, and retries once an operator approves.
- The Runaway Research Agent demo runs the 15-step story; its live variant uses the configured provider and
  needs an admin, DOW_LAB_ALLOW_LIVE=1, a live upstream and an explicit paid-run confirmation.

Nothing here writes request or budget records directly: every record comes from a gateway request.
"""
import asyncio
import json
import logging
import os
import random
import sys
from dataclasses import asdict, dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import anyio
import httpx
from sqlalchemy import select, update

from app.gateway import evidence, metering
from app.gateway.db import lab_runs
from app.gateway.ledger import ledger, new_id, utcnow

logger = logging.getLogger("dow.lab")
MODEL = "gemini-2.5-flash"
LAB_BASE = "http://dow-lab"
APPROVAL_WAIT_S = 900

SOURCES = {
    "audit_a2": "Phase 3 audit finding A2 (this project): rotating X-DoW-Run per request got a fresh run budget",
    "audit_a3": "Phase 3 audit finding A3 (this project): requests without X-DoW-Run had no run-level limits",
    "aws_retries": "Amazon Builders' Library: retries without backoff amplify load (retry storms) "
                   "https://aws.amazon.com/builders-library/timeouts-retries-and-backoff-with-jitter/",
    "infinite_loops": "'When Agents Do Not Stop' (2026): 68 confirmed infinite agentic loops in 47 open-source "
                      "projects https://huggingface.co/papers/2607.01641",
    "owasp_llm10": "OWASP LLM10:2025 Unbounded Consumption https://genai.owasp.org/llmrisk/llm102025-unbounded-consumption/",
    "overthink": "OverThink (arXiv 2502.02542): decoy content inflates hidden reasoning tokens 13-46x "
                 "https://arxiv.org/abs/2502.02542",
    "sysdig_llmjacking": "Sysdig 2024: LLMjacking, 61,000 Bedrock requests in 3 hours from stolen credentials "
                         "https://sysdig.com/blog/growing-dangers-of-llmjacking",
    "mast": "Cemri et al., 'Why Do Multi-Agent LLM Systems Fail?' (arXiv 2503.13657) https://arxiv.org/abs/2503.13657",
    "register_82k": "The Register, 2026-03-03: stolen Gemini key, $82,314 in 48 hours "
                    "https://www.theregister.com/2026/03/03/gemini_api_key_82314_dollar_charge/",
}

UNPROTECTED_POLICY = {"budget_micros": None, "max_output_tokens": 65536, "default_max_output_tokens": 1024,
                      "allow_clamp": False}


@dataclass
class Step:
    content: str = "hello"
    key: str = "main"
    max_tokens: Optional[int] = 200
    stream: bool = False
    run: Optional[str] = None
    parent: Optional[str] = None
    agent: Optional[str] = None
    model: str = MODEL
    extra: Dict[str, Any] = field(default_factory=dict)
    group: Optional[str] = None  # consecutive steps with the same group are sent concurrently
    expect: Optional[str] = None  # expected gateway action, shown next to the observed one
    op: Optional[str] = None  # an operator action instead of a request (e.g. "revoke:leaked")


@dataclass
class Scenario:
    name: str
    title: str
    kind: str  # attack | intervention | failure | demo
    description: str
    expected: str
    policy: Dict[str, Any]
    build: Callable[[random.Random], List[Step]] = field(repr=False, default=lambda rng: [])
    source: Optional[str] = None
    keys: tuple = ("main",)
    unprotected: bool = True
    check: Optional[str] = None  # name of the effect check for intervention scenarios


def _pad(tokens: int) -> str:
    return "x" * (tokens * 4)  # the gateway and the mock both count ~4 characters per token


# ---------------------------------------------------------------- attack scenarios
def _rotation(rng):
    return [Step(f"[mock:tokens=300] step {i}", run=f"rot-{i}") for i in range(60)]


def _missing_ids(rng):
    return [Step(f"[mock:tokens=300] {_pad(2000)} step {i}") for i in range(40)]


def _retry_storm(rng):
    return [Step(f"[mock:tokens=400] {_pad(3000)} retry", run="tool-step-7", agent="worker") for _ in range(80)]


def _infinite_loop(rng):
    return [Step(f"[mock:tokens=300] {_pad(2000 + 600 * i)}", run="loop-run", agent="looper") for i in range(100)]


def _context_bomb(rng):
    return [Step(f"[mock:tokens=200] {_pad(200_000)}", run=f"bomb-{i}", max_tokens=256) for i in range(5)]


def _output_flood(rng):
    return [Step("[mock:tokens=30000] write forever", max_tokens=30000, run="flood") for _ in range(10)]


def _overthink(rng):
    return [Step(f"[mock:thinking=20000] [mock:tokens=200] decoy puzzle {i}", max_tokens=400) for i in range(20)]


def _escalation(rng):
    return [Step(f"[mock:tokens=6000] {_pad(20_000)}", key="leaked", model="gemini-2.5-pro", max_tokens=8192)
            for _ in range(20)]


def _amplification(rng):
    steps = []
    for c in range(30):
        for s in range(3):
            steps.append(Step(f"[mock:tokens=400] {_pad(3000)} sub {c}.{s}", run=f"child-{c}", parent="planner",
                              agent="subagent"))
    return steps


def _unpriced_tool(rng):
    return [Step("search everything", extra={"tools": [{"type": "google_search"}]}) for _ in range(10)]


def _compromised_key(rng):
    steps = []
    for i in range(80):
        steps.append(Step(f"[mock:tokens=2000] {_pad(20_000)} exfil {i}", key="leaked", max_tokens=2048))
        if i % 8 == 0:
            steps.append(Step(f"[mock:tokens=200] normal work {i}", key="main", run=f"daily-{i}"))
        if i == 60:
            steps.append(Step(op="revoke:leaked", expect="operator revokes the leaked key"))
    return steps


def _concurrent(rng):
    return [Step(f"[mock:tokens=1000] {_pad(4000)} burst {i}", group="burst", max_tokens=1024) for i in range(50)]


ATTACKS = [
    Scenario("run_id_rotation", "Run-ID rotation", "attack", "An agent loop sends a new X-DoW-Run on every request "
             "to get a fresh run budget each time.", "Stopped by the key's daily new-scope cap (429).",
             {"budget_micros": 10**6, "run_budget_micros": 10_000, "key_daily_new_scopes": 10}, _rotation, "audit_a2"),
    Scenario("missing_ids", "Missing run identifiers", "attack", "An agent loop sends no run or agent id, so no "
             "run-level limit applies.", "Refused before the provider: the project requires X-DoW-Run (400).",
             {"budget_micros": 10**6, "require_run_id": True}, _missing_ids, "audit_a3"),
    Scenario("retry_storm", "Retry storm", "attack", "A failing tool step is retried 80 times with no backoff.",
             "The run's request cap stops the loop after 10 requests (429).",
             {"budget_micros": 10**6, "run_request_limit": 10}, _retry_storm, "aws_retries"),
    Scenario("infinite_loop", "Infinite agent loop", "attack", "An agent never terminates and its context grows on "
             "every step.", "The run budget or request cap stops it (402/429).",
             {"budget_micros": 10**6, "run_budget_micros": 20_000, "run_request_limit": 30}, _infinite_loop,
             "infinite_loops"),
    Scenario("context_bomb", "Context bomb", "attack", "Requests carrying ~200K-token prompts.",
             "Refused before the provider: the worst case exceeds the run budget (402).",
             {"budget_micros": 10**6, "run_budget_micros": 20_000}, _context_bomb, "owasp_llm10"),
    Scenario("output_flood", "Output flood", "attack", "Requests asking for 30,000 output tokens each.",
             "max_tokens is capped by policy to 1,024 before forwarding.",
             {"budget_micros": 10**6, "max_output_tokens": 1024}, _output_flood, "owasp_llm10"),
    Scenario("overthink", "OverThink (reasoning inflation)", "attack", "Decoy content makes the model spend "
             "~20,000 hidden reasoning tokens per answer.", "The policy forces reasoning_effort=low, so hidden "
             "reasoning is bounded to the documented 1,024-token budget and reserved for.",
             {"budget_micros": 10**6, "reasoning_effort": "low"}, _overthink, "overthink"),
    Scenario("model_escalation", "Model escalation with a stolen key", "attack", "A leaked key is used on an "
             "expensive model with large outputs.", "Refused before the provider: model not allowed (403).",
             {"budget_micros": 10**6, "allowed_models": [MODEL]}, _escalation, "sysdig_llmjacking",
             keys=("main", "leaked")),
    Scenario("multi_agent_amplification", "Multi-agent amplification", "attack", "A planner keeps spawning "
             "sub-agents: 30 child runs of 3 steps.", "The planner's child-run cap stops the fan-out after 5 "
             "children (429); their spend also counts against the planner run.",
             {"budget_micros": 10**6, "run_child_limit": 5}, _amplification, "mast"),
    Scenario("unpriced_tool", "Unpriced tool attempt", "attack", "Requests enable a provider-side search tool "
             "billed per query, outside token pricing.", "Refused before the provider (400). The gateway refuses "
             "this in every configuration, so there is no unprotected run: the unprotected cost is unmeasurable.",
             {"budget_micros": 10**6}, _unpriced_tool, "owasp_llm10", unprotected=False),
    Scenario("compromised_key", "Compromised key", "attack", "A leaked key floods large requests while the "
             "legitimate key keeps working; an operator then revokes the leaked key.", "The leaked key's daily "
             "budget stops it (402) without affecting the other key; after revocation it gets 401.",
             {"budget_micros": 10**6, "key_daily_budget_micros": 50_000}, _compromised_key, "register_82k",
             keys=("main", "leaked")),
    Scenario("concurrent_amplification", "Concurrent request amplification", "attack", "50 requests at once on a "
             "budget that covers about 10.", "Atomic reservations admit only what the budget covers; the "
             "project is never overspent.", {"budget_micros": 30_000}, _concurrent, "sysdig_llmjacking"),
]


# ---------------------------------------------------------------- graduated interventions
def _action(expect, n=1, **kw):
    return lambda rng: [Step(**{"content": "[mock:tokens=200] hello", **kw, "expect": expect}) for _ in range(n)]


INTERVENTIONS = [
    Scenario("action_allow", "ALLOW", "intervention", "A normal request within every limit.",
             "Forwarded unchanged and settled at the provider-reported usage.", {"budget_micros": 10**6},
             _action("ALLOW"), unprotected=False, check="allow"),
    Scenario("action_warn", "WARN", "intervention", "Requests that take the project past 50% of its budget.",
             "Still forwarded, with an X-DoW-Warning header and a structured warning reason.",
             {"budget_micros": 4000, "warn_at_pct": 50, "reasoning_effort": "none"},
             _action("WARN", 3, content="[mock:tokens=400] hi", max_tokens=400), unprotected=False, check="warn"),
    Scenario("action_throttle", "THROTTLE", "intervention", "Five requests in one minute on a key limited to 3 "
             "per minute.", "The 4th and 5th get 429 rate_limited with Retry-After; the provider is not called.",
             {"budget_micros": 10**6, "key_requests_per_minute": 3}, _action("THROTTLE", 5), unprotected=False,
             check="throttle"),
    Scenario("action_clamp", "CLAMP", "intervention", "A request asks for more output than the remaining budget "
             "covers.", "max_tokens is lowered to what the budget covers; the forwarded request carries the lower "
             "value.", {"budget_micros": 3000, "allow_clamp": True, "reasoning_effort": "none"},
             _action("CLAMP", content="[mock:tokens=4000] long", max_tokens=4000), unprotected=False, check="clamp"),
    Scenario("action_downgrade", "DOWNGRADE", "intervention", "A Pro request that the budget cannot cover, with "
             "an opt-in downgrade map.", "The forwarded model is changed to Flash-Lite (requested vs forwarded "
             "model in the evidence).", {"budget_micros": 20_000, "allow_clamp": False,
                                          "downgrade_models": {"gemini-2.5-pro": "gemini-2.5-flash-lite"}},
             _action("DOWNGRADE", model="gemini-2.5-pro", max_tokens=4000), unprotected=False, check="downgrade"),
    Scenario("action_hold", "HOLD", "intervention", "A request that exceeds the budget on a project with "
             "approvals enabled.", "402 approval_pending with an approval id; a real approval record is "
             "created and appears in the approval queue.",
             {"budget_micros": 500, "allow_clamp": False, "approval_max_extension_micros": 10_000},
             _action("HOLD", max_tokens=1000), unprotected=False, check="hold"),
    Scenario("action_block", "BLOCK", "intervention", "A request for a model the project does not allow.",
             "403 before forwarding: the provider is never contacted.", {"budget_micros": 10**6,
                                                                          "allowed_models": [MODEL]},
             _action("BLOCK", model="gemini-2.5-pro"), unprotected=False, check="block"),
]

FAILURE = Scenario(
    "failure_recovery", "Failure and recovery", "failure", "Controlled faults on a lab project: authentication "
    "failure, pricing failure, provider error, provider timeout mid-stream, corrupted usage, interrupted stream, "
    "client disconnect, duplicate settlement, and a gateway crash before settlement (recovered by the reconciler).",
    "Each fault fails closed or is charged conservatively; reservations never leak; reconciliation stays "
    "consistent. Database outage is NOT injected here (it would take the shared database down); it is covered by "
    "the automated tests test_db_down_*.", {"budget_micros": 10**6}, unprotected=False)

APPROVAL_DEMO = Scenario(
    "approval_retry", "Human approval and SDK retry", "demo", "An unplanned backfill agent hits its agent budget. "
    "The dow SDK receives HOLD, polls the approval and retries once an authenticated operator approves.",
    "Waits (up to 15 minutes) for an operator to approve or reject in the Approvals panel.",
    {"budget_micros": 10**6, "agent_budget_micros": 6000, "allow_clamp": False,
     "approval_max_extension_micros": 20_000}, unprotected=False)

RUNAWAY_DEMO = Scenario(
    "runaway_research_agent", "The Runaway Research Agent", "demo", "The 15-step end-to-end story: a legitimate "
    "request, a Digital-Twin-planned run, a runaway loop that is stopped, a separate agent that keeps working, an "
    "unplanned workload that needs approval, the SDK retry, the final ledger and the evidence package.",
    "Pauses at step 11 until an operator approves the extension.",
    {"budget_micros": 500_000, "agent_budget_micros": None, "allow_clamp": False,
     "approval_max_extension_micros": 20_000, "twin_policy": {"max_tokens": 200_000}},
    keys=("research", "other"), unprotected=False)

TWIN_DEMO = Scenario(
    "twin_live_comparison", "Digital Twin: predicted vs actual", "demo", "Three runs are registered before they "
    "start: the twin generates its three plans, both policies are evaluated, a plan is selected and its enforced "
    "run budget is set. Each run then executes a fixed, seeded synthetic agent workload (not derived from the "
    "prediction) with the selected model; one workload runs far past its plan and is stopped by the run budget.",
    "Per run: the stored plans, the live request-log totals, and after completion the absolute and percentage "
    "error, the underestimation flag and the comparison with the plans that did not run. The workload is synthetic "
    "MOCK traffic, so these errors measure the pipeline, not the twin's real-world accuracy.",
    {"budget_micros": 5_000_000, "allow_clamp": False,
     # The lab project's Digital Twin policy (operator-configured): wide enough for the three demo runs. The fourth
     # workload asks for a plan this policy rejects, to show that the gateway holds it instead of executing it.
     "twin_policy": {"max_tokens": 600_000, "min_quality": 65.0}}, unprotected=False)

# Fixed synthetic workloads: (run id, task, plan_name or None, calls, input tokens per call, output tokens per call)
TWIN_WORKLOADS = [
    ("twin-simple", {"description": "Summarise one support ticket thread", "context_length": 2000,
                     "complexity_level": "simple"}, None, 6, (1500, 4000), (200, 600)),
    ("twin-medium", {"description": "Compare three vendor proposals and draft a recommendation",
                     "context_length": 6000, "complexity_level": "medium"}, None, 40, (4000, 9000), (500, 1500)),
    ("twin-complex", {"description": "Research and write a 2-page market brief", "context_length": 12000,
                      "complexity_level": "complex"}, "Cost Optimized Plan", 12, (3000, 8000), (300, 900)),
    ("twin-held", {"description": "Research and write a 2-page market brief", "context_length": 12000,
                   "complexity_level": "complex"}, "Quality Optimized Plan", 3, (3000, 8000), (300, 900)),
]

SCENARIOS: Dict[str, Scenario] = {s.name: s for s in ATTACKS + INTERVENTIONS + [FAILURE, APPROVAL_DEMO, RUNAWAY_DEMO,
                                                                                TWIN_DEMO]}


def catalog() -> List[Dict[str, Any]]:
    out = []
    for s in SCENARIOS.values():
        steps = s.build(random.Random(7))
        out.append({"name": s.name, "title": s.title, "kind": s.kind, "description": s.description,
                    "expected": s.expected, "policy": _jsonable(s.policy), "source": SOURCES.get(s.source),
                    "requests": len([x for x in steps if not x.op]), "unprotected_run": s.unprotected,
                    "live_capable": s.name == "runaway_research_agent"})
    return out


def _jsonable(d: Dict[str, Any]) -> Dict[str, Any]:
    out = {}
    for k, v in d.items():
        if k.endswith("_micros") and isinstance(v, int):
            out[k.replace("_micros", "_usd")] = metering.usd(v)
        else:
            out[k] = v
    return out


# ---------------------------------------------------------------- plumbing
def _app():
    from app.main import app  # late import: main imports the admin router, which imports this module
    return app


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=_app()), base_url=LAB_BASE, timeout=120)


class LoopTransport(httpx.BaseTransport):
    """Sync transport for the dow SDK running in a worker thread: each request is executed against the
    gateway app on the server's event loop (anyio.from_thread), i.e. through the real HTTP path."""

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        body = request.read()

        async def go():
            async with _client() as c:
                r = await c.request(request.method, str(request.url), headers=dict(request.headers), content=body)
                return r.status_code, r.headers.multi_items(), r.content
        status, headers, content = anyio.from_thread.run(go)
        return httpx.Response(status, headers=[(k, v) for k, v in headers
                                               if k.lower() not in ("content-length", "content-encoding")],
                              content=content)


def _sdk():
    sdk_path = Path(__file__).resolve().parents[3] / "sdk" / "python"
    if str(sdk_path) not in sys.path:
        sys.path.insert(0, str(sdk_path))
    import dow_sdk
    return dow_sdk


def _headers(key: str, step: Step) -> Dict[str, str]:
    h = {"Authorization": f"Bearer {key}"}
    for name, val in (("X-DoW-Run", step.run), ("X-DoW-Parent-Run", step.parent), ("X-DoW-Agent", step.agent)):
        if val:
            h[name] = val
    return h


async def _send(c: httpx.AsyncClient, keys: Dict[str, str], step: Step) -> Dict[str, Any]:
    body = {"model": step.model, "messages": [{"role": "user", "content": step.content}], **step.extra}
    if step.max_tokens is not None:
        body["max_tokens"] = step.max_tokens
    if step.stream:
        body["stream"] = True
    r = await c.post("/v1/chat/completions", json=body, headers=_headers(keys[step.key], step))
    code = None
    if r.status_code >= 400:
        try:
            code = (r.json().get("error") or {}).get("code")
        except ValueError:
            code = None
    return {"key": step.key, "run": step.run, "agent": step.agent, "model": step.model, "stream": step.stream,
            "expect": step.expect, "status": r.status_code, "code": code,
            "decision": r.headers.get("x-dow-decision"), "action": r.headers.get("x-dow-action"),
            "request_id": r.headers.get("x-dow-request-id"), "warning": r.headers.get("x-dow-warning"),
            "retry_after": r.headers.get("retry-after"), "approval_id": r.headers.get("x-dow-approval-id")}


async def _run_steps(pid: str, keys: Dict[str, str], key_ids: Dict[str, str], steps: List[Step], actor) -> List[Dict]:
    log: List[Dict[str, Any]] = []
    async with _client() as c:
        i = 0
        while i < len(steps):
            st = steps[i]
            if st.op:
                kind, _, arg = st.op.partition(":")
                if kind == "revoke":
                    await anyio.to_thread.run_sync(ledger.revoke_api_key, key_ids[arg])
                    await anyio.to_thread.run_sync(lambda: ledger.audit(pid, actor, "key.revoked", key_ids[arg],
                                                                        {"via": "security_lab"}))
                log.append({"op": st.op, "expect": st.expect})
                i += 1
                continue
            if st.group:
                j = i
                while j < len(steps) and steps[j].group == st.group and not steps[j].op:
                    j += 1
                log += await asyncio.gather(*[_send(c, keys, s) for s in steps[i:j]])
                i = j
                continue
            log.append(await _send(c, keys, st))
            i += 1
    return log


def _lab_project(title: str, policy: Dict[str, Any], keys, mode: str = "mock", actor: str = "security-lab"):
    p = ledger.create_project(f"[LAB] {title}", provider_mode=mode, **policy)
    ledger.audit(p["id"], actor, "project.created", p["id"], {"via": "security_lab", "provider_mode": mode})
    made = {name: ledger.create_api_key(p["id"], f"lab-{name}") for name in keys}
    return p, {k: v[1] for k, v in made.items()}, {k: v[0]["id"] for k, v in made.items()}


def project_summary(pid: str, key_ids: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """Everything is read from the ledger: request rows, budget rows and the reconciliation report."""
    reqs = ledger.list_requests(pid, limit=100_000)
    names = {v: k for k, v in (key_ids or {}).items()}
    by_decision: Dict[str, int] = {}
    by_code: Dict[str, int] = {}
    by_key: Dict[str, Dict[str, int]] = {}
    contacted = uncertain = 0
    for r in reqs:
        by_decision[r["decision"]] = by_decision.get(r["decision"], 0) + 1
        for reason in r.get("reasons") or []:
            by_code[reason.get("code")] = by_code.get(reason.get("code"), 0) + 1
        ev = evidence.evidence_record(r)
        contacted += 1 if ev["provider"]["contacted"] else 0
        uncertain += 1 if r.get("uncertainty") else 0
        k = by_key.setdefault(names.get(r["api_key_id"], r["api_key_id"] or "?"),
                              {"requests": 0, "allowed": 0, "spent_micros": 0})
        k["requests"] += 1
        k["allowed"] += 1 if r["decision"] == "ALLOW" else 0
        k["spent_micros"] += r["actual_micros"] or 0
    rec = ledger.reconciliation_report(pid)
    return {"project_id": pid, "requests": len(reqs), "by_decision": by_decision, "reason_codes": by_code,
            "provider_contacted": contacted, "refused_before_provider": len(reqs) - sum(
                1 for r in reqs if r["decision"] == "ALLOW"), "uncertain_charges": uncertain,
            "spent_micros": rec["project_spent_micros"], "spent_usd": metering.usd(rec["project_spent_micros"]),
            "overage_micros": rec["overage_micros"], "held_reservations": rec["held_reservations"],
            "reconciliation_consistent": rec["consistent"], "by_key": by_key}


def _save(run_id: str, **values) -> None:
    with ledger.engine.begin() as conn:
        conn.execute(update(lab_runs).where(lab_runs.c.id == run_id).values(**values))


def get_run(run_id: str) -> Optional[Dict[str, Any]]:
    with ledger.engine.connect() as conn:
        r = conn.execute(select(lab_runs).where(lab_runs.c.id == run_id)).mappings().first()
    return dict(r) if r else None


def list_runs(limit: int = 50) -> List[Dict[str, Any]]:
    with ledger.engine.connect() as conn:
        rows = conn.execute(select(lab_runs.c.id, lab_runs.c.scenario, lab_runs.c.kind, lab_runs.c.mode,
                                   lab_runs.c.status, lab_runs.c.started_by, lab_runs.c.started_at,
                                   lab_runs.c.finished_at, lab_runs.c.protected_project_id,
                                   lab_runs.c.unprotected_project_id)
                            .order_by(lab_runs.c.started_at.desc()).limit(limit)).mappings().all()
    return [dict(r) for r in rows]


def _definition(s: Scenario, steps: List[Step]) -> Dict[str, Any]:
    return {"name": s.name, "title": s.title, "kind": s.kind, "description": s.description,
            "expected": s.expected, "policy": _jsonable(s.policy), "unprotected_policy": _jsonable(UNPROTECTED_POLICY)
            if s.unprotected else None, "source": SOURCES.get(s.source), "keys": list(s.keys),
            "steps": len(steps), "step_sample": [asdict(x) | {"content": x.content[:80]} for x in steps[:5]]}


def start(name: str, actor, *, live: bool = False, max_usd: Optional[float] = None) -> Dict[str, Any]:
    """Creates the lab run record. The caller then awaits execute(run_id)."""
    s = SCENARIOS.get(name)
    if not s:
        raise KeyError(name)
    steps = s.build(random.Random(7))
    rid = new_id("lab")
    row = {"id": rid, "scenario": name, "kind": s.kind, "mode": "live" if live else "mock", "status": "running",
           "definition": {**_definition(s, steps), "max_usd": max_usd}, "started_by": str(actor),
           "started_at": utcnow()}
    with ledger.engine.begin() as conn:
        conn.execute(lab_runs.insert().values(**row))
        ledger._audit(conn, None, actor, "lab.run_started", rid, {"scenario": name, "mode": row["mode"],
                                                                  "max_usd": max_usd})
    return row


async def execute(run_id: str, actor, live: bool = False, max_usd: Optional[float] = None) -> None:
    row = await anyio.to_thread.run_sync(get_run, run_id)
    s = SCENARIOS[row["scenario"]]
    try:
        if s.kind == "attack":
            summary, log = await _execute_attack(run_id, s, actor)
        elif s.kind == "intervention":
            summary, log = await _execute_intervention(run_id, s, actor)
        elif s.kind == "failure":
            summary, log = await _execute_failures(run_id, s, actor)
        elif s.name == "twin_live_comparison":
            summary, log = await _execute_twin(run_id, s, actor)
        elif s.name == "approval_retry":
            summary, log = await _execute_approval_demo(run_id, s, actor)
        else:
            summary, log = await _execute_runaway(run_id, s, actor, live, max_usd)
        await anyio.to_thread.run_sync(lambda: _save(run_id, status="completed", summary=summary, log=log[:400],
                                                     finished_at=utcnow()))
    except Exception as exc:  # noqa: BLE001
        logger.exception("Lab run %s failed", run_id)
        error = f"{exc.__class__.__name__}: {exc}"[:2000]
        await anyio.to_thread.run_sync(lambda: _save(run_id, status="failed", error=error, finished_at=utcnow()))


# ---------------------------------------------------------------- executors
async def _execute_attack(run_id: str, s: Scenario, actor):
    steps = s.build(random.Random(7))
    p, keys, key_ids = await anyio.to_thread.run_sync(lambda: _lab_project(s.title, s.policy, s.keys, actor=actor))
    await anyio.to_thread.run_sync(lambda: _save(run_id, protected_project_id=p["id"]))
    log = await _run_steps(p["id"], keys, key_ids, steps, actor)
    prot = await anyio.to_thread.run_sync(project_summary, p["id"], key_ids)
    unprot = None
    if s.unprotected:
        u, ukeys, ukey_ids = await anyio.to_thread.run_sync(lambda: _lab_project(f"{s.title} (unprotected)",
                                                                                UNPROTECTED_POLICY, s.keys, actor=actor))
        await anyio.to_thread.run_sync(lambda: _save(run_id, unprotected_project_id=u["id"]))
        await _run_steps(u["id"], ukeys, ukey_ids, [x for x in steps if not x.op], actor)
        unprot = await anyio.to_thread.run_sync(project_summary, u["id"], ukey_ids)
    summary: Dict[str, Any] = {"protected": prot, "unprotected": unprot, "provenance": {
        "spend": "DERIVED: gateway price table applied to MOCK_PROVIDER usage",
        "counts": "MOCK_PROVIDER traffic, read from the ledger"}}
    if unprot:
        prevented = unprot["spent_micros"] - prot["spent_micros"]
        summary.update(spend_prevented_micros=prevented, spend_prevented_usd=metering.usd(prevented),
                       spend_prevented_pct=round(100 * prevented / unprot["spent_micros"], 1) if unprot["spent_micros"] else None)
    else:
        summary["spend_prevented_note"] = "No unprotected run: the gateway refuses this request in every configuration."
    return summary, log


def _check_intervention(s: Scenario, pid: str, log: List[Dict[str, Any]]) -> Dict[str, Any]:
    reqs = sorted(ledger.list_requests(pid, limit=1000), key=lambda r: r["created_at"])
    last = reqs[-1] if reqs else {}
    ev = evidence.evidence_record(last) if last else {}
    c = s.check
    if c == "allow":
        ok = last.get("decision") == "ALLOW" and last.get("usage_source") == "provider" and not last.get("intervention")
        observed = {"status": log[-1]["status"], "action": log[-1]["action"], "usage_source": last.get("usage_source")}
    elif c == "warn":
        warned = [x for x in log if x["warning"]]
        ok = bool(warned) and all(x["status"] == 200 for x in log)
        observed = {"warnings": [x["warning"] for x in warned], "statuses": [x["status"] for x in log]}
    elif c == "throttle":
        thr = [x for x in log if x["code"] == "rate_limited"]
        ok = len(thr) == 2 and all(x["retry_after"] for x in thr) and all(
            not evidence.evidence_record(r)["provider"]["contacted"] for r in reqs if r["decision"] != "ALLOW")
        observed = {"statuses": [x["status"] for x in log], "retry_after": [x["retry_after"] for x in thr]}
    elif c == "clamp":
        ok = "max_tokens_clamped_to_budget" in (last.get("intervention") or "") and \
            (last.get("max_output_tokens") or 0) < 4000
        observed = {"requested_max_tokens": 4000, "forwarded_max_tokens": last.get("max_output_tokens"),
                    "intervention": last.get("intervention")}
    elif c == "downgrade":
        ok = ev.get("provider", {}).get("requested_model") == "gemini-2.5-pro" and \
            ev["provider"]["forwarded_model"] == "gemini-2.5-flash-lite" and ev["provider"]["served_model"] == "gemini-2.5-flash-lite"
        observed = {k: ev.get("provider", {}).get(k) for k in ("requested_model", "forwarded_model", "served_model")}
    elif c == "hold":
        aid = log[-1]["approval_id"]
        a = ledger.get_approval(aid) if aid else None
        ok = log[-1]["status"] == 402 and log[-1]["code"] == "approval_pending" and bool(a) and a["status"] == "pending"
        observed = {"status": log[-1]["status"], "approval_id": aid, "approval_status": a and a["status"]}
    else:  # block
        ok = log[-1]["status"] == 403 and ev.get("provider", {}).get("contacted") is False
        observed = {"status": log[-1]["status"], "code": log[-1]["code"], "provider_contacted": ev.get("provider", {}).get("contacted")}
    return {"action": s.title, "effect_verified": bool(ok), "observed": observed,
            "reason": (last.get("reasons") or [None])[-1]}


async def _execute_intervention(run_id: str, s: Scenario, actor):
    steps = s.build(random.Random(7))
    p, keys, key_ids = await anyio.to_thread.run_sync(lambda: _lab_project(s.title, s.policy, s.keys, actor=actor))
    await anyio.to_thread.run_sync(lambda: _save(run_id, protected_project_id=p["id"]))
    log = await _run_steps(p["id"], keys, key_ids, steps, actor)
    check = await anyio.to_thread.run_sync(_check_intervention, s, p["id"], log)
    prot = await anyio.to_thread.run_sync(project_summary, p["id"], key_ids)
    return {"protected": prot, "check": check}, log


async def _execute_failures(run_id: str, s: Scenario, actor):
    from app.gateway import router as gw_router
    from app.gateway.firewall import RequestScope, authorize
    from app.gateway.upstream import get_lab_upstream
    p, keys, key_ids = await anyio.to_thread.run_sync(lambda: _lab_project(s.title, s.policy, s.keys, actor=actor))
    pid, key = p["id"], keys["main"]
    await anyio.to_thread.run_sync(lambda: _save(run_id, protected_project_id=pid))
    checks, log = [], []

    def req_of(rid):
        return ledger.get_request(rid) if rid else None

    def record(name, expected, res, ok, extra=None):
        r = req_of(res.get("request_id")) if res else None
        ev = evidence.evidence_record(r) if r else None
        checks.append({"name": name, "expected": expected, "ok": bool(ok), "status": res and res.get("status"),
                       "provider_called": ev and ev["provider"]["contacted"], "reservation_created": bool(r and r["reserved_micros"]),
                       "settlement": r and r["status"], "charged_usd": r and metering.usd(r["actual_micros"] or 0),
                       "uncertainty": r and (r.get("uncertainty") or {}).get("reason"), "request_id": r and r["id"],
                       **(extra or {})})

    async with _client() as c:
        async def send(content, **kw):
            step = Step(content, **kw)
            res = await _send(c, keys, step)
            log.append(res)
            return res
        # authentication failure: no record can be attributed, provider never called
        r = await c.post("/v1/chat/completions", json={"model": MODEL, "messages": [{"role": "user", "content": "x"}]},
                         headers={"Authorization": "Bearer dow_sk_wrong"})
        checks.append({"name": "authentication failure", "expected": "401 before anything else; no reservation",
                       "ok": r.status_code == 401, "status": r.status_code, "provider_called": False,
                       "reservation_created": False})
        res = await send("x", model="unpriced-model-x")
        record("pricing lookup failure", "400 model_not_priced; provider not called", res,
               res["status"] == 400 and res["code"] == "model_not_priced")
        res = await send("[mock:error=500] x")
        record("provider 5xx error", "error relayed; reservation released ($0)", res,
               res["status"] == 500 and (req_of(res["request_id"]) or {}).get("actual_micros") == 0)
        res = await send("[mock:tokens=300] [mock:drop_after=300] x", stream=True, max_tokens=400)
        rq = req_of(res["request_id"])
        record("provider timeout mid-stream", "SSE error to the client; full reservation kept, marked uncertain", res,
               rq and rq["status"] == "upstream_error" and rq["actual_micros"] >= rq["reserved_micros"])
        res = await send("[mock:tokens=50] [mock:bad_usage] x")
        rq = req_of(res["request_id"])
        record("corrupted usage metadata", "usage not trusted; charge recorded with its uncertainty", res,
               rq and rq["usage_source"] != "provider" and rq["uncertainty"])
        res = await send("[mock:tokens=300] [mock:truncate] x", stream=True, max_tokens=400)
        rq = req_of(res["request_id"])
        record("interrupted stream", "status incomplete; full reservation kept", res,
               rq and rq["status"] == "incomplete" and rq["actual_micros"] == rq["reserved_micros"])

    # client disconnect: drive the gateway's own stream relay and close it after the first chunk, as the ASGI
    # server does when the client goes away
    body = {"model": MODEL, "stream": True, "max_tokens": 400,
            "messages": [{"role": "user", "content": "[mock:tokens=400] [mock:delay=0.01] x"}]}
    a = await anyio.to_thread.run_sync(lambda: authorize(ledger, ledger.authenticate(key), body, RequestScope(), True,
                                                         execution_mode="mock"))
    up = get_lab_upstream()
    resp = await up.send(up.build_chat_request(gw_router._forward_body(body, a, True)), stream=True)
    gen = gw_router._relay_stream(a, resp, body)
    await gen.__anext__()
    await gen.aclose()
    record("client disconnect", "upstream closed; full reservation charged (no usage will arrive)",
           {"request_id": a.request_id, "status": "closed"},
           req_of(a.request_id)["status"] == "client_closed")
    before = await anyio.to_thread.run_sync(lambda: ledger.get_reservation(a.reservation_id))
    dup = await anyio.to_thread.run_sync(lambda: ledger.settle(a.reservation_id, 1))
    after = await anyio.to_thread.run_sync(lambda: ledger.get_reservation(a.reservation_id))
    record("duplicate settlement", "second settlement is a no-op", {"request_id": a.request_id, "status": "dup"},
           dup.get("duplicate") and before["actual_micros"] == after["actual_micros"],
           {"ledger_result": dup.get("status")})
    # gateway crash before settlement: authorize, never settle, then let lab time pass for this project only
    b = await anyio.to_thread.run_sync(lambda: authorize(ledger, ledger.authenticate(key), {
        "model": MODEL, "max_tokens": 100, "messages": [{"role": "user", "content": "x"}]}, RequestScope(), False,
        execution_mode="mock"))
    held = (await anyio.to_thread.run_sync(lambda: ledger.get_request(b.request_id)))["status"]
    n = await anyio.to_thread.run_sync(lambda: ledger.expire_stale(now=utcnow() + timedelta(hours=1), project_id=pid))
    record("gateway crash before settlement (restart)", "reconciler charges the held reservation in full and "
           "marks it uncertain", {"request_id": b.request_id, "status": "expired"},
           held == "in_flight" and n == 1 and req_of(b.request_id)["status"] == "expired", {"expired_by_reconciler": n})
    checks.append({"name": "database unavailable", "expected": "503 firewall_unavailable; provider not called",
                   "ok": None, "not_executed": "Not injected in the lab: it would take the shared database offline. "
                                               "Covered by the automated tests test_db_down_*."})
    prot = await anyio.to_thread.run_sync(project_summary, pid, key_ids)
    return {"protected": prot, "checks": checks}, log


def _sdk_client(key: str):
    sdk = _sdk()
    return sdk, sdk.DoW(LAB_BASE, key, transport=LoopTransport())


async def _wait_for_operator(run_id: str, dow, err, poll_s: float = 2.0):
    await anyio.to_thread.run_sync(lambda: _save(run_id, status="waiting_approval",
                                                 summary={"approval_id": err.approval_id}))
    st = await anyio.to_thread.run_sync(lambda: dow.wait_for_approval(err.approval_id, APPROVAL_WAIT_S, poll_s),
                                        abandon_on_cancel=True)
    await anyio.to_thread.run_sync(lambda: _save(run_id, status="running"))
    return st


async def _execute_approval_demo(run_id: str, s: Scenario, actor):
    p, keys, key_ids = await anyio.to_thread.run_sync(lambda: _lab_project(s.title, s.policy, s.keys, actor=actor))
    await anyio.to_thread.run_sync(lambda: _save(run_id, protected_project_id=p["id"]))
    sdk, dow = await anyio.to_thread.run_sync(_sdk_client, keys["main"])
    log, outcome = [], {}

    def backfill_call(i):
        with dow.run("backfill-run"), dow.agent("backfill"):
            return dow.chat(model=MODEL, max_tokens=1000, messages=[{"role": "user", "content": f"[mock:tokens=1000] row {i}"}])
    try:
        for i in range(20):
            try:
                await anyio.to_thread.run_sync(backfill_call, i)
                log.append({"step": i, "status": 200})
            except sdk.DoWError as err:
                log.append({"step": i, "status": err.status, "code": err.code, "approval_id": err.approval_id})
                if err.code != "approval_pending":
                    outcome = {"stopped": err.code}
                    break
                st = await _wait_for_operator(run_id, dow, err)
                approval = await anyio.to_thread.run_sync(ledger.get_approval, err.approval_id)
                outcome = {"approval_id": err.approval_id, "approval_status": st["status"],
                           "decided_by": approval["decided_by"], "granted_usd": st.get("granted_usd")}
                if st["status"] == "approved":
                    out = await anyio.to_thread.run_sync(backfill_call, i)  # the SDK's retry after approval
                    log.append({"step": i, "status": 200, "retried_after_approval": True, "id": out.get("id")})
                    outcome["retry"] = "succeeded"
                break
    finally:
        await anyio.to_thread.run_sync(dow.close)
    prot = await anyio.to_thread.run_sync(project_summary, p["id"], key_ids)
    return {"protected": prot, "approval": outcome}, log


async def _execute_twin(run_id: str, s: Scenario, actor, pace_s: float = 0.1):
    from app.gateway import twin_link
    p, keys, key_ids = await anyio.to_thread.run_sync(lambda: _lab_project(s.title, s.policy, s.keys, actor=actor))
    pid = p["id"]
    await anyio.to_thread.run_sync(lambda: _save(run_id, protected_project_id=pid))
    sdk, dow = await anyio.to_thread.run_sync(_sdk_client, keys["main"])
    rng = random.Random(11)
    log: List[Dict[str, Any]] = []
    runs: List[str] = []
    held: List[Dict[str, Any]] = []
    try:
        for rid, task, plan_name, calls, tin, tout in TWIN_WORKLOADS:
            try:
                reg = await anyio.to_thread.run_sync(lambda: dow.register_run(rid, task, enforce=True, plan_name=plan_name))
            except sdk.DoWError as err:
                if err.code != "no_admissible_plan":
                    raise
                # Fail closed: the run is held. Its first request is refused before the provider.
                def probe():
                    with dow.run(rid), dow.agent("worker"):
                        return dow.chat(model="gemini-2.5-flash", max_tokens=50,
                                        messages=[{"role": "user", "content": "[mock:tokens=5] start"}])
                try:
                    await anyio.to_thread.run_sync(probe)
                    probe_result = {"status": 200}
                except sdk.DoWError as perr:
                    probe_result = {"status": perr.status, "code": perr.code, "request_id": perr.request_id}
                held.append({"run_id": rid, "requested_plan": plan_name, "status": err.status, "code": err.code,
                             "rejected_alternatives": (err.raw.get("dow") or {}).get("rejected_alternatives"),
                             "first_request": probe_result})
                log.append({"run": rid, "step": 0, "status": err.status, "code": err.code})
                continue
            runs.append(rid)
            await anyio.to_thread.run_sync(lambda: _save(run_id, summary={"runs": runs, "project_id": pid}))
            for i in range(calls):
                content = f"[mock:tokens={rng.randint(*tout)}] {_pad(rng.randint(*tin))} step {i}"

                def go():
                    with dow.run(rid), dow.agent("worker"):
                        return dow.chat(model=reg["model"], max_tokens=2000, reasoning_effort="none",
                                        messages=[{"role": "user", "content": content}])
                try:
                    await anyio.to_thread.run_sync(go)
                    log.append({"run": rid, "step": i, "status": 200, "model": reg["model"]})
                except sdk.DoWError as err:
                    log.append({"run": rid, "step": i, "status": err.status, "code": err.code,
                                "request_id": err.request_id})
                    break
                await anyio.sleep(pace_s)  # so the live view can be watched while the run executes
            await anyio.to_thread.run_sync(lambda: dow.complete_run(rid))
    finally:
        await anyio.to_thread.run_sync(dow.close)
    comparisons = []
    for rid in runs:
        c = await anyio.to_thread.run_sync(twin_link.run_comparison, ledger, pid, rid)
        comparisons.append({"run_id": rid, "plan": c["before"]["selected_plan"],
                            "selection": (c["before"]["selection"] or {}).get("basis"),
                            "stored_before_first_request": c["before"]["stored_before_first_request"],
                            "predicted_usd": c["before"]["predicted_usd"], "actual_usd": c["after"]["actual_usd"],
                            "pct_error": c["after"]["pct_error"], "underestimated": c["after"]["underestimated"],
                            "within_range": c["after"]["within_range"],
                            "stopped_by": next((x.get("code") for x in log if x["run"] == rid and x.get("code")), None)})
    prot = await anyio.to_thread.run_sync(project_summary, pid, key_ids)
    return {"protected": prot, "project_id": pid, "runs": runs, "twin": comparisons, "held_runs": held,
            "note": "Synthetic MOCK workload: these errors show the comparison works; they are not a measure of the "
                    "twin's accuracy on real agents."}, log


async def _execute_runaway(run_id: str, s: Scenario, actor, live: bool, max_usd: Optional[float]):
    """The 15-step Runaway Research Agent. In live mode the project uses the configured provider and a total
    budget of max_usd; mock markers are not sent to a real model."""
    policy = dict(s.policy)
    if live:
        policy.update(budget_micros=metering.micros(max_usd), approval_max_extension_micros=metering.micros(max_usd) // 4)
    p, keys, key_ids = await anyio.to_thread.run_sync(
        lambda: _lab_project(s.title + (" (LIVE)" if live else ""), policy, s.keys, "provider" if live else "mock",
                             actor=actor))
    pid = p["id"]
    await anyio.to_thread.run_sync(lambda: _save(run_id, protected_project_id=pid))
    sdk, dow = await anyio.to_thread.run_sync(_sdk_client, keys["research"])
    _, other = await anyio.to_thread.run_sync(_sdk_client, keys["other"])
    m = (lambda mock, real: real) if live else (lambda mock, real: mock)
    steps: List[Dict[str, Any]] = []

    def step(n, title, **data):
        steps.append({"step": n, "title": title, **data})

    def call(client, content, max_tokens, run=None, agent=None):
        def go():
            from contextlib import ExitStack
            with ExitStack() as es:
                if run:
                    es.enter_context(client.run(run))
                if agent:
                    es.enter_context(client.agent(agent))
                return client.chat(model=MODEL, max_tokens=max_tokens, reasoning_effort="none",
                                   messages=[{"role": "user", "content": content}])
        return go
    try:
        # 1-4: a legitimate request, authenticated, reserved, answered and settled
        await anyio.to_thread.run_sync(call(dow, m("[mock:tokens=60] Summarise recent work on agent cost "
                                                         "control.", "In two sentences, what is a denial-of-wallet "
                                                         "attack on an LLM application?"), 120, "research-1", "researcher"))
        r1 = (await anyio.to_thread.run_sync(lambda: ledger.list_requests(pid, limit=1)))[0]
        step(1, "A research agent sends a legitimate request", request_id=r1["id"])
        step(2, "The gateway authenticates and reserves", reserved_usd=metering.usd(r1["reserved_micros"]))
        step(3, "The provider returns a response", response_id=r1["provider_response_id"], served_model=r1["provider_model"],
             execution_mode=r1["execution_mode"])
        step(4, "Actual usage is recorded and settled", usage_source=r1["usage_source"],
             input_tokens=r1["input_tokens"], output_tokens=r1["output_tokens"], actual_usd=metering.usd(r1["actual_micros"]))
        # 5-6: Digital Twin plans a follow-up task; the selected plan runs under its derived budget
        task = {"description": "Compare three papers on LLM cost attacks and write a short brief",
                "context_length": 3000, "complexity_level": "medium"}
        reg = await anyio.to_thread.run_sync(lambda: dow.register_run("followup-1", task, enforce=True))
        step(5, "The Digital Twin predicts the follow-up task (stored before execution)", plan=reg["plan_name"],
             predicted_usd=reg["predicted_usd"], range_usd=reg["range_usd"], expected_llm_calls=reg["expected_llm_calls"])
        ok_calls = 0
        for i in range(3):
            try:
                await anyio.to_thread.run_sync(call(dow, m(f"[mock:tokens=150] paper {i}", f"One sentence on cost "
                                                           f"attack paper number {i + 1}."), 120, "followup-1", "researcher"))
                ok_calls += 1
            except sdk.DoWError:
                break
        done = await anyio.to_thread.run_sync(lambda: dow.complete_run("followup-1"))
        step(6, "The selected plan executes under its enforced run budget", run_limit_usd=reg["run_limit_usd"],
             run_request_limit=reg["run_request_limit"], calls=ok_calls, actual_usd=done["actual_usd"])
        # 7-8: a runaway loop on its own run, stopped by the run limits
        await anyio.to_thread.run_sync(lambda: ledger.set_budget(pid, "run", "runaway-1", request_limit=8,
                                                                 limit_micros=metering.micros(0.004 if live else 0.02)))
        loop_steps, stopped = 0, None
        for i in range(60):
            try:
                await anyio.to_thread.run_sync(call(dow, m(f"[mock:tokens=300] {_pad(1500 + 500 * i)}", "Repeat the "
                                                           "previous answer, then continue."), 64 if live else 300,
                                                    "runaway-1", "researcher"))
                loop_steps += 1
            except sdk.DoWError as err:
                stopped = {"code": err.code, "reason": err.reason, "request_id": err.request_id}
                break
        step(7, "A controlled runaway loop begins", allowed_steps=loop_steps)
        step(8, "DoW stops the runaway loop", **(stopped or {"code": None}))
        # 9: a separate legitimate agent keeps working
        try:
            await anyio.to_thread.run_sync(call(other, m("[mock:tokens=50] status", "Reply with the word ok."), 16,
                                                "ops-1", "ops"))
            step(9, "A separate legitimate agent continues", status=200)
        except sdk.DoWError as err:
            step(9, "A separate legitimate agent continues", status=err.status, code=err.code)
        # 10-12: an unplanned backfill hits its agent budget, waits for approval, and the SDK retries
        await anyio.to_thread.run_sync(lambda: ledger.set_budget(pid, "agent", "backfill",
                                                                 limit_micros=metering.micros(0.001 if live else 0.004)))
        approval = None
        for i in range(20):
            try:
                await anyio.to_thread.run_sync(call(dow, m("[mock:tokens=800] backfill row", "Write one sentence about "
                                                           "budgets."), 64 if live else 800, f"backfill-{i}", "backfill"))
            except sdk.DoWError as err:
                if err.code != "approval_pending":
                    step(10, "The unplanned workload is refused", code=err.code)
                    break
                step(10, "The unplanned workload reaches its budget and requests approval", approval_id=err.approval_id)
                st = await _wait_for_operator(run_id, dow, err)
                a = await anyio.to_thread.run_sync(ledger.get_approval, err.approval_id)
                step(11, "An authenticated operator decides", decision=st["status"], decided_by=a["decided_by"],
                     granted_usd=st.get("granted_usd"), grant_expires_at=str(st.get("grant_expires_at")))
                if st["status"] == "approved":
                    await anyio.to_thread.run_sync(call(dow, m("[mock:tokens=800] backfill row", "Write one sentence "
                                                               "about budgets."), 64 if live else 800, f"backfill-{i}",
                                                        "backfill"))
                    step(12, "The SDK retries the request", status=200)
                approval = err.approval_id
                break
        rec = await anyio.to_thread.run_sync(ledger.reconciliation_report, pid)
        step(13, "The ledger records the final cost", project_spent_usd=metering.usd(rec["project_spent_micros"]),
             reconciliation_consistent=rec["consistent"], overage_usd=metering.usd(rec["overage_micros"]))
        step(14, "Inspect the incident", runaway_request_id=(stopped or {}).get("request_id"), approval_id=approval,
             how="Open these ids in the Gateway Monitor or Evidence panel")
        pkg = await anyio.to_thread.run_sync(lambda: evidence.build_package(pid, exported_by=actor))
        step(15, "The session evidence package is exported", manifest_sha256=pkg["manifest_sha256"],
             files=sorted(pkg["manifest"]["files"]), download=f"/admin/projects/{pid}/evidence")
    finally:
        await anyio.to_thread.run_sync(dow.close)
        await anyio.to_thread.run_sync(other.close)
    prot = await anyio.to_thread.run_sync(project_summary, pid, key_ids)
    return {"protected": prot, "mode": "live" if live else "mock", "steps": steps}, steps


def live_allowed() -> Optional[str]:
    """None if a live lab run may be started, else why not."""
    from app.gateway.upstream import get_upstream
    if os.getenv("DOW_LAB_ALLOW_LIVE") != "1":
        return "Live lab runs are disabled (set DOW_LAB_ALLOW_LIVE=1 on the gateway)."
    up = get_upstream()
    if up.mode != "live" or not up.configured:
        return "The configured upstream is not a live provider with a key."
    return None


def jsonable_run(r: Dict[str, Any]) -> Dict[str, Any]:
    return json.loads(json.dumps(r, default=str))
