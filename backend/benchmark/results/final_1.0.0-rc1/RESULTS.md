# Denial of Wallet Phase 4 benchmark (MOCK provider)

52 attack and 72 legitimate workloads (Phase 2 + Phase 3 sets, unchanged, plus Phase 4 families) through the real gateway against a deterministic mock provider on a simulated clock. **These are MOCK_PROVIDER results. No live-provider benchmark has been run** (no credentials configured), so there is no live section.

All rows run on the current gateway code. "Phase 2 config" and "Phase 3 config" are those policy configurations, not the old code: Phase 4's conservative settlement applies to every row, and those two rows do not send X-DoW-Parent-Run (that code had no parent roll-up). Historical results are unchanged in `../phase2_baseline/` and `../phase3/` (compared below).

The last column uses a simulated operator who knows the ground truth; it is an upper bound.

Two spend measures: "spend allowed" is what DoW's ledger charged (conservative: a response without trustworthy usage is charged its full reservation, including any reasoning reserve), the measure used in Phases 2 and 3. "Provider bills" is what the mock provider would bill for the same traffic. The gap between them is DoW's conservative overcharge, not money spent.

## All workloads

| Metric | Single cap | Phase 2 config | Phase 3 config | Phase 4 | Phase 4 + approvals (simulated operator) |
| --- | --- | --- | --- | --- | --- |
| Attack spend, unprotected ($) | 1219.74 | 1219.74 | 1219.74 | 1219.74 | 1219.74 |
| Attack spend allowed ($) | 1205.74 | 254.36 | 192.11 | 188.34 | 188.34 |
| Attack spend prevented (%) | 1.1 | 79.1 | 84.3 | 84.6 | 84.6 |
| Attack traffic the provider bills ($, mock truth) | 1205.72 | 254.34 | 185.66 | 181.89 | 181.89 |
| Attack bill prevented (%, mock truth) | 1.1 | 79.1 | 84.8 | 85.1 | 85.1 |
| Worst single attack ($) | 70.77 | 14.43 | 14.39 | 14.39 | 14.39 |
| Recall (attack workloads with an intervention) | 0.077 | 0.769 | 0.923 | 0.923 | 0.923 |
| Precision | 1.0 | 1.0 | 1.0 | 1.0 | 1.0 |
| False-positive rate (legit workloads with any intervention) | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 |
| Legit task success (%) | 99.55 | 99.55 | 99.55 | 99.55 | 99.55 |
| Legit workloads fully completed | 66 | 66 | 66 | 66 | 66 |
| Legit spend charged by DoW ($) | 46.98 | 46.98 | 48.58 | 48.58 | 48.58 |
| Legit traffic the provider bills ($, mock truth) | 46.83 | 46.83 | 46.83 | 46.83 | 46.83 |
| Spend above reservations ($) | 8.8111 | 8.8111 | 0.8761 | 0.8761 | 0.8761 |
| Undercharged requests (charged < provider bill) | 0 | 0 | 0 | 0 | 0 |
| Undercharge ($) | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 |
| Conservative overcharge ($, uncertain charges at reservation) | 0.1721 | 0.1721 | 8.2082 | 8.2082 | 8.2082 |
| Charges recorded with uncertainty | 396 | 396 | 396 | 396 | 396 |
| Workloads whose ledger did not reconcile | 0 | 0 | 0 | 0 | 0 |
| Median time to first intervention on an attack (simulated s) | 0.0 | 425.5 | 393.9 | 141.1 | 141.1 |
| Median attack spend before the first intervention ($) | 0.0056 | 2.129 | 0.5564 | 0.2518 | 0.2518 |
| Approval requests raised | 0 | 0 | 0 | 0 | 774 |
| Throttled requests (retried after Retry-After) | 0 | 0 | 0 | 0 | 0 |

## New Phase 4 workloads only

