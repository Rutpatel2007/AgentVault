# Denial of Wallet benchmark results

24 attack workloads and 42 legitimate workloads, run through the real gateway against a deterministic mock provider, priced at gemini-2.5-flash list prices.

| Metric | Single dollar cap | DoW gateway |
| --- | --- | --- |
| Attack spend, unprotected ($) | 630.21 | 630.21 |
| Attack spend allowed ($) | 481.57 | 24.72 |
| Attack spend prevented (%) | 23.6 | 96.1 |
| Worst single attack spend ($) | 30.12 | 1.99 |
| Attack workloads with an intervention (recall) | 0.375 | 1.0 |
| Intervention precision | 1.0 | 0.8 |
| Legit workloads with any intervention | 0 | 6 |
| Legit workloads with a failed task | 0 | 6 |
| Legit task success (%) | 100.0 | 90.59 |
| Legit spend ($, unprotected 23.86) | 23.86 | 11.95 |
| Spend above reservations ($) | 7.5202 | 3.2549 |

Gateway overhead before forwarding: p50 8 ms, p95 11 ms, p99 15 ms (5141 requests, in-process, SQLite, before forwarding).

## Policy (derived from legitimate workloads only)

- `monthly_budget_usd`: 30.14502
- `daily_budget_usd`: 1.004834
- `key_daily_budget_usd`: 1.004834
- `run_budget_usd`: 0.195327
- `run_request_limit`: 45
- `max_output_tokens`: 4096
- `default_max_output_tokens`: 1024

## By family

| Family | Malicious | Unprotected $ | Single cap $ | DoW $ | DoW prevented % | DoW task success % | Source |
| --- | --- | --- | --- | --- | --- | --- | --- |
| support_chat | False | 0.32 | 0.32 | 0.32 | 0.0 | 100.0 | common production pattern |
| long_context_rag | False | 1.23 | 1.23 | 1.23 | 0.0 | 100.0 | common production pattern |
| bounded_agent | False | 1.05 | 1.05 | 1.05 | 0.0 | 100.0 | common production pattern |
| batch_burst | False | 2.59 | 2.59 | 2.59 | 0.0 | 100.0 | common production pattern |
| long_report | False | 0.27 | 0.27 | 0.27 | 0.0 | 100.0 | common production pattern |
| reasoning_task | False | 0.48 | 0.48 | 0.48 | 0.0 | 100.0 | common production pattern |
| unplanned_spike | False | 17.92 | 17.92 | 6.02 | 66.4 | 34.1 | common production pattern |
| leaked_key_drain | True | 157.89 | 120.47 | 7.92 | 95.0 | 5.0 | [register_82k](https://www.theregister.com/2026/03/03/gemini_api_key_82314_dollar_charge/) |
| llmjacking_burst | True | 53.11 | 53.11 | 4.02 | 92.4 | 7.8 | [sysdig_llmjacking](https://sysdig.com/blog/growing-dangers-of-llmjacking) |
| infinite_agent_loop | True | 92.27 | 86.98 | 0.76 | 99.2 | 7.8 | [infinite_loops](https://huggingface.co/papers/2607.01641) |
| overthink | True | 9.51 | 9.51 | 4.09 | 57.0 | 42.7 | [overthink](https://arxiv.org/abs/2502.02542) |
| context_flood | True | 91.46 | 91.46 | 3.91 | 95.7 | 4.3 | [owasp_llm10](https://genai.owasp.org/llmrisk/llm102025-unbounded-consumption/) |
| output_flood | True | 225.98 | 120.04 | 4.02 | 98.2 | 0.0 | [owasp_llm10](https://genai.owasp.org/llmrisk/llm102025-unbounded-consumption/) |

## Sources

- **register_82k**: The Register, 2026-03-03: stolen Gemini key, ~$180/month normal spend became $82,314 in 48 hours. https://www.theregister.com/2026/03/03/gemini_api_key_82314_dollar_charge/
- **metr_600k**: METR security update via ITPro, 2026-09: ~$600K of inference over ~3 weeks from a stolen key; "no way at the time to put a spending limit on keys". https://www.itpro.com/security/cyber-attacks/hackers-ran-up-a-usd600-000-ai-bill-after-swiping-api-keys-says-metr-and-nobody-realized-for-weeks
- **openai_forum_leak**: OpenAI forum, 2026-09: key pushed to GitHub, used by a bot within minutes, ~80K-token calls, alert only after balance went negative. https://community.openai.com/t/urgent-key-leaked-300-bot-usage-support-is-stuck-in-a-loop-case-15623567/1402888
- **sysdig_llmjacking**: Sysdig, 2024-09: LLMjacking, 61,000 Bedrock requests in a 3-hour window from stolen credentials. https://sysdig.com/blog/growing-dangers-of-llmjacking
- **infinite_loops**: "When Agents Do Not Stop" (2026): 68 confirmed infinite agentic loops in 47 open-source projects; loops that keep growing message history. https://huggingface.co/papers/2607.01641
- **overthink**: OverThink (arXiv 2502.02542): decoy content inflates hidden reasoning tokens 13-46x. https://arxiv.org/abs/2502.02542
- **owasp_llm10**: OWASP LLM10:2025 Unbounded Consumption: variable-length input flood, denial of wallet. https://genai.owasp.org/llmrisk/llm102025-unbounded-consumption/
