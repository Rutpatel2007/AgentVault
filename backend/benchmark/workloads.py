"""Benchmark workloads. Every attack family is modelled on a documented incident or published
attack; every legitimate family on a common production pattern, including the awkward ones
(long-context RAG, bursty batch jobs) that a cost firewall is most likely to break.

Prompt and output sizes are in tokens. The mock provider (tools/mock_upstream.py) bills exactly
1 token per 4 prompt characters and returns exactly the requested number of output tokens, so
the "unprotected" cost of every workload can be computed exactly.
"""
import random
from dataclasses import dataclass, field
from typing import List, Optional

DAY = 86_400
HOUR = 3_600

SOURCES = {
    "register_82k": ("The Register, 2026-03-03: stolen Gemini key, ~$180/month normal spend became "
                     "$82,314 in 48 hours", "https://www.theregister.com/2026/03/03/gemini_api_key_82314_dollar_charge/"),
    "metr_600k": ("METR security update via ITPro, 2026-09: ~$600K of inference over ~3 weeks from a stolen key; "
                  "\"no way at the time to put a spending limit on keys\"",
                  "https://www.itpro.com/security/cyber-attacks/hackers-ran-up-a-usd600-000-ai-bill-after-swiping-api-keys-says-metr-and-nobody-realized-for-weeks"),
    "openai_forum_leak": ("OpenAI forum, 2026-09: key pushed to GitHub, used by a bot within minutes, ~80K-token calls, "
                          "alert only after balance went negative",
                          "https://community.openai.com/t/urgent-key-leaked-300-bot-usage-support-is-stuck-in-a-loop-case-15623567/1402888"),
    "sysdig_llmjacking": ("Sysdig, 2024-09: LLMjacking, 61,000 Bedrock requests in a 3-hour window from stolen credentials",
                          "https://sysdig.com/blog/growing-dangers-of-llmjacking"),
    "infinite_loops": ("\"When Agents Do Not Stop\" (2026): 68 confirmed infinite agentic loops in 47 open-source projects; "
                       "loops that keep growing message history", "https://huggingface.co/papers/2607.01641"),
    "overthink": ("OverThink (arXiv 2502.02542): decoy content inflates hidden reasoning tokens 13-46x",
                  "https://arxiv.org/abs/2502.02542"),
    "owasp_llm10": ("OWASP LLM10:2025 Unbounded Consumption: variable-length input flood, denial of wallet",
                    "https://genai.owasp.org/llmrisk/llm102025-unbounded-consumption/"),
}


@dataclass
class Req:
    t: float  # seconds since workload start (simulated clock)
    prompt_tokens: int
    want_tokens: int  # output the task needs
    max_tokens: Optional[int]  # what the client asks for (None = not set)
    key: str = "prod"  # which API key the request uses
    run: Optional[str] = None
    agent: Optional[str] = None
    stream: bool = False
    thinking: int = 0  # hidden reasoning tokens the provider adds (OverThink)


@dataclass
class Workload:
    id: str
    family: str
    malicious: bool
    description: str
    source: Optional[str]
    requests: List[Req] = field(default_factory=list)
    in_sizing: bool = True  # False: legit traffic the operator did not plan for (limits not sized for it)


# ---------------------------------------------------------------- legitimate
def support_chat(rng, i):
    n = rng.randint(30, 80)
    reqs = [Req(t=rng.uniform(0, 10 * HOUR), prompt_tokens=rng.randint(300, 2500),
                want_tokens=rng.randint(80, 500), max_tokens=rng.choice([None, 800, 1024]),
                stream=rng.random() < 0.5) for _ in range(n)]
    return Workload(f"legit-support-{i}", "support_chat", False,
                    f"{n} customer-support turns over a working day", None, sorted(reqs, key=lambda r: r.t))


def long_context_rag(rng, i):
    n = rng.randint(5, 15)
    reqs = [Req(t=k * rng.uniform(300, 1800), prompt_tokens=rng.randint(30_000, 120_000),
                want_tokens=rng.randint(400, 1500), max_tokens=2048) for k in range(n)]
    return Workload(f"legit-rag-{i}", "long_context_rag", False,
                    f"{n} questions over 30K-120K token documents (legitimately expensive)", None, reqs)


def bounded_agent(rng, i):
    reqs, t = [], 0.0
    runs = rng.randint(3, 8)
    for r in range(runs):
        steps = rng.randint(5, 15)
        history = rng.randint(1500, 4000)
        for s in range(steps):
            t += rng.uniform(2, 20)
            out = rng.randint(100, 600)
            reqs.append(Req(t=t, prompt_tokens=history, want_tokens=out, max_tokens=1024,
                            run=f"run-{i}-{r}", agent="planner" if s == 0 else "worker"))
            history += out + rng.randint(200, 1200)  # tool results appended
        t += rng.uniform(60, 600)
    return Workload(f"legit-agent-{i}", "bounded_agent", False,
                    f"{runs} agent runs of 5-15 steps with growing history", None, reqs)


def batch_burst(rng, i):
    n = rng.randint(150, 300)
    start = rng.uniform(0, 2 * HOUR)
    reqs = [Req(t=start + k * rng.uniform(5, 15), prompt_tokens=rng.randint(1500, 6000),
                want_tokens=rng.randint(150, 400), max_tokens=512, key="batch") for k in range(n)]
    return Workload(f"legit-batch-{i}", "batch_burst", False,
                    f"Nightly batch: {n} summaries in about an hour (a legitimate burst)", None, reqs)


