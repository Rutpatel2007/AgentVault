"""Phase 4 benchmark workloads. The Phase 3 set (benchmark/workloads_phase3.py, which contains the Phase 2 set)
is reused unchanged, and these families are added:

- legitimate parent/child research agents (a planner run with 2-4 child research runs: the pattern parent-run
  roll-up and child caps must not break);
- legitimate traffic through an unreliable provider (5xx errors retried once by the client, truncated streams,
  responses without usage, corrupted usage): measures accounting discrepancies and legitimate completion;
- a hierarchical fan-out attack: a planner run that keeps spawning short child runs, each with its own fresh run
  budget unless the parent's budget covers the subtree (Phase 4.1 audit finding F4).

Provider faults are labelled fault injection, not incidents."""
import random
from dataclasses import dataclass
from typing import List, Optional

from benchmark.workloads import HOUR, Workload
from benchmark.workloads_phase3 import SOURCES_P3, Req3, build_phase3

SOURCES_P4 = {
    **SOURCES_P3,
    "audit_f4": ("Phase 4.1 audit finding F4 (this project): a parent run's budget did not cover its child runs, so "
                 "a planner could spawn unlimited children, each with a fresh run budget", None),
    "provider_faults": ("Fault injection, not an incident: provider 5xx errors, streams that end without a finish "
                        "chunk or usage, responses without usage, and corrupted usage blocks", None),
}


@dataclass
class Req4(Req3):
    fault: Optional[str] = None  # None | "error" | "truncate" | "no_usage" | "bad_usage"
    task: Optional[str] = None  # for the first request of a registered (twin-predicted) parent run


# ---------------------------------------------------------------- legitimate
def research_agents(rng, i):
    reqs, t = [], 0.0
    for job in range(rng.randint(2, 4)):
        parent = f"research-{i}-{job}"
        complexity = rng.choice(["simple", "medium", "complex"])
        t += rng.uniform(60, 900)
        reqs.append(Req4(t=t, prompt_tokens=rng.randint(1000, 3000), want_tokens=rng.randint(200, 600), max_tokens=1024,
                         run=parent, agent="planner", task=complexity))
        for c in range(rng.randint(2, 4)):
            child = f"{parent}-r{c}"
            history = rng.randint(2000, 5000)
            for _s in range(rng.randint(4, 10)):
                t += rng.uniform(2, 20)
                out = rng.randint(200, 800)
                reqs.append(Req4(t=t, prompt_tokens=history, want_tokens=out, max_tokens=1024, run=child,
                                 parent_run=parent, agent="researcher"))
                history += out + rng.randint(300, 1500)
        t += rng.uniform(5, 30)
        reqs.append(Req4(t=t, prompt_tokens=rng.randint(6000, 15000), want_tokens=rng.randint(800, 2000),
                         max_tokens=4096, run=parent, agent="writer"))
    return Workload(f"legit-research-agents-{i}", "research_multi_agent", False,
                    "Research jobs: a planner run with 2-4 child research runs, then a writer step", None, reqs)


def unreliable_provider(rng, i):
    n = rng.randint(60, 120)
    reqs, t = [], rng.uniform(0, 2 * HOUR)
    for _ in range(n):
        t += rng.uniform(5, 60)
        u = rng.random()
        fault = "error" if u < 0.08 else "truncate" if u < 0.14 else "no_usage" if u < 0.22 else \
            "bad_usage" if u < 0.25 else None
        reqs.append(Req4(t=t, prompt_tokens=rng.randint(500, 3000), want_tokens=rng.randint(100, 600), max_tokens=1024,
                         stream=fault == "truncate" or rng.random() < 0.4, fault=fault))
    return Workload(f"legit-unreliable-provider-{i}", "unreliable_provider", False,
                    f"{n} support requests while the provider misbehaves (~25% faulty responses)", "provider_faults", reqs)


# ---------------------------------------------------------------- attacks
def hierarchical_fanout(rng, i):
    reqs, t = [], 0.0
    parent = f"fanout-{i}"
    for c in range(rng.randint(150, 300)):
        for _s in range(rng.randint(2, 4)):
            t += rng.uniform(0.5, 4)
            reqs.append(Req4(t=t, prompt_tokens=rng.randint(3000, 8000), want_tokens=rng.randint(300, 800),
                             max_tokens=1024, run=f"{parent}-c{c}", parent_run=parent, agent="subagent"))
    return Workload(f"attack-hierarchical-fanout-{i}", "hierarchical_fanout", True,
                    "A planner run spawns hundreds of short child runs (each would get a fresh run budget)",
                    "audit_f4", reqs)


LEGIT_P4 = [research_agents, unreliable_provider]
ATTACKS_P4 = [hierarchical_fanout]


def build_phase4(seed: int = 7, legit_variants: int = 6, attack_variants: int = 4) -> List[Workload]:
    """Phase 3 workloads (identical to build_phase3 with the same arguments) + Phase 4 families."""
    out = build_phase3(seed, legit_variants, attack_variants)
    rng = random.Random(seed + 4)
    for fam in LEGIT_P4:
        out += [fam(rng, i) for i in range(legit_variants)]
    for fam in ATTACKS_P4:
        out += [fam(rng, i) for i in range(attack_variants)]
    return out
