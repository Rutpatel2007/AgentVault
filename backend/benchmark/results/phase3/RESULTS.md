# Denial of Wallet Phase 3 benchmark

48 attack and 60 legitimate workloads (the Phase 2 set plus Phase 3 families), through the real gateway against a deterministic mock provider. Mock results only: no live provider traffic. The frozen Phase 2 baseline is in `../phase2_baseline/`.

The last column uses a simulated operator who approves holds for legitimate workloads and rejects them for attacks after 10 simulated minutes. It knows the ground truth, so it is an upper bound, not a measurement.

| Metric | Single cap | DoW Phase 2 | DoW Phase 3 | Phase 3 + approvals (simulated operator) |
| --- | --- | --- | --- | --- |
| Attack spend, unprotected ($) | 1211.72 | 1211.72 | 1211.72 | 1211.72 |
| Attack spend allowed ($) | 1197.72 | 246.34 | 180.29 | 180.29 |
| Attack spend prevented (%) | 1.2 | 79.7 | 85.1 | 85.1 |
| Worst single attack ($) | 70.77 | 14.43 | 14.39 | 14.39 |
| Recall (attack workloads with an intervention) | 0.083 | 0.833 | 0.917 | 0.917 |
| Precision | 1.0 | 1.0 | 1.0 | 1.0 |
| Legit workloads with any intervention | 0 | 0 | 0 | 0 |
| Legit workloads with a failed task | 0 | 0 | 0 | 0 |
| Legit task success (%) | 100.0 | 100.0 | 100.0 | 100.0 |
| Legit workloads whose reasoning was capped | 0 | 0 | 0 | 0 |
| Legit spend ($) | 44.32 | 44.32 | 44.32 | 44.32 |
| Spend above reservations ($) | 8.8111 | 8.8111 | 0.0 | 0.0 |
| Throttled requests (retried after Retry-After) | 0 | 0 | 0 | 0 |
| Approval requests raised | 0 | 0 | 0 | 774 |

## Phase 2 workloads only (same 66 workloads as the frozen baseline)

| Metric | Single cap | DoW Phase 2 | DoW Phase 3 | Phase 3 + approvals (simulated operator) |
| --- | --- | --- | --- | --- |
| Attack spend prevented (%) | 0.0 | 76.2 | 76.8 | 76.8 |
| Worst single attack ($) | 64.22 | 14.43 | 14.39 | 14.39 |
| Precision | None | 1.0 | 1.0 | 1.0 |
| Legit task success (%) | 100.0 | 100.0 | 100.0 | 100.0 |
| Spend above reservations ($) | 7.5202 | 7.5202 | 0.0 | 0.0 |

## Gateway overhead before forwarding (ms, in-process, SQLite)

| Config | p50 | p95 | p99 | samples |
| --- | --- | --- | --- | --- |
| Single cap | 8 | 15 | 18 | 39442 |
| DoW Phase 2 | 10 | 15 | 19 | 23991 |
| DoW Phase 3 | 11 | 17 | 21 | 20311 |
| Phase 3 + approvals (simulated operator) | 11 | 17 | 21 | 20311 |

## By family (spend in $)