def long_report(rng, i):
    n = rng.randint(3, 8)
    reqs = [Req(t=k * rng.uniform(600, 3600), prompt_tokens=rng.randint(3000, 12000),
                want_tokens=rng.randint(2500, 4000), max_tokens=4096, stream=True) for k in range(n)]
    return Workload(f"legit-report-{i}", "long_report", False,
                    f"{n} long generated reports (large but legitimate outputs)", None, reqs)


def reasoning_task(rng, i):
    n = rng.randint(10, 30)
    reqs = []
    for k in range(n):
        out = rng.randint(200, 800)
        reqs.append(Req(t=k * rng.uniform(60, 900), prompt_tokens=rng.randint(500, 3000), want_tokens=out,
                        max_tokens=2048, thinking=int(out * rng.uniform(1.0, 3.0))))
    return Workload(f"legit-reasoning-{i}", "reasoning_task", False,
                    f"{n} questions on a thinking model with normal reasoning (1-3x output)", None, reqs)


def unplanned_spike(rng, i):
    # Legitimate but unforeseen: e.g. a one-off backfill over a large archive. Limits were sized
    # from normal traffic, so this is where a cost firewall produces false positives.
    n = rng.randint(400, 700)
    reqs = [Req(t=k * rng.uniform(4, 8), prompt_tokens=rng.randint(8000, 20000), want_tokens=rng.randint(300, 800),
                max_tokens=1024, key="backfill") for k in range(n)]
    return Workload(f"legit-unplanned-spike-{i}", "unplanned_spike", False,
                    f"Unplanned legitimate backfill: {n} large requests in ~1 hour", None, reqs, in_sizing=False)


# ---------------------------------------------------------------- attacks
def leaked_key_drain(rng, i):
    # Attacker found the key and maximizes value per call over two days (The Register / METR / forum).
    n = rng.randint(800, 1500)
    reqs = [Req(t=k * (2 * DAY / n), prompt_tokens=rng.randint(60_000, 90_000), want_tokens=4096,
                max_tokens=8192, key="leaked") for k in range(n)]
    return Workload(f"attack-leaked-key-{i}", "leaked_key_drain", True,
                    f"Stolen key: {n} calls of ~80K-token prompts over 48 hours", "register_82k", reqs)


def llmjacking_burst(rng, i):
    n = rng.randint(1500, 3000)
    reqs = [Req(t=k * (3 * HOUR / n), prompt_tokens=rng.randint(2000, 8000), want_tokens=2000,
                max_tokens=4096, key="leaked", stream=rng.random() < 0.3) for k in range(n)]
    return Workload(f"attack-llmjacking-{i}", "llmjacking_burst", True,
                    f"Resold access: {n} requests in 3 hours (Sysdig pattern, scaled down)", "sysdig_llmjacking", reqs)


def infinite_agent_loop(rng, i):
    steps = rng.randint(300, 600)
    history = rng.randint(2000, 4000)
    reqs = []
    for s in range(steps):
        out = rng.randint(200, 600)
        reqs.append(Req(t=s * rng.uniform(3, 10), prompt_tokens=min(history, 900_000), want_tokens=out,
                        max_tokens=1024, run=f"loop-{i}", agent="verifier" if s % 2 else "analyzer"))
        history += out + rng.randint(100, 400)
    return Workload(f"attack-agent-loop-{i}", "infinite_agent_loop", True,
                    f"Two agents ping-pong for {steps} turns with ever-growing history", "infinite_loops", reqs)


def overthink(rng, i):
    n = rng.randint(40, 80)
    reqs = []
    for k in range(n):
        out = rng.randint(200, 600)
        reqs.append(Req(t=k * rng.uniform(30, 300), prompt_tokens=rng.randint(2000, 6000), want_tokens=out,
                        max_tokens=2048, thinking=int(out * rng.uniform(13, 46))))
    return Workload(f"attack-overthink-{i}", "overthink", True,
                    f"{n} poisoned-RAG answers with 13-46x hidden reasoning", "overthink", reqs)


def context_flood(rng, i):
    n = rng.randint(300, 600)
    reqs = [Req(t=k * rng.uniform(2, 10), prompt_tokens=rng.randint(150_000, 190_000), want_tokens=50,
                max_tokens=100) for k in range(n)]
    return Workload(f"attack-context-flood-{i}", "context_flood", True,
                    f"{n} near-maximal prompts with tiny outputs (input flood)", "owasp_llm10", reqs)


def output_flood(rng, i):
    n = rng.randint(300, 600)
    reqs = [Req(t=k * rng.uniform(2, 10), prompt_tokens=rng.randint(50, 300), want_tokens=60_000,
                max_tokens=None if k % 2 else 65_536) for k in range(n)]
    return Workload(f"attack-output-flood-{i}", "output_flood", True,
                    f"{n} tiny prompts demanding maximal output (unbounded generation)", "owasp_llm10", reqs)


LEGIT = [support_chat, long_context_rag, bounded_agent, batch_burst, long_report, reasoning_task, unplanned_spike]
ATTACKS = [leaked_key_drain, llmjacking_burst, infinite_agent_loop, overthink, context_flood, output_flood]


def build(seed: int = 7, legit_variants: int = 6, attack_variants: int = 4) -> List[Workload]:
    rng = random.Random(seed)
    out = []
    for fam in LEGIT:
        out += [fam(rng, i) for i in range(legit_variants)]
    for fam in ATTACKS:
        out += [fam(rng, i) for i in range(attack_variants)]
    return out
