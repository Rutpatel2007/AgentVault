# Live demo: every feature, with real requests, watched in the console

`backend/tools/live_demo.py` signs in to a running gateway as an admin, creates four "Live demo" projects and
sends real requests through the gateway to Gemini, one feature at a time, while you watch the console. It is not
seeded data: every row you see is a request the gateway handled, and every allowed request has a provider
response id from Google.

## Run it (Windows, two PowerShell windows)

1. Window 1, start the gateway with your Gemini key (hidden prompt; the key is never saved):

   ```powershell
   cd "$HOME\OneDrive\Documents\GitHub\AgentVault"
   powershell -ExecutionPolicy Bypass -File backend\tools\start_live_gateway.ps1
   ```

   If an older gateway is still on port 8000, it offers to stop it. Leave this window open.

2. Open http://localhost:8000/monitor in your browser and sign in.

3. Window 2, run the demo (asks for your console username and password, hidden):

   ```powershell
   cd "$HOME\OneDrive\Documents\GitHub\AgentVault"
   powershell -ExecutionPolicy Bypass -File backend\tools\run_live_demo.ps1
   ```

   Each section prints which console page to look at. At the approval and held-run steps you get about a minute
   to click Approve / Reject on the Alerts page yourself; otherwise the script decides for you.

The report is written to `backend/tools/live_results/<time>_demo/` (report.md, results.json, evidence.zip).

## What it covers

| Section | Real behaviour shown |
|---|---|
| Health and sign-in | live provider configured; admin API refuses anonymous callers |
| Projects, keys, budgets | 4 projects, 6 keys (shown once), project/day/key budgets; signed webhook alert channel |
| Authentication | no key, made-up key and raw provider key all get 401 |
| ALLOW | real answer; reserve before forward; provider usage; price recomputed |
| Streaming | streamed answer settled from the usage chunk; client hang-up still settled |
| WARN, CLAMP, DOWNGRADE, BLOCK | each graduated action on a tight budget; BLOCK never reaches Google |
| THROTTLE | per-key 2/minute limit, 429 + Retry-After, SDK retry after the wait |
| Runaway loop, parent/child | run request cap stops a loop; child-run cap; subtree cost roll-up |
| Kill switches | agent killed and revived, leaked key revoked, whole project suspended and resumed |
| HOLD | approval approved (app retries and succeeds) and rejected (app gets ApprovalRejected) |
| Digital Twin | preview, planned enforced run, held run (fail closed) resolved by an operator, accuracy report |
| Provider failure | a model Google refuses for new keys: recorded, $0 charged |
| Oversight | monitor, spend, reconciliation, audit hash chain, /metrics, alerts delivered with valid HMAC |
| Evidence | export, verify, tampered copy detected |
| Security Lab | all 20 attack/intervention/failure scenarios (mock lab projects by design) |

## Limits, stated plainly

- The Security Lab replays attacks such as 200K-token prompts and 30,000-token outputs. It always uses mock-mode lab
  projects so it can never spend real money; the report labels it MOCK.
- On a free-tier key Google charges $0, so the ledger figures cannot be reconciled against a Google invoice.
- The Digital Twin's plans name models such as gemini-2.5-flash; the demo sends the run's requests with
  gemini-3.5-flash-lite, the model a new free key can call. The gateway enforces the plan's budget either way.
- Slack delivery needs a Slack webhook URL, so the demo checks alert delivery with a signed webhook to a receiver it
  runs on 127.0.0.1.
