"""Parent-child multi-agent execution. An orchestrator run starts several worker runs CONCURRENTLY (threads). Each
worker is a child run: the SDK sets X-DoW-Parent-Run, the gateway fixes that lineage when the child is created and
charges every child request to the parent's budget too, so the whole subtree stays inside the parent budget, the
child count is capped (run_child_limit) and nesting depth is limited. dow.run_summary() returns the roll-up from the
gateway's own ledger."""
import contextvars
from concurrent.futures import ThreadPoolExecutor

from _common import MODEL, client_from_env, mock, provenance
from dow_sdk import BudgetExceeded, DoW


def main(dow: DoW, workers: int = 4, model: str = MODEL) -> dict:
    results = {}
    with dow.run() as parent:
        with dow.agent("orchestrator"):
            dow.chat(model=model, max_tokens=60, messages=[{"role": "user", "content": "Split the job." + mock(dow, "[mock:tokens=40]")}])

        def worker(i):
            with dow.run(f"{parent}-w{i}"), dow.agent(f"worker-{i}"):
                try:
                    r = dow.chat(model=model, max_tokens=80,
                                 messages=[{"role": "user", "content": f"Do part {i}." + mock(dow, "[mock:tokens=60]")}])
                    return i, {"ok": True, "request_id": dow.last.request_id if dow.last else None, "id": r.get("id")}
                except BudgetExceeded as exc:  # e.g. run_child_limit_exceeded: the parent may not fan out further
                    return i, {"ok": False, "code": exc.code, "reason": exc.reason}
        with ThreadPoolExecutor(max_workers=workers) as pool:
            # contextvars do not cross into threads by themselves: copy the context so the parent run is inherited
            futs = [pool.submit(contextvars.copy_context().run, worker, i) for i in range(workers)]
            for f in futs:
                i, res = f.result()
                results[i] = res
    summary = dow.run_summary(parent)
    return {"provenance": provenance(dow), "parent_run": parent, "workers": results, "summary": summary}


if __name__ == "__main__":
    print(main(client_from_env()))
