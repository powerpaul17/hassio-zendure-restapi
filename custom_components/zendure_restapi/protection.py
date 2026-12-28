"""SOC protection and the battery's own bounds (split out of controller.py in v1.8.8).

Below its lower SOC limit a battery charges back, at once or waiting for a
cheap price; full and empty, as the device reports them, block a
direction. These are methods of ZendureController plus the module-level reads
of the device's SOC fields; nothing here holds state of its own.
"""

from __future__ import annotations

from datetime import datetime, timedelta

import logging
from typing import Any

from homeassistant.util import dt as dt_util

from .const import (
    DOMAIN,
    AC_MODE_CHARGE,
    REST_LIMITS,
    DEVICE_SELF_CHARGE_W,
    PV_PASS_MIN_W,
    PV_PASS_STOP_W,
    SOC_REARM_POINTS,
    SOC_PROTECT_HARD_POINTS,
    SOC_PROTECT_START_POINTS,
    SOC_PROTECT_PRICE,
    SOC_PROTECT_WINDOW_H,
    MODE_MANUAL,
    MODE_QUICK_DISCHARGE,
    MODE_STANDBY,
    OPT_SOC_PROTECTION,
    SOC_PROTECT_OFF,
    soc_protection_choice,
)
from .control_util import Direction, _as_int

# The controller's own logger, so log settings for it keep covering these lines.
_LOGGER = logging.getLogger(__package__ + ".controller")


# ── SOC bounds ───────────────────────────────────────────────────────────

SOC_LIMIT_UPPER = 1
SOC_LIMIT_LOWER = 2

SOC_BLOCKED = {
    Direction.CHARGE: "charging blocked: battery full (upper limit)",
    Direction.DISCHARGE: "discharging blocked: battery empty (lower limit)",
}


def _soc_bounds(data: dict[str, Any]) -> tuple[bool, bool]:
    """(full, empty) from the device's socLimit. Missing or unreadable is
    neither: a bound is only respected when the device reports one."""
    try:
        flag = int(data.get("socLimit"))
    except (TypeError, ValueError):
        return False, False
    return flag == SOC_LIMIT_UPPER, flag == SOC_LIMIT_LOWER


def _solar_watts(data: dict[str, Any]) -> float:
    """The PV power the device reports on its own DC inputs, in watts.

    A device without panels reports no ``solarInputPower``; a missing or
    unreadable value reads as zero, which is what an AC-coupled model (whose
    panels sit behind an external inverter) also reports. While the output is
    closed the PV still feeds the battery, so this reads the generation even at
    the lower SOC bound, where it is what lets the pass-through open.
    """
    try:
        return max(0.0, float(data.get("solarInputPower") or 0))
    except (TypeError, ValueError):
        return 0.0


def _soc_percent(data: dict[str, Any], key: str, scale: float) -> float | None:
    """A state of charge in percent: electricLevel as is, minSoc and socSet in tenths."""
    try:
        return float(data.get(key)) * scale
    except (TypeError, ValueError):
        return None


def _refused(data: dict[str, Any], direction: Direction) -> str:
    """Suffix for quick and manual: those modes keep their order at a bound,
    because the order is the operator's, but the status says it lands nowhere."""
    full, empty = _soc_bounds(data)
    if direction is Direction.CHARGE and full:
        return ", refused by device: battery full (upper limit)"
    if direction is Direction.DISCHARGE and empty:
        return ", refused by device: battery empty (lower limit)"
    return ""


