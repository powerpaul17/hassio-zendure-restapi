"""Low demand: stopping, starting and raising (split out of controller.py in v1.8.8).

A direction stops when the demand stays under its stop threshold for Stop
after; it starts again once a demand has lasted Start after, above a start
threshold with a gap; a running limit is raised only after Raise after. The
peaks skipped and followed are counted here. These are methods of
ZendureController; nothing here holds state of its own.
"""

from __future__ import annotations

from datetime import timedelta

import logging
from typing import TYPE_CHECKING, Any

from homeassistant.util import dt as dt_util

if TYPE_CHECKING:
    from .controller import SmartGate

from .const import (
    FOLLOWED_PEAK_S,
    REST_LIMITS,
    OPT_RAISE_AFTER,
    RAISE_MARGIN_SHARE,
    RAISE_MARGIN_W,
    RISE_MIN_W,
    SOFT_START_S,
    START_GAP_MIN_W,
    START_GAP_SHARE,
    CONTROL_MIN_STEP,
    OPT_DISCHARGE_BUFFER,
    OPT_MODE_THRESHOLD,
    OPT_OPERATION_MODE,
    OPT_START_AFTER,
    OPT_STOP_AFTER,
    OPT_STOP_CHARGE_BELOW,
    OPT_STOP_DISCHARGE_BELOW,
)
from .control_util import Direction, _today

if TYPE_CHECKING:
    from .controller import SmartGate

# The controller's own logger, so log settings for it keep covering these lines.
_LOGGER = logging.getLogger(__package__ + ".controller")


