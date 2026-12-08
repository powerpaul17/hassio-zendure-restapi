# Device and controller: one seam, two jobs

This is the design note for splitting the integration into a **device** that
mirrors the local REST API and a **controller** that regulates. It records the
boundary, the port that enforces it, and the migration that keeps existing
installs — and their entity history — intact.

Status: steps 1–3 are built (v1.10.0). Step 4 (optional ports) is planned.

## Why

One config entry currently creates the HTTP client, the coordinator, the
settings and the controller together, and the controller writes through
`coordinator.api`. That makes three things hard:

* The device part cannot be used on its own (by an automation, EMHASS, or a
  different controller) without dragging the regulation in.
* The regulation cannot drive a battery it does not own the transport for.
* Every change to a control detail risks the device layer and vice versa.

## The two jobs

| | Device (`zendure_restapi`) | Controller |
|---|---|---|
| Knows | report, properties, serial, packs, firmware, restarts | mode, direction, limits, buffers, SOC protection, prices |
| Does | read on an interval, write one or more properties | decide *what* to write, and when |
| Must not | know modes, buffers, thresholds | know HTTP, JSON, the 512 byte body limit |
| Entities | one per API property, plus the device's own settables | mode select, tuning numbers, status, measured diagnostics |
| Survives | device swap (same serial) | controller replacement |

The meter inputs (HomeWizard, YouLess, Shelly, Zendure P1) are **device side**:
they are data sources, not policy. They keep their entry types. A future
`MeterPort` can hand them to the controller the same way `BatteryPort` hands
over the battery.

## The port

`port.py` defines `BatteryPort` — the only thing a controller may use:

```python
snapshot          # flat report, as of updated_at
raw               # the report exactly as the device sent it
updated_at        # when the last report arrived
fetch_started_at  # when the request that produced it went out
restart_seq       # the device restarted; limits came back from flash
last_update_success  # whether the latest poll succeeded
pack_count, update_interval, sn, device_id, entry_id, config_entry, hass
product           # the device's model, learned from the first report
subscribe(cb)     # after every successful poll
note_restart(...) # record a restart the controller spotted
refresh()         # poll now
write_property(key, value)
write_properties({...})
```

Two implementations:

* `LocalBatteryPort` — wraps the coordinator, used today. The controller and
  its device live in the same entry; no data crosses a process boundary.
* `ServicePort` (planned) — talks through Home Assistant services and entity
  states, so a controller can regulate a battery another integration owns.

Writes raise `BatteryWriteError`, which keeps the transport's message. The
controller still distinguishes "the device refused several properties in one
request" (fall back to one at a time) from "connection failed" (give up) — the
same behaviour as before, without importing `api.py`.

`VirtualApi` already matches the same shape, which is why the virtual cluster
keeps working unchanged: it is simply another port.

## Target entry model

```
Config entry "device"     host, port, serial, scan interval
  └─ HA device "SolarFlow 2400 Pro" (serial)
       entities: one per property, device settables (limits, SOC, max power)
       services: write_properties, refresh

Config entry "controller"  device_entry_id, options (mode, buffers, prices…)
  └─ HA device "Regulation <battery>"
       entities: mode select, tuning numbers, status, measured diagnostics
```

A controller entry references a device entry by id. Without one it does not
start; with a device that has no controller the battery is simply readable and
writable by hand. Several controllers for one device are possible in principle
and are guarded by the existing "one battery steers the grid" claim.

## Migration without losing history

The rule: **`unique_id` never changes, `entity_id` is preserved explicitly.**

1. Domain `zendure_restapi` stays the device domain. Every property entity
   keeps its current `unique_id` (`<sn>_<key>`) and therefore its entity id,
   statistics and history.
2. `async_migrate_entry` raises the config entry version. On the first start
   after the update it
   * keeps the existing entry as the device entry,
   * creates a controller entry from the old options (same values, same
     defaults), pointing at the device entry,
   * moves the control entities by `entity_registry.async_update_entity`, so
     their `entity_id`s survive even though they now hang off a different
     device,
   * leaves the stores (`measure`, `seen`) on their current keys.
3. Only after that do the platform files physically separate. A rollback to
   the previous release then still finds its entries.

Two visible changes remain, both unavoidable and documented in the release
notes: the control entities appear under a second device, and the controller
gets its own config entry (which is the point).

## Entity split

| File | Device | Controller |
|---|---|---|
| `sensor.py` | report sensors, pack sensors, energy | status, measured diagnostics, price sensors |
| `number.py` | `inputLimit`, `outputLimit`, `chargeMaxLimit`, `inverseMaxPower`, `socSet`, `minSoc` | buffers, thresholds, min/max power, start/stop windows, trim |
| `select.py` | `acMode`, `smartMode`, `gridReverse` | operation mode, meter source, price decisions |
| `switch.py` | device switches (`smartMode`, `pvpSwitch`…) | SOC protection, price control, trace recording |
| `binary_sensor.py` | connectivity, restart, packs | second controller, protection state |

A property is device side if the device itself stores and reports it. It is
controller side if it only means something to a decision the controller makes.

## Steps

1. **Port** — `port.py`, controller and mixins use it, tests use a recording
   port. No behaviour change. *Done.*
2. **Entity split** — each platform file creates only its own entities, by
   entry type. *Done.*
3. **Two entries** — a `DEVICE_TYPE_CONTROLLER` entry pointing at a device entry,
   a config flow to add one, and `async_migrate_entry` (VERSION 2) that splits
   an existing battery and preserves the device entities' ids. *Done.*
4. **Optional ports** — `ServicePort`, `MeterPort`, and a controller that can
   run against a foreign battery. *Planned.*
