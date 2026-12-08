"""Human approval (HOLD) and retry. When a budget with an approval workflow is exhausted, the gateway refuses the
request with 402 approval_pending and opens an approval request for an operator (Security Lab > Human approvals, or
`python -m app.gateway.cli approve --id apr_...`). dow.call() waits for the decision and retries ONCE if approved;
a rejection raises ApprovalRejected. The extension is temporary and never changes the permanent limit.

Needs a project with approvals enabled (approval_max_extension_usd) and a small budget."""
from _common import MODEL, client_from_env, mock, provenance
from dow_sdk import ApprovalPending, DoW


def main(dow: DoW, model: str = MODEL, wait_s: float = 900, poll_s: float = 5, sleep=None) -> dict:
    def step(i):
        return lambda: dow.chat(model=model, max_tokens=200,
                                messages=[{"role": "user", "content": f"Summarise section {i}." + mock(dow, "[mock:tokens=200]")}])
    done, held = 0, None
    for i in range(100):
        try:
            step(i)()
            done += 1
        except ApprovalPending as exc:
            held = exc
            break
    out = {"provenance": provenance(dow), "calls_before_hold": done}
    if held is None:
        return {**out, "note": "the budget was never exhausted"}
    print(f"HELD: approval {held.approval_id} is waiting for an operator ({held.suggested_action})", flush=True)
    kw = {"sleep": sleep} if sleep else {}
    reply = dow.call(step(done), wait_s=wait_s, poll_s=poll_s, **kw)  # waits, then retries once
    st = dow.approval_status(held.approval_id)
    return {**out, "approval_id": held.approval_id, "approval": st, "retried_ok": bool(reply.get("choices")),
            "retry_request_id": dow.last.request_id}


if __name__ == "__main__":
    print(main(client_from_env()))
