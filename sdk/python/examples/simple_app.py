"""Simplest integration: an existing OpenAI-SDK app, pointed at the gateway. Shows the firewall's
decision headers and a structured refusal."""
from openai import APIStatusError

from _common import client_from_env
from dow_sdk import DoW

from _common import MODEL  # noqa: E402


def main(dow: DoW, model: str = MODEL) -> dict:
    client = dow.openai()
    raw = client.chat.completions.with_raw_response.create(
        model=model, messages=[{"role": "user", "content": "Give me one sentence about budgets."}], max_tokens=60)
    resp = raw.parse()
    out = {"text": resp.choices[0].message.content, "decision": raw.headers.get("x-dow-action"),
           "reserved_usd": raw.headers.get("x-dow-reserved-usd"), "actual_usd": raw.headers.get("x-dow-actual-usd")}
    try:  # a parameter whose cost the firewall cannot bound is refused with a structured error
        client.chat.completions.create(model=model, messages=[{"role": "user", "content": "hi"}],
                                       extra_body={"service_tier": "priority"})
    except APIStatusError as exc:
        err = DoW.as_error(exc)
        out["refusal"] = {"code": err.code, "suggested_action": err.suggested_action}
    return out


if __name__ == "__main__":
    print(main(client_from_env()))
