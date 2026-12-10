"""SOC protection and the battery's own bounds (split out of controller.py in v1.8.8).

Below its lower SOC limit a battery charges back, at once or waiting for a
cheap price or the sun; full and empty, as the device reports them, block a
direction. These are methods of ZendureController plus the module-level reads
of the device's SOC fields; nothing here holds state of its own.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

import logging
from typing import Any

from homeassistant.util import dt as dt_util

from .const import (
    DOMAIN,
    AC_MODE_CHARGE,
    REST_LIMITS,
    DEVICE_SELF_CHARGE_W,
    PV_PASS_DRAIN_HOLD_S,
    PV_PASS_DRAIN_W,
    PV_PASS_MIN_W,
    PV_PASS_SETTLE_S,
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
from .control_util import _as_int

# The controller's own logger, so log settings for it keep covering these lines.
_LOGGER = logging.getLogger(__package__ + ".controller")


# ── SOC bounds ───────────────────────────────────────────────────────────

SOC_LIMIT_UPPER = 1
SOC_LIMIT_LOWER = 2

SOC_BLOCKED = {
    "charge": "charging blocked: battery full (upper limit)",
    "discharge": "discharging blocked: battery empty (lower limit)",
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


def _refused(data: dict[str, Any], charging: bool) -> str:
    """Suffix for quick and manual: those modes keep their order at a bound,
    because the order is the operator's, but the status says it lands nowhere."""
    full, empty = _soc_bounds(data)
    if charging and full:
        return ", refused by device: battery full (upper limit)"
    if not charging and empty:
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
            # Explicit user intent; protection would fight the operator.
            self._stand_down()
            return False
        if mode == MODE_STANDBY:
            # Standby means hands off, and a protection that still writes would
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
        # power. Once charging it carries on to the margin.
        target = floor + SOC_REARM_POINTS
        # A start needs the battery SOC_PROTECT_START_POINTS under its floor
        # (v1.8.6): the point the device drops at rest after closing is no reason.
        if soc >= target or (not self._protecting and soc > floor - SOC_PROTECT_START_POINTS):
            self._stand_down()
            return False

        if not self._protecting:
            # With Price Control (v1.7.6) the start may wait for the
            # cheapest quarter; once charging it carries on to the margin.
            self.protect_note = self._protect_waits(data, soc, floor)
            if self.protect_note is not None:
                return False

        if await self._reverse_guard(data, "charge"):
            return True

        self._protecting = True
        self.protect_note = None
        limit = self._cap(data, charging=True)
        await self._write_direction(data, AC_MODE_CHARGE, limit)
        self._set_state(
            "protecting",
            f"SOC {soc:g}% under {target:g}% (floor {floor:g}% + {SOC_REARM_POINTS}), charging"
            + (f"; {self._protect_why}" if self._protect_why else ""),
            target=limit,
            direction="charge",
        )
        return True

    def _soc_protection(self) -> str:
        """off, direct or price_control (v1.7.6); a stored switch value reads as before."""
        return soc_protection_choice(self.settings.get(OPT_SOC_PROTECTION))

    def _stand_down(self) -> None:
        """SOC protection does not act: forget a run and a wait."""
        self._protecting = False
        self._protect_since = None
        self._protect_why = None
        self.protect_note = None

    def _protect_waits(self, data: dict[str, Any], soc: float, floor: float) -> str | None:
        """With Price Control: why the charge waits, or None to charge now (v1.7.6).

        The battery waits for the cheapest period of the Price Control price
        list within SOC_PROTECT_WINDOW_H of the moment it fell under its
        floor. One period is enough: from just under the floor to 5 points
        above it is a few minutes at full power. Meanwhile it charges from
        surplus as usual and the device keeps it from discharging. Direct,
        with the reason in the status, when there is no Price Control or no
        price list, when the window is over, or when the battery sits
        SOC_PROTECT_HARD_POINTS or more under its floor. Under the fixed tariff
        (v1.8.2) every quarter costs the same, so it waits for the sun instead:
        solar surplus by day, the grid at the end of the day or after the window.
        """
        self._protect_why = None
        if self._soc_protection() != SOC_PROTECT_PRICE:
            return None
        now = dt_util.utcnow()
        if self._protect_since is None:
            self._protect_since = now
        if soc <= floor - SOC_PROTECT_HARD_POINTS:
            self._protect_why = f"direct: {SOC_PROTECT_HARD_POINTS} points or more under the floor"
            return None
        deadline = self._protect_since + timedelta(hours=SOC_PROTECT_WINDOW_H)
        if now >= deadline:
            self._protect_why = f"direct: waited {SOC_PROTECT_WINDOW_H} h"
            return None
        windows = self._solar_windows()
        if windows is not None:
            # Fixed tariff (v1.8.2): every quarter costs the same; wait for the sun.
            wait = solar_wait(self._protect_since.timestamp(), now.timestamp(), windows,
                              SOC_PROTECT_WINDOW_H * 3600)
            if wait.charge_at is None:
                self._protect_why = wait.why
                return None
            at = wait.charge_label or dt_util.as_local(dt_util.utc_from_timestamp(wait.charge_at)).strftime("%H:%M")
            head = f"SOC {soc:g}% under the floor {floor:g}%"
            if wait.daylight_at:
                return f"{head}: waits for daylight at {wait.daylight_at}, from the grid at {at} at the latest"
            return f"{head}: charges from solar, from the grid at {at} at the latest"
        periods = [p for p in self._import_periods() if p[0] < deadline and p[1] > now]
        if not periods:
            self._protect_why = "direct: no prices from Price Control"
            return None
        # The cheapest, and of equal ones the first.
        best = min(periods, key=lambda p: (round(p[2], 5), p[0]))
        if best[0] <= now:
            self._protect_why = f"cheapest price within {SOC_PROTECT_WINDOW_H} h: {best[2]:g} per kWh"
            return None
        current = next((p for p in periods if p[0] <= now < p[1]), None)
        at = dt_util.as_local(best[0]).strftime("%H:%M")
        text = f"SOC {soc:g}% under the floor {floor:g}%: charges at {at}, {best[2]:g} per kWh"
        if current is not None:
            text += f" (now {current[2]:g})"
        return text

    def _solar_windows(self) -> tuple | None:
        """The day windows of this battery's Price Control under the fixed tariff (v1.8.2)."""
        entry = getattr(self.port, "config_entry", None)
        if entry is None:
            return None
        from .pricecontrol import solar_windows_for

        return solar_windows_for(self.port.hass, entry.entry_id)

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
        the pack for its whole duration. Past PV_PASS_SETTLE_S with the output
        open the cells are watched: two reports in a row drawing more than
        PV_PASS_DRAIN_W mean the device serves the limit from the pack after
        all, and the pass stands down for PV_PASS_DRAIN_HOLD_S.
        """
        _, empty = self._bounds(data)
        if not empty:
            self._end_pass()
            return True

        now = dt_util.utcnow()
        if self._pass_hold_until is not None and now < self._pass_hold_until:
            return False

        solar = _solar_watts(data)
        threshold = PV_PASS_STOP_W if self._passing else PV_PASS_MIN_W
        if solar < threshold:
            self._end_pass()
            return False

        if self._passing and self._pass_since is not None:
            settled = (now - self._pass_since).total_seconds() >= PV_PASS_SETTLE_S
            if settled:
                pack, _state = self._pack_power(data)
                draining = isinstance(pack, (int, float)) and pack > PV_PASS_DRAIN_W
                self._pass_drain = self._pass_drain + 1 if draining else 0
                if self._pass_drain >= 2:
                    # Two reports in a row: this device serves the limit from
                    # the pack after all. The output closes and the pass
                    # stands down for a while before it tries again.
                    self._end_pass()
                    self._pass_hold_until = now + timedelta(seconds=PV_PASS_DRAIN_HOLD_S)
                    return False

        self._passing = True
        self._pass_watts = solar
        if self._pass_since is None and self._output_open(data):
            # A pass can begin while the direction is already running (a load
            # kept the limit open); the settle window starts with the power,
            # not with the gate.
            self._pass_since = now
        return True

    def _pass_cap(self, data: dict[str, Any], cap: int) -> int:
        """The discharge ceiling while solar is passed, or ``cap``.

        The pack is never asked for the difference: a device asked for more
        than its panels carry serves the rest from the cells — panels and pack
        sit behind one converter and the device decides the mix. The limit is
        therefore the reported solar and nothing above it; the panels coming
        up raise it on the next cycle by themselves.
        """
        if not self._passing:
            return cap
        return int(min(cap, _solar_watts(data)))

    def _end_pass(self) -> None:
        """End a pass-through episode; a stand-down already set still holds."""
        self._passing = False
        self._pass_since = None
        self._pass_drain = 0
        self._pass_watts = 0.0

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
        threshold = PV_PASS_STOP_W if self._returning else PV_PASS_MIN_W
        if solar < threshold:
            self._end_return()
            return False

        self._returning = True
        self._return_watts = solar
        return True

    def _return_floor(self, data: dict[str, Any], cap: int) -> int:
        """The discharge floor while PV is exported, or zero.

        The output is never asked for less than the panels carry, or the
        device throttles the MPPTs down to the limit and clips the harvest. A
        floor, not a ceiling: the full pack still covers demand above the
        solar, and the panels coming up raise the limit on the next cycle by
        themselves.
        """
        if not self._returning:
            return 0
        return int(min(cap, _solar_watts(data)))

    def _end_return(self) -> None:
        """End an export episode."""
        self._returning = False
        self._return_watts = 0.0

    def _output_open(self, data: dict[str, Any]) -> bool:
        """Whether the discharge output carries a limit right now."""
        return (_as_int(data.get("outputLimit")) or 0) > 0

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
            self._empty_latch = True
        elif self._empty_latch and soc is not None and floor is not None and soc >= floor + SOC_REARM_POINTS:
            self._empty_latch = False
        if full:
            self._full_latch = True
        elif self._full_latch and soc is not None and ceiling is not None and soc <= ceiling - SOC_REARM_POINTS:
            self._full_latch = False
        full = full or self._full_latch
        empty = empty or self._empty_latch
        return full, empty

    def _blocked(self, direction: str) -> str:
        """Why a direction is closed, with where it opens again while held past the device."""
        text = SOC_BLOCKED[direction]
        data = self.port.snapshot or {}
        if direction == "discharge" and self._empty_latch:
            floor = _soc_percent(data, "minSoc", 0.1)
            if floor is not None:
                text += f", discharges again from {floor + SOC_REARM_POINTS:g} %"
        if direction == "charge" and self._full_latch:
            ceiling = _soc_percent(data, "socSet", 0.1)
            if ceiling is not None:
                text += f", charges again below {ceiling - SOC_REARM_POINTS:g} %"
        return text

    def _rest_limits(self, data: dict[str, Any], direction: str = "none") -> list[tuple[str, int]]:
        """Both limits to 0, except a small charge limit the device set itself
        at its lower bound (its own SOC protection): writing 0 against it every
        cycle only fights the device (v1.7.5). A limit of that size that this
        integration wrote itself is not the device's and goes to 0 (v1.8.7):
        a battery whose small charge was ended by its group would otherwise
        keep charging at its lower bound."""
        items = list(REST_LIMITS)
        if direction != "charge" and _soc_bounds(data)[1]:
            held = _as_int(data.get("inputLimit")) or 0
            ours = any(w[0] == held for w in self._last_written.get("inputLimit", ()))
            if 0 < held <= DEVICE_SELF_CHARGE_W and not ours:
                items = [("outputLimit", 0)]
        return items


@dataclass(frozen=True)
class SolarWait:
    """What SOC protection does under the fixed tariff (v1.8.2).

    `charge_at` None: charge from the grid now, `why` says why. Otherwise it
    waits until `charge_at` (epoch seconds): for daylight first when
    `daylight_at` is set, then for solar surplus; `charge_label` is the end of
    the day as HH:MM when that is the moment, None when the wait runs out first.
    """

    charge_at: float | None
    why: str | None = None
    daylight_at: str | None = None
    charge_label: str | None = None


def solar_wait(since: float, now: float, windows: tuple | list, window_s: float) -> SolarWait:
    """Under the fixed tariff every quarter costs the same: wait for the sun.

    From the moment the battery fell under its floor (`since`) it charges from
    solar surplus during the window of the day, and from the grid at the end
    of that window, or once `window_s` has passed if that comes first. Under
    the floor at night, it first waits for the window to open, if that is
    within `window_s`. Windows are (start, end, start HH:MM, end HH:MM).
    """
    later = [w for w in windows if w[1] > since]
    if not later:
        return SolarWait(None, "direct: no daylight")
    start, end, start_label, end_label = later[0]
    deadline = since + window_s
    hours = int(window_s // 3600)
    if start > deadline:
        return SolarWait(None, f"direct: no daylight within {hours} h")
    charge_at = min(end, deadline)
    if now >= charge_at:
        return SolarWait(None, "direct: no solar surplus by the end of the day" if end <= deadline
                         else f"direct: waited {hours} h")
    return SolarWait(
        charge_at,
        daylight_at=start_label if now < start else None,
        charge_label=end_label if end <= deadline else None,
    )
