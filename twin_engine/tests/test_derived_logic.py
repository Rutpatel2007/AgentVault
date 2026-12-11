import unittest

from domain.models import Task, EnterprisePolicy, CurrentExecutionState, ProposedAction
from providers.pricing import ProviderPricingConfig
from engine.planner import PlanGenerator
from engine.resimulator import ResimulationEngine
from engine.ledger import EconomicLedger
from engine.firewall import RuntimeEconomicFirewall
from engine.digital_twin import DigitalTwinFacade


def plans_for(**kw):
    task = Task(task_id="task_derived", description="derived", **kw)
    return {p.plan_name: p for p in PlanGenerator.generate_baseline_plans(task)}


class TestPlannerDerivedScores(unittest.TestCase):

    def test_quality_follows_model_capability_and_research(self):
        lite = PlanGenerator.estimate_quality("gemini-2.5-flash-lite", 6, 6)["score"]
        pro = PlanGenerator.estimate_quality("gemini-3.1-pro", 6, 6)["score"]
        self.assertLess(lite, pro)
        less_research = PlanGenerator.estimate_quality("gemini-2.5-flash", 1, 6)["score"]
        full_research = PlanGenerator.estimate_quality("gemini-2.5-flash", 6, 6)["score"]
        self.assertLess(less_research, full_research)

    def test_risk_grows_with_autonomy_retries_and_price(self):
        base = PlanGenerator.estimate_risk("gemini-2.5-flash", 10, 1, 10)["score"]
        self.assertGreater(PlanGenerator.estimate_risk("gemini-2.5-flash", 30, 1, 10)["score"], base)
        self.assertGreater(PlanGenerator.estimate_risk("gemini-2.5-flash", 10, 5, 10)["score"], base)
        self.assertGreater(PlanGenerator.estimate_risk("gemini-3.1-pro", 10, 1, 10)["score"], base)

    def test_context_length_is_resent_on_every_call(self):
        small = plans_for(context_length=0)["Balanced Plan"]
        large = plans_for(context_length=2000)["Balanced Plan"]
        self.assertEqual(large.expected_input_tokens - small.expected_input_tokens, 2000 * small.expected_llm_calls)
        self.assertGreater(large.estimated_cost, small.estimated_cost)

    def test_complexity_changes_derived_scores(self):
        simple = plans_for(complexity_level="simple")["Balanced Plan"]
        complex_ = plans_for(complexity_level="complex")["Balanced Plan"]
        self.assertGreater(complex_.estimated_risk_score, simple.estimated_risk_score)
        self.assertGreater(complex_.estimated_cost, simple.estimated_cost)

    def test_cost_envelope_covers_retries(self):
        for p in plans_for().values():
            self.assertEqual(p.cost_range_lower, p.estimated_cost)
            self.assertGreaterEqual(p.cost_range_upper, p.cost_range_lower)
            self.assertIn("quality", p.score_factors)


class TestResimulatorDerived(unittest.TestCase):

    def _state(self, step, cost, plan, budget=2.0, model="gemini-2.5-flash", tools=0):
        return CurrentExecutionState(
            execution_id="exec_x", task_id="t", current_step=step, actual_cost_so_far=cost,
            actual_tokens_so_far=0, actual_tool_calls_so_far=tools, actual_retries_so_far=0,
            current_model=model, budget=budget, expected_plan=plan)

    def test_on_track_execution_is_within_range(self):
        plan = plans_for()["Balanced Plan"]
        half = plan.expected_steps // 2
        expected = plan.estimated_cost * half / plan.expected_steps
        res = ResimulationEngine.resimulate(self._state(half, expected, plan))
        self.assertEqual(res.trajectory_status, "WITHIN_EXPECTED_RANGE")
        self.assertAlmostEqual(res.trajectory_deviation_percent, 0.0, places=0)
        self.assertLess(res.predicted_cost_range_at_current_step["lower"], expected)
        self.assertGreater(res.predicted_cost_range_at_current_step["upper"], expected)
        cont = next(p for p in res.future_paths if p.strategy_name == "Continue Current Route")
        self.assertAlmostEqual(cont.projected_final_cost, plan.estimated_cost, places=3)

    def test_overspend_is_outside_range_and_switch_is_cheaper(self):
        plan = plans_for()["Quality Optimized Plan"]
        res = ResimulationEngine.resimulate(self._state(5, plan.estimated_cost, plan, budget=10.0, model="gemini-3.1-pro"))
        self.assertEqual(res.trajectory_status, "OUTSIDE_EXPECTED_RANGE")
        cont = next(p for p in res.future_paths if p.strategy_name == "Continue Current Route")
        switch = next(p for p in res.future_paths if p.strategy_name.startswith("Switch Model to"))
        self.assertEqual(switch.strategy_name, "Switch Model to Flash Lite")
        self.assertLess(switch.expected_remaining_cost, cont.expected_remaining_cost)
        self.assertLess(switch.expected_quality_score, cont.expected_quality_score)

    def test_switch_uses_cheapest_allowed_model(self):
        plan = plans_for()["Quality Optimized Plan"]
        policy = EnterprisePolicy(allowed_models=["gemini-2.5-flash", "gemini-3.1-pro"], max_cost=10.0)
        res = ResimulationEngine.resimulate(self._state(5, 0.2, plan, budget=10.0, model="gemini-3.1-pro"), policy)
        self.assertTrue(any(p.strategy_name == "Switch Model to Flash" for p in res.future_paths))

    def test_without_plan_uses_observed_rate(self):
        res = ResimulationEngine.resimulate(self._state(4, 0.40, None))
        self.assertEqual(res.trajectory_deviation_percent, 0.0)
        self.assertLess(res.prediction_confidence, 75.0)


class TestGatewayUsesPlanModel(unittest.TestCase):

    def setUp(self):
        EconomicLedger().clear()
        RuntimeEconomicFirewall()._sessions.clear()

    def test_llm_event_recorded_with_plan_model(self):
        policy = EnterprisePolicy(max_cost=10, max_steps=100, max_tool_calls=100, max_tokens=500000, min_quality=50)
        session = DigitalTwinFacade.start_execution_session(Task(description="t"), "Cost Optimized Plan", policy)
        act = ProposedAction(execution_id=session.execution_id, action_type="llm_call", provider="gemini",
                             input_tokens=1000, output_tokens=100)
        dec, _ = DigitalTwinFacade.execute_action_via_gateway(session.execution_id, act)
        self.assertEqual(dec.decision, "ALLOW")
        events = EconomicLedger().get_events(session.execution_id)
        self.assertEqual(events[0].model, session.selected_plan.selected_model)
        expected = ProviderPricingConfig.calculate_llm_cost(session.selected_plan.selected_model, 1000, 100)
        self.assertAlmostEqual(events[0].actual_cost, expected)
        state = DigitalTwinFacade.get_ledger_state(session.execution_id)
        self.assertEqual(state["plan_name"], "Cost Optimized Plan")


if __name__ == "__main__":
    unittest.main()
