# Live validation (paid, opt-in)

`python -m tools.live_validation` checks the gateway against the real Gemini API with your key, spending at most
**$0.05** by default. It is the only part of the product that needs a provider secret, and it never runs by itself:
not in the test suite, not in CI.

**Status: pending.** No Gemini key has been configured for this project, so the harness has only been run against
the mock provider. Nothing in this repository claims live Gemini results.

## Run it

```bash
cd backend
export GEMINI_API_KEY=...                 # or GEMINI_API_KEY_FILE; never commit it
python -m tools.live_validation --dry-run # preflight and plan only, no network
python -m tools.live_validation           # interactive: shows the plan, asks twice, then runs
```

In Docker (the key comes from the gateway's environment; the container's filesystem is read-only apart from `/tmp`):

```bash
docker compose exec gateway python -m tools.live_validation --out /tmp/lv
docker compose cp gateway:/tmp/lv ./live-validation-results     # keep it out of the repository
```

Non-interactive: `--yes --accept-residual-exposure`. `--mock` runs the identical request set against the built-in mock
provider for free; its output is labelled `MOCK_PROVIDER` and is not live evidence.

## What it does

1. **Key check.** Without `GEMINI_API_KEY` / `DOW_UPSTREAM_API_KEY` it writes a "live validation pending" report and
   stops. The key is never printed or written; output containing it is refused (exit 3).
2. **Model check.** The model (`--model`, else `GEMINI_MODEL`, else `gemini-2.5-flash-lite`) must have a gateway price,
   and the provider's `GET /models` (free, no tokens) must accept the key and list the model.
3. **Ceiling check.** `DOW_LIVE_MAX_USD` or `--max-usd` (default 0.05, maximum 1). See "Why the run cannot exceed the
   ceiling" below.
4. **Plan.** Every scenario, its requests, its worst-case cost, the totals, the residual exposure and the output folder.
5. **Confirmation.** Type `yes` to send paid requests, then `I accept` for the residual exposure.
6. **Requests.** The harness starts the real gateway on `127.0.0.1` with its own throwaway SQLite ledger and sends
   every request over HTTP through it, exactly as an application would.
7. **Provider metadata**, redacted: response id, served model, provider usage, upstream status. Prompts and
   completions are never stored.
8. **Gateway events**: the lifecycle trace of every request.
9. **Ledger records** of every request.
10. **Reconciliation**: every provider-settled charge is re-priced from its tokens; provider usage is compared with the
    settled usage; the ledger reconciliation report is attached.
11. **Report**: `report.md` and `results.json`.
12. **Evidence package**: `evidence.zip` (the format of `cli evidence-export`), verified after writing.

Output goes to `backend/tools/live_results/<UTC time>_live/` (gitignored) or `--out`. Do not commit it.

## Scenarios

| Scenario | Default | Checks |
|---|---|---|
| `basic_request` | yes | Usage extracted; settled from provider usage at or below the reservation; response id and served model recorded and equal to the provider's; pricing re-computes exactly |
| `multiple_requests` | yes | Three requests in one run; the run budget equals the sum of the charges |
| `streaming` | yes | Normal end of stream; usage arrives on the final chunk (the gateway adds `include_usage`) and the request settles from it |
| `provider_error` | yes | `temperature=5` is forwarded; the provider's 4xx is relayed and the reservation released ($0). If Gemini accepts it, the report says the error path was not observed |
| `timeout` | yes | Provider read timeout of 0.05 s: 502, charged the full reservation because the provider may still bill it |
| `client_disconnect` | yes | The client closes the stream after the first chunk: the provider connection is closed and the reservation kept unless provider usage arrived |
| `local_refusal` | yes | A Google Search tool is refused locally (`unpriced_tool`) and never reaches the provider |
| `reasoning_max_tokens` | `--reasoning` | Does `max_tokens` bound hidden reasoning on the OpenAI-compatible endpoint? |
| `reasoning_effort_low` | `--reasoning` | Does `reasoning_effort=low` stay within the documented 1,024 thinking tokens? |
| `reasoning_effort_none` | `--reasoning` | Does `reasoning_effort=none` switch thinking off? |
| `concurrent_reservations` | `--stress` | Four concurrent requests against a run budget that fits two: at most two reach the provider, the run never overspends |

The reasoning scenarios are opt-in because they are the ones most likely to be billed beyond their reservation. The
stress scenario is opt-in because it puts four requests in flight at once.

## Why the run cannot exceed the ceiling

Gemini has no hard per-request spending cap, and Google does not document that `max_tokens` bounds hidden reasoning on
the OpenAI-compatible endpoint. A single request could therefore be billed beyond the gateway's reservation, up to
the model's maximum thinking budget (24,576 tokens for 2.5 Flash and Flash-Lite, 32,768 for 2.5 Pro; 65,536 assumed
for unknown models). That amount is the **residual exposure**: $0.0098 per request for `gemini-2.5-flash-lite`.

The harness:

1. gives the gateway a budget of *ceiling − residual exposure × requests in flight*, so even the worst overage on the
   last request in flight stays under the ceiling;
2. lets the gateway reserve each request's worst case against that budget before sending it (a request that does not
   fit is refused, not sent);
3. stops at the first request billed above its reservation and skips everything after it;
4. refuses to run when the ceiling cannot cover the residual exposure plus the planned requests. At $0.05, that
   rules out `gemini-2.5-flash` (its residual exposure alone is $0.061); raise the ceiling or use Flash-Lite.

The remaining exposure is a provider billing more than its own documented maximum thinking budget for one request.
That cannot be bounded from the client side, which is why the run asks for a separate confirmation.

## After a live run

- Compare `provider_response_id`s with Google's billing export (Cloud Billing) to confirm the charges; the harness
  re-prices from the gateway's price table, it does not see Google's bill.
- Update [gemini.md](gemini.md)'s open questions with what the reasoning scenarios observed, and the price table if
  any re-computation differed.
- Keep the report and evidence package outside the repository.