class ProtectionMixin:
    """SOC protection, waiting for price or sun, and the bounds a direction stops at."""

    # ── Safety ───────────────────────────────────────────────────────────

    async def _handle_soc_protection(self, data: dict[str, Any], mode: str) -> bool:
        """Charge from under the lower SOC bound to that bound + SOC_REARM_POINTS. Returns True when it acted."""
        if self._soc_protection() == SOC_PROTECT_OFF:
            self._stand_down()
            return False
        if mode in (MODE_QUICK_DISCHARGE, MODE_MANUAL):
            # Explicit user intent; protection would counteract the operator.
            self._stand_down()
            return False
        if mode == MODE_STANDBY:
            # Standby means passive, and a protection that still writes would
            # make that a lie. The device guards its own floor regardless.
            self._stand_down()
            return False

        soc = _soc_percent(data, "electricLevel", 1.0)
        floor = _soc_percent(data, "minSoc", 0.1)  # minSoc is stored in tenths
        if soc is None or floor is None:
            self._stand_down()
            return False
        # Charge from under the floor to the floor + SOC_REARM_POINTS (v1.7.5):
        # stopping at the floor itself left the battery on the edge, where it
        # swings across it. The planner does the same with a quarter at full
        # power. Once charging it continues to the margin.
        target = floor + SOC_REARM_POINTS
        # A start needs the battery SOC_PROTECT_START_POINTS under its floor
        # (v1.8.6): the point the device drops at rest after closing is no reason.
        if soc >= target or (not self.protect_state.protecting and soc > floor - SOC_PROTECT_START_POINTS):
            self._stand_down()
            return False

        if not self.protect_state.protecting:
            # With Price Control (v1.7.6) the start may wait for the
            # cheapest quarter; once charging it continues to the margin.
            self.protect_state.note = self._protect_waits(data, soc, floor)
            if self.protect_state.note is not None:
                return False

        if await self._reverse_guard(data, Direction.CHARGE):
            return True

        self.protect_state.protecting = True
        self.protect_state.note = None
        limit = self._cap(data, Direction.CHARGE)
        await self._write_direction(data, AC_MODE_CHARGE, limit)
        self._set_state(
            "protecting",
            f"SOC {soc:g}% under {target:g}% (floor {floor:g}% + {SOC_REARM_POINTS}), charging"
            + (f"; {self.protect_state.why}" if self.protect_state.why else ""),
            target=limit,
            direction=Direction.CHARGE,
        )
        return True

    def _soc_protection(self) -> str:
        """off, direct or price_control (v1.7.6); a stored switch value reads as before."""
        return soc_protection_choice(self.settings.get(OPT_SOC_PROTECTION))

    def _stand_down(self) -> None:
        """SOC protection does not act: forget a run and a wait."""
        self.protect_state.protecting = False
        self.protect_state.since = None
        self.protect_state.why = None
        self.protect_state.note = None

    def _protect_waits(self, data: dict[str, Any], soc: float, floor: float) -> str | None:
        """With Price Control: why the charge waits, or None to charge now (v1.7.6).

        The battery waits for the cheapest period of the Price Control price
        list within SOC_PROTECT_WINDOW_H of the moment it fell under its
        floor. One period is enough: from just under the floor to 5 points
        above it is a few minutes at full power. Meanwhile it charges from
        surplus as usual and the device keeps it from discharging. Direct,
        with the reason in the status, when there is no Price Control or no
        price list, when the window is over, or when the battery sits
        SOC_PROTECT_HARD_POINTS or more under its floor.
        """
        self.protect_state.why = None
        if self._soc_protection() != SOC_PROTECT_PRICE:
            return None
        now = dt_util.utcnow()
        if self.protect_state.since is None:
            self.protect_state.since = now
        if soc <= floor - SOC_PROTECT_HARD_POINTS:
            self.protect_state.why = f"direct: {SOC_PROTECT_HARD_POINTS} points or more under the floor"
            return None
        deadline = self.protect_state.since + timedelta(hours=SOC_PROTECT_WINDOW_H)
        if now >= deadline:
            self.protect_state.why = f"direct: waited {SOC_PROTECT_WINDOW_H} h"
            return None
        periods = [p for p in self._import_periods() if p[0] < deadline and p[1] > now]
        if not periods:
            self.protect_state.why = "direct: no prices from Price Control"
            return None
        # The cheapest, and of equal ones the first.
        best = min(periods, key=lambda p: (round(p[2], 5), p[0]))
        if best[0] <= now:
            self.protect_state.why = f"cheapest price within {SOC_PROTECT_WINDOW_H} h: {best[2]:g} per kWh"
            return None
        current = next((p for p in periods if p[0] <= now < p[1]), None)
        at = dt_util.as_local(best[0]).strftime("%H:%M")
        text = f"SOC {soc:g}% under the floor {floor:g}%: charges at {at}, {best[2]:g} per kWh"
        if current is not None:
            text += f" (now {current[2]:g})"
        return text

    def _import_periods(self) -> list[tuple[datetime, datetime, float]]:
        """(start, end, import price) ahead, from the Price Control entry of this battery."""
        entry = getattr(self.port, "config_entry", None)
        if entry is None:
            return []
        for item in self.port.hass.data.get(DOMAIN, {}).values():
            if getattr(item, "battery_entry_id", None) == entry.entry_id and hasattr(item, "import_periods"):
                try:
                    return list(item.import_periods())
                except Exception:  # noqa: BLE001 - a price list must not stop protection
                    _LOGGER.debug("No import periods from price control", exc_info=True)
                    return []
        return []

    def _discharge_open(self, data: dict[str, Any]) -> bool:
        """Whether the discharge direction may open, PV pass-through included.

        At the lower SOC bound the device closes discharging, and with it the
        AC output that carries a device's own PV to the house. Since the BMS
        still refuses to draw from the cells, the bound is not protecting the
        battery there — it only blocks the PV. So with PV on its own inputs the
        discharge direction stays open, letting the PV pass through while the
        empty battery stays put. A device without panels reports no
        ``solarInputPower``, so nothing changes for the AC-coupled models.

        The gate is hysteretic (v1.10.1): a pass starts at PV_PASS_MIN_W but a
        running one is only given up below PV_PASS_STOP_W. On a single
        threshold a solar reading hovering at it cleared the output on every
        dip, and each clear cost the start gate and sent the panels back to
        the pack for its whole duration.

        The pack charges to its lower limit first (v1.11.0): below the limit the
        pass stays closed, so the whole harvest goes into the cells instead of
        the house, and it opens once the pack has reached the limit. Nothing
        else may close it. The device enforces its own lower bound: even if it
        is asked for more than the panels carry it refuses to draw from the
        cells, so the pack is never drained by the pass. The limit is capped at
        the reported solar in `_pass_cap`, and the converter's own consumption
        is not a reason to stand the pass down.
        """
        # Charged to the lower limit before anything is passed through: below
        # it the discharge stays closed and the panels refill the pack. An
        # unreadable value leaves the pass as it was, since a battery whose
        # bound is not reported is treated as having none (_soc_bounds). This
        # check comes before the empty flag: the device may not flag its
        # bound (or the latch may be gone after a restart) while the pack is
        # already below minSoc, and that must still hold the discharge closed.
        _, empty = self._bounds(data)
        soc = _soc_percent(data, "electricLevel", 1.0)
        floor = _soc_percent(data, "minSoc", 0.1)
        if soc is not None and floor is not None and soc < floor:
            self._end_pass()
            return False

        if not empty:
            self._end_pass()
            return True

        solar = _solar_watts(data)
        threshold = PV_PASS_STOP_W if self.pass_state.active else PV_PASS_MIN_W
        if solar < threshold:
            self._end_pass()
            return False

        self.pass_state.active = True
        self.pass_state.watts = solar

        return True

    def _pass_cap(self, data: dict[str, Any], cap: int) -> int:
        """The discharge ceiling while solar is passed, or ``cap``.

        The pack is never asked for the difference: a device asked for more
        than its panels carry serves the rest from the cells — panels and pack
        sit behind one converter and the device decides the mix. The limit is
        therefore the reported solar and nothing above it; the panels coming
        up raise it on the next cycle by themselves.
        """
        if not self.pass_state.active:
            return cap
        return int(min(cap, _solar_watts(data)))

    def _end_pass(self) -> None:
        """End a pass-through episode."""
        self.pass_state.active = False
        self.pass_state.watts = 0.0

    def _passing_reason(self) -> str:
        """The sentence the status appends while the lower-bound pass-through runs.

        Matches the wording of the pre-split controller: how much of the reported
        solar actually reaches the house, plus the grid import it still leaves and
        where discharging opens again.
        """
        solar = self.pass_state.watts
        delivered = self.state.battery_power
        passed = min(solar, max(0.0, delivered)) if isinstance(delivered, (int, float)) else solar
        text = f"passing {passed:g} W of {solar:g} W solar to the house"
        grid = self.state.meter_power
        if grid is not None and grid > 0:
            text += f", {grid:.0f} W from the grid"
        data = self.port.snapshot or {}
        floor = _soc_percent(data, "minSoc", 0.1)
        if floor is not None:
            text += f", discharges again from {floor + SOC_REARM_POINTS:g} %"
        return text

    def _returning_reason(self) -> str:
        """The sentence the status appends while the upper-bound PV export runs.

        Matches _passing_reason: how much of the reported solar actually reaches
        the grid, the house taking the rest first.
        """
        solar = self.return_state.watts
        export = self.state.meter_power
        exported = max(0.0, -(export)) if isinstance(export, (int, float)) else solar
        return f"exporting {exported:g} W of {solar:g} W solar to the grid"

    # ── PV export at the upper SOC bound ──────────────────────────────────

    def _grid_return_allowed(self, data: dict[str, Any]) -> bool:
        """Whether the device may feed PV back to the grid right now.

        ``gridReverse`` 1 allows export, 2 forbids it and 0 is off. Only the
        permissive value counts: reading 2 as ``auto`` would treat a device
        that is actually blocking export as returning.
        """
        try:
            return int(data.get("gridReverse")) == 1
        except (TypeError, ValueError):
            return False

    def _return_open(self, data: dict[str, Any]) -> bool:
        """Whether the discharge direction may stay open to export PV, at the
        upper SOC bound.

        At the upper bound the device closes charging, and a full battery with
        no grid return has nowhere to put the surplus: the device throttles its
        MPPTs down to the output limit, clipping the harvest. With PV on its
        own inputs and grid return allowed, the discharge direction stays open
        and the limit is held at the reported solar, so the surplus exports
        instead. A device without panels reports no ``solarInputPower``, so
        nothing changes for the AC-coupled models.

        The gate is hysteretic like the lower-bound pass: it opens at
        PV_PASS_MIN_W and a running one only closes below PV_PASS_STOP_W. No
        drain detection is needed here: the pack is full and the export is the
        goal, not a sign the cells are being drawn.
        """
        full, _ = self._bounds(data)
        if not full or not self._grid_return_allowed(data):
            self._end_return()
            return False

        solar = _solar_watts(data)
        threshold = PV_PASS_STOP_W if self.return_state.active else PV_PASS_MIN_W
        if solar < threshold:
            self._end_return()
            return False

        self.return_state.active = True
        self.return_state.watts = solar
        return True

    def _return_floor(self, data: dict[str, Any], cap: int) -> int:
        """The discharge floor while PV is exported, or zero.

        The output is never asked for less than the panels carry, or the
        device throttles the MPPTs down to the limit and clips the harvest. A
        floor, not a ceiling: the full pack still covers demand above the
        solar, and the panels coming up raise the limit on the next cycle by
        themselves.
        """
        if not self.return_state.active:
            return 0
        return int(min(cap, _solar_watts(data)))

    def _end_return(self) -> None:
        """End an export episode."""
        self.return_state.active = False
        self.return_state.watts = 0.0

    def _bounds(self, data: dict[str, Any]) -> tuple[bool, bool]:
        """(full, empty) as this battery must respect them."""
        full, empty = _soc_bounds(data)
        # Kept past the device's own flag (v1.7.5): empty until minSoc +
        # SOC_REARM_POINTS, full until socSet − SOC_REARM_POINTS. The device
        # reopens a direction one point away from its bound, and the battery
        # then swings across it every few seconds.
        soc = _soc_percent(data, "electricLevel", 1.0)
        floor = _soc_percent(data, "minSoc", 0.1)
        ceiling = _soc_percent(data, "socSet", 0.1)
        if empty:
            self.bounds_state.empty_latch = True
        elif self.bounds_state.empty_latch and soc is not None and floor is not None and soc >= floor + SOC_REARM_POINTS:
            self.bounds_state.empty_latch = False
        if full:
            self.bounds_state.full_latch = True
        elif self.bounds_state.full_latch and soc is not None and ceiling is not None and soc <= ceiling - SOC_REARM_POINTS:
            self.bounds_state.full_latch = False
        full = full or self.bounds_state.full_latch
        empty = empty or self.bounds_state.empty_latch
        return full, empty

    def _blocked(self, direction: Direction) -> str:
        """Why a direction is closed, with where it opens again while held past the device."""
        text = SOC_BLOCKED[direction]
        data = self.port.snapshot or {}
        if direction == Direction.DISCHARGE and self.bounds_state.empty_latch:
            floor = _soc_percent(data, "minSoc", 0.1)
            if floor is not None:
                text += f", discharges again from {floor + SOC_REARM_POINTS:g} %"
        if direction == Direction.CHARGE and self.bounds_state.full_latch:
            ceiling = _soc_percent(data, "socSet", 0.1)
            if ceiling is not None:
                text += f", charges again below {ceiling - SOC_REARM_POINTS:g} %"
        return text

    def _rest_limits(self, data: dict[str, Any], direction: Direction | None = None) -> list[tuple[str, int]]:
        """Both limits to 0, except a small charge limit the device set itself
        at its lower bound (its own SOC protection): writing 0 against it every
        cycle only counteracts the device (v1.7.5). A limit of that size that this
        integration wrote itself is not the device's and goes to 0 (v1.8.7):
        a battery whose small charge was ended by its group would otherwise
        keep charging at its lower bound."""
        items = list(REST_LIMITS)
        if direction != Direction.CHARGE and _soc_bounds(data)[1]:
            held = _as_int(data.get("inputLimit")) or 0
            ours = any(w[0] == held for w in self._last_written.get("inputLimit", ()))
            if 0 < held <= DEVICE_SELF_CHARGE_W and not ours:
                items = [("outputLimit", 0)]
        return items
