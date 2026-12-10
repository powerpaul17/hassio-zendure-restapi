"""The phases _apply_smart was split into (v1.10.x), tested directly.

The full cycle is covered elsewhere (test_stop_below_deadband, test_start_clock,
test_pv_pass, test_entry_start); these pin the seams the split introduced so a
refactor that changes a phase's contract fails where the change is.
"""

import asyncio
from datetime import timedelta

from custom_components.zendure_restapi import controller as C

from .helpers import T0, make_controller


class FakeSettings:
    """The few settings the smart gate and settle paths read."""

    def __init__(self, values):
        self.values = values

    def get(self, key, default=None):
        return self.values.get(key, default)

    def get_int(self, key):
        return int(self.values[key])


def run(coro):
    return asyncio.run(coro)


# ── _smart_gate ───────────────────────────────────────────────────────────

def test_gate_opens_both_directions_in_matching(monkeypatch):
    c = make_controller(C.MODE_SMART_MATCHING)
    c.settings = FakeSettings({C.OPT_START_DISCHARGE_AT: 5, C.OPT_START_CHARGE_AT: 5})
    monkeypatch.setattr(c, "_bounds", lambda data: (False, False))
    monkeypatch.setattr(c, "_discharge_open", lambda data: True)

    gate = c._smart_gate({}, C.MODE_SMART_MATCHING)

    assert gate.allow_charge is True and gate.allow_discharge is True
    assert gate.start_discharge == 5 and gate.start_charge == -5
    assert gate.mode_charge is True and gate.mode_discharge is True


def test_gate_closes_charge_at_the_upper_bound(monkeypatch):
    c = make_controller(C.MODE_SMART_CHARGE)
    c.settings = FakeSettings({C.OPT_START_DISCHARGE_AT: 5, C.OPT_START_CHARGE_AT: 5})
    monkeypatch.setattr(c, "_bounds", lambda data: (True, False))
    monkeypatch.setattr(c, "_discharge_open", lambda data: True)

    gate = c._smart_gate({}, C.MODE_SMART_CHARGE)

    assert gate.allow_charge is False, "full blocks charging"
    assert gate.allow_discharge is False, "charge-only mode never discharges"
    assert gate.mode_charge is True and gate.mode_discharge is False


def test_gate_closes_discharge_when_the_output_is_shut(monkeypatch):
    c = make_controller(C.MODE_SMART_MATCHING)
    c.settings = FakeSettings({C.OPT_START_DISCHARGE_AT: 5, C.OPT_START_CHARGE_AT: 5})
    monkeypatch.setattr(c, "_bounds", lambda data: (False, False))
    monkeypatch.setattr(c, "_discharge_open", lambda data: False)

    gate = c._smart_gate({}, C.MODE_SMART_MATCHING)

    assert gate.allow_charge is True and gate.allow_discharge is False


# ── _adopt_device_direction ──────────────────────────────────────────────

def test_adopt_takes_the_device_direction_over_memory(monkeypatch):
    c = make_controller(C.MODE_SMART_MATCHING)
    c._last_direction = "charge"
    monkeypatch.setattr(c, "_device_direction", lambda data: "discharge")

    c._adopt_device_direction({})

    assert c._last_direction == "discharge" and c._owns_limits is True


def test_adopt_leaves_a_matching_or_idle_direction(monkeypatch):
    c = make_controller(C.MODE_SMART_MATCHING)
    c._last_direction = "charge"
    monkeypatch.setattr(c, "_device_direction", lambda data: "charge")
    c._adopt_device_direction({})
    assert c._last_direction == "charge" and c._owns_limits is False

    monkeypatch.setattr(c, "_device_direction", lambda data: "none")
    c._adopt_device_direction({})
    assert c._last_direction == "charge" and c._owns_limits is False


# ── _settle_or_report ────────────────────────────────────────────────────

def test_settle_reports_and_stops_within_the_threshold(monkeypatch):
    c = make_controller(C.MODE_SMART_MATCHING)
    monkeypatch.setattr(c, "_mode_threshold", lambda: 10)
    c._raise_since = None
    c._trim_direction = None

    assert run(c._settle_or_report("charge", 100, 105, False, False)) is True
    assert c._trim_direction == "charge"
    assert "within 10 W" in c._set_state.call_args.args[1]


def test_settle_writes_nothing_when_outside_the_threshold(monkeypatch):
    c = make_controller(C.MODE_SMART_MATCHING)
    monkeypatch.setattr(c, "_mode_threshold", lambda: 10)
    c._raise_since = None

    assert run(c._settle_or_report("charge", 100, 200, False, False)) is False


def test_settle_never_swallows_a_start_or_an_end(monkeypatch):
    c = make_controller(C.MODE_SMART_MATCHING)
    monkeypatch.setattr(c, "_mode_threshold", lambda: 10)
    c._raise_since = None

    assert run(c._settle_or_report("charge", 100, 100, True, False)) is False, "a start is always written"
    assert run(c._settle_or_report("charge", 100, 0, False, True)) is False, "an end is always written"


def test_settle_reports_a_held_discharge(monkeypatch):
    c = make_controller(C.MODE_SMART_MATCHING)
    monkeypatch.setattr(c, "_mode_threshold", lambda: 10)
    monkeypatch.setattr(c, "_raise_after", lambda: 30)
    c._raise_since = T0
    c._raise_done = False
    monkeypatch.setattr(C.dt_util, "utcnow", lambda: T0 + timedelta(seconds=5))
    c._trim_direction = None

    assert run(c._settle_or_report("discharge", 100, 100, False, False)) is True
    assert c._trim_direction == "discharge"
    assert "holds at 100 W" in c._set_state.call_args.args[1]
