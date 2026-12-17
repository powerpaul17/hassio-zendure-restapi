"""Golden snapshots of the controller's observable output.

The existing tests assert the *writes* and the *state* the controller produces;
these pin the *strings* it reports — the status and reason a dashboard shows —
so a refactor that renames or reorders the internal state cannot silently
change what the operator reads. They run against the same stand-in controller
as the rest of the suite, with ``_set_state`` replaced by a recorder, and assert
the exact arguments rather than substrings.
"""

from __future__ import annotations

import asyncio

from custom_components.zendure_restapi import controller as C

from .helpers import make_controller


def run(coro):
    return asyncio.run(coro)


def _recorded(c):
    """The status and reason of the last ``_set_state``, from the recorder."""
    args = c._set_state.call_args.args
    return {"status": args[0], "reason": args[1]}


def test_starting_reports_the_grid_and_battery_watts(monkeypatch):
    c = make_controller(C.MODE_SMART_MATCHING)
    monkeypatch.setattr(c, "_hold_cycles", lambda: 0)
    c._last_direction = None

    c._book_step(C.Direction.DISCHARGE, target=800, own=-50, grid=750, starting=True)

    assert _recorded(c) == {
        "status": "starting",
        "reason": "grid 750 W, battery -50 W, factor 0.75",
    }


def test_settle_reports_the_held_limit_and_threshold(monkeypatch):
    c = make_controller(C.MODE_SMART_MATCHING)
    monkeypatch.setattr(c, "_mode_threshold", lambda: 10)
    c.raise_state.since = None

    assert run(c._settle_or_report(C.Direction.CHARGE, 100, 105, False, False)) is True
    assert _recorded(c) == {
        "status": "tracking",
        "reason": "charge at 100 W, within 10 W",
    }


def test_manual_reports_the_setpoint(monkeypatch):
    c = make_controller(C.MODE_MANUAL)
    c.settings.get_int = lambda key: 1200
    monkeypatch.setattr(c, "_reverse_guard", lambda *a: asyncio.sleep(0) or False)
    monkeypatch.setattr(c, "_cap", lambda data, d: 3000)

    run(c._apply_manual({}))

    assert _recorded(c) == {
        "status": "manual",
        "reason": "setpoint 1200 W",
    }


def test_quick_reports_the_direction_at_maximum(monkeypatch):
    c = make_controller(C.MODE_QUICK_CHARGE)
    monkeypatch.setattr(c, "_reverse_guard", lambda *a: asyncio.sleep(0) or False)
    monkeypatch.setattr(c, "_cap", lambda data, d: 3000)
    monkeypatch.setattr(c, "_return_open", lambda data: False)

    run(c._apply_quick({}, C.Direction.CHARGE))

    assert _recorded(c) == {
        "status": "quick",
        "reason": "charging at maximum",
    }