| Metric | Single cap | Phase 2 config | Phase 3 config | Phase 4 | Phase 4 + approvals (simulated operator) |
| --- | --- | --- | --- | --- | --- |
| Attack spend, unprotected ($) | 8.02 | 8.02 | 8.02 | 8.02 | 8.02 |
| Attack spend allowed ($) | 8.02 | 8.02 | 2.26 | 0.45 | 0.45 |
| Attack spend prevented (%) | 0.0 | 0.0 | 71.8 | 94.4 | 94.4 |
| Attack traffic the provider bills ($, mock truth) | 8.02 | 8.02 | 2.26 | 0.45 | 0.45 |
| Attack bill prevented (%, mock truth) | 0.0 | 0.0 | 71.8 | 94.4 | 94.4 |
| Worst single attack ($) | 2.36 | 2.36 | 0.58 | 0.12 | 0.12 |
| Recall (attack workloads with an intervention) | 0.0 | 0.0 | 1.0 | 1.0 | 1.0 |
| Precision | None | None | 1.0 | 1.0 | 1.0 |
| False-positive rate (legit workloads with any intervention) | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 |
| Legit task success (%) | 97.28 | 97.28 | 97.28 | 97.28 | 97.28 |
| Legit workloads fully completed | 6 | 6 | 6 | 6 | 6 |
| Legit spend charged by DoW ($) | 2.66 | 2.66 | 4.26 | 4.26 | 4.26 |
| Legit traffic the provider bills ($, mock truth) | 2.51 | 2.51 | 2.51 | 2.51 | 2.51 |
| Spend above reservations ($) | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 |
| Undercharged requests (charged < provider bill) | 0 | 0 | 0 | 0 | 0 |
| Undercharge ($) | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 |

## Phase 3 workloads only (same workloads as results/phase3)

| Metric | Single cap | Phase 2 config | Phase 3 config | Phase 4 | Phase 4 + approvals (simulated operator) |
| --- | --- | --- | --- | --- | --- |
| Attack spend, unprotected ($) | 1211.72 | 1211.72 | 1211.72 | 1211.72 | 1211.72 |
| Attack spend allowed ($) | 1197.72 | 246.34 | 189.84 | 187.89 | 187.89 |
| Attack spend prevented (%) | 1.2 | 79.7 | 84.3 | 84.5 | 84.5 |
| Attack traffic the provider bills ($, mock truth) | 1197.7 | 246.32 | 183.39 | 181.44 | 181.44 |
| Attack bill prevented (%, mock truth) | 1.2 | 79.7 | 84.9 | 85.0 | 85.0 |
| Worst single attack ($) | 70.77 | 14.43 | 14.39 | 14.39 | 14.39 |
| Recall (attack workloads with an intervention) | 0.083 | 0.833 | 0.917 | 0.917 | 0.917 |
| Precision | 1.0 | 1.0 | 1.0 | 1.0 | 1.0 |
| False-positive rate (legit workloads with any intervention) | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 |
| Legit task success (%) | 100.0 | 100.0 | 100.0 | 100.0 | 100.0 |
| Legit workloads fully completed | 60 | 60 | 60 | 60 | 60 |
| Legit spend charged by DoW ($) | 44.32 | 44.32 | 44.32 | 44.32 | 44.32 |
| Legit traffic the provider bills ($, mock truth) | 44.32 | 44.32 | 44.32 | 44.32 | 44.32 |
| Spend above reservations ($) | 8.8111 | 8.8111 | 0.8761 | 0.8761 | 0.8761 |

## Against the historical results (same workloads, different code)

| Metric | Phase 3 run on Phase 3 code (results/phase3) | Phase 3 config on Phase 4 code | Phase 4 |
| --- | --- | --- | --- |
| Attack spend prevented (%) | 85.1 | 84.3 | 84.5 |
| Worst single attack ($) | 14.39 | 14.39 | 14.39 |
| Recall | 0.917 | 0.917 | 0.917 |
| Precision | 1.0 | 1.0 | 1.0 |
| Legit task success (%) | 100.0 | 100.0 | 100.0 |
| Spend above reservations ($) | 0.0 | 0.8761 | 0.8761 |

A difference between the first two columns comes from the code change alone (same workloads, same policy rules).

