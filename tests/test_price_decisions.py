"""Price bands and the day plan: the two ways to decide.

Price bands and the day plan are the two decisions; a stored decision that no
longer exists falls back to Price bands.
"""

from custom_components.zendure_restapi.const import (
    DECISION_BANDS,
    DECISION_PLAN,
    DEFAULTS,
    OPT_PRICE_DECISION,
    PRICE_DECISIONS,
    decision_choice,
    price_presets,
)


def test_two_decisions_and_unknown_reads_as_price_bands():
    assert PRICE_DECISIONS == (DECISION_BANDS, DECISION_PLAN)
    assert DEFAULTS[OPT_PRICE_DECISION] == DECISION_BANDS == "price_bands"
    assert decision_choice(DECISION_BANDS) == DECISION_BANDS
    assert decision_choice(DECISION_PLAN) == DECISION_PLAN
    assert decision_choice("something else") == DECISION_BANDS


def test_presets_cover_only_the_three_band_modes():
    assert price_presets(DECISION_BANDS) == {
        "price_cheap_mode": "quick_charge",
        "price_expensive_mode": "smart_discharge_only",
        "price_between_mode": "smart_matching",
    }
    assert price_presets(DECISION_PLAN) == {
        "price_cheap_mode": "quick_charge",
        "price_expensive_mode": "quick_discharge",
        "price_between_mode": "smart_matching",
    }
