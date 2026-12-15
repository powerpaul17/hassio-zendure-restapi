"""Settings and entities a release withdrew, and what takes them away (v1.11.0).

Two removals share this file because they share the mechanism.

**The minimum powers.** `Min charge power` and `Min discharge power` raised the
limit above what the meter asked for, in every smart mode. What they were for —
keeping the converter out of the band where it mostly feeds itself — is done by
the stop limits that arrived later, and a price layer that wants a particular
power uses `quick_charge` at the maximum. Both are gone, silently: a stored
value stops having any effect, its entity leaves the registry, and the key
leaves the entry's options.

**Net metering and the fixed tariff.** Removed in v1.11.0 as settings, but their
entities and their stored options were left behind, in the Price Control entry
rather than the battery's. Same three halves, different entry, and a unique id
built from the entry id instead of the battery's serial.
"""

import asyncio
from unittest.mock import AsyncMock, MagicMock

import custom_components.zendure_restapi as I
from custom_components.zendure_restapi import controller as C
from custom_components.zendure_restapi import const as K
from custom_components.zendure_restapi.const import (
    RETIRED_BATTERY_ENTITIES,
    RETIRED_PRICE_ENTITIES,
    RETIRED_PRICE_SETTING_KEYS,
    RETIRED_SETTING_KEYS,
)
from custom_components.zendure_restapi.control_util import Direction

from .helpers import make_controller


def run(coro):
    return asyncio.run(coro)


class Settings:
    """Settings that still hold the withdrawn keys, as an older entry does."""

    def __init__(self, **values):
        self.values = values

    def get(self, key, default=None):
        return self.values.get(key, default)

    def get_int(self, key):
        return int(self.values[key])


# ── Nothing reads the setting any more ─────────────────────────────────────

def test_a_stored_charge_floor_does_not_raise_the_target(monkeypatch):
    """A leftover 200 W in the options changes nothing: the meter decides.

    The keys are not in DEFAULTS, so the old code cannot even be reached; this
    goes through `_compute_target` with them present to state the promise.
    """
    c = make_controller(C.MODE_SMART_MATCHING)
    c.settings = Settings(
        **{C.OPT_CHARGE_BUFFER: 0, C.OPT_DISCHARGE_BUFFER: 0, "min_charge_power": 200}
    )
    monkeypatch.setattr(c, "_limit_cap", lambda data, charging: 3000)
    monkeypatch.setattr(c, "_stop_below", AsyncMock(return_value=False))
    monkeypatch.setattr(c, "_hold_raise", lambda current, target, grid: target)
    c._zero_once = False

    target, _ = run(
        c._compute_target({}, direction=Direction.CHARGE, grid=-50, own=0, starting=False)
    )

    assert target == 50, "the correction alone (balance factor 1.00), no minimum above it"


def test_a_stored_discharge_floor_does_not_raise_the_trim_target(monkeypatch):
    """Neither loop honours it: the trim loop is where a floor kept a direction alive."""
    c = make_controller(C.MODE_SMART_MATCHING)
    c.settings = Settings(
        **{C.OPT_CHARGE_BUFFER: 0, C.OPT_DISCHARGE_BUFFER: 0, "min_discharge_power": 200}
    )
    monkeypatch.setattr(c, "_trim_factor", lambda: 0.5)
    monkeypatch.setattr(c, "_limit_cap", lambda data, direction: 3000)
    monkeypatch.setattr(c, "_hold_raise", lambda current, target, grid: target)
    c.trim_state.pending = 0.0

    target, _ = c._trim_target({}, direction=Direction.DISCHARGE, grid=400, current=300)

    assert target == 500, "the correction alone; nothing holds the limit at 200 W"


def test_the_keys_are_no_longer_settings_of_the_integration():
    """Not merely unread: gone, so the options form cannot offer them again."""
    for key in RETIRED_SETTING_KEYS:
        assert key not in K.DEFAULTS
    assert not hasattr(C, "OPT_MIN_CHARGE_POWER")
    assert not hasattr(C, "OPT_MIN_DISCHARGE_POWER")


def test_the_number_entities_are_no_longer_provided():
    from custom_components.zendure_restapi.number import SETTING_NUMBERS

    names = {d.name for d, _ in SETTING_NUMBERS}
    assert "Min charge power" not in names and "Min discharge power" not in names


# ── The entities are retired ───────────────────────────────────────────────

def test_both_entities_are_retired_as_numbers():
    """`_remove_retired` looks up `<identity>_<key>` as a number of this domain."""
    retired = {(platform, key) for platform, key in RETIRED_BATTERY_ENTITIES}
    assert ("number", "min_charge_power") in retired
    assert ("number", "min_discharge_power") in retired


