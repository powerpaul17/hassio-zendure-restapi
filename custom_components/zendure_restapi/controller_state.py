"""The controller's internal state, grouped into the small machines that own it.

The controller used to keep ~seventy fields flat on the one object, declared
across ``__init__`` and the mixins' class defaults. Reading any one of them
without knowing its group made the object intransparent. Each class here is one
small state machine — a handful of fields that always move together — so the
object reads as ``self.start_clock.since`` instead of ``self._start_since``.

Every field has a default, so a controller built with ``ZendureController.__new__``
(the tests do this) still answers: the class-level defaults that used to live
in ``controller.py`` and the mixins are now the dataclass defaults. Nothing here
is a loop; these are plain records of what the loops decided.

See docs/controller_architecture.md for the map of which group owns what.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import datetime

from .control_util import Direction


@dataclass
class StartClock:
    """The Start after clock: a demand must stand past its threshold before a start."""

    active: bool = False        # a smart mode is steering this cycle
    mode: str | None = None     # the smart mode last steered
    entry_at: datetime | None = None  # when the smart mode was entered
    since: datetime | None = None     # when the current wait began
    direction: Direction | None = None  # the direction the wait asks for
    peak: float = 0.0                 # highest demand of the wait
    wh: float = 0.0                   # grid energy given while the wait ran
    last: datetime | None = None      # when the energy was last added
    kicked: bool = False              # the mode loop already ran for this start
    jump: bool = False                # the demand began with a jump (a real peak)
    quiet: bool = False               # the wait began from standstill


@dataclass
class StopState:
    """A running direction whose demand stays under its stop limit."""

    below_since: datetime | None = None  # since demand fell under the stop limit
    below_dir: Direction | None = None   # the direction that fell under
    stopped: Direction | None = None     # the direction this controller stopped itself
    stopped_mode: str | None = None      # the mode it stopped in


@dataclass
class RaiseState:
    """A running discharge held back while a higher demand waits Raise after."""

    since: datetime | None = None  # since the rise began
    ref: int = 0                   # the limit held when the rise began
    wh: float = 0.0                # the grid's share of the rise so far
    peak: int = 0                  # the highest target seen during the rise
    last: datetime | None = None   # when the energy was last added
    done: bool = False             # the wait is over; the rise may follow


@dataclass
class FollowState:
    """A raise of the running direction that came back within a minute."""

    base: int | None = None            # the limit before it went up
    since: datetime | None = None      # since the rise began
    import_wh: float = 0.0             # the part of the peak not covered
    export_wh: float = 0.0             # the part overdone on the way down
    last: datetime | None = None       # the previous sample's moment


@dataclass
class PassState:
    """PV pass-through at the lower SOC bound: output held open for the panels."""

    active: bool = False                # the pass is open
    watts: float = 0.0                 # the solar the pass is held at


@dataclass
class ReturnState:
    """PV export at the upper SOC bound: a full battery exporting its surplus."""

    active: bool = False   # the output is held open for export
    watts: float = 0.0    # the solar the output is held at


@dataclass
class ProtectState:
    """SOC protection: charging from under the lower bound, at once or waiting."""

    protecting: bool = False           # protection is charging now
    since: datetime | None = None      # when the battery fell under its floor
    why: str | None = None             # why it charges (direct, or the wait)
    note: str | None = None            # the wait's message, shown in the status


@dataclass
class BoundsState:
    """The SOC bounds held past the device's own flags (hysteresis)."""

    empty_latch: bool = False
    full_latch: bool = False


@dataclass
class TrimState:
    """The trim loop's own bookkeeping and what it learns from the meter."""

    direction: Direction | None = None   # the direction the mode loop handed over
    busy: bool = False                  # a trim step is in flight
    source: str = "none"                # the meter the last trim read
    writes: int = 0                     # trim writes since start
    fast_write_at: datetime | None = None  # the last trim write, for staleness
    pending: float = 0.0                # ordered but not yet seen, in grid watts
    prev_grid: float | None = None       # the previous grid reading
    noise: deque | None = None           # the meter's step per sample window
    noise_prev: float | None = None      # the previous sample, for the step
    noise_source: str = "none"           # the meter the noise window is for


@dataclass
class RestState:
    """Resting: both own limits at zero, the flash-write flag handed back."""

    since: datetime | None = None  # when the pair was first seen at zero
    resting: bool = False         # the flag has already been released


@dataclass
class ReverseState:
    """A reversal pause: the inverter settling between opposite directions."""

    until: datetime | None = None  # when a reversal may complete


@dataclass
class StaleState:
    """A limit left behind in standby."""

    since: datetime | None = None  # since the stray limit was first seen
    issue: bool = False            # whether the repair is up
