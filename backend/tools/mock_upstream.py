"""A free, deterministic OpenAI-compatible upstream for tests, demos and benchmarks.

Run:  uvicorn tools.mock_upstream:app --port 9000   (from the backend folder)
Then point the gateway at it: DOW_UPSTREAM_BASE_URL=http://localhost:9000/v1 DOW_UPSTREAM_API_KEY=mock

Each output token is the 4-character string "tok " so token counts are exact.
Behaviour is controlled by markers in the last user message:
  [mock:tokens=N]   reply length in tokens (default 50), still capped by max_tokens
  [mock:runaway]    ignore max_tokens and keep generating (simulates a misbehaving provider)
  [mock:no_usage]   omit the usage block (forces the gateway to estimate)
  [mock:error=CODE] return that HTTP error status
  [mock:delay=S]    sleep S seconds between streamed chunks (non-streaming: before responding)
  [mock:thinking=N] add N hidden reasoning tokens, reported the way Gemini's OpenAI-compatible layer
                    does: in total_tokens only, not in completion_tokens, and not bounded by max_tokens
  [mock:bad_usage]  report a negative prompt_tokens (a corrupted usage block)
  [mock:truncate]   streaming only: stop after half the output, with no finish chunk, usage or [DONE]
                    (a stream the provider or network cut short)

If the request carries reasoning_effort and the model is a gemini-2.5 model, hidden reasoning is capped at
the thinking budget Google documents for that effort on its OpenAI-compatible endpoint (low 1,024,
medium 8,192, high 24,576, none 0). This is a MODEL of the documented behaviour, not a measurement of it:
tools/live_validation.py is how to check it against the real provider.

Like OpenAI's API, a temperature outside [0, 2] is refused with 400, and GET /v1/models lists the priced models.
"""
import asyncio
import json
import math
import re
import time
from typing import Any, Dict

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

app = FastAPI(title="DoW mock upstream")
RUNAWAY_TOKENS = 20000
CHUNK_TOKENS = 5
THINKING_BUDGET = {"none": 0, "minimal": 1024, "low": 1024, "medium": 8192, "high": 24576}


def _text_of(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(str(p.get("text", "")) if isinstance(p, dict) else str(p) for p in content)
    return ""


def _plan(body: Dict[str, Any]):
    messages = body.get("messages") or []
    prompt_chars = sum(len(_text_of(m.get("content"))) for m in messages if isinstance(m, dict))
    prompt_tokens = max(1, math.ceil(prompt_chars / 4))
    last = _text_of(messages[-1].get("content")) if messages and isinstance(messages[-1], dict) else ""
    m = re.search(r"\[mock:tokens=(\d+)\]", last)
    want = int(m.group(1)) if m else 50
    cap = body.get("max_completion_tokens") or body.get("max_tokens")
    runaway = "[mock:runaway]" in last
    out = RUNAWAY_TOKENS if runaway else (min(want, int(cap)) if cap else want)
    finish = "length" if (cap and not runaway and want > int(cap)) else "stop"
    err = re.search(r"\[mock:error=(\d{3})\]", last)
    delay = re.search(r"\[mock:delay=([\d.]+)\]", last)
    thinking = re.search(r"\[mock:thinking=(\d+)\]", last)
    think = int(thinking.group(1)) if thinking else 0
    effort = body.get("reasoning_effort")
    if effort in THINKING_BUDGET and str(body.get("model", "")).startswith("gemini-2.5"):
        think = min(think, THINKING_BUDGET[effort])
    return {
        "prompt_tokens": prompt_tokens, "out": out, "finish": finish, "no_usage": "[mock:no_usage]" in last,
        "error": int(err.group(1)) if err else None, "delay": float(delay.group(1)) if delay else 0.0,
        "thinking": think, "bad_usage": "[mock:bad_usage]" in last, "truncate": "[mock:truncate]" in last,
    }


def _authorized(request: Request) -> bool:
    return (request.headers.get("authorization") or "").lower().startswith("bearer ")


@app.get("/v1/models")
async def models(request: Request):
    if not _authorized(request):
        return JSONResponse(status_code=401, content={"error": {"message": "missing key", "type": "auth"}})
    import app.core.engine_path  # noqa: F401  (puts twin_engine on sys.path)
    from providers.pricing import ProviderPricingConfig
    return {"object": "list", "data": [{"id": f"models/{m}", "object": "model", "owned_by": "mock"}
                                       for m in ProviderPricingConfig.LLM_PRICING]}


@app.post("/v1/chat/completions")
async def chat(request: Request):
    if not _authorized(request):
        return JSONResponse(status_code=401, content={"error": {"message": "missing key", "type": "auth"}})
    body = await request.json()
    temp = body.get("temperature")
    if isinstance(temp, (int, float)) and not 0 <= temp <= 2:
        return JSONResponse(status_code=400, content={"error": {"message": "temperature must be in [0, 2]",
                                                                "type": "invalid_request_error", "code": "invalid_value"}})
    plan = _plan(body)
    if plan["error"]:
        return JSONResponse(status_code=plan["error"], content={"error": {"message": "mock upstream error",
                                                                          "type": "server_error", "code": "mock"}})
    model = body.get("model", "mock")
    cid = f"chatcmpl-mock{int(time.time() * 1000)}"
    usage = {"prompt_tokens": plan["prompt_tokens"], "completion_tokens": plan["out"],
             "total_tokens": plan["prompt_tokens"] + plan["out"] + plan["thinking"]}
    if plan["bad_usage"]:
        usage["prompt_tokens"] = -5

    if not body.get("stream"):
        if plan["delay"]:
            await asyncio.sleep(plan["delay"])
        data = {"id": cid, "object": "chat.completion", "created": int(time.time()), "model": model,
                "choices": [{"index": 0, "message": {"role": "assistant", "content": "tok " * plan["out"]},
                             "finish_reason": plan["finish"]}]}
        if not plan["no_usage"]:
            data["usage"] = usage
        return data

    include_usage = bool((body.get("stream_options") or {}).get("include_usage")) and not plan["no_usage"]

    async def gen():
        base = {"id": cid, "object": "chat.completion.chunk", "created": int(time.time()), "model": model}
        yield f"data: {json.dumps({**base, 'choices': [{'index': 0, 'delta': {'role': 'assistant', 'content': ''}, 'finish_reason': None}]})}\n\n"
        sent = 0
        while sent < plan["out"]:
            n = min(CHUNK_TOKENS, plan["out"] - sent)
            sent += n
            yield f"data: {json.dumps({**base, 'choices': [{'index': 0, 'delta': {'content': 'tok ' * n}, 'finish_reason': None}]})}\n\n"
            if plan["delay"]:
                await asyncio.sleep(plan["delay"])
            if plan["truncate"] and sent * 2 >= plan["out"]:
                return
        yield f"data: {json.dumps({**base, 'choices': [{'index': 0, 'delta': {}, 'finish_reason': plan['finish']}]})}\n\n"
        if include_usage:
            yield f"data: {json.dumps({**base, 'choices': [], 'usage': usage})}\n\n"
        yield "data: [DONE]\n\n"

    return StreamingResponse(gen(), media_type="text/event-stream")
