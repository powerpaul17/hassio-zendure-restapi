"""The phases _apply_smart was split into (v1.10.x), tested directly.

The full cycle is covered elsewhere (test_stop_below_deadband, test_start_clock,
test_pv_pass, test_entry_start); these pin the seams the split introduced so a
refactor that changes a phase's contract fails where the change is.
"""

import asyncio
from datetime import timedelta
from unittest.mock import AsyncMock

from custom_components.zendure_restapi import controller as C
from custom_components.zendure_restapi.control_util import Direction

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
    c._last_direction = C.Direction.CHARGE
    monkeypatch.setattr(c, "_device_direction", lambda data: C.Direction.DISCHARGE)

    c._adopt_device_direction({})

    assert c._last_direction == C.Direction.DISCHARGE and c._owns_limits is True


def test_adopt_leaves_a_matching_or_idle_direction(monkeypatch):
    c = make_controller(C.MODE_SMART_MATCHING)
    c._last_direction = C.Direction.CHARGE
    monkeypatch.setattr(c, "_device_direction", lambda data: C.Direction.CHARGE)
    c._adopt_device_direction({})
    assert c._last_direction == C.Direction.CHARGE and c._owns_limits is False

    monkeypatch.setattr(c, "_device_direction", lambda data: None)
    c._adopt_device_direction({})
    assert c._last_direction == C.Direction.CHARGE and c._owns_limits is False


# ── _settle_or_report ────────────────────────────────────────────────────

def test_settle_reports_and_stops_within_the_threshold(monkeypatch):
    c = make_controller(C.MODE_SMART_MATCHING)
    monkeypatch.setattr(c, "_mode_threshold", lambda: 10)
    c.raise_state.since = None
    c.trim_state.direction = None

    assert run(c._settle_or_report(C.Direction.CHARGE, 100, 105, False, False)) is True
    assert c.trim_state.direction == Direction.CHARGE
    assert "within 10 W" in c._set_state.call_args.args[1]


def test_settle_writes_nothing_when_outside_the_threshold(monkeypatch):
    c = make_controller(C.MODE_SMART_MATCHING)
    monkeypatch.setattr(c, "_mode_threshold", lambda: 10)
    c.raise_state.since = None

    assert run(c._settle_or_report(C.Direction.CHARGE, 100, 200, False, False)) is False


def test_settle_never_swallows_a_start_or_an_end(monkeypatch):
    c = make_controller(C.MODE_SMART_MATCHING)
    monkeypatch.setattr(c, "_mode_threshold", lambda: 10)
    c.raise_state.since = None

    assert run(c._settle_or_report(C.Direction.CHARGE, 100, 100, True, False)) is False, "a start is always written"
    assert run(c._settle_or_report(C.Direction.CHARGE, 100, 0, False, True)) is False, "an end is always written"


def test_settle_reports_a_held_discharge(monkeypatch):
    c = make_controller(C.MODE_SMART_MATCHING)
    monkeypatch.setattr(c, "_mode_threshold", lambda: 10)
    monkeypatch.setattr(c, "_raise_after", lambda: 30)
    c.raise_state.since = T0
    c.raise_state.done = False
    monkeypatch.setattr(C.dt_util, "utcnow", lambda: T0 + timedelta(seconds=5))
    c.trim_state.direction = None

    assert run(c._settle_or_report(C.Direction.DISCHARGE, 100, 100, False, False)) is True
    assert c.trim_state.direction == Direction.DISCHARGE
    assert "holds at 100 W" in c._set_state.call_args.args[1]


# ── _compute_target ───────────────────────────────────────────────────────

def _smart_step_controller(monkeypatch, **settings):
    c = make_controller(C.MODE_SMART_MATCHING)
    c.settings = FakeSettings({
        C.OPT_CHARGE_BUFFER: 0,
        C.OPT_DISCHARGE_BUFFER: 0,
        **settings,
    })
    monkeypatch.setattr(c, "_limit_cap", lambda data, charging: 3000)
    monkeypatch.setattr(c, "_stop_below", AsyncMock(return_value=False))
    monkeypatch.setattr(c, "_hold_raise", lambda current, target, grid: target)
    c._zero_once = False
    return c


def test_compute_target_charges_from_export_when_charging(monkeypatch):
    c = _smart_step_controller(monkeypatch)
    data = {"inputLimit": 400, "outputLimit": 0}

    result = run(c._compute_target(data, direction=Direction.CHARGE, grid=-500, own=0, starting=False))

    assert result == (500, 400)


def test_compute_target_returns_none_when_the_stop_rule_ends_it(monkeypatch):
    c = _smart_step_controller(monkeypatch)
    monkeypatch.setattr(c, "_stop_below", AsyncMock(return_value=True))

    assert run(c._compute_target({}, direction=Direction.DISCHARGE, grid=0, own=0, starting=False)) is None


def test_compute_target_is_what_the_meter_asks(monkeypatch):
    """No floor: the target is the correction, and nothing raises it (v1.11.0).

    Balancing, a 50 W surplus charges 50 W and nothing more. Until v1.11.0 a
    *Min charge power* of 200 W made this 200 W, buying the difference from
    the grid.
    """
    c = _smart_step_controller(monkeypatch)
    data = {"inputLimit": 0, "outputLimit": 0}

    target, current_val = run(c._compute_target(data, direction=Direction.CHARGE, grid=-50, own=0, starting=False))

    assert target == 50, "the target follows the meter, with no minimum below it"


# ── _book_step ─────────────────────────────────────────────────────────────

def test_book_step_records_a_start(monkeypatch):
    c = make_controller(C.MODE_SMART_MATCHING)
    monkeypatch.setattr(c, "_hold_cycles", lambda: 3)
    c._last_direction = None
    c.stop_state.stopped = Direction.DISCHARGE

    c._book_step(direction=Direction.CHARGE, target=500, own=-100, grid=-500, starting=True)

    assert c.trim_state.pending == 400
    assert c.trim_state.prev_grid == -500
    assert c._hold == 3 and c.stop_state.stopped is None
    assert c._last_direction == Direction.CHARGE and c.trim_state.direction == Direction.CHARGE
    assert "starting" in c._set_state.call_args.args[0]


# ── _trim_target / _trim_arrival ──────────────────────────────────────────

def test_trim_target_moves_the_limit_against_the_meter(monkeypatch):
    c = make_controller(C.MODE_SMART_MATCHING)
    c.settings = FakeSettings({C.OPT_CHARGE_BUFFER: 0, C.OPT_DISCHARGE_BUFFER: 0})
    monkeypatch.setattr(c, "_trim_factor", lambda: 0.5)
    monkeypatch.setattr(c, "_limit_cap", lambda data, charging: 3000)
    monkeypatch.setattr(c, "_hold_raise", lambda current, target, grid: target)
    c.trim_state.pending = 0.0

    target, buffer = c._trim_target({}, direction=Direction.CHARGE, grid=-100, current=500)

    assert (target, buffer) == (550, 0)


def test_trim_arrival_credits_a_landing_order(monkeypatch):
    c = make_controller(C.MODE_SMART_MATCHING)
    c.trim_state.prev_grid = 100
    c.trim_state.pending = 50.0

    c._trim_arrival(grid=200)

    assert c.trim_state.pending == 0.0 and c.trim_state.prev_grid == 200
