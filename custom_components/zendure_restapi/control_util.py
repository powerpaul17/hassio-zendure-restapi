"""Small helpers shared by the controller and its parts (v1.8.8)."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any

from homeassistant.util import dt as dt_util

from .const import AC_MODE_CHARGE, AC_MODE_DISCHARGE


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def _today(now: datetime) -> str:
    """The local date of a moment, for the counters that start again every day."""
    return dt_util.as_local(now).date().isoformat()


def _as_int(value: Any) -> int | None:
    """Best-effort integer, for recording rather than steering."""
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


class Direction(StrEnum):
    """Charge or discharge: the one axis every controller decision runs on.

    The controller used to thread a bare ``charging`` bool through every
    method and translate it through four helpers (``_direction``, ``_limit_key``,
    ``_ac_mode``, ``_pick``). Bundling the flag with what it derives lets a
    branch read as "for this direction" instead of "if charging, pick A else B".

    It is a ``StrEnum``, so its members compare, hash and format as the plain
    strings ``"charge"``/``"discharge"`` the device, the state machines, the
    trace and the tests all use. "No direction running" is ``None``, not a
    third member: a direction is one of exactly two, and an absent one is the
    absence of the choice rather than a value on the same axis.
    """

    CHARGE = "charge"
    DISCHARGE = "discharge"

    @property
    def key(self) -> str:
        """The device limit key this direction writes: inputLimit or outputLimit."""
        return "inputLimit" if self is Direction.CHARGE else "outputLimit"

    @property
    def ac_mode(self) -> int:
        """The acMode the device expects for this direction."""
        return AC_MODE_CHARGE if self is Direction.CHARGE else AC_MODE_DISCHARGE

    def pick(self, charge: Any, discharge: Any) -> Any:
        """One of two values, chosen by the direction.

        ``pick(OPT_CHARGE_BUFFER, OPT_DISCHARGE_BUFFER)`` reads as one setting
        with two values rather than two settings, so the argument order cannot
        be swapped by mistake.
        """
        return charge if self is Direction.CHARGE else discharge

    @classmethod
    def of(cls, charging: bool) -> "Direction":
        """The direction a charging flag names."""
        return cls.CHARGE if charging else cls.DISCHARGE
