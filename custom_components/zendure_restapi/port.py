"""The one interface through which a controller reaches a battery.

The integration holds two jobs that change for different reasons:

* **The device.** Poll ``/properties/report``, flatten the payload, write
  properties back, know the serial number, the packs, the firmware, notice
  that the device restarted. Nothing in there decides *what* to write.
* **The regulation.** Decide a mode, a direction, a limit, a pause. Nothing
  in there knows HTTP, JSON or the 512 byte receive buffer.

``BatteryPort`` is the line between them. A controller is passed a port and
nothing else: it reads ``snapshot`` and writes through ``write_property`` /
``write_properties``. Everything below the port is the device's business,
everything above it the controller's.

Two implementations are intended:

``LocalBatteryPort``
    The one shipped here. Wraps the device's coordinator, so a controller and
    its device live in the same Home Assistant config entry and no data
    crosses a process boundary.

``ServicePort`` (later)
    Talks to the device through Home Assistant services and entity states.
    Then the regulation can drive a battery that another integration owns —
    a SolarFlow over MQTT, or a different brand entirely.

The shape is deliberately small: a handful of read attributes, the snapshot,
the raw payload, a write pair, a refresh and a restart notice. Every addition
here is coupling that both sides have to keep, so a value that only one
controller needs belongs in that controller, not in the port.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Callable, Protocol

from .api import ZendureApiError
from .coordinator import ZendureCoordinator


class BatteryError(Exception):
    """A battery could not be reached, or refused something."""


class BatteryWriteError(BatteryError):
    """A write did not reach the device, or the device did not accept it.

    The message is the transport's own, so a caller can still tell a refused
    request (retry one property at a time) from a dead connection (give up).
    """


class BatteryPort(Protocol):
    """What a controller may know about the battery it regulates."""

    hass: Any
    """Home Assistant, for the event bus, the store and the task helper."""

    config_entry: Any | None
    """The config entry the device belongs to, if it has one."""

    device_id: str | None
    """The Home Assistant device registry id, for issue messages."""

    entry_id: str | None
    """The config entry id, used to tell two batteries apart in shared state."""

    sn: str | None
    """Serial number, learned from the first report if it was not configured."""

    pack_count: int
    """Number of battery packs the device reports."""

    product: str | None
    """The device's product/model name, learned from the first report."""

    last_update_success: bool | None
    """Whether the most recent poll succeeded; ``None`` before the first."""

    updated_at: datetime | None
    """When the last successful report arrived."""

    fetch_started_at: datetime | None
    """When the request that produced the last report went out.

    A reading older than a write cannot be trusted to show its effect.
    """

    restart_seq: int
    """Counts device restarts; a change means the device forgot its limits."""

    update_interval: timedelta
    """How often the device is polled."""

    @property
    def snapshot(self) -> dict[str, Any]:
        """The last report as a flat ``key: value`` map.

        Exactly what the device said, per pack flattened to ``pack1.socLevel``
        and so on, plus what the coordinator learned about the payload. A
        controller reads it and never writes to it.
        """
        ...

    @property
    def raw(self) -> dict[str, Any]:
        """The last report exactly as the device sent it.

        Device side only: a clone needs the raw payload to mirror the battery.
        A controller that only decides what to write never reads this.
        """
        ...

    def subscribe(self, callback: Callable[[], None]) -> Callable[[], None]:
        """Call ``callback`` after every successful poll. Returns the remover."""
        ...

    def note_restart(self, reason: str, before: dict[str, Any], after: dict[str, Any]) -> None:
        """Record that the device came back with its flash values.

        Detecting the restart is the device's job; what a controller does
        about it — restoring a limit it had set — is the controller's.
        """
        ...

    async def refresh(self) -> None:
        """Poll the device now instead of waiting for the next interval."""
        ...

    async def write_property(self, key: str, value: Any) -> None:
        """Write exactly one property, through the device's own write path."""
        ...

    async def write_properties(self, properties: dict[str, Any]) -> None:
        """Write properties that belong together in one request."""
        ...


class LocalBatteryPort:
    """``BatteryPort`` for a device in this integration's own config entry.

    Deliberately thin: every method is one call on the coordinator or its API.
    Whatever policy the coordinator applies (one property per write, the 512
    byte check, the serial number in the body) stays where it is.
    """

    def __init__(self, coordinator: ZendureCoordinator) -> None:
        self.source = coordinator

    # ── Identity and timing ──────────────────────────────────────────────

    @property
    def hass(self) -> Any:
        return self.source.hass

    @property
    def config_entry(self) -> Any | None:
        return getattr(self.source, "config_entry", None)

    @property
    def device_id(self) -> str | None:
        return self.source.device_id

    @property
    def entry_id(self) -> str | None:
        return self.source.entry_id

    @property
    def sn(self) -> str | None:
        return self.source.api.sn

    @property
    def pack_count(self) -> int:
        return self.source.pack_count

    @property
    def product(self) -> str | None:
        return self.source.product

    @property
    def last_update_success(self) -> bool | None:
        return self.source.last_update_success

    @property
    def updated_at(self) -> datetime | None:
        return self.source.updated_at

    @property
    def fetch_started_at(self) -> datetime | None:
        return self.source.fetch_started_at

    @property
    def restart_seq(self) -> int:
        return self.source.restart_seq

    @property
    def update_interval(self) -> timedelta:
        return self.source.update_interval

    # ── Reading ──────────────────────────────────────────────────────────

    @property
    def snapshot(self) -> dict[str, Any]:
        return self.source.data or {}

    @property
    def raw(self) -> dict[str, Any]:
        return self.source.raw or {}

    def subscribe(self, callback: Callable[[], None]) -> Callable[[], None]:
        return self.source.async_add_listener(callback)

    def note_restart(self, reason: str, before: dict[str, Any], after: dict[str, Any]) -> None:
        self.source.note_restart(reason, before, after)

    async def refresh(self) -> None:
        await self.source.async_request_refresh()

    # ── Writing ──────────────────────────────────────────────────────────

    async def write_property(self, key: str, value: Any) -> None:
        try:
            await self.source.api.async_write_property(key, value)
        except ZendureApiError as err:
            raise BatteryWriteError(str(err)) from err

    async def write_properties(self, properties: dict[str, Any]) -> None:
        try:
            await self.source.api.async_write_properties(properties)
        except ZendureApiError as err:
            raise BatteryWriteError(str(err)) from err