class LowDemandMixin:
    """Stopping under the threshold, starting after a wait, and raising a running limit."""

    # The gate the mode loop computed on its last cycle; the meter-sample clock
    # reads it instead of re-deriving the same answer (v1.11.1).
    _gate = None

    # ── Stop below (v1.7.4) ──────────────────────────────────────────────

    def _stop_limit(self, direction: Direction) -> int:
        """The demand under which a running direction stops, 0 when off."""
        return max(0, self.settings.get_int(direction.pick(OPT_STOP_CHARGE_BELOW, OPT_STOP_DISCHARGE_BELOW)))

    def _stop_after(self) -> int:
        """Seconds the demand must stay under the limit before a direction stops."""
        return max(0, self.settings.get_int(OPT_STOP_AFTER))

    async def _stop_below(self, data: dict[str, Any], direction: Direction, raw: float) -> bool:
        """Stop a running direction whose demand stays under its limit; True when stopped.

        The demand is the target before clamp and floor: with the battery
        running the grid sits near zero and says nothing, the target is what the
        battery needs to keep it there. Stopping writes both limits to 0 in one
        request, the state in which the device rests (5 W measured, against
        ~37 W of conversion loss at 145 W). The trim loop is not touched before:
        it follows the low demand until the time is up.
        """
        limit = self._stop_limit(direction)
        if limit <= 0 or raw >= limit:
            self.stop_state.below_since = None
            self.stop_state.below_dir = None
            return False
        now = dt_util.utcnow()
        if self.stop_state.below_since is None or self.stop_state.below_dir != direction:
            self.stop_state.below_since = now
            self.stop_state.below_dir = direction
        waited = (now - self.stop_state.below_since).total_seconds()
        after = self._stop_after()
        if waited < after:
            return False
        await self._write_many(REST_LIMITS, data)
        self._owns_limits = False
        self._last_direction = None
        self.trim_state.direction = None
        self.trim_state.pending = 0.0
        self.stop_state.below_since = None
        self.stop_state.below_dir = None
        self.stop_state.stopped = direction
        self.stop_state.stopped_mode = str(self.settings.get(OPT_OPERATION_MODE))
        self.start_clock.since = None
        self.start_clock.direction = None
        self._set_state(
            "tracking",
            f"stopped {direction}: demand {max(0.0, raw):.0f} W under {limit} W for {waited:.0f} s",
        )
        return True

    def _start_after(self) -> int:
        """Seconds the demand must stay past the start threshold before a direction starts."""
        return max(0, self.settings.get_int(OPT_START_AFTER))

    def _start_demand(self, grid: float, gate: SmartGate) -> tuple[Direction | None, float, int]:
        """Which direction the grid asks to start, its size, and the threshold it passed.

        One decision, used by both the clock (_start_wanted) and the start hold
        (_hold_start), which used to spell it out twice. The start thresholds
        carry the stop gap already (_start_threshold); ``gate.start_charge`` is
        negative, the export side of zero. Returns ``(None, 0, 0)`` when the
        demand is within both thresholds or the mode rules the direction out.
        """
        discharge_at = self._start_threshold(Direction.DISCHARGE, gate.start_discharge)
        charge_at = self._start_threshold(Direction.CHARGE, -gate.start_charge)
        if grid > discharge_at and gate.allow_discharge:
            return Direction.DISCHARGE, grid, discharge_at
        if -grid > charge_at and gate.allow_charge:
            return Direction.CHARGE, -grid, charge_at
        return None, 0.0, 0

    async def _hold_start(self, grid: float, mode: str, gate: SmartGate) -> bool:
        """Hold back a start until the demand has stayed past its threshold; True while it holds.

        Only called while no direction runs: a running direction is balanced
        until it ends, also under the deadband (v1.9.0, see _apply_smart). The
        wait itself is the Start after clock, kept on every meter sample by
        _tick_start_clock; this hands it the cycle's reading and reads it
        (v1.9.0).
        The threshold of a direction is
        the larger of its start threshold and its stop limit plus a gap
        (v1.7.6, _start_threshold), always (v1.7.4):
        a start below the stop limit would only stop again after Stop after.
        Until then this applied only after a stop of its own, which the
        controller keeps in memory alone, so after a restart of Home Assistant,
        a reload or a mode change the first start came at the start threshold
        and stopped again a minute later. A changed mode or a stop limit set
        back to 0 ends a stop of its own; a start ends it too (_smart_step).
        With the stop limits at 0 and Start after at 0 this holds nothing, and
        the start is exactly as in v1.7.3.
        """
        # Nothing runs here, so nothing is excluded from the wait.
        self._clock_sample(grid, None, gate)
        stopped = self.stop_state.stopped
        if stopped is not None:
            if self._stop_limit(stopped) <= 0 or self.stop_state.stopped_mode != mode:
                stopped = self.stop_state.stopped = None
        discharge_at = self._start_threshold(Direction.DISCHARGE, gate.start_discharge)
        charge_at = self._start_threshold(Direction.CHARGE, -gate.start_charge)
        wanted, demand, threshold = self._start_demand(grid, gate)
        if wanted is None:
            # A demand that fell back before Start after was up is a skipped
            # peak; the clock counts it on the sample that ends it.
            if stopped is None:
                # Past the start threshold but not past the stop limit: a start
                # here would stop again after Stop after.
                if grid > gate.start_discharge and gate.allow_discharge:
                    waiting, demand, limit = Direction.DISCHARGE, grid, discharge_at
                elif grid < gate.start_charge and gate.allow_charge:
                    waiting, demand, limit = Direction.CHARGE, -grid, charge_at
                else:
                    return False
                self._set_state(
                    "tracking",
                    f"{waiting} waits: demand {demand:.0f} W under the start threshold {limit} W",
                )
                return True
            limit = discharge_at if stopped == Direction.DISCHARGE else charge_at
            demand = grid if stopped == Direction.DISCHARGE else -grid
            self._set_state(
                "tracking",
                f"stopped {stopped}: demand {max(0.0, demand):.0f} W, "
                f"starts again above {limit} W for {self._start_after()} s",
            )
            return True
        after = self._start_after()
        if after <= 0 or self._entry_start(wanted):
            return False
        needed = self._start_needed(wanted)
        waited = self._start_waited(wanted)
        if waited >= needed:
            return False
        self._set_state(
            "tracking",
            f"{wanted} waits: demand {demand:.0f} W above {threshold} W for {waited:.0f} of {needed:.0f} s",
        )
        return True

    # ── Start after: the clock (v1.9.0) ──────────────────────────────────

    def _start_wanted(self, grid: float, running: Direction | None, gate: SmartGate) -> tuple[Direction | None, float]:
        """The direction the grid asks to start past its start threshold, and how much.

        The start settings as _apply_smart has them: start_charge negative.
        None when the demand stays within both thresholds, when the mode or
        the device's bounds rule that direction out, or when it already runs:
        a running direction does not wait for itself.
        """
        wanted, demand, _ = self._start_demand(grid, gate)
        if wanted is None or wanted == running:
            return None, 0.0
        return wanted, demand

    def _tick_start_clock(self) -> bool:
        """Keep the Start after clock on one meter sample (v1.9.0).

        Called on every meter sample, whatever runs; the mode cycle hands in
        its own reading through _clock_sample. Until v1.8.9 the clock was
        kept only while nothing ran, once per mode cycle: a peak met while a
        direction ran
        left its start time standing, and minutes later a single sample past
        the threshold counted as Start after already over, so the battery
        started or reversed at once. Now every sample that does not ask for
        the same direction ends the wait, and an ended wait is a skipped peak
        with its real length. Only while a smart mode steers (start_clock.active);
        anything else, or a meter without a reading, clears it.

        True when the wait is over on this sample while nothing runs, once
        per wait: the caller then runs the mode loop at once, so the start
        comes on this sample rather than at the next mode cycle, up to a poll
        interval later. Until then a Start after of 30 s started after 30 to
        40 s; with Start after at 0 the first sample past the threshold now
        starts the battery.
        """
        if not self.start_clock.active:
            self._clear_start_clock()
            return False
        data = self.port.snapshot
        grid = self._meter_power()
        if grid is None or not isinstance(data, dict) or not data:
            self._clear_start_clock()
            return False
        # The gate the mode loop computed is the single answer to "which
        # directions may run". Re-deriving it here is a second answer to the
        # same question — and the pass-through (a discharge allowed while the
        # battery reads empty) is exactly the case the two used to disagree on,
        # so the clock cleared the start every sample and the panels never
        # reached the house.
        gate = self._gate
        if gate is None:
            self._clear_start_clock()
            return False
        running = self._device_direction(data)
        self._clock_sample(grid, running, gate)
        wanted = self.start_clock.direction
        if running is not None or wanted is None or self.start_clock.kicked:
            return False
        if self._start_waited(wanted) < self._start_needed(wanted) and not self._entry_start(wanted):
            return False
        self.start_clock.kicked = True
        return True

    def _clock_sample(self, grid: float, running: Direction | None, gate: SmartGate) -> None:
        """One reading for the Start after clock (v1.9.0).

        The mode loop and the meter can hand in the same reading twice; that
        changes nothing, the same demand at the same moment keeps the clock
        as it is. A meter that goes quiet gives no reading at all, and
        _tick_start_clock clears the clock then.
        """
        now = dt_util.utcnow()
        wanted, demand = self._start_wanted(grid, running, gate)
        if self.start_clock.direction is not None and wanted != self.start_clock.direction:
            self._skipped_peak()
            self.start_clock.since = None
            self.start_clock.direction = None
        if wanted is None:
            return
        if self.start_clock.direction is None:
            self.start_clock.since = now
            self.start_clock.direction = wanted
            self.start_clock.wh = 0.0
            self.start_clock.last = now
            self.start_clock.peak = 0.0
            self.start_clock.kicked = False
            self.start_clock.jump = False
            self.start_clock.quiet = running is None
        self.start_clock.peak = max(self.start_clock.peak, demand)
        # Soft start (v1.9.2): a jump only counts in the first seconds, and a
        # wait during which a direction ran is a change, never a soft start.
        if demand >= RISE_MIN_W and (now - self.start_clock.since).total_seconds() < SOFT_START_S:
            self.start_clock.jump = True
        if running is not None:
            self.start_clock.quiet = False
        # What the grid gave meanwhile, for the skipped peak should it end so.
        self.start_clock.wh += demand * max(0.0, (now - self.start_clock.last).total_seconds()) / 3600.0
        self.start_clock.last = now

    def _entry_start(self, wanted: Direction) -> bool:
        """Whether this wait began with the entry into the smart mode (v1.9.1).

        Start after keeps a peak that has just begun off the battery. At the
        entry into a smart mode (a restart, a reload, a switch from standby,
        quick, manual, follow or another smart mode) no peak has just begun:
        the demand was there already and nothing steered it. A start for a
        demand that stood at the entry goes at once; a demand that begins
        later in the mode waits Start after as always.
        """
        if self.start_clock.entry_at is None or self.start_clock.since is None or self.start_clock.direction != wanted:
            return False
        return (self.start_clock.since - self.start_clock.entry_at).total_seconds() < 1.0

    def _start_needed(self, wanted: Direction) -> float:
        """Seconds this wait has to last before `wanted` starts (v1.9.2).

        Start after holds a peak that has just begun off the battery. A peak
        begins with a jump: a kettle or a coffee machine asks 1.4 to 2.2 kW
        within a second. A demand that stays under RISE_MIN_W in its first
        SOFT_START_S seconds is none (sunset, a cloud, a fridge, a base load
        that grows) and starts after those seconds. Only from standstill: a
        change from a direction that still ran waits Start after as always.
        """
        after = self._start_after()
        if (
            self.start_clock.direction == wanted
            and self.start_clock.quiet
            and not self.start_clock.jump
        ):
            return float(min(after, SOFT_START_S))
        return float(after)

    def _start_waited(self, wanted: Direction) -> float:
        """Seconds the demand has asked for `wanted` without a break, 0 if it does not."""
        if self.start_clock.since is None or self.start_clock.direction != wanted:
            return 0.0
        return max(0.0, (dt_util.utcnow() - self.start_clock.since).total_seconds())

    def _clear_start_clock(self) -> None:
        """Forget a running wait without counting it as a skipped peak."""
        self.start_clock.since = None
        self.start_clock.direction = None

    def _raise_after(self) -> int:
        """Seconds a higher demand lasts before a running discharge goes up for it (v1.8.3)."""
        return max(0, self.settings.get_int(OPT_RAISE_AFTER))

    @staticmethod
    def _raise_margin(limit: int) -> int:
        """How far above a running limit a demand counts as a rise (v1.8.3)."""
        return max(RAISE_MARGIN_W, int(limit * RAISE_MARGIN_SHARE))

    def _hold_raise(self, current: int, target: int, grid: float) -> int:
        """The limit a running discharge may go to now: held while a rise waits (v1.8.3).

        Start after keeps a short peak from starting a battery that stands still;
        a battery that already discharges followed every rise at once until
        v1.8.2: 4-5 s late on a peak of about 10 s, then exported for as long
        again while it came back down. Now a demand more than the margin above
        the running limit waits Raise after; lower and within the margin go at
        once, so the base load stays covered. A rise that falls back before
        the wait is over is a skipped peak, while running. Once the wait is
        over the battery follows that rise freely until the demand is back
        within the margin. Raise after 0 is the behaviour of v1.8.2.
        """
        after = self._raise_after()
        if after <= 0 or current <= 0:
            self._reset_raise()
            return target
        now = dt_util.utcnow()
        ref = self.raise_state.ref if self.raise_state.since is not None else current
        if target <= ref + self._raise_margin(ref):
            if self.raise_state.since is not None and not self.raise_state.done and self.raise_state.peak - ref >= RISE_MIN_W:
                # The demand fell back in time: a peak the battery did not follow.
                # Counted from RISE_MIN_W only: a held rise of 120 W on a low
                # base load is not a peak, and a night gave 52 of those.
                self.measure.on_skipped_peak(
                    _today(now), Direction.DISCHARGE, (now - self.raise_state.since).total_seconds(),
                    self.raise_state.wh, running=True,
                )
            self._reset_raise()
            return target
        if self.raise_state.done:
            return target
        if self.raise_state.since is None:
            self.raise_state.since = now
            self.raise_state.ref = current
            self.raise_state.wh = 0.0
            self.raise_state.last = now
            self.raise_state.peak = current
        self.raise_state.peak = max(self.raise_state.peak, target)
        # The grid's share of the rise, for the skipped peak should it end so.
        excess = max(0.0, grid - self.settings.get_int(OPT_DISCHARGE_BUFFER))
        self.raise_state.wh += excess * max(0.0, (now - self.raise_state.last).total_seconds()) / 3600.0
        self.raise_state.last = now
        if (now - self.raise_state.since).total_seconds() >= after:
            self.raise_state.done = True
            return target
        return min(target, max(current, self.raise_state.ref))

    def _reset_raise(self) -> None:
        self.raise_state.since = None
        self.raise_state.ref = 0
        self.raise_state.wh = 0.0
        self.raise_state.last = None
        self.raise_state.done = False
        self.raise_state.peak = 0

    def _track_follow(self, direction: Direction, current: int, grid: float) -> None:
        """Count a raise of the running direction that is back within a minute (v1.8.3).

        Measured on every meter sample while a discharge runs: the limit before
        it went up is the base; going at least RISE_MIN_W (and the margin) above
        it starts a follow, coming back within the margin of the base ends it. Within
        FOLLOWED_PEAK_S that was a short peak followed: the grid gave the start
        of it, and took the battery's late way back down. Longer is a load the
        battery covered, and is not counted.
        """
        now = dt_util.utcnow()
        seconds = max(0.0, (now - self.follow_state.last).total_seconds()) if self.follow_state.last else 0.0
        self.follow_state.last = now
        if direction is Direction.CHARGE:
            # Charging follows the sun, not the house: a rise there is a cloud
            # passing, and a noisy meter made 45 "peaks" of it in 22 minutes.
            self.follow_state.since = None
            self.follow_state.base = None
            return
        if self.follow_state.since is None:
            if self.follow_state.base is not None and current > self.follow_state.base + max(RISE_MIN_W, self._raise_margin(self.follow_state.base)):
                # Up since the previous sample: this sample's grid is already part of it.
                self.follow_state.since = now - timedelta(seconds=seconds)
                self.follow_state.import_wh = 0.0
                self.follow_state.export_wh = 0.0
            else:
                self.follow_state.base = current
                return
        # Import is the part of the peak not covered, export the part overdone
        # while the battery came back down.
        self.follow_state.import_wh += max(0.0, grid) * seconds / 3600.0
        self.follow_state.export_wh += max(0.0, -grid) * seconds / 3600.0
        lasted = (now - self.follow_state.since).total_seconds()
        base = self.follow_state.base or 0
        if current <= base + self._raise_margin(base):
            if lasted <= FOLLOWED_PEAK_S:
                self.measure.on_followed_peak(_today(now), lasted, self.follow_state.import_wh, self.follow_state.export_wh)
            self.follow_state.since = None
            self.follow_state.base = current
        elif lasted > FOLLOWED_PEAK_S:
            # A load the battery covers, not a peak: start again from here.
            self.follow_state.since = None
            self.follow_state.base = None

    def _start_threshold(self, direction: Direction, start: int) -> int:
        """Where a direction starts: its start threshold, or past its stop limit (v1.7.6).

        With a stop limit set the start lies START_GAP_SHARE above it, at least
        START_GAP_MIN_W: 50 W stops, 70 W starts; 80 W stops, 100 W starts.
        Until v1.7.5 the start lay at the stop limit itself, and a load that
        hovered there, 55 W on a 50 W limit, started the battery and stopped it
        again after Stop after, and again. With the stop limit at 0 nothing
        changes.
        """
        stop = self._stop_limit(direction)
        if stop <= 0:
            return start
        return max(start, stop + max(START_GAP_MIN_W, round(stop * START_GAP_SHARE)))

    def _skipped_peak(self) -> None:
        """File a start that Start after held back and that never came (v1.7.4).

        Only a demand that reached RISE_MIN_W counts (v1.9.0), the floor of a
        held rise and of Followed peaks: kept on every meter reading, a wait
        ends at every dip, and a grid hovering around the start threshold made
        about 150 such waits in one morning. They are no peaks.

        A single reading is no peak either: right after a peak the meter can
        lag a sample behind the battery and show its export for one reading.
        The demand has to stand on two readings at least a second apart.
        """
        since, direction = self.start_clock.since, self.start_clock.direction
        if since is None or direction is None or self.start_clock.peak < RISE_MIN_W:
            return
        last = self.start_clock.last
        if last is None or (last - since).total_seconds() < 1.0:
            return
        now = dt_util.utcnow()
        self.measure.on_skipped_peak(
            _today(now), direction, (now - since).total_seconds(), self.start_clock.wh
        )

    def _mode_threshold(self) -> int:
        """Smallest adjustment the mode loop bothers to write."""
        return max(CONTROL_MIN_STEP, self.settings.get_int(OPT_MODE_THRESHOLD))
