"""PV pass-through at the lower SOC bound: hysteresis, ceiling and stand-down.

At the device's lower SOC bound the AC output closes, and with it the only path
a battery's own DC PV has to the house. The controller keeps the discharge
direction open instead and holds the limit at what the panels report. These
tests pin the three properties that keep that from becoming a flapping output:
the start/stop hysteresis, the ceiling at the reported solar, and the
stand-down after the pack answered.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta

from homeassistant.util import dt as dt_util

from custom_components.zendure_restapi import const as K
from custom_components.zendure_restapi import controller as C
from custom_components.zendure_restapi.protection import SOC_LIMIT_LOWER, _solar_watts
from tests.helpers import make_controller, make_coordinator, sent


def empty_battery(solar: float | int = 0, pack: float | int | None = None) -> dict:
    """A snapshot of a battery sitting on its lower bound, with PV on its inputs."""
    data: dict = {
        "socLimit": SOC_LIMIT_LOWER,
        "electricLevel": 10,
        "minSoc": 100,
        "socSet": 1000,
        "solarInputPower": solar,
    }
    if pack is not None:
        data[f"{K.PACK_PREFIX}1.power"] = pack
        data[f"{K.PACK_PREFIX}1.state"] = 2  # not charging: the value is a discharge
    return data


def controller_with_pack():
    coordinator = make_coordinator()
    coordinator.pack_count = 1
    return make_controller("smart_matching", coordinator)


def test_no_panels_leave_the_bound_alone():
    c = make_controller("smart_matching")
    assert c._discharge_open(empty_battery(0)) is False
    assert c._passing is False


def test_solar_above_the_start_threshold_opens_the_pass():
    c = make_controller("smart_matching")
    assert c._discharge_open(empty_battery(60)) is True
    assert c._passing is True


def test_pass_starts_only_above_the_start_threshold():
    c = make_controller("smart_matching")
    assert c._discharge_open(empty_battery(K.PV_PASS_MIN_W - 1)) is False
    assert c._passing is False


def test_running_pass_survives_below_the_start_threshold():
    """Hysteresis: 30 W is too little to start a pass, but plenty to keep one."""
    c = make_controller("smart_matching")
    assert c._discharge_open(empty_battery(60)) is True
    assert c._discharge_open(empty_battery(30)) is True
    assert c._passing is True


def test_running_pass_ends_below_the_stop_threshold():
    c = make_controller("smart_matching")
    assert c._discharge_open(empty_battery(60)) is True
    assert c._discharge_open(empty_battery(K.PV_PASS_STOP_W - 1)) is False
    assert c._passing is False


def test_ceiling_is_the_reported_solar():
    c = make_controller("smart_matching")
    assert c._discharge_open(empty_battery(60)) is True
    assert c._pass_cap(empty_battery(60), 800) == 60
    # A setting below the panels still wins.
    assert c._pass_cap(empty_battery(60), 40) == 40


def test_ceiling_does_not_apply_outside_a_pass():
    c = make_controller("smart_matching")
    data = empty_battery(0)
    assert c._pass_cap(data, 800) == 800


def test_full_or_mid_battery_ignores_the_pass():
    """Only the lower bound opens the gate; elsewhere the mode decides alone."""
    c = make_controller("smart_matching")
    data = empty_battery(60)
    data["socLimit"] = 0
    assert c._discharge_open(data) is True
    assert c._passing is False


def test_settle_window_ignores_an_early_pack_draw():
    """Right after opening, the cells still charge; that is not a drain."""
    c = controller_with_pack()
    data = empty_battery(60, pack=500)
    assert c._discharge_open(data) is True
    c._pass_since = dt_util.utcnow() - timedelta(seconds=K.PV_PASS_SETTLE_S - 10)
    assert c._discharge_open(data) is True
    assert c._passing is True


def test_pack_draw_during_the_pass_stands_it_down():
    c = controller_with_pack()
    data = empty_battery(60, pack=500)
    assert c._discharge_open(data) is True
    c._pass_since = dt_util.utcnow() - timedelta(seconds=K.PV_PASS_SETTLE_S + 1)

    assert c._discharge_open(data) is True   # first report: still a transient
    assert c._discharge_open(data) is False  # second in a row: the pack answers
    assert c._passing is False
    assert c._pass_hold_until is not None
    hold = (c._pass_hold_until - dt_util.utcnow()).total_seconds()
    assert K.PV_PASS_DRAIN_HOLD_S - 5 < hold <= K.PV_PASS_DRAIN_HOLD_S

    # Even a strong sun does not reopen it during the stand-down.
    assert c._discharge_open(empty_battery(400)) is False


def test_stand_down_expires():
    c = controller_with_pack()
    c._pass_hold_until = dt_util.utcnow() - timedelta(seconds=1)
    assert c._discharge_open(empty_battery(60)) is True
    assert c._passing is True


def test_leaving_the_bound_clears_the_episode():
    """Once the pack is recharged past the latch, the pass is over."""
    c = make_controller("smart_matching")
    assert c._discharge_open(empty_battery(60)) is True
    data = empty_battery(60)
    data["socLimit"] = 0
    data["electricLevel"] = 20  # past minSoc + SOC_REARM_POINTS, so the latch clears
    assert c._discharge_open(data) is True
    assert c._passing is False
    assert c._pass_since is None


# ── _solar_watts ──────────────────────────────────────────────────────────

def test_solar_watts_reads_the_device_pv_input():
    assert _solar_watts({"solarInputPower": 500}) == 500.0
    assert _solar_watts({"solarInputPower": 0}) == 0.0
    assert _solar_watts({"solarInputPower": None}) == 0.0
    assert _solar_watts({}) == 0.0
    assert _solar_watts({"solarInputPower": "not a number"}) == 0.0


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
            C.OPT_MIN_DISCHARGE_POWER: 0,
            C.OPT_MIN_CHARGE_POWER: 0,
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
    c._trim_direction = None
    c._pending = 0.0
    c._hold = 0
    c._resting = False
    c._fast_write_at = None
    c._aside_logged = False
    c._commanded = 0
    c._idle_flag = False
    c._last_direction = "none"
    c._owns_limits = False
    c._below_since = None
    c._below_dir = None
    c._stopped = None
    c._stopped_mode = None
    c._start_since = None
    c._start_dir = None
    c._prev_grid = None
    c.start_check = None
    c.waiting_for = "none"
    c.virtual = False
    return c


def empty(soc_limit=2, solar=None):
    """A device at the lower SOC bound, optionally with PV on its own inputs."""
    data = {"smartMode": 1, "inputLimit": 0, "outputLimit": 0,
            "acMode": C.AC_MODE_DISCHARGE, "socLimit": soc_limit,
            "electricLevel": 5, "minSoc": 50}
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


def test_empty_with_pv_writes_the_discharge_limit(monkeypatch):
    c, feed = battery(monkeypatch)
    data = empty(solar=500)
    feed.grid, feed.own = 100.0, 0.0
    cycle(c, data)
    assert data["outputLimit"] > 0, "PV passes through: the output is opened"
    assert sent(c), "the discharge direction was written this cycle"


def test_empty_without_pv_writes_nothing(monkeypatch):
    c, feed = battery(monkeypatch)
    data = empty()
    feed.grid, feed.own = 100.0, 0.0
    cycle(c, data)
    assert data["outputLimit"] == 0, "an empty battery with no PV stays closed"
    assert sent(c) == [], "no discharge is ordered into an empty battery"
