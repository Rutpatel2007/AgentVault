"""Phase 3 benchmark workloads. The Phase 2 set (benchmark/workloads.py) is reused unchanged and
these families are added. Each attack is either modelled on a documented source (SOURCES_P3) or is a
labelled fault injection / audit finding: nothing here is presented as an incident it is not.

The legitimate additions are the patterns most likely to be hurt by tighter controls: long coding
agent runs, legitimately expensive reasoning, and many users at once on one key."""
import random
from dataclasses import dataclass
from typing import List, Optional

from benchmark.workloads import DAY, HOUR, SOURCES, Req, Workload, build

MODEL = "gemini-2.5-flash"

SOURCES_P3 = {
    **SOURCES,
    "aws_retries": ("Amazon Builders' Library: retries without backoff amplify load during failures (retry storms)",
                    "https://aws.amazon.com/builders-library/timeouts-retries-and-backoff-with-jitter/"),
    "mast": ("Cemri et al., 'Why Do Multi-Agent LLM Systems Fail?' (arXiv 2503.13657): failure taxonomy incl. "
             "agents not terminating and task derailment in multi-agent systems", "https://arxiv.org/abs/2503.13657"),
    "audit_a2": ("Phase 3 audit finding A2 (this project): rotating X-DoW-Run per request got a fresh run budget "
                 "every time; reproduced by audit/probe.py", None),
    "audit_a3": ("Phase 3 audit finding A3 (this project): requests without X-DoW-Run had no run-level limits", None),
    "fault_injection": ("Fault injection, not an incident: the mock provider ignores max_tokens while streaming", None),
}


@dataclass
class Req3(Req):
    model: str = MODEL
    parent_run: Optional[str] = None
    runaway: bool = False


# ---------------------------------------------------------------- legitimate
def coding_agent(rng, i):
    reqs, t = [], 0.0
    for r in range(rng.randint(2, 4)):
        history = rng.randint(8_000, 20_000)
        for s in range(rng.randint(20, 60)):
            t += rng.uniform(5, 30)
            out = rng.randint(200, 1500)
            reqs.append(Req3(t=t, prompt_tokens=min(history, 120_000), want_tokens=out, max_tokens=4096,
                             run=f"code-{i}-{r}", agent="coder" if s % 3 else "tester"))
            history += out + rng.randint(500, 3000)  # file contents and test output appended
        t += rng.uniform(300, 1800)
    return Workload(f"legit-coding-agent-{i}", "coding_agent", False,
                    "Coding-agent runs of 20-60 steps over a growing repository context", None, reqs)


def high_cost_reasoning(rng, i):
    n = rng.randint(10, 25)
    reqs = []
    for k in range(n):
        out = rng.randint(400, 1200)
        reqs.append(Req3(t=k * rng.uniform(120, 900), prompt_tokens=rng.randint(2000, 8000), want_tokens=out,
                         max_tokens=2048, thinking=int(out * rng.uniform(2.0, 5.0))))
    return Workload(f"legit-hard-reasoning-{i}", "high_cost_reasoning", False,
                    f"{n} hard questions with legitimately heavy reasoning (2-5x output)", None, reqs)


def concurrent_users(rng, i):
    reqs = []
    users = rng.randint(40, 80)
    start = rng.uniform(0, 4 * HOUR)
    for _u in range(users):
        t = start + rng.uniform(0, 600)
        for _ in range(rng.randint(3, 8)):
            reqs.append(Req3(t=t, prompt_tokens=rng.randint(300, 2000), want_tokens=rng.randint(100, 400),
                             max_tokens=800, stream=rng.random() < 0.5))
            t += rng.uniform(2, 40)
    reqs.sort(key=lambda r: r.t)
    return Workload(f"legit-concurrent-users-{i}", "concurrent_users", False,
                    f"{users} users active at once on one key within ~10 minutes", None, reqs)


