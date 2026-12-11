from typing import List, Dict, Any
from domain.models import Task, PlanOption
from providers.pricing import ProviderPricingConfig


# Strategy shapes. Each strategy is defined by the model it runs on and how much work it
# budgets per unit of task complexity. Costs, quality and risk are all *derived* from these
# shapes, the task and the pricing/model profiles; nothing about the outcome is fixed.
STRATEGIES: List[Dict[str, Any]] = [
    {
        "key": "cost", "plan_name": "Cost Optimized Plan", "model": "gemini-2.5-flash-lite",
        "llm_calls": (6, 3), "base_input_tokens": (15000, 5000), "output_tokens": (3000, 1000),
        "tool_calls": (2, 1), "retries": 1, "extra_tools": [],
    },
    {
        "key": "bal", "plan_name": "Balanced Plan", "model": "gemini-2.5-flash",
        "llm_calls": (12, 6), "base_input_tokens": (40000, 15000), "output_tokens": (8000, 3000),
        "tool_calls": (6, 3), "retries": 2, "extra_tools": [],
    },
    {
        "key": "qual", "plan_name": "Quality Optimized Plan", "model": "gemini-3.1-pro",
        "llm_calls": (20, 10), "base_input_tokens": (120000, 40000), "output_tokens": (25000, 8000),
        "tool_calls": (12, 6), "retries": 3, "extra_tools": [("elevenlabs", "tts", 1000)],
    },
]

COMPLEXITY_MULTIPLIER = {"simple": 0.7, "medium": 1.0, "complex": 1.8}

# Number of research/tool calls a task of "medium" complexity needs for full coverage.
BASE_RESEARCH_DEMAND = 6

# Step count at which an autonomous run is considered maximally exposed to loops/amplification.
STEP_EXPOSURE_CEILING = 40

# Risk weights (sum to 1.0): autonomy (steps), retry amplification, per-token price exposure.
RISK_WEIGHTS = {"steps": 0.45, "retries": 0.25, "price": 0.30}


class PlanGenerator:
    """
    Baseline Strategy Planner.
    Generates the 3 baseline execution plans for any given user task:
      1. Plan 1 — Cost Optimized (Cheap model, minimal search)
      2. Plan 2 — Balanced (Balanced model, moderate research)
      3. Plan 3 — Quality Optimized (Pro model, extensive research & tool calls)

    Token estimates include the task's own context being re-sent on every LLM call
    (the dominant cost driver for agents), and quality/risk scores are computed from
    the model profile, research coverage, autonomy and retry exposure.
    """

    @staticmethod
    def complexity_multiplier(task: Task) -> float:
        return COMPLEXITY_MULTIPLIER.get((task.complexity_level or "medium").lower().strip(), 1.0)

    @staticmethod
    def research_demand(task: Task) -> int:
        return max(1, round(BASE_RESEARCH_DEMAND * PlanGenerator.complexity_multiplier(task)))

    @staticmethod
    def estimate_quality(model: str, tool_calls: int, research_demand: int) -> Dict[str, float]:
        """Quality = model capability ceiling scaled by how much of the task's research
        demand the plan covers (85% of the ceiling is reachable with no research at all)."""
        capability = ProviderPricingConfig.model_capability(model)
        coverage = min(1.0, tool_calls / research_demand) if research_demand > 0 else 1.0
        score = 100.0 * capability * (0.85 + 0.15 * coverage)
        return {"score": round(min(100.0, max(0.0, score)), 1), "capability": capability, "coverage": round(coverage, 3)}

    @staticmethod
    def estimate_risk(model: str, steps: int, retries: int, llm_calls: int, output_share: float = 0.2) -> Dict[str, float]:
        """Economic risk = exposure to runaway spend. Long autonomous runs, retry-heavy
        plans and expensive per-token models all widen the blast radius of a loop."""
        step_factor = min(1.0, steps / STEP_EXPOSURE_CEILING)
        retry_factor = min(1.0, retries / llm_calls) if llm_calls > 0 else (1.0 if retries else 0.0)
        max_price = ProviderPricingConfig.max_blended_price_per_token(output_share)
        price_factor = ProviderPricingConfig.blended_price_per_token(model, output_share) / max_price if max_price > 0 else 0.0
        score = 100.0 * (
            RISK_WEIGHTS["steps"] * step_factor
            + RISK_WEIGHTS["retries"] * retry_factor
            + RISK_WEIGHTS["price"] * price_factor
        )
        return {
            "score": round(min(100.0, max(0.0, score)), 1),
            "step_factor": round(step_factor, 3),
            "retry_factor": round(retry_factor, 3),
            "price_factor": round(price_factor, 3),
        }

    @staticmethod
    def _build_plan(task: Task, spec: Dict[str, Any]) -> PlanOption:
        mult = PlanGenerator.complexity_multiplier(task)
        context = task.context_length or 0

        def scaled(pair):
            base, floor = pair
            return max(floor, int(base * mult))

        llm_calls = scaled(spec["llm_calls"])
        # Each LLM call re-sends the task context on top of the strategy's own working tokens.
        input_tokens = scaled(spec["base_input_tokens"]) + llm_calls * context
        output_tokens = scaled(spec["output_tokens"])
        tool_calls = scaled(spec["tool_calls"])
        retries = spec["retries"]
        steps = llm_calls + tool_calls
        model = spec["model"]

        llm_cost = round(ProviderPricingConfig.calculate_llm_cost(model, input_tokens, output_tokens), 6)
        tool_cost = ProviderPricingConfig.calculate_tool_cost("serpapi", "search", tool_calls)
        for provider, operation, units in spec["extra_tools"]:
            tool_cost += ProviderPricingConfig.calculate_tool_cost(provider, operation, units)
        tool_cost = round(tool_cost, 6)
        total_cost = round(llm_cost + tool_cost, 4)

        total_tokens = input_tokens + output_tokens
        output_share = output_tokens / total_tokens if total_tokens else 0.2
        quality = PlanGenerator.estimate_quality(model, tool_calls, PlanGenerator.research_demand(task))
        risk = PlanGenerator.estimate_risk(model, steps, retries, llm_calls, output_share)

        avg_llm_call_cost = llm_cost / llm_calls if llm_calls else 0.0
        upper = round(total_cost + retries * avg_llm_call_cost, 4)

        return PlanOption(
            plan_id=f"plan_{spec['key']}_{task.task_id[:8]}",
            plan_name=spec["plan_name"],
            selected_model=model,
            expected_llm_calls=llm_calls,
            expected_input_tokens=input_tokens,
            expected_output_tokens=output_tokens,
            expected_tool_calls=tool_calls,
            expected_retries=retries,
            expected_steps=steps,
            estimated_cost=total_cost,
            estimated_quality_score=quality["score"],
            estimated_risk_score=risk["score"],
            usage_breakdown={"llm_cost": llm_cost, "tool_cost": tool_cost},
            cost_range_lower=total_cost,
            cost_range_upper=upper,
            score_factors={"quality": quality, "risk": risk},
        )

    @staticmethod
    def generate_baseline_plans(task: Task) -> List[PlanOption]:
        return [PlanGenerator._build_plan(task, spec) for spec in STRATEGIES]
