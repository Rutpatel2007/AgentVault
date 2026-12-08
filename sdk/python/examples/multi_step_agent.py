"""A multi-step agent whose run is registered with the Digital Twin first. With enforce=True the
run's budget and request cap come from the twin's prediction, so a run that loops far past its plan
is stopped by the gateway (request_limit_exceeded or budget_exceeded) instead of running up a bill."""
from openai import APIStatusError

from _common import client_from_env
from dow_sdk import DoW

from _common import MODEL  # noqa: E402


def main(dow: DoW, max_steps: int = 50, model: str = MODEL) -> dict:
    client = dow.openai()
    task = {"description": "Draft and refine a short product FAQ", "context_length": 800, "complexity_level": "simple"}
    history = [{"role": "user", "content": task["description"]}]
    steps, stopped = 0, None
    with dow.run(task=task, enforce=True, margin=1.0) as run_id:
        for _ in range(max_steps):  # a buggy agent that never decides it is done
            try:
                r = client.chat.completions.create(model=model, messages=history, max_tokens=80)
            except APIStatusError as exc:
                err = DoW.as_error(exc)
                stopped = {"code": err.code, "reason": err.reason, "scope": err.scope}
                break
            history += [{"role": "assistant", "content": r.choices[0].message.content},
                        {"role": "user", "content": "Improve it."}]
            steps += 1
    return {"run_id": run_id, "steps_completed": steps, "stopped_by_gateway": stopped}


if __name__ == "__main__":
    print(main(client_from_env()))
