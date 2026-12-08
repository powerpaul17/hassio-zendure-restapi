"""Persistent settings for the operation-mode controller.

Values live in the config entry options rather than in entity state, so they
survive a restart without every number and select entity needing its own
restore logic. Entities read and write through this class.
"""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import (
    DEFAULTS,
    METER_SOURCES,
    OPERATION_MODES,
    OPT_METER_SOURCE,
    OPT_OPERATION_MODE,
    OPT_PRICE_CONTAINS,
    OPT_PRICE_DECISION,
    PRICE_CONTAINS_OPTIONS,
    PRICE_DECISIONS,
    PRICE_MODE_OPTIONS,
    OPT_SOC_PROTECTION,
    soc_protection_choice,
    decision_choice,
)

# Settings with a fixed set of values: a stored value outside it falls back
# to the default.
CHOICES = {
    OPT_METER_SOURCE: METER_SOURCES,
    OPT_PRICE_DECISION: PRICE_DECISIONS,
    OPT_PRICE_CONTAINS: PRICE_CONTAINS_OPTIONS,
    **PRICE_MODE_OPTIONS,
}

_LOGGER = logging.getLogger(__name__)


class ZendureSettings:
    """Typed read/write access to the controller settings."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self._hass = hass
        self._entry = entry

    def get(self, key: str) -> Any:
        """Return a setting, falling back to its default.

        A stored operation mode that no longer exists falls back to the
        default rather than leaving the select on a value it cannot offer.
        This is what an entry saved under an older version looks like after a
        mode is withdrawn.
        """
        value = self._entry.options.get(key, self.default(key))
        if key == OPT_OPERATION_MODE and value not in OPERATION_MODES:
            _LOGGER.info(
                "Stored operation mode '%s' no longer exists, falling back to '%s'",
                value, DEFAULTS[key],
            )
            return DEFAULTS[key]
        if key == OPT_PRICE_DECISION:
            # "fixed_prices" until v1.8.1 is Price bands (v1.8.2).
            return decision_choice(value)
        if key == OPT_SOC_PROTECTION:
            # The switch of v1.7.5 and earlier stored True or False (v1.7.6).
            return soc_protection_choice(value)
        if key in CHOICES and value not in CHOICES[key]:
            return DEFAULTS[key]
        return value

    def default(self, key: str) -> Any:
        """The default of a setting for this entry."""
        return DEFAULTS[key]

    def get_float(self, key: str) -> float:
        try:
            return float(self.get(key))
        except (TypeError, ValueError):
            return float(self.default(key))

    def get_int(self, key: str) -> int:
        try:
            return int(self.get(key))
        except (TypeError, ValueError):
            return int(self.default(key))

    def get_bool(self, key: str) -> bool:
        return bool(self.get(key))

    def set(self, key: str, value: Any) -> None:
        """Persist a setting.

        Writing options triggers the entry's update listener, which applies the
        polling interval and requests a refresh. That is intentional: a changed
        setting should take effect on the next cycle, not several cycles later.
        """
        if self.get(key) == value:
            return
        options = {**self._entry.options, key: value}
        self._hass.config_entries.async_update_entry(self._entry, options=options)
        _LOGGER.debug("Setting %s = %s", key, value)

    def set_many(self, values: dict[str, Any]) -> None:
        """Persist several settings in one write: one update, not one per key."""
        changed = {k: v for k, v in values.items() if self.get(k) != v}
        if not changed:
            return
        options = {**self._entry.options, **changed}
        self._hass.config_entries.async_update_entry(self._entry, options=options)
        _LOGGER.debug("Settings %s", changed)


class SettingsView:
    """What the controller reads: the battery's own settings."""

    def __init__(self, own: ZendureSettings) -> None:
        self.own = own

    def get(self, key: str) -> Any:
        return self.own.get(key)

    def get_float(self, key: str) -> float:
        try:
            return float(self.get(key))
        except (TypeError, ValueError):
            return float(DEFAULTS[key])

    def get_int(self, key: str) -> int:
        try:
            return int(self.get(key))
        except (TypeError, ValueError):
            return int(DEFAULTS[key])

    def get_bool(self, key: str) -> bool:
        return bool(self.get(key))

    def set(self, key: str, value: Any) -> None:
        self.own.set(key, value)

    def set_many(self, values: dict[str, Any]) -> None:
        self.own.set_many(values)
