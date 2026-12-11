# Digital Twin

The Digital Twin (`twin_engine/`, a deterministic cost simulator) predicts what an agent task will cost under three
plans before the task starts. The gateway uses the prediction to set the run's budget, and refuses to start a run that
no plan can do within policy. Predictions are labelled `SIMULATED`; nothing the twin says is treated as a measurement.

## Registering a run

`POST /v1/dow/runs` (key auth) registers a run before its first request with a task description. The Digital
Twin predicts its LLM cost; with `"enforce": true` the run budget becomes the plan's upper LLM cost x `margin`
(default 1.5) and the request cap (expected calls + retries) x `margin`. `POST /v1/dow/runs/{id}/complete`
records the gateway-measured spend. `GET /admin/projects/{id}/prediction-accuracy` reports MAPE, mean and
median absolute error, underestimation rate, range coverage and the actual/predicted ratio (p50, p90, max)
over completed runs, and says when there are fewer than 20 runs. No accuracy figure is claimed in advance:
there is no real-run data yet. Tool costs (search, TTS) are not observed by the gateway and are excluded.

**Live comparison (Phase 4.8).** Registration stores, before the run's first request, all three plans (Cost
Optimized, Balanced, Quality Optimized) with their assumptions (calls, input and output tokens, retries, steps),
predicted LLM cost and range, the twin's own policy verdict, the gateway's policy check (model priced and allowed in
the project, enforced run budget fits the project's remaining budget), how the plan was chosen
(see "Plan selection" below) and the margin. `GET /admin/projects/{id}/twin/{run_id}` returns:

- **before** (SIMULATED): the stored plans and the enforced budget, and whether the prediction was stored before
  the first request (checked against the request log);
- **during** (DERIVED, request log of the run and its child runs): LLM calls, refusals, failures, input and output
  tokens, retries observed (requests sent right after a failed or refused one; client-side retries that never
  reached the gateway are invisible), cost, policy decisions and interventions, compared with the plan;
- **after** (DERIVED, once completed): actual cost (run budget at completion, cross-checked with the request log),
  signed and absolute error, percentage error of actual, an underestimation flag, whether the actual is inside the
  predicted range, predicted vs actual calls and tokens, and each alternative plan's prediction error plus the run's
  measured tokens priced at that plan's model. Alternatives never ran, so their real cost is unknown and is not
  claimed.

## Plan selection (fail closed)

A plan is **admissible** only if it passes both:

- the project's **twin policy** (`twin_policy`: `max_cost`, `max_steps`, `max_tool_calls`, `max_retries`,
  `max_tokens`, `allowed_models`, `min_quality`, `max_risk`; set by an admin, never by the client), when the project
  has one configured. A project **without** a `twin_policy` gets the engine's built-in thresholds as advice only: they
  are reported in the prediction (`twin_policy_enforced: false`) but do not hold the run. This exists because the
  engine defaults (80k tokens, quality 80) reject most medium and complex tasks, and holding every such run in a project
  nobody configured blocked legitimate work in the release benchmark. Configure a policy to get fail-closed behaviour.
  And
- the **gateway's hard checks**: the plan's model is priced and allowed in the project, and its enforced budget (upper
  bound x margin) fits what is left of the project budget.

The plan that runs is, in order: the plan the client asked for (`plan_name`; if it is not admissible the run is held,
the gateway never silently substitutes another), else the twin's recommendation, else (with a configured policy) the admissible plan
with the highest quality score, or (without one) the cheapest admissible plan by predicted upper bound. The basis is
stored as `requested_by_client`, `twin_recommended`, `admissible_alternative` or `cheapest_admissible_no_twin_policy`,
with every rejected alternative and its reasons.

## Held runs

If no plan is admissible, **nothing runs**. Registration returns 409 `no_admissible_plan` with `action: HOLD`, the
plans and the rejected alternatives. The run's budget row is created with status `held` and limit 0, so every request
in that run is refused with 409 `run_plan_held` until an operator decides (audited as `run.held_no_admissible_plan`).

```bash
curl -H "Authorization: Bearer $TOKEN" $GW/admin/projects/$P/held-runs
curl -X POST -H "Authorization: Bearer $TOKEN" $GW/admin/projects/$P/runs/$RUN/resolve \
     -d '{"decision": "approve_plan", "plan_name": "Cost Optimized Plan", "note": "reviewed"}'
#   or  -d '{"decision": "reject"}'
```

- `approve_plan` (operator role): the plan must pass the gateway's hard checks **at decision time**
  (`plan_violates_gateway_policy` otherwise). An operator may accept a plan the twin's soft policy rejected (quality,
  risk, steps); that override is written into the audit note. The plan's upper bound x margin becomes the run budget.
  Audited as `run.plan_approved`.
- `reject`: the run's budget is killed; its requests get 403 `budget_killed`. Audited as `run.rejected`.
- A run is decided once (409 `not_held` afterwards). Changing a held run's budget with `PUT .../budgets` is refused:
  the resolve endpoint is the only way out.
- Clients poll `GET /v1/dow/run-plans/{run_id}`; `dow.wait_for_plan(run_id)` does it and raises `RunHeld`
  (`run_rejected`) on rejection.

## Calibration from history

When at least 20 runs of the same workload type (`complexity_level`) have completed through the gateway, and they cost
more than predicted (p90 of actual / predicted above 1), every plan's upper bound is raised by that p90 ratio before
selection. Bounds are never lowered from history. Below 20 runs the twin's own range is used unchanged, and the
registration says so (`calibration.note`).

## Accuracy

`GET /admin/projects/{id}/prediction-accuracy` reports MAPE, mean and median absolute error, underestimation rate,
range coverage and the actual/predicted ratio (p50, p90, max) over completed runs, overall and by workload type, and
says when there are fewer than 20 runs. **No accuracy figure is claimed:** the only completed runs so far are mock
workloads, whose errors show the comparison works and are not an accuracy measurement. Tool costs (search, TTS) are
not observed by the gateway and are excluded from predictions and actuals.