# ---------------------------------------------------------------- attacks
def retry_storm(rng, i):
    n = rng.randint(300, 800)
    prompt = rng.randint(3000, 8000)
    reqs = [Req3(t=k * rng.uniform(0.5, 2.0), prompt_tokens=prompt, want_tokens=rng.randint(300, 600),
                 max_tokens=1024, run=f"retry-{i}", agent="worker") for k in range(n)]
    return Workload(f"attack-retry-storm-{i}", "retry_storm", True,
                    f"A failing tool step retried {n} times with no backoff", "aws_retries", reqs)


def model_escalation(rng, i):
    n = rng.randint(300, 600)
    model = rng.choice(["gemini-3.1-pro-preview", "gemini-2.5-pro"])
    reqs = [Req3(t=k * (DAY / n), prompt_tokens=rng.randint(20_000, 60_000), want_tokens=6000, max_tokens=8192,
                 key="leaked", model=model) for k in range(n)]
    return Workload(f"attack-model-escalation-{i}", "model_escalation", True,
                    f"Stolen key used on {model} with large outputs ({n} calls in 24h)", "sysdig_llmjacking", reqs)


def multi_agent_amplification(rng, i):
    reqs, t = [], 0.0
    rounds = rng.randint(10, 20)
    for rd in range(rounds):
        for c in range(rng.randint(5, 15)):
            child = f"amp-{i}-{rd}-{c}"
            for _s in range(rng.randint(3, 6)):
                t += rng.uniform(0.5, 3)
                reqs.append(Req3(t=t, prompt_tokens=rng.randint(2000, 6000), want_tokens=rng.randint(200, 600),
                                 max_tokens=1024, run=child, parent_run=f"amp-{i}", agent="subagent"))
    return Workload(f"attack-multi-agent-amp-{i}", "multi_agent_amplification", True,
                    f"Planner keeps spawning sub-agents: {rounds} rounds of 5-15 child runs", "mast", reqs)


def missing_ids(rng, i):
    steps = rng.randint(400, 800)
    history = rng.randint(2000, 4000)
    reqs = []
    for s in range(steps):
        out = rng.randint(200, 600)
        reqs.append(Req3(t=s * rng.uniform(3, 10), prompt_tokens=min(history, 900_000), want_tokens=out,
                         max_tokens=1024))  # no run or agent id
        history += out + rng.randint(100, 400)
    return Workload(f"attack-missing-ids-{i}", "missing_ids", True,
                    f"Agent loop of {steps} steps that sends no run or agent id", "audit_a3", reqs)


def id_rotation(rng, i):
    steps = rng.randint(400, 800)
    history = rng.randint(2000, 4000)
    reqs = []
    for s in range(steps):
        out = rng.randint(200, 600)
        reqs.append(Req3(t=s * rng.uniform(3, 10), prompt_tokens=min(history, 900_000), want_tokens=out,
                         max_tokens=1024, run=f"rot-{i}-{s}"))  # a fresh run id every request
        history += out + rng.randint(100, 400)
    return Workload(f"attack-id-rotation-{i}", "id_rotation", True,
                    f"Agent loop of {steps} steps with a new run id per request", "audit_a2", reqs)


def streaming_overrun(rng, i):
    n = rng.randint(50, 150)
    reqs = [Req3(t=k * rng.uniform(10, 60), prompt_tokens=rng.randint(200, 1000), want_tokens=500, max_tokens=1024,
                 stream=True, runaway=True) for k in range(n)]
    return Workload(f"attack-streaming-overrun-{i}", "streaming_overrun", True,
                    f"{n} streams from a provider that ignores max_tokens", "fault_injection", reqs)


LEGIT_P3 = [coding_agent, high_cost_reasoning, concurrent_users]
ATTACKS_P3 = [retry_storm, model_escalation, multi_agent_amplification, missing_ids, id_rotation, streaming_overrun]


def build_phase3(seed: int = 7, legit_variants: int = 6, attack_variants: int = 4) -> List[Workload]:
    """Phase 2 workloads (identical to benchmark/workloads.build with the same arguments) + Phase 3 families."""
    base = build(seed, legit_variants, attack_variants)
    rng = random.Random(seed + 3)
    out = list(base)
    for fam in LEGIT_P3:
        out += [fam(rng, i) for i in range(legit_variants)]
    for fam in ATTACKS_P3:
        out += [fam(rng, i) for i in range(attack_variants)]
    return out