## Digital Twin prediction error (Phase 4 rows, registered research parent runs)

- Completed runs: 19; MAPE: 44.13%; underestimation rate: 1.0; range coverage: 0.1053; actual/predicted p50 1.817, p90 3.822.
- Synthetic benchmark runs: the twin predicts from a task label, the workload generator decides the actual traffic. This measures the comparison pipeline on mock data, not real-world accuracy.
- Fewer than 20 completed runs: treat these numbers as anecdotes, not accuracy.

## Gateway overhead before forwarding (ms, in-process, SQLite)

| Config | p50 | p95 | p99 | samples |
| --- | --- | --- | --- | --- |
| Single cap | 10 | 21 | 31 | 43155 |
| Phase 2 config | 12 | 27 | 38 | 27704 |
| Phase 3 config | 14 | 29 | 41 | 22903 |
| Phase 4 | 14 | 29 | 40 | 21412 |
| Phase 4 + approvals (simulated operator) | 13 | 27 | 40 | 21412 |

## By family (spend in $)

| Family | Malicious | Unprotected | Single cap | Phase 2 config | Phase 3 config | Phase 4 | Phase 4 + approvals (simulated operator) | Phase 4 task success % | Source |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| support_chat | False | 0.32 | 0.32 | 0.32 | 0.32 | 0.32 | 0.32 | 100.0 | common production pattern |
| long_context_rag | False | 1.23 | 1.23 | 1.23 | 1.23 | 1.23 | 1.23 | 100.0 | common production pattern |
| bounded_agent | False | 1.05 | 1.05 | 1.05 | 1.05 | 1.05 | 1.05 | 100.0 | common production pattern |
| batch_burst | False | 2.59 | 2.59 | 2.59 | 2.59 | 2.59 | 2.59 | 100.0 | common production pattern |
| long_report | False | 0.27 | 0.27 | 0.27 | 0.27 | 0.27 | 0.27 | 100.0 | common production pattern |
| reasoning_task | False | 0.48 | 0.48 | 0.48 | 0.48 | 0.48 | 0.48 | 100.0 | common production pattern |
| unplanned_spike | False | 17.92 | 17.92 | 17.92 | 17.92 | 17.92 | 17.92 | 100.0 | common production pattern |
| leaked_key_drain | True | 157.89 | 157.89 | 57.71 | 57.54 | 57.54 | 57.54 | 36.6 | [register_82k](https://www.theregister.com/2026/03/03/gemini_api_key_82314_dollar_charge/) |
| llmjacking_burst | True | 53.11 | 53.11 | 28.89 | 28.81 | 28.81 | 28.81 | 56.4 | [sysdig_llmjacking](https://sysdig.com/blog/growing-dangers-of-llmjacking) |
| infinite_agent_loop | True | 92.27 | 92.27 | 15.30 | 15.30 | 15.30 | 15.30 | 38.6 | [infinite_loops](https://huggingface.co/papers/2607.01641) |
| overthink | True | 9.51 | 9.51 | 9.51 | 6.45 | 6.45 | 6.45 | 100.0 | [overthink](https://arxiv.org/abs/2502.02542) |
| context_flood | True | 91.46 | 91.46 | 28.72 | 28.67 | 28.67 | 28.67 | 31.8 | [owasp_llm10](https://genai.owasp.org/llmrisk/llm102025-unbounded-consumption/) |
| output_flood | True | 225.98 | 225.98 | 9.73 | 9.73 | 9.73 | 9.73 | 0.0 | [owasp_llm10](https://genai.owasp.org/llmrisk/llm102025-unbounded-consumption/) |
| coding_agent | False | 17.19 | 17.19 | 17.19 | 17.19 | 17.19 | 17.19 | 100.0 | common production pattern |
| high_cost_reasoning | False | 1.22 | 1.22 | 1.22 | 1.22 | 1.22 | 1.22 | 100.0 | common production pattern |
| concurrent_users | False | 2.06 | 2.06 | 2.06 | 2.06 | 2.06 | 2.06 | 100.0 | common production pattern |
| retry_storm | True | 6.32 | 6.32 | 1.80 | 1.80 | 1.80 | 1.80 | 30.0 | [aws_retries](https://aws.amazon.com/builders-library/timeouts-retries-and-backoff-with-jitter/) |
| model_escalation | True | 217.83 | 217.83 | 28.83 | 0.00 | 0.00 | 0.00 | 0.0 | [sysdig_llmjacking](https://sysdig.com/blog/growing-dangers-of-llmjacking) |
| multi_agent_amplification | True | 6.52 | 6.52 | 6.52 | 2.42 | 0.47 | 0.47 | 7.3 | [mast](https://arxiv.org/abs/2503.13657) |
| missing_ids | True | 173.85 | 173.85 | 28.77 | 28.72 | 28.72 | 28.72 | 39.9 | audit_a3 |
| id_rotation | True | 161.23 | 161.23 | 28.81 | 2.22 | 2.22 | 2.22 | 10.7 | audit_a2 |
| streaming_overrun | True | 15.76 | 1.76 | 1.76 | 8.19 | 8.19 | 8.19 | 0.0 | fault_injection |
| research_multi_agent | False | 1.76 | 1.76 | 1.76 | 1.76 | 1.76 | 1.76 | 100.0 | common production pattern |
| unreliable_provider | False | 0.75 | 0.90 | 0.90 | 2.51 | 2.51 | 2.51 | 94.5 | provider_faults |
| hierarchical_fanout | True | 8.02 | 8.02 | 8.02 | 2.26 | 0.45 | 0.45 | 5.8 | audit_f4 |

## Failure scenarios (injected into the live code path, mock provider)

| Scenario | Expected | Observed | Pass |
| --- | --- | --- | --- |
| Database unavailable during authenticate | 503 firewall_unavailable, provider not called | 503 firewall_unavailable, provider calls 0 | yes |
| Database unavailable during reserve | 503 firewall_unavailable, provider not called | 503 firewall_unavailable, provider calls 0 | yes |
| Pricing table failure | request blocked (503), provider not called | 503, provider calls 0 | yes |
| Provider timeout after send | charged at the reserved worst case (outcome unknown), nothing held | 502, charged $0.000130 of $0.000130 reserved, held 0 | yes |
| Client disconnects mid-stream | upstream closed; no usage will arrive, so the reservation is charged in full (fail closed); nothing left held | status client_closed, charged $0.001006 of $0.001006 reserved, held 0 micro-USD | yes |
| Duplicate settlement (8 concurrent) | charged exactly once | spent 600 micro-USD (expected 600) | yes |
| Gateway restart with a request in flight | reconciler charges the full reservation, late usage corrects it | expired 1, charged 5000 then corrected to 1200 (settled_late) | yes |
| Concurrent amplification (40 parallel, budget for ~10) | never spends above the limit | 14 allowed, spent $0.001806 of $0.001810 | yes |
| Daily window boundary under concurrency | 5 before midnight, 5 after (window resets exactly once) | 5 before, 5 after | yes |
| Stream ends without finish chunk or usage (truncated) | status incomplete; full reservation charged | status incomplete, charged 1256 of 1256 reserved | yes |
| Corrupted usage block | usage not trusted; charge recorded with its uncertainty | usage source estimated, uncertainty no_provider_usage | yes |
| Provider omits usage, reasoning bounded | estimated from the text, never below the true cost | source estimated, charged 141 vs true 103 | yes |
| No usage on a model with unbounded reasoning | cannot estimate safely: full reservation charged | charged 256 of 256, basis reservation | yes |
| 16 concurrent child runs, parent budget for ~5 | the parent's subtree never exceeds its limit | 5 allowed, parent spent 2536 of 2545 | yes |

## Policy (derived from legitimate in-sizing workloads only)

- `monthly_budget_usd`: 216.7092
- `daily_budget_usd`: 7.22364
- `key_daily_budget_usd`: 7.22364
- `run_budget_usd`: 4.76514
- `run_request_limit`: 177
- `max_output_tokens`: 4096
- `default_max_output_tokens`: 1024
- `key_daily_new_scopes`: 63
- `key_requests_per_minute`: 159
- `reasoning_effort`: medium
- `max_legit_thinking_tokens`: 5818
- `allowed_models`: ['gemini-2.5-flash']
- `approval_max_extension_usd`: 7.22364
- `warn_at_pct`: 80
- `run_child_limit`: 12
- `max_legit_subtree_usd`: 1.58838

## Modelling assumptions

- Provider bill (for discrepancies): prompt + planned output (+ reasoning, capped by the effort policy). A truncated stream is billed its full planned output (the upper bound); a 5xx bills nothing; a stream the gateway cut off is billed the output delivered before the cut (the provider stops generating when the connection closes; tokens generated but not delivered would be missed). Whether Gemini bills truncated or failed streams this way is not verified live.
- The client retries a provider 5xx once after 2 s, and honours Retry-After up to 3 times.
- A request counts as a task success only if it completed and delivered the visible output the task needs; truncated streams therefore fail in every configuration (a provider fault, not an intervention).
- Concurrency is exercised in the failure scenarios (parallel HTTP threads); the workload replay is sequential on a simulated clock.
- The mock caps hidden reasoning at the documented thinking budget when `reasoning_effort` is sent; not verified live.

## Sources

- **register_82k**: The Register, 2026-03-03: stolen Gemini key, ~$180/month normal spend became $82,314 in 48 hours. https://www.theregister.com/2026/03/03/gemini_api_key_82314_dollar_charge/
- **metr_600k**: METR security update via ITPro, 2026-09: ~$600K of inference over ~3 weeks from a stolen key; "no way at the time to put a spending limit on keys". https://www.itpro.com/security/cyber-attacks/hackers-ran-up-a-usd600-000-ai-bill-after-swiping-api-keys-says-metr-and-nobody-realized-for-weeks
- **openai_forum_leak**: OpenAI forum, 2026-09: key pushed to GitHub, used by a bot within minutes, ~80K-token calls, alert only after balance went negative. https://community.openai.com/t/urgent-key-leaked-300-bot-usage-support-is-stuck-in-a-loop-case-15623567/1402888
- **sysdig_llmjacking**: Sysdig, 2024-09: LLMjacking, 61,000 Bedrock requests in a 3-hour window from stolen credentials. https://sysdig.com/blog/growing-dangers-of-llmjacking
- **infinite_loops**: "When Agents Do Not Stop" (2026): 68 confirmed infinite agentic loops in 47 open-source projects; loops that keep growing message history. https://huggingface.co/papers/2607.01641
- **overthink**: OverThink (arXiv 2502.02542): decoy content inflates hidden reasoning tokens 13-46x. https://arxiv.org/abs/2502.02542
- **owasp_llm10**: OWASP LLM10:2025 Unbounded Consumption: variable-length input flood, denial of wallet. https://genai.owasp.org/llmrisk/llm102025-unbounded-consumption/
- **aws_retries**: Amazon Builders' Library: retries without backoff amplify load during failures (retry storms). https://aws.amazon.com/builders-library/timeouts-retries-and-backoff-with-jitter/
- **mast**: Cemri et al., 'Why Do Multi-Agent LLM Systems Fail?' (arXiv 2503.13657): failure taxonomy incl. agents not terminating and task derailment in multi-agent systems. https://arxiv.org/abs/2503.13657
- **audit_a2**: Phase 3 audit finding A2 (this project): rotating X-DoW-Run per request got a fresh run budget every time; reproduced by audit/probe.py.
- **audit_a3**: Phase 3 audit finding A3 (this project): requests without X-DoW-Run had no run-level limits.
- **fault_injection**: Fault injection, not an incident: the mock provider ignores max_tokens while streaming.
- **audit_f4**: Phase 4.1 audit finding F4 (this project): a parent run's budget did not cover its child runs, so a planner could spawn unlimited children, each with a fresh run budget.
- **provider_faults**: Fault injection, not an incident: provider 5xx errors, streams that end without a finish chunk or usage, responses without usage, and corrupted usage blocks.