def test_the_retired_entities_are_found_by_their_unique_id():
    """The lookup hits, and only for the two the removal retired.

    The unique id is what `entity.py` composes for a controller number —
    `f"{coordinator.identity}_{description.key}"` — and what the device entry
    passes to `_remove_retired` as the prefix, so the pair has to match.
    """
    from homeassistant.helpers import entity_registry as er

    registry = MagicMock()
    removed: list[str] = []
    existing = {
        "SN01_min_charge_power": "number.sn01_min_charge_power",
        "SN01_min_discharge_power": "number.sn01_min_discharge_power",
    }
    registry.async_get_entity_id.side_effect = (
        lambda platform, domain, unique_id: existing.get(unique_id)
    )
    registry.async_remove.side_effect = removed.append

    hass = MagicMock()
    with_er = MagicMock(return_value=registry)
    original = er.async_get
    er.async_get = with_er
    try:
        I._remove_retired(hass, "SN01", RETIRED_BATTERY_ENTITIES)
    finally:
        er.async_get = original

    assert sorted(removed) == [
        "number.sn01_min_charge_power",
        "number.sn01_min_discharge_power",
    ]
    looked_up = [c.args[2] for c in registry.async_get_entity_id.call_args_list]
    assert "SN01_min_charge_power" in looked_up and "SN01_min_discharge_power" in looked_up
    assert all(c.args[0] == "number" for c in registry.async_get_entity_id.call_args_list
               if c.args[2].startswith("SN01_min_"))


# ── The stored keys are dropped once ───────────────────────────────────────

def _hass_and_entry(options):
    hass = MagicMock()
    entry = MagicMock()
    entry.options = dict(options)
    return hass, entry


def test_the_stored_keys_are_dropped_from_the_options():
    hass, entry = _hass_and_entry(
        {"min_charge_power": 200, "min_discharge_power": 150, C.OPT_CHARGE_BUFFER: 5}
    )

    I._prune_options(hass, entry, RETIRED_SETTING_KEYS)

    written = hass.config_entries.async_update_entry.call_args.kwargs["options"]
    assert written == {C.OPT_CHARGE_BUFFER: 5}, "the keys go, the rest stays"


def test_an_entry_without_the_keys_is_not_written():
    """Nothing is updated, so setup does not trigger an options reload."""
    hass, entry = _hass_and_entry({C.OPT_CHARGE_BUFFER: 5})

    I._prune_options(hass, entry, RETIRED_SETTING_KEYS)

    hass.config_entries.async_update_entry.assert_not_called()


def test_only_the_withdrawn_keys_are_pruned():
    hass, entry = _hass_and_entry({"min_charge_power": 200, "mode_threshold": 40})

    I._prune_options(hass, entry, RETIRED_SETTING_KEYS)

    written = hass.config_entries.async_update_entry.call_args.kwargs["options"]
    assert written == {"mode_threshold": 40}


# ── The withdrawn Fixed tariff and Net metering (v1.11.0) ────────────────

def test_the_fixed_tariff_entities_are_retired():
    """Every entity of the withdrawn decision, and nothing that still exists."""
    retired = set(RETIRED_PRICE_ENTITIES)
    assert retired == {
        ("switch", "net_metering"),
        ("number", "fixed_import_price"),
        ("number", "fixed_export_price"),
        ("number", "sunrise_offset"),
        ("number", "sunset_offset"),
        ("select", "sunrise_mode"),
        ("select", "sunset_mode"),
        ("select", "net_metering_mode"),
    }


def test_no_retired_entity_is_still_provided():
    """Retiring something that is still made would delete a live entity."""
    from custom_components.zendure_restapi.price_entities import (
        PRICE_NUMBERS,
        PRICE_SELECTS,
        PRICE_SWITCHES,
    )

    live = {("switch", d.key) for d, _ in PRICE_SWITCHES}
    live |= {("number", d.key) for d, _ in PRICE_NUMBERS}
    live |= {("select", d.key) for d, _ in PRICE_SELECTS}
    assert live & set(RETIRED_PRICE_ENTITIES) == set()


def test_the_fixed_tariff_settings_are_pruned_from_a_price_control():
    hass, entry = _hass_and_entry(
        {
            "net_metering": True,
            "fixed_import_price": 0.25,
            "fixed_export_price": 0.01,
            "sunrise_mode": "smart_charge_only",
            "sunset_mode": "smart_matching",
            "sunrise_offset": 60,
            "sunset_offset": -30,
            "price_cheap": 0.2,
        }
    )

    I._prune_options(hass, entry, RETIRED_PRICE_SETTING_KEYS)

    written = hass.config_entries.async_update_entry.call_args.kwargs["options"]
    assert written == {"price_cheap": 0.2}, "the settings that remain stay untouched"


def test_a_price_control_without_them_is_not_written():
    hass, entry = _hass_and_entry({"price_cheap": 0.2, "price_decision": "day_plan"})

    I._prune_options(hass, entry, RETIRED_PRICE_SETTING_KEYS)

    hass.config_entries.async_update_entry.assert_not_called()


def test_the_price_entities_are_found_by_the_entry_id():
    """A price entity's unique id is `<entry.entry_id>_<key>`, not the serial.

    `_async_setup_price` passes the entry id for that reason; passing the
    battery's identity here would look up ids that never existed and retire
    nothing.
    """
    from homeassistant.helpers import entity_registry as er

    registry = MagicMock()
    removed: list[str] = []
    existing = {
        "priceentry1_net_metering": "switch.price_control_net_metering",
        "priceentry1_sunrise_mode": "select.price_control_sunrise_mode",
    }
    registry.async_get_entity_id.side_effect = (
        lambda platform, domain, unique_id: existing.get(unique_id)
    )
    registry.async_remove.side_effect = removed.append

    original = er.async_get
    er.async_get = MagicMock(return_value=registry)
    try:
        I._remove_retired(MagicMock(), "priceentry1", RETIRED_PRICE_ENTITIES)
    finally:
        er.async_get = original

    assert sorted(removed) == [
        "select.price_control_sunrise_mode",
        "switch.price_control_net_metering",
    ]
