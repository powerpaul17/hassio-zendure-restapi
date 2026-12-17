"""Builders shared by the tests."""

from __future__ import annotations

from collections import deque
from datetime import datetime, timezone
from typing import Any
from unittest.mock import AsyncMock, MagicMock

from custom_components.zendure_restapi import controller as C
from custom_components.zendure_restapi import coordinator as CO
from custom_components.zendure_restapi.measure import BatteryMeasure
from custom_components.zendure_restapi.port import LocalBatteryPort

T0 = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)


class RecordingPort(LocalBatteryPort):
    """A local port whose writes are recorded instead of sent to a device.

    Reading still goes through the real adapter, so a test that sets
    ``coordinator.data`` or ``coordinator.updated_at`` sees what the controller
    sees; only the two write methods are stand-ins.
    """

    def __init__(self, coordinator: Any) -> None:
        super().__init__(coordinator)
        self.write_property = AsyncMock()
        self.write_properties = AsyncMock()


def make_coordinator() -> CO.ZendureCoordinator:
    """A coordinator without Home Assistant: the restart and key bookkeeping only."""
    co = CO.ZendureCoordinator.__new__(CO.ZendureCoordinator)
    co.hass = MagicMock()
    co.restarts = deque(maxlen=CO.RESTART_HISTORY)
    co.restart_seq = 0
    co.message_id_resets = deque(maxlen=CO.RESTART_HISTORY)
    co._failing_since = None
    co._last_good_at = None
    co._last_good = {}
    co.title = "Test battery"
    co.device_id = "test"
    co.entry_id = "entry1"
    co.unknown_keys = set()
    co._reported_unknown = set()
    co._known_keys = set()
    co.first_seen = {}
    co._seen_store = None
    co._seen_all = {}
    co._seen_loaded = False
    co._new_keys = []
    co.updated_at = None
    co.fetch_started_at = None
    co.data = {}
    co.api = MagicMock()
    co.pack_count = 0
    co.device_type = "battery"
    return co


def make_controller(mode: str, coordinator: Any | None = None) -> C.ZendureController:
    """A controller with a stand-in device API that records every write."""
    c = C.ZendureController.__new__(C.ZendureController)
    c.port = RecordingPort(coordinator or MagicMock())
    # The tests still poke the coordinator directly (entry_id, device_id, data);
    # the port reads through to it, so both names see the same object.
    c.coordinator = c.port.source
    c._last_written = {}
    c._write_source = "mode"
    c.measure = BatteryMeasure()
    c._multi_write = True
    c.meter = None
    c.external = None
    c.settings = MagicMock()
    c.settings.get.side_effect = lambda key, default=None: mode if key == C.OPT_OPERATION_MODE else default
    c._owns_limits = False
    c._standby_sent = False
    c._last_direction = None
    # The grouped internal state, one object per small machine (see
    # controller_state.py). A controller built without __init__ has none.
    c.reverse_state = C.ReverseState()
    c.stop_state = C.StopState()
    c.start_clock = C.StartClock()
    c.trim_state = C.TrimState()
    c.rest_state = C.RestState()
    c.stale_state = C.StaleState()
    c.raise_state = C.RaiseState()
    c.follow_state = C.FollowState()
    c.pass_state = C.PassState()
    c.return_state = C.ReturnState()
    c.protect_state = C.ProtectState()
    c.bounds_state = C.BoundsState()
    c._seen_limits = {}
    c._foreign_writes = 0
    c._writer = "none"
    c._foreign_values = []
    c._foreign_times = deque()
    c.second_controller = False
    c._restart_seen = 0
    c._restart_mismatch = False
    c._restore = None
    c._restore_seen_at = None
    c._smart_checked_at = None
    c._prev_smart = None
    c._prev_snapshot = {}
    c._smart_off_at = None
    c.state = MagicMock()
    c._set_state = MagicMock()  # the status entity is not under test here
    return c


def sent(c: C.ZendureController) -> list[list[tuple[str, Any]]]:
    """Every request the controller sent, in order, as (key, value) lists."""
    out = [list(call.args[0].items()) for call in c.port.write_properties.await_args_list]
    out += [[call.args] for call in c.port.write_property.await_args_list]
    return out


def gate(
    start_discharge: int = 5,
    start_charge: int = -5,
    allow_discharge: bool = True,
    allow_charge: bool = True,
    mode_charge: bool = True,
    mode_discharge: bool = True,
) -> C.SmartGate:
    """A SmartGate for tests that call the start/clock methods directly.

    ``start_charge`` is negative (the export side of zero), matching what
    ``_smart_gate`` builds; the other arguments are the gate fields.
    """
    return C.SmartGate(
        allow_charge=allow_charge,
        allow_discharge=allow_discharge,
        start_discharge=start_discharge,
        start_charge=start_charge,
        mode_charge=mode_charge,
        mode_discharge=mode_discharge,
    )
