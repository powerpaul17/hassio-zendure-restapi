"""PV pass-through at the lower SOC bound: charging first, hysteresis, ceiling.

At the device's lower SOC bound the AC output closes, and with it the only path
a battery's own DC PV has to the house. The controller keeps the discharge
direction open instead and holds the limit at what the panels report. These
tests pin the four properties that keep that from becoming a flapping output:
the charge to the lower limit before anything is passed, the start/stop
hysteresis, the ceiling at the reported solar, and that the pass stays open
however the pack answers — the device enforces its own lower bound, so a pack
draw is not a reason to stand the pass down.
"""

from __future__ import annotations

import asyncio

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
    assert c.pass_state.active is False


def test_solar_above_the_start_threshold_opens_the_pass():
    c = make_controller("smart_matching")
    assert c._discharge_open(empty_battery(60)) is True
    assert c.pass_state.active is True


def test_pass_starts_only_above_the_start_threshold():
    c = make_controller("smart_matching")
    assert c._discharge_open(empty_battery(K.PV_PASS_MIN_W - 1)) is False
    assert c.pass_state.active is False


def test_running_pass_survives_below_the_start_threshold():
    """Hysteresis: 30 W is too little to start a pass, but plenty to keep one."""
    c = make_controller("smart_matching")
    assert c._discharge_open(empty_battery(60)) is True
    assert c._discharge_open(empty_battery(30)) is True
    assert c.pass_state.active is True


def test_running_pass_ends_below_the_stop_threshold():
    c = make_controller("smart_matching")
    assert c._discharge_open(empty_battery(60)) is True
    assert c._discharge_open(empty_battery(K.PV_PASS_STOP_W - 1)) is False
    assert c.pass_state.active is False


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
    assert c.pass_state.active is False


def test_a_pack_draw_does_not_stop_the_pass():
    """The device enforces its own lower bound; a pack draw is no reason to close."""
    c = controller_with_pack()
    data = empty_battery(60, pack=500)
    for _ in range(10):
        assert c._discharge_open(data) is True
    assert c.pass_state.active is True
    assert c.pass_state.watts == 60.0


def test_the_converter_draw_keeps_the_pass_open():
    """The 19-24 W pack draw seen in the field is the converter, not a drain."""
    c = controller_with_pack()
    for solar, pack in ((66, 19), (66, 24), (115, 24), (63, 69)):
        data = empty_battery(solar, pack)
        assert c._discharge_open(data) is True
        assert c.pass_state.active is True


def test_leaving_the_bound_clears_the_episode():
    """Once the pack is recharged past the latch, the pass is over."""
    c = make_controller("smart_matching")
    assert c._discharge_open(empty_battery(60)) is True
    data = empty_battery(60)
    data["socLimit"] = 0
    data["electricLevel"] = 20  # past minSoc + SOC_REARM_POINTS, so the latch clears
    assert c._discharge_open(data) is True
    assert c.pass_state.active is False


# ── charged to the lower limit before anything is passed ─────────────────

def test_no_pass_below_the_lower_limit():
    """The pack under its limit refills from the panels; the house waits."""
    c = make_controller("smart_matching")
    data = empty_battery(200)
    data["electricLevel"] = 9  # minSoc is 10 %, so this is under it
    assert c._discharge_open(data) is False
    assert c.pass_state.active is False


def test_the_pass_opens_once_the_lower_limit_is_reached():
    """At the limit itself the panels go to the house, as before."""
    c = make_controller("smart_matching")
    data = empty_battery(200)
    data["electricLevel"] = 10  # exactly minSoc
    assert c._discharge_open(data) is True
    assert c.pass_state.active is True


def test_a_pass_closes_when_the_pack_sinks_under_the_limit():
    """A running pass does not keep the house fed from a sinking pack."""
    c = make_controller("smart_matching")
    assert c._discharge_open(empty_battery(200)) is True
    data = empty_battery(200)
    data["electricLevel"] = 9
    assert c._discharge_open(data) is False
    assert c.pass_state.active is False


def test_no_pass_below_the_lower_limit_without_the_device_flag():
    """The floor holds on its own when the device has not flagged empty."""
    c = make_controller("smart_matching")
    data = empty_battery(200)
    data["socLimit"] = 0
    data["electricLevel"] = 9
    assert data["electricLevel"] < data["minSoc"] / 10
    assert c._discharge_open(data) is False
    assert c.pass_state.active is False


def test_an_unreadable_soc_leaves_the_pass_alone():
    """A bound that is not reported is no bound, as everywhere else."""
    c = make_controller("smart_matching")
    for missing in ("electricLevel", "minSoc"):
        data = empty_battery(200)
        del data[missing]
        assert c._discharge_open(data) is True
        assert c.pass_state.active is True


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


def test_below_the_lower_limit_no_discharge_is_written(monkeypatch):
    """Under the limit the panels charge the pack, and nothing passes through."""
    c, feed = battery(monkeypatch)
    data = empty(solar=500)
    data["electricLevel"] = 4  # minSoc is 5 %, so this is under it
    feed.grid, feed.own = 100.0, 0.0
    cycle(c, data)
    assert data["outputLimit"] == 0, "the discharge stays closed until the limit"
    assert sent(c) == [], "no discharge is ordered into a pack under its limit"


def test_charge_only_still_refreshes_the_pass_episode(monkeypatch):
    """A mode that rules discharge out must not freeze an episode stale."""
    c, _ = battery(monkeypatch)
    assert c._discharge_open(empty_battery(60)) is True
    data = empty_battery(200)
    c._smart_gate(data, C.MODE_SMART_CHARGE)
    assert c.pass_state.watts == 200.0, "the shown wattage follows the panels"
    assert c._smart_gate(data, C.MODE_SMART_CHARGE).allow_discharge is False

    data["socLimit"] = 0
    data["electricLevel"] = 20
    c._smart_gate(data, C.MODE_SMART_CHARGE)
    assert c.pass_state.active is False, "leaving the bound ends the episode"


def test_a_manual_cycle_does_not_keep_a_stale_pass(monkeypatch):
    """The mode loop refreshes the boundary even in modes that ignore it."""
    c, _ = battery(monkeypatch, **{C.OPT_OPERATION_MODE: C.MODE_MANUAL, C.OPT_MANUAL_POWER: 0})
    assert c._discharge_open(empty_battery(60)) is True
    data = empty_battery(200)
    data.update({"socLimit": 0, "electricLevel": 20, "inputLimit": 0, "outputLimit": 0,
                 "smartMode": 1, "acMode": C.AC_MODE_CHARGE})
    c.coordinator.data = data
    c.coordinator.restart_seq = 0
    c.coordinator.updated_at = C.dt_util.utcnow()
    asyncio.run(c._run())
    assert c.pass_state.active is False
