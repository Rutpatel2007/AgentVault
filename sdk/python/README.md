# dow_sdk (Python)

Client for the Denial of Wallet gateway: scope propagation, typed errors, usage inspection, and waiting for approvals
and Digital Twin plans. Version 1.0.0rc1. Full guide: [docs/sdk.md](https://github.com/Rutpatel2007/AgentVault/blob/main/docs/sdk.md).

```bash
pip install -e "sdk/python[openai]"
```

```python
import os
from dow_sdk import DoW

dow = DoW(os.environ.get("DOW_BASE_URL", "http://localhost:8000"), os.environ["DOW_API_KEY"])
client = dow.openai()                                         # an ordinary OpenAI client
with dow.run("report-42", task={"description": "weekly report"}, enforce=True):
    with dow.agent("researcher"):
        client.chat.completions.create(model="gemini-2.5-flash-lite", max_tokens=200,
                                       messages=[{"role": "user", "content": "..."}])
print(dow.last.action, dow.last.actual_usd)
```

Examples (`examples/`, each prints whether its results came from the mock or a live provider): `simple_app.py`,
`streaming.py`, `budget_exhaustion.py`, `approval_retry.py`, `parent_child_agents.py`, `runaway_agent.py`,
`twin_planning.py`, `research_agent.py`, `multi_step_agent.py`, `tool_agent.py`. They read `DOW_BASE_URL` and
`DOW_API_KEY` and are run end to end against the gateway by `backend/tests/test_sdk_examples.py` and
`backend/tests/test_release_sdk.py`.

Not included: LangChain or LlamaIndex adapters. Frameworks that accept an OpenAI or `httpx` client can use
`dow.openai()` or `dow.http_client`.
