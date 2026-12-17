"""The controller invariants, pinned as tests.

These are the six load-bearing rules from ``docs/controller_architecture.md``.
Some behaviour was already covered inside feature tests; these name each rule
once, so a refactor that breaks one fails here by name rather than somewhere
vague. Three of them — one battery steers, the dead-meter stop, and the
protection-before-mode order — had no test at all.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta
from unittest.mock import MagicMock

from custom_components.zendure_restapi import controller as C

from .helpers import make_controller, make_coordinator, sent


def run(coro):
    return asyncio.run(coro)


# ── SOC protection outranks every mode ──────────────────────────────────────

def test_soc_protection_outranks_a_smart_mode(monkeypatch):
    """A pack below its floor charges whatever the strategy would prefer."""
    c = make_controller(C.MODE_SMART_MATCHING, make_coordinator())
    c.coordinator.data = {"electricLevel": 3, "minSoc": 100, "smartMode": 1}

    smart_ran: list[str] = []

    async def protection(data, mode):
        return True

    async def smart(data, mode):
        smart_ran.append(mode)

    monkeypatch.setattr(c, "_handle_soc_protection", protection)
    monkeypatch.setattr(c, "_apply_smart", smart)

    run(c._run())

    assert smart_ran == [], "the smart strategy must not run under SOC protection"


# ── One battery steers on the grid ───────────────────────────────────────────

def _two_smart_controllers():
    hass = MagicMock()
    hass.data = {}
    first_coord = make_coordinator()
    first_coord.hass = hass
    second_coord = make_coordinator()
    second_coord.hass = hass
    first = make_controller(C.MODE_SMART_MATCHING, first_coord)
    second = make_controller(C.MODE_SMART_MATCHING, second_coord)
    for controller in (first, second):
        controller._unloaded = False
        controller._aside_logged = False
    return first, second


def test_the_first_smart_controller_takes_the_grid_and_the_second_stands_aside():
    first, second = _two_smart_controllers()

    assert first._claim_grid() is None, "the first smart controller takes the grid"
    assert second._claim_grid() is first, "the second is told who holds it"

    run(second._stand_aside({}, first))

    keys = {key for request in sent(second) for key, _ in request}
    assert {"inputLimit", "outputLimit"} <= keys, "the standing-aside battery is stopped"
    assert second._last_direction is None
    assert second._set_state.call_args.kwargs.get("blocked") is True


def test_the_claim_lapses_when_the_owner_leaves_the_smart_modes():
    first, second = _two_smart_controllers()
    first._claim_grid()

    first.settings.get.side_effect = lambda key, default=None: (
        C.MODE_STANDBY if key == C.OPT_OPERATION_MODE else default
    )

    assert second._claim_grid() is None, "a stale claim does not block the next controller"


# ── Standby writes once, then is passive ─────────────────────────────────────

def test_standby_writes_once_then_is_passive():
    c = make_controller(C.MODE_STANDBY, make_coordinator())

    before = len(sent(c))
    run(c._apply_standby({}))
    after_first = len(sent(c))
    assert after_first > before, "the stop is sent on entry"

    run(c._apply_standby({}))
    assert len(sent(c)) == after_first, "and nothing at all afterwards"


# ── Rest hands the flash-write flag back once ────────────────────────────────

def test_rest_hands_the_flag_back_once():
    c = make_controller(C.MODE_SMART_MATCHING, make_coordinator())
    c._last_direction = None
    data = {"inputLimit": 0, "outputLimit": 0, "smartMode": 1}
    c.rest_state.since = C.dt_util.utcnow() - timedelta(seconds=C.CONTROL_REST_MIN_SECONDS + 1)

    run(c._rest_step(data))

    pairs = {kv for request in sent(c) for kv in request}
    assert ("smartMode", 0) in pairs, "the flag is handed back"
    assert c.rest_state.resting is True

    before = len(sent(c))
    run(c._rest_step(data))
    assert len(sent(c)) == before, "and it is not held down"


# ── The trim loop never reverses ─────────────────────────────────────────────

def test_the_trim_loop_only_writes_the_running_direction(monkeypatch):
    c = make_controller(C.MODE_SMART_MATCHING, make_coordinator())
    c._busy = False
    c._source_used = "zendure"
    c._last_direction = C.Direction.DISCHARGE
    c.trim_state.direction = C.Direction.DISCHARGE
    c.trim_state.source = "zendure"
    c.coordinator.data = {"outputLimit": 500, "inputLimit": 0, "smartMode": 1,
                          "acMode": C.AC_MODE_DISCHARGE}
    c.coordinator.updated_at = C.dt_util.utcnow()
    c.settings.get_int = lambda key: 0
    monkeypatch.setattr(c, "_meter_power", lambda: -2000.0)
    monkeypatch.setattr(c, "_meter_reading", lambda: (-2000.0, "zendure"))
    monkeypatch.setattr(c, "_trim_target", lambda data, d, grid, current: (60, 0))

    written: list[str] = []

    async def spy_write(key, value, data, force=False):
        written.append(key)

    monkeypatch.setattr(c, "_write", spy_write)

    run(c.async_trim())

    assert written == ["outputLimit"], "trim touches only the running direction's limit"
    assert c._last_direction == C.Direction.DISCHARGE, "and never the remembered direction"


# ── A dead meter stops the battery ───────────────────────────────────────────

def test_a_dead_meter_stops_the_battery():
    c = make_controller(C.MODE_SMART_MATCHING, make_coordinator())
    data = {"inputLimit": 800, "outputLimit": 500, "smartMode": 1}

    run(c._fail_safe(dict(data), "no valid meter reading"))

    pairs = {kv for request in sent(c) for kv in request}
    assert ("inputLimit", 0) in pairs and ("outputLimit", 0) in pairs, "both limits go to zero"
    assert c._last_direction is None
    assert c.trim_state.direction is None
    assert c.trim_state.pending == 0.0
    assert c._set_state.call_args.args == ("blocked", "no valid meter reading")
    assert c._set_state.call_args.kwargs.get("blocked") is True
