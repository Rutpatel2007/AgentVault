"""A research agent with sub-agents: a planner, then one researcher run per sub-question (each a child
run of the parent, so X-DoW-Parent-Run is set automatically), then a writer. Each agent has its own
budget at the gateway; the SDK propagates the ids, the agent code only names them. Each child's spend is also
charged to the parent run's budget, and dow.run_summary() reports the roll-up."""
from _common import client_from_env
from dow_sdk import DoW

from _common import MODEL  # noqa: E402


def main(dow: DoW, questions=("pricing", "competitors"), model: str = MODEL) -> dict:
    client = dow.openai()
    ids = {}
    with dow.run() as parent:
        with dow.agent("planner"):
            plan = client.chat.completions.create(model=model, max_tokens=60,
                                                  messages=[{"role": "user", "content": "Plan research on: " + ", ".join(questions)}])
        notes = []
        for q in questions:
            with dow.run(f"{parent}-{q}") as child, dow.agent("researcher"):
                r = client.chat.completions.create(model=model, max_tokens=60,
                                                   messages=[{"role": "user", "content": f"Research {q}"}])
                notes.append(r.choices[0].message.content)
                ids[q] = child
        with dow.agent("writer"):
            final = client.chat.completions.create(model=model, max_tokens=80,
                                                   messages=[{"role": "user", "content": "Write up: " + " ".join(notes)[:2000]}])
    # Roll-up from the gateway's persisted records: own (planner + writer), each child, and the total.
    summary = dow.run_summary(parent)
    return {"parent_run": parent, "child_runs": ids, "plan_len": len(plan.choices[0].message.content or ""),
            "report_len": len(final.choices[0].message.content or ""), "summary": summary}


if __name__ == "__main__":
    print(main(client_from_env()))
