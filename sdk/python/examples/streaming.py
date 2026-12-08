"""Streaming through the firewall. The gateway reserves the worst case before the stream starts, relays the
chunks, asks the provider for a usage block (stream_options.include_usage) and settles from it. If the gateway has
to cut the stream (kill switch, output overrun) or the provider fails mid-stream, the SDK raises StreamInterrupted
and the ledger records the charge with its uncertainty."""
from _common import MODEL, client_from_env, mock, provenance
from dow_sdk import DoW, StreamInterrupted


def main(dow: DoW, model: str = MODEL) -> dict:
    text, usage = [], None
    with dow.run() as run_id:
        for chunk in dow.stream(model=model, max_tokens=120, stream_options={"include_usage": True},
                                messages=[{"role": "user", "content": "Count from one to ten in words." + mock(dow, "[mock:tokens=40]")}]):
            for ch in chunk.get("choices") or []:
                text.append((ch.get("delta") or {}).get("content") or "")
            usage = chunk.get("usage") or usage
    started = dow.last  # headers of the stream response: decision and reservation
    record = dow.request(started.request_id)  # settled after the stream ended
    out = {"provenance": provenance(dow), "run_id": run_id, "text_chars": len("".join(text)), "usage": usage,
           "reserved_usd": record["reserved_usd"], "charged_usd": record["actual_usd"],
           "usage_source": record["usage_source"], "status": record["status"]}
    if out["provenance"] == "MOCK_PROVIDER":  # the mock provider can simulate a provider failure mid-stream
        try:
            for _ in dow.stream(model=model, max_tokens=100, messages=[{"role": "user", "content": "x [mock:truncate] [mock:tokens=80]"}]):
                pass
        except StreamInterrupted as exc:
            rec = dow.request(exc.request_id)
            out["interrupted"] = {"code": exc.code, "charged_usd": rec["actual_usd"], "uncertainty": rec["uncertainty"]}
    return out


if __name__ == "__main__":
    print(main(client_from_env()))
