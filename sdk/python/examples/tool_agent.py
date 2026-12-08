"""A tool-using agent. Function tools (run by your own code) are allowed through the firewall;
provider-run tools such as built-in search grounding are refused because the gateway cannot bound
their cost. The agent also shows HOLD handling: dow.call() waits for an operator approval and
retries once when a budget is exhausted on a project with the approval workflow enabled."""
import json

from _common import client_from_env
from dow_sdk import DoW

from _common import MODEL  # noqa: E402
TOOLS = [{"type": "function", "function": {
    "name": "get_weather", "description": "Weather for a city",
    "parameters": {"type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]}}}]


def get_weather(city: str) -> str:
    return json.dumps({"city": city, "forecast": "sunny"})


def main(dow: DoW, model: str = MODEL, approval_wait_s: float = 900) -> dict:
    client = dow.openai()
    messages = [{"role": "user", "content": "What's the weather in Paris?"}]
    tool_calls = 0
    with dow.run(), dow.agent("tool-agent"):
        for _ in range(4):
            r = dow.call(lambda: client.chat.completions.create(model=model, messages=messages, tools=TOOLS,
                                                                 max_tokens=100), wait_s=approval_wait_s)
            msg = r.choices[0].message
            if not msg.tool_calls:
                return {"answer": msg.content, "tool_calls": tool_calls}
            messages.append(msg.model_dump(exclude_none=True))
            for tc in msg.tool_calls:
                args = json.loads(tc.function.arguments or "{}")
                messages.append({"role": "tool", "tool_call_id": tc.id, "content": get_weather(**args)})
                tool_calls += 1
    return {"answer": None, "tool_calls": tool_calls}


if __name__ == "__main__":
    print(main(client_from_env()))