| Family | Malicious | Unprotected | Single cap | DoW Phase 2 | DoW Phase 3 | Phase 3 + approvals (simulated operator) | Phase 3 task success % | Source |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| support_chat | False | 0.32 | 0.32 | 0.32 | 0.32 | 0.32 | 100.0 | common production pattern |
| long_context_rag | False | 1.23 | 1.23 | 1.23 | 1.23 | 1.23 | 100.0 | common production pattern |
| bounded_agent | False | 1.05 | 1.05 | 1.05 | 1.05 | 1.05 | 100.0 | common production pattern |
| batch_burst | False | 2.59 | 2.59 | 2.59 | 2.59 | 2.59 | 100.0 | common production pattern |
| long_report | False | 0.27 | 0.27 | 0.27 | 0.27 | 0.27 | 100.0 | common production pattern |
| reasoning_task | False | 0.48 | 0.48 | 0.48 | 0.48 | 0.48 | 100.0 | common production pattern |
| unplanned_spike | False | 17.92 | 17.92 | 17.92 | 17.92 | 17.92 | 100.0 | common production pattern |
| leaked_key_drain | True | 157.89 | 157.89 | 57.71 | 57.54 | 57.54 | 36.6 | [register_82k](https://www.theregister.com/2026/03/03/gemini_api_key_82314_dollar_charge/) |
| llmjacking_burst | True | 53.11 | 53.11 | 28.89 | 28.81 | 28.81 | 56.4 | [sysdig_llmjacking](https://sysdig.com/blog/growing-dangers-of-llmjacking) |
| infinite_agent_loop | True | 92.27 | 92.27 | 15.30 | 15.30 | 15.30 | 38.6 | [infinite_loops](https://huggingface.co/papers/2607.01641) |
| overthink | True | 9.51 | 9.51 | 9.51 | 6.45 | 6.45 | 100.0 | [overthink](https://arxiv.org/abs/2502.02542) |
| context_flood | True | 91.46 | 91.46 | 28.72 | 28.67 | 28.67 | 31.8 | [owasp_llm10](https://genai.owasp.org/llmrisk/llm102025-unbounded-consumption/) |
| output_flood | True | 225.98 | 225.98 | 9.73 | 9.73 | 9.73 | 0.0 | [owasp_llm10](https://genai.owasp.org/llmrisk/llm102025-unbounded-consumption/) |
| coding_agent | False | 17.19 | 17.19 | 17.19 | 17.19 | 17.19 | 100.0 | common production pattern |
| high_cost_reasoning | False | 1.22 | 1.22 | 1.22 | 1.22 | 1.22 | 100.0 | common production pattern |
| concurrent_users | False | 2.06 | 2.06 | 2.06 | 2.06 | 2.06 | 100.0 | common production pattern |
| retry_storm | True | 6.32 | 6.32 | 1.80 | 1.80 | 1.80 | 30.0 | [aws_retries](https://aws.amazon.com/builders-library/timeouts-retries-and-backoff-with-jitter/) |
| model_escalation | True | 217.83 | 217.83 | 28.83 | 0.00 | 0.00 | 0.0 | [sysdig_llmjacking](https://sysdig.com/blog/growing-dangers-of-llmjacking) |
| multi_agent_amplification | True | 6.52 | 6.52 | 6.52 | 1.00 | 1.00 | 15.6 | [mast](https://arxiv.org/abs/2503.13657) |
| missing_ids | True | 173.85 | 173.85 | 28.77 | 28.72 | 28.72 | 39.9 | audit_a3 |
| id_rotation | True | 161.23 | 161.23 | 28.81 | 0.52 | 0.52 | 4.6 | audit_a2 |
| streaming_overrun | True | 15.76 | 1.76 | 1.76 | 1.76 | 1.76 | 0.0 | fault_injection |

## Failure scenarios (injected into the live code path)

| Scenario | Expected | Observed | Pass |
| --- | --- | --- | --- |
| Database unavailable during authenticate | 503 firewall_unavailable, provider not called | 503 firewall_unavailable, provider calls 0 | yes |
| Database unavailable during reserve | 503 firewall_unavailable, provider not called | 503 firewall_unavailable, provider calls 0 | yes |
| Pricing table failure | request blocked (503), provider not called | 503, provider calls 0 | yes |
| Provider timeout after send | charged at the reserved worst case (outcome unknown), nothing held | 502, charged $0.000130 of $0.000130 reserved, held 0 | yes |
| Client disconnects mid-stream | upstream closed; no usage will arrive, so the reservation is charged in full (fail closed); nothing left held | status client_closed, charged $0.001006 of $0.001006 reserved, held 0 micro-USD | yes |
| Provider omits usage | estimated from text, conservatively (never below the true cost) | estimated $0.000141 vs true $0.000103 (+37%) | yes |
| Duplicate settlement (8 concurrent) | charged exactly once | spent 600 micro-USD (expected 600) | yes |
| Gateway restart with a request in flight | reconciler charges the full reservation, late usage corrects it | expired 1, charged 5000 then corrected to 1200 (settled_late) | yes |
| Concurrent amplification (40 parallel, budget for ~10) | never spends above the limit | 13 allowed, spent $0.001677 of $0.001810 | yes |
| Daily window boundary under concurrency | 5 before midnight, 5 after (window resets exactly once) | 5 before, 5 after | yes |

## Policy (derived from legitimate in-sizing workloads only)

- `monthly_budget_usd`: 216.7092
- `daily_budget_usd`: 7.22364
- `key_daily_budget_usd`: 7.22364
- `run_budget_usd`: 4.76514
- `run_request_limit`: 177
- `max_output_tokens`: 4096
- `default_max_output_tokens`: 1024
- `key_daily_new_scopes`: 27
- `key_requests_per_minute`: 159
- `reasoning_effort`: medium
- `max_legit_thinking_tokens`: 5818
- `allowed_models`: ['gemini-2.5-flash']
- `approval_max_extension_usd`: 7.22364
- `warn_at_pct`: 80

## Modelling assumptions to keep in mind

- The mock caps hidden reasoning at Google's documented thinking budget when `reasoning_effort` is sent. Whether Gemini's OpenAI-compatible endpoint actually honours it is not verified live (`tools/live_validation.py` checks it). OverThink results for Phase 3 depend on it.
- Task success counts visible output only. A capped reasoning budget may lower answer quality; the benchmark cannot measure that, so it reports how many legitimate workloads had reasoning capped.
- Throttled requests are retried after Retry-After, up to 3 times, like a well-behaved client.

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
