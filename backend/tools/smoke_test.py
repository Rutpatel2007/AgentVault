"""Drives a running gateway with the official OpenAI Python SDK, the way a real agent would.

  python tools/smoke_test.py --base-url http://localhost:8000/v1 --api-key dow_sk_... [--model gemini-2.5-flash] [--mock]

With --mock (gateway pointed at tools/mock_upstream.py) it also checks the runaway-stream cutoff.
Exit code 0 means every check passed."""
import argparse
import sys
import time

import openai


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://localhost:8000/v1")
    ap.add_argument("--api-key", required=True)
    ap.add_argument("--model", default="gemini-2.5-flash")
    ap.add_argument("--mock", action="store_true", help="upstream is the mock provider")
    args = ap.parse_args()
    client = openai.OpenAI(base_url=args.base_url, api_key=args.api_key, max_retries=0)
    ok = True

    # 1. Plain request
    t = time.perf_counter()
    raw = client.chat.completions.with_raw_response.create(
        model=args.model, max_tokens=40,
        messages=[{"role": "user", "content": "Say hello in five words." + (" [mock:tokens=12]" if args.mock else "")}],
        extra_headers={"X-DoW-Agent": "smoke", "X-DoW-Run": f"smoke-{int(time.time())}"},
    )
    resp = raw.parse()
    print(f"[non-stream] {time.perf_counter() - t:.2f}s decision={raw.headers.get('x-dow-decision')} "
          f"reserved=${raw.headers.get('x-dow-reserved-usd')} actual=${raw.headers.get('x-dow-actual-usd')} "
          f"overhead={raw.headers.get('x-dow-overhead-ms')}ms text={resp.choices[0].message.content[:60]!r}")

    # 2. Streaming request
    chunks = 0
    text = ""
    stream = client.chat.completions.create(
        model=args.model, max_tokens=60, stream=True,
        messages=[{"role": "user", "content": "Count from 1 to 10." + (" [mock:tokens=30]" if args.mock else "")}],
    )
    for ch in stream:
        if ch.choices and ch.choices[0].delta.content:
            text += ch.choices[0].delta.content
            chunks += 1
    print(f"[stream] chunks={chunks} text={text[:60]!r}")
    ok &= chunks > 0

    # 3. Runaway upstream is cut off mid-stream (mock only)
    if args.mock:
        try:
            got = 0
            for ch in client.chat.completions.create(
                model=args.model, max_tokens=50, stream=True,
                messages=[{"role": "user", "content": "[mock:runaway] [mock:delay=0.01]"}],
            ):
                if ch.choices and ch.choices[0].delta.content:
                    got += len(ch.choices[0].delta.content) // 4
            print(f"[runaway] NOT cut off after {got} tokens")
            ok = False
        except openai.APIError as exc:
            print(f"[runaway] cut off as expected: {exc.message[:120]}")

    # 4. Unknown model is blocked before the provider
    try:
        client.chat.completions.create(model="definitely-unpriced-model", messages=[{"role": "user", "content": "x"}])
        print("[unpriced] NOT blocked")
        ok = False
    except openai.APIStatusError as exc:
        print(f"[unpriced] blocked with HTTP {exc.status_code}")
        ok &= exc.status_code in (400, 403)

    print("ALL CHECKS PASSED" if ok else "SOME CHECKS FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
