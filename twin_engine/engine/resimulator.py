from typing import List, Optional
from domain.models import CurrentExecutionState, FuturePathOption, ResimulationResult, EnterprisePolicy, PlanOption
from providers.pricing import ProviderPricingConfig
from engine.planner import PlanGenerator

# How many "virtual steps" of the plan's own cost-per-step are blended with what we have
# observed. With few observed steps the plan dominates; as evidence accumulates the
# observed rate takes over (a simple Bayesian shrinkage estimator).
PRIOR_WEIGHT_STEPS = 3

# Prediction band around the expected cost-to-date: wide at the start, narrowing as the
# execution progresses (MIN at completion, MIN+SPREAD at step 0).
BAND_MIN = 0.10
BAND_SPREAD = 0.25

# Fraction of the remaining tool calls dropped by the "Reduce Tools Scope" strategy.
TOOL_REDUCTION = 0.5


class ResimulationEngine:
    """
    Mid-execution what-if engine. Compares the observed trajectory against the selected
    plan and projects the final cost, quality and risk of each possible intervention.
    """

    @staticmethod
    def _plan_rates(plan: Optional[PlanOption], state: CurrentExecutionState):
        """Returns (expected_total, expected_steps, llm_share, plan_rate_per_step)."""
        if plan and plan.expected_steps > 0:
            llm_cost = float(plan.usage_breakdown.get("llm_cost", plan.estimated_cost))
            llm_share = llm_cost / plan.estimated_cost if plan.estimated_cost > 0 else 1.0
            return plan.estimated_cost, plan.expected_steps, llm_share, plan.estimated_cost / plan.expected_steps

        # No plan: the observed trajectory is the only evidence we have.
        steps = max(1, state.current_step)
        rate = state.actual_cost_so_far / steps
        return state.actual_cost_so_far, state.current_step, 1.0, rate

    @staticmethod
    def resimulate(
        state: CurrentExecutionState,
        policy: Optional[EnterprisePolicy] = None
    ) -> ResimulationResult:
        policy = policy or EnterprisePolicy()
        budget = min(state.budget, policy.max_cost) if state.budget > 0 else policy.max_cost
        plan = state.expected_plan

        expected_total, expected_steps, llm_share, plan_rate = ResimulationEngine._plan_rates(plan, state)

        if expected_steps > 0:
            progress_ratio = max(0.0, min(1.0, state.current_step / expected_steps))
        else:
            progress_ratio = 1.0

        expected_cost_so_far = round(progress_ratio * expected_total, 6)

        if expected_cost_so_far > 0:
            deviation_pct = round(((state.actual_cost_so_far - expected_cost_so_far) / expected_cost_so_far) * 100, 1)
        else:
            deviation_pct = 0.0

        band = BAND_MIN + BAND_SPREAD * (1.0 - progress_ratio)
        lower = round(expected_cost_so_far * (1 - band), 4)
        upper = round(expected_cost_so_far * (1 + band), 4)
        within = lower <= state.actual_cost_so_far <= upper or expected_cost_so_far == 0
        # Confidence grows with evidence; without a plan we have no prior to compare against.
        confidence = round((55.0 if plan else 30.0) + 40.0 * progress_ratio, 1)

        remaining_steps = max(0, expected_steps - state.current_step)

        # Blended per-step burn rate (plan prior + observed evidence).
        observed_weight = state.current_step
        blended_rate = (
            (plan_rate * PRIOR_WEIGHT_STEPS + state.actual_cost_so_far) / (PRIOR_WEIGHT_STEPS + observed_weight)
            if (PRIOR_WEIGHT_STEPS + observed_weight) > 0 else plan_rate
        )

        plan_quality = plan.estimated_quality_score if plan else 100.0 * ProviderPricingConfig.model_capability(state.current_model)
        plan_risk = plan.estimated_risk_score if plan else 0.0
        llm_calls = plan.expected_llm_calls if plan else max(1, state.current_step)
        retries = plan.expected_retries if plan else state.actual_retries_so_far
        tool_calls = plan.expected_tool_calls if plan else state.actual_tool_calls_so_far
        research_demand = max(1, tool_calls)

        def admissible(path: FuturePathOption, label: str):
            if path.projected_final_cost > budget:
                path.is_policy_admissible = False
                path.rejection_reasons.append(f"{label} (${path.projected_final_cost:.2f}) breaches budget (${budget:.2f})")
            return path

        # 1. Continue Current Route
        cont_remaining_cost = round(remaining_steps * blended_rate, 4)
        cont_final_cost = round(state.actual_cost_so_far + cont_remaining_cost, 4)
        path_continue = admissible(FuturePathOption(
            strategy_name="Continue Current Route",
            projected_final_cost=cont_final_cost,
            expected_remaining_cost=cont_remaining_cost,
            expected_quality_score=round(plan_quality, 1),
            expected_risk_score=round(min(100.0, max(0.0, plan_risk + max(0.0, deviation_pct) * 0.4)), 1),
        ), "Projected final cost")

        # 2. Switch remaining LLM work to the cheapest model the policy allows.
        cheap_model = ProviderPricingConfig.cheapest_model(policy.allowed_models) or state.current_model
        current_price = ProviderPricingConfig.blended_price_per_token(state.current_model)
        cheap_price = ProviderPricingConfig.blended_price_per_token(cheap_model)
        price_ratio = min(1.0, cheap_price / current_price) if current_price > 0 else 1.0
        switch_remaining_cost = round(cont_remaining_cost * (llm_share * price_ratio + (1 - llm_share)), 4)
        switch_final_cost = round(state.actual_cost_so_far + switch_remaining_cost, 4)
        cap_now = ProviderPricingConfig.model_capability(state.current_model)
        cap_cheap = ProviderPricingConfig.model_capability(cheap_model)
        # Work already done keeps its quality; only the remaining share is degraded.
        switch_quality = plan_quality * (progress_ratio + (1 - progress_ratio) * min(1.0, cap_cheap / cap_now if cap_now else 1.0))
        switch_risk = PlanGenerator.estimate_risk(cheap_model, remaining_steps, retries, llm_calls)["score"]
        path_switch = admissible(FuturePathOption(
            strategy_name=f"Switch Model to {ProviderPricingConfig.model_display_name(cheap_model)}",
            projected_final_cost=switch_final_cost,
            expected_remaining_cost=switch_remaining_cost,
            expected_quality_score=round(min(100.0, switch_quality), 1),
            expected_risk_score=switch_risk,
        ), "Cost")

        # 3. Reduce Tools Scope: drop a share of the remaining tool calls.
        tool_share = 1 - llm_share
        remaining_tools = max(0, tool_calls - state.actual_tool_calls_so_far)
        kept_tools = state.actual_tool_calls_so_far + int(remaining_tools * (1 - TOOL_REDUCTION))
        reduce_remaining_cost = round(cont_remaining_cost * (1 - tool_share * TOOL_REDUCTION), 4)
        reduce_final_cost = round(state.actual_cost_so_far + reduce_remaining_cost, 4)
        reduce_quality = PlanGenerator.estimate_quality(state.current_model, kept_tools, research_demand)["score"]
        reduce_quality = min(reduce_quality, plan_quality)
        dropped_steps = remaining_tools - int(remaining_tools * (1 - TOOL_REDUCTION))
        reduce_risk = PlanGenerator.estimate_risk(state.current_model, max(0, remaining_steps - dropped_steps), retries, llm_calls)["score"]
        path_reduce = admissible(FuturePathOption(
            strategy_name="Reduce Tools Scope",
            projected_final_cost=reduce_final_cost,
            expected_remaining_cost=reduce_remaining_cost,
            expected_quality_score=round(reduce_quality, 1),
            expected_risk_score=reduce_risk,
        ), "Cost")

        # 4. Stop Execution
        path_stop = FuturePathOption(
            strategy_name="Stop Execution",
            projected_final_cost=state.actual_cost_so_far,
            expected_remaining_cost=0.0,
            expected_quality_score=0.0,
            expected_risk_score=0.0
        )

        future_paths = [path_continue, path_switch, path_reduce, path_stop]

        direction = "above" if deviation_pct >= 0 else "below"
        admissible_futures = [p for p in future_paths if p.is_policy_admissible and p.expected_quality_score >= policy.min_quality]
        if admissible_futures:
            admissible_futures.sort(key=lambda x: (-x.expected_quality_score, x.projected_final_cost))
            recommended = admissible_futures[0]
            explanation = (
                f"Resimulation completed. Trajectory deviation is {abs(deviation_pct)}% {direction} expected. "
                f"Recommended reroute: '{recommended.strategy_name}' (Projected cost: ${recommended.projected_final_cost:.2f}, "
                f"Quality: Q{int(recommended.expected_quality_score)})."
            )
        else:
            within_budget = [p for p in future_paths if p.is_policy_admissible and p is not path_stop]
            if within_budget:
                within_budget.sort(key=lambda x: (-x.expected_quality_score, x.projected_final_cost))
                recommended = within_budget[0]
                explanation = (
                    f"No route meets the quality floor (Q{int(policy.min_quality)}). "
                    f"'{recommended.strategy_name}' is the best route that stays within budget."
                )
            else:
                recommended = path_stop
                explanation = (
                    f"Trajectory deviation ({deviation_pct:+}%) breaches the budget on every route. "
                    f"Rerouting to '{recommended.strategy_name}' to contain further economic loss."
                )

        return ResimulationResult(
            execution_id=state.execution_id,
            current_state=state,
            trajectory_deviation_percent=deviation_pct,
            expected_cost_at_current_step=round(expected_cost_so_far, 4),
            predicted_cost_range_at_current_step={"lower": lower, "upper": upper},
            trajectory_status="WITHIN_EXPECTED_RANGE" if within else "OUTSIDE_EXPECTED_RANGE",
            prediction_confidence=confidence,
            future_paths=future_paths,
            recommended_future_path=recommended,
            resimulation_explanation=explanation
        )
