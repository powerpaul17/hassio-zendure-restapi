"""PV export at the upper SOC bound: the grid-return gate, hysteresis and floor.

At the device's upper SOC bound the charging direction closes, and a full
battery with no grid return has nowhere to put a surplus: the device throttles
its MPPTs down to the output limit, clipping the harvest. With grid return
enabled (``gridReverse`` 1) the discharge direction is kept open, held at the
reported solar, so the surplus exports instead. These tests pin the gate, the
start/stop hysteresis and the floor; the quick-mode paths cap and export the
same way the smart mode does.
"""

from __future__ import annotations

import asyncio

from custom_components.zendure_restapi import const as K
from custom_components.zendure_restapi import controller as C
from custom_components.zendure_restapi.control_util import Direction
from custom_components.zendure_restapi.protection import SOC_LIMIT_LOWER, SOC_LIMIT_UPPER, _solar_watts
from tests.helpers import make_controller, sent


def full_battery(solar: float | int = 0, grid_return: int = 1) -> dict:
    """A snapshot of a battery sitting on its upper bound, with PV on its inputs."""
    return {
        "socLimit": SOC_LIMIT_UPPER,
        "electricLevel": 100,
        "minSoc": 100,
        "socSet": 1000,
        "solarInputPower": solar,
        "gridReverse": grid_return,
    }


def empty_battery(solar: float | int = 0) -> dict:
    """A snapshot of a battery sitting on its lower bound, with PV on its inputs."""
    return {
        "socLimit": SOC_LIMIT_LOWER,
        "electricLevel": 10,
        "minSoc": 100,
        "socSet": 1000,
        "solarInputPower": solar,
    }


# ── _grid_return_allowed and the gate ────────────────────────────────────

def test_grid_return_must_be_explicitly_allowed():
    c = make_controller("smart_matching")
    assert c._grid_return_allowed({"gridReverse": 1}) is True
    assert c._grid_return_allowed({"gridReverse": 2}) is False
    assert c._grid_return_allowed({"gridReverse": 0}) is False
    assert c._grid_return_allowed({}) is False


def test_return_open_requires_grid_return():
    c = make_controller("smart_matching")
    assert c._return_open(full_battery(60, grid_return=2)) is False
    assert c._return_open(full_battery(60, grid_return=0)) is False
    assert c.return_state.active is False


def test_return_opens_above_the_start_threshold():
    c = make_controller("smart_matching")
    assert c._return_open(full_battery(60)) is True
    assert c.return_state.active is True


def test_return_starts_only_above_the_start_threshold():
    c = make_controller("smart_matching")
    assert c._return_open(full_battery(K.PV_PASS_MIN_W - 1)) is False
    assert c.return_state.active is False


def test_running_return_survives_below_the_start_threshold():
    """Hysteresis: 30 W is too little to open, but plenty to keep one open."""
    c = make_controller("smart_matching")
    assert c._return_open(full_battery(60)) is True
    assert c._return_open(full_battery(30)) is True
    assert c.return_state.active is True


def test_running_return_ends_below_the_stop_threshold():
    c = make_controller("smart_matching")
    assert c._return_open(full_battery(60)) is True
    assert c._return_open(full_battery(K.PV_PASS_STOP_W - 1)) is False
    assert c.return_state.active is False


def test_leaving_grid_return_ends_the_episode():
    c = make_controller("smart_matching")
    assert c._return_open(full_battery(60)) is True
    assert c._return_open(full_battery(60, grid_return=2)) is False
    assert c.return_state.active is False
    assert c.return_state.watts == 0.0


def test_mid_soc_ignores_the_return():
    """Only the upper bound opens the gate; elsewhere the mode decides alone."""
    c = make_controller("smart_matching")
    data = full_battery(60)
    data["socLimit"] = 0
    assert c._return_open(data) is False
    assert c.return_state.active is False


# ── the floor ─────────────────────────────────────────────────────────────

def test_floor_is_the_reported_solar():
    c = make_controller("smart_matching")
    assert c._return_open(full_battery(60)) is True
    assert c._return_floor(full_battery(60), 800) == 60
    # A ceiling below the panels still wins.
    assert c._return_floor(full_battery(60), 40) == 40


def test_floor_is_zero_outside_a_return():
    c = make_controller("smart_matching")
    assert c._return_floor(full_battery(60), 800) == 0


def test_solar_watts_reads_the_device_pv_input():
    assert _solar_watts({"solarInputPower": 500}) == 500.0
    assert _solar_watts({"solarInputPower": 0}) == 0.0
    assert _solar_watts({}) == 0.0


# ── quick mode writes the limit ───────────────────────────────────────────

def quick_controller(monkeypatch):
    c = make_controller(C.MODE_QUICK_CHARGE)
    c._cap = lambda data, charging: 2400

    async def no_guard(data, wanted):
        return False

    c._reverse_guard = no_guard
    monkeypatch.setattr(C, "_OPEN_LIMITS", set())
    return c


def test_quick_charge_exports_at_full(monkeypatch):
    c = quick_controller(monkeypatch)
    data = full_battery(500)
    asyncio.run(c._apply_quick(data, direction=Direction.CHARGE))
    assert data["outputLimit"] == 500, "the surplus exports through the discharge direction"
    assert data["inputLimit"] == 0, "the charge direction is cleared"


