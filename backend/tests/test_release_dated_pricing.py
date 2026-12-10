"""Announced provider price changes take effect on their date (pricing table price_changes)."""
from app.gateway import metering
from providers.pricing import ProviderPricingConfig


def test_flash_prices_double_on_2027_01_01():
    before = metering.model_prices("gemini-3.6-flash", on="2026-12-31")
    after = metering.model_prices("gemini-3.6-flash", on="2027-01-01")
    assert (before["input_per_1m"], before["output_per_1m"]) == (0.75, 3.75)
    assert (after["input_per_1m"], after["output_per_1m"]) == (1.50, 7.50)
    assert "price_changes" not in after


def test_models_without_changes_are_unaffected():
    assert metering.model_prices("gemini-2.5-flash-lite", on="2030-01-01")["output_per_1m"] == 0.40


def test_engine_and_gateway_agree_on_current_rates():
    for model in ProviderPricingConfig.LLM_PRICING:
        eff = ProviderPricingConfig.effective_pricing(model)
        assert metering.model_prices(model) == eff
