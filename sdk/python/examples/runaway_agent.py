"""Runaway agent containment. A buggy agent never decides it is done and re-sends a growing conversation (the
"agent that does not stop" pattern; see docs/security.md for the incidents this models). Its run has a request cap
and a budget, so the gateway stops it; every refused request costs $0 because it never reaches the provider.
Meanwhile a second agent on the same project keeps working."""
from _common import MODEL, client_from_env, mock, provenance
from dow_sdk import BudgetExceeded, DoW


def main(dow: DoW, model: str = MODEL, max_iterations: int = 100) -> dict:
    history = [{"role": "user", "content": "Research everything about LLM pricing." + mock(dow, "[mock:tokens=200]")}]
    allowed, stop, refused_ids = 0, None, []
    with dow.run() as run_id, dow.agent("runaway"):
        for _ in range(max_iterations):
            try:
                r = dow.chat(model=model, max_tokens=250, messages=history)
            except BudgetExceeded as exc:
                stop = stop or {"code": exc.code, "scope": exc.scope, "reason": exc.reason}
                refused_ids.append(exc.request_id)
                if len(refused_ids) >= 3:  # it keeps hammering; each attempt is refused before the provider
                    break
                continue
            allowed += 1
            history += [{"role": "assistant", "content": (r["choices"][0]["message"]["content"] or "")[:2000]},
                        {"role": "user", "content": "Go deeper and repeat everything so far." + mock(dow, "[mock:tokens=200]")}]
    with dow.run() as other, dow.agent("billing-assistant"):
        dow.chat(model=model, max_tokens=50, messages=[{"role": "user", "content": "One-line invoice summary." + mock(dow, "[mock:tokens=20]")}])
    refused = [dow.request(i) for i in refused_ids if i]
    return {"provenance": provenance(dow), "runaway_run": run_id, "calls_allowed": allowed, "stopped_by": stop,
            "refused_attempts": len(refused), "refused_reached_provider": any(r["upstream_status"] is not None for r in refused),
            "refused_charged_usd": sum(r["actual_usd"] or 0 for r in refused),
            "runaway_spend": dow.run_summary(run_id)["subtree_spent_usd"],
            "other_agent_ok": dow.last.status == 200, "other_run": other}


if __name__ == "__main__":
    print(main(client_from_env()))