def test_quick_charge_charges_when_grid_return_off(monkeypatch):
    c = quick_controller(monkeypatch)
    data = full_battery(500, grid_return=2)
    asyncio.run(c._apply_quick(data, direction=Direction.CHARGE))
    assert data["inputLimit"] == 2400, "without grid return the charge keeps its order"


def test_quick_charge_clears_a_stale_lower_bound_pass(monkeypatch):
    c = quick_controller(monkeypatch)
    assert c._discharge_open(empty_battery(200)) is True
    data = full_battery(500)
    asyncio.run(c._apply_quick(data, direction=Direction.CHARGE))
    assert c.pass_state.active is False
    assert c.return_state.active is True
    assert c.return_state.watts == 500.0


def test_quick_charge_charges_when_not_full(monkeypatch):
    c = quick_controller(monkeypatch)
    data = full_battery(500)
    data["socLimit"] = 0
    asyncio.run(c._apply_quick(data, direction=Direction.CHARGE))
    assert data["inputLimit"] == 2400


def test_quick_discharge_caps_at_solar_when_empty(monkeypatch):
    c = quick_controller(monkeypatch)
    data = empty_battery(500)
    asyncio.run(c._apply_quick(data, direction=Direction.DISCHARGE))
    assert data["outputLimit"] == 500, "an empty battery passes PV, capped at the panels"


def test_quick_discharge_at_max_when_not_empty(monkeypatch):
    c = quick_controller(monkeypatch)
    data = empty_battery(500)
    data["socLimit"] = 0
    asyncio.run(c._apply_quick(data, direction=Direction.DISCHARGE))
    assert data["outputLimit"] == 2400


# ── the smart cycle writes the limit ──────────────────────────────────────

class Settings:
    """The few settings the smart path reads, as a single battery sees them."""

    def __init__(self, **values):
        self.values = {
            C.OPT_OPERATION_MODE: C.MODE_SMART_DISCHARGE,
            C.OPT_START_DISCHARGE_AT: 5,
            C.OPT_START_CHARGE_AT: 5,
            C.OPT_DISCHARGE_BUFFER: 5,
            C.OPT_CHARGE_BUFFER: 5,
            C.OPT_MODE_THRESHOLD: 40,
            C.OPT_STOP_AFTER: 0,
            C.OPT_START_AFTER: 0,
        }
        self.values.update(values)

    def get(self, key, default=None):
        return self.values.get(key, default)

    def get_int(self, key):
        return int(self.values.get(key, 0))


def controller(**values):
    c = make_controller(C.MODE_SMART_DISCHARGE)
    c.settings = Settings(**values)
    c.trim_state.direction = None
    c.trim_state.pending = 0.0
    c._hold = 0
    c.rest_state.resting = False
    c.trim_state.fast_write_at = None
    c._aside_logged = False
    c._commanded = 0
    c._idle_flag = False
    c._last_direction = None
    c._owns_limits = False
    c.stop_state.below_since = None
    c.stop_state.below_dir = None
    c.stop_state.stopped = None
    c.stop_state.stopped_mode = None
    c.start_clock.since = None
    c.start_clock.direction = None
    c.trim_state.prev_grid = None
    c.start_check = None
    c.waiting_for = "none"
    c.virtual = False
    return c


def full(soc_limit=1, solar=None, grid_return=1):
    """A device at the upper SOC bound, optionally with PV on its own inputs."""
    data = {"smartMode": 1, "inputLimit": 0, "outputLimit": 0,
            "acMode": C.AC_MODE_DISCHARGE, "socLimit": soc_limit,
            "electricLevel": 100, "socSet": 1000, "minSoc": 100,
            "gridReverse": grid_return}
    if solar is not None:
        data["solarInputPower"] = solar
    return data


class Feed:
    grid = 0.0
    own = 0.0


def battery(monkeypatch, **values):
    c = controller(**values)
    c.coordinator.fetch_started_at = None
    feed = Feed()
    c._claim_grid = lambda: None
    c._meter_power = lambda: feed.grid
    c._meter_reading = lambda: (feed.grid, "test")
    c._battery_power = lambda data: feed.own
    c._cap = lambda data, charging: 2400
    c._hold_cycles = lambda: 0
    c._stop_key = lambda: "test"

    async def no_guard(data, wanted):
        return False

    c._reverse_guard = no_guard
    monkeypatch.setattr(C, "_OPEN_LIMITS", set())
    return c, feed


def cycle(c, data):
    asyncio.run(c._apply_smart(data, C.MODE_SMART_DISCHARGE))


def test_full_returning_writes_the_discharge_limit(monkeypatch):
    """The pass starts with no import: the clipped surplus is the whole reason."""
    c, feed = battery(monkeypatch)
    data = full(solar=500)
    feed.grid, feed.own = 0.0, 0.0
    cycle(c, data)
    assert data["outputLimit"] > 0, "the discharge direction is opened to export"
    assert sent(c), "the discharge direction was written this cycle"


def test_full_without_grid_return_writes_nothing(monkeypatch):
    c, feed = battery(monkeypatch)
    data = full(solar=500, grid_return=2)
    feed.grid, feed.own = 0.0, 0.0
    cycle(c, data)
    assert data["outputLimit"] == 0, "a full battery without grid return stays closed"
    assert sent(c) == [], "no discharge is ordered into a full battery"
