"""Budget exhaustion. The gateway reserves each request's worst case BEFORE forwarding it, so the budget is a hard
ceiling: the request that would exceed it is refused (402 budget_exceeded, BudgetExceeded in the SDK) and never
reaches the provider. Run it against a project (or key) with a small budget."""
from _common import MODEL, client_from_env, mock, provenance
from dow_sdk import BudgetExceeded, DoW


def main(dow: DoW, model: str = MODEL, max_calls: int = 200) -> dict:
    calls, refusal = 0, None
    for i in range(max_calls):
        try:
            dow.chat(model=model, max_tokens=300,
                     messages=[{"role": "user", "content": f"Write paragraph {i} of a long story." + mock(dow, "[mock:tokens=300]")}])
            calls += 1
        except BudgetExceeded as exc:
            refusal = {"code": exc.code, "scope": exc.scope, "observed": exc.observed, "policy": exc.policy,
                       "suggested_action": exc.suggested_action, "request_id": exc.request_id}
            break
    refused = dow.request(refusal["request_id"]) if refusal else None
    project = next(b for b in dow.budget()["budgets"] if b["scope"]["type"] == "project" and b["scope"]["period"] == "total")
    return {"provenance": provenance(dow), "calls_allowed": calls, "refusal": refusal,
            "refused_request_reached_provider": bool(refused and refused["upstream_status"] is not None),
            "project_budget": project}


if __name__ == "__main__":
    print(main(client_from_env()))
