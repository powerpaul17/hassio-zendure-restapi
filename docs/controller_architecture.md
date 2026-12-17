# Controller architecture: a map for reading the code

This is the developer's map of the operation-mode controller. It does not
explain *what* the controller does — that is [README2.md](../README2.md) and the
[guides](./guides.md) — but *where* each decision lives in the code, so a change
lands in the right place and does not disturb the wrong one.

Status: describes the controller as of v1.11.x. The code is split across
`controller.py` (the mode loop and the shared object), three mixins
`trim.py`, `protection.py` and `lowdemand.py` (all methods of one
`ZendureController`), and `controller_state.py` (the small state machines).

## One object, two loops

The controller is **one object** (`ZendureController`) with **two loops** that
run at different tempos. The two loops exist because the two kinds of decision
change on different timescales, and merging them was measured to be the source
of the worst faults (see the module docstring in `controller.py`).

| | Mode loop | Trim loop |
|---|---|---|
| Runs | once per **battery poll** (`async_run`) | once per **meter sample** (`async_sample`) |
| May | choose a mode, start/stop/reverse a direction, SOC protection, ceilings | adjust the limit *within* a direction already running |
| Must not | — | start, reverse, or overrule a mode |
| Formula | absolute: `(grid + battery - buffer) × factor` | incremental: `limit + (grid - buffer) × factor` |
| Needs | a fresh battery reading | only the limit it last wrote |

The single point of contact is **`trim_state.direction`**. The mode loop sets it
to a direction when it has established a healthy, running direction to balance;
every other path sets it back to `None`. The trim loop acts *if and only if* it
holds a direction. Nothing is re-derived inside the fast loop — the mode loop
owns the "is trimming allowed" question, and the trim loop simply trusts it.

The outstanding amount (`trim_state.pending`) and the previous grid reading
(`trim_state.prev_grid`) let the trim loop avoid ordering the same watts twice.
The mode loop re-derives `trim_state.pending` from measured battery power every
cycle.

## Data flow

```
port.snapshot (flat dict, as of updated_at)
   └─ readings: _meter_power()  _battery_power()  _bounds()  _device_direction()
        └─ mode loop (async_run → _run → _apply_*)
             └─ write layer (_write / _write_many → _written)
                  ├─ trace (_record)          — records, never steers
                  └─ measure (BatteryMeasure) — records, never steers
```

* `port` is the only access to the device; the controller never touches
  `api.py`. See [device_controller_split.md](./device_controller_split.md).
* `trace` and `measure` are pure observers. They must never influence a
  decision, and a write failure in them is logged and dropped.

## The mode loop, top to bottom

`_run` dispatches in this order, and the order is part of the design:

1. Refresh `meter_power` and `battery_power` in **every** mode (a stale reading
   read as "charging" was worse than nothing).
2. **SOC protection** (`_handle_soc_protection`) — outranks every mode.
3. Dispatch on the operation mode:
   `standby` → `manual` → `quick_charge/quick_discharge` → smart modes.

The smart path (`_apply_smart`) has two parts. A linear **preamble** reads the
cycle and can return early twice (it has side effects the gates depend on):

```
claim grid (_claim_grid) → stand aside or fail-safe if no reading →
adopt device direction → ensure smartMode=1 → build gate (_smart_gate) →
is idle (_is_idle) → note entry (_smart_enter)
```

then an ordered **gate list** runs, and the first gate that returns `True` has
handled the cycle:

```
_smart_hold          a freshly changed direction is still settling;
_wind_down_forbidden a direction this mode rules out is reduced to zero;
_balance_running     a running direction is followed, never abandoned;
_start_or_report     otherwise a direction starts, or the wait is shown.
```

The gates share one `SmartContext` (the cycle's `data`, `mode`, `grid`, `own`,
`idle`, `gate`), so each takes a single argument and the order is the list
literal in `_apply_smart`. `_start_or_report` always returns `True`, so the run
never falls off the end.

The gate object (`SmartGate`) is also what the start/clock helpers take, rather
than four separate scalars: `_hold_start`, `_start_wanted`, `_clock_sample` and
`_start_demand` all read `gate.start_discharge` / `gate.allow_charge` etc. from
the one authoritative gate the mode loop built, so the meter-sample clock cannot
disagree with the mode loop about which directions may run.

One correction per cycle (`_smart_step`) is a short readable sequence:
`_compute_target` → `_settle_or_report` (report and stop when nothing moves) →
`_write_direction` → `_reverse_guard` on a start → `_book_step`. `_compute_target`
itself reads as named steps: `_raw_target` (the correction before clamp), the stop
rule, `_apply_floors` (the PV export floor and the one-cycle run floor), then
`_hold_raise` for a running discharge.

## The state: twelve small machines, not seventy fields

The controller is best understood as ~12 small state machines. Each is a
handful of fields that always move together, and each is one dataclass in
`controller_state.py`. The object reads as `self.start_clock.since` rather than
a bare `self._start_since`, so reading a field shows its group.

| Object (`self.<name>`) | Fields | Owned by |
|---|---|---|
| `start_clock` (Start after) | `active`, `mode`, `entry_at`, `since`, `direction`, `peak`, `wh`, `last`, `kicked`, `jump`, `quiet` | `lowdemand.py` |
| `stop_state` (Stop below) | `below_since`, `below_dir`, `stopped`, `stopped_mode` | `lowdemand.py` |
| `raise_state` (Raise after) | `since`, `ref`, `wh`, `peak`, `last`, `done` | `lowdemand.py` |
| `follow_state` (Followed peaks) | `base`, `since`, `import_wh`, `export_wh`, `last` | `lowdemand.py` |
| `pass_state` (PV pass-through) | `active`, `watts` | `protection.py` |
| `return_state` (PV export) | `active`, `watts` | `protection.py` |
| `protect_state` (SOC protection) | `protecting`, `since`, `why`, `note` | `protection.py` |
| `bounds_state` (Bounds latch) | `empty_latch`, `full_latch` | `protection.py` |
| `trim_state` (Trim loop) | `direction`, `busy`, `source`, `writes`, `fast_write_at`, `pending`, `prev_grid`, `noise`, `noise_prev`, `noise_source` | `trim.py` |
| `rest_state` (Rest / flash flag) | `since`, `resting` | `controller.py` |
| `reverse_state` (Reversal pause) | `until` | `controller.py` |
| `stale_state` (Stale limit) | `since`, `issue` | `controller.py` |

Two fields stay flat on the object because they are not part of a machine:
`_zero_once` (one "nothing to do" cycle seen for a running direction) and
`_restart_issue_up` (whether a restart repair is up).

The recurring shape is a `since`-timestamp plus flags and counters — e.g. a
direction stops only after `Stop after` seconds *under* the stop limit, tracked
as `stop_state.below_since` + `stop_state.below_dir`. Groups are deliberately
small enough to read in one glance.

## The direction axis

Every control decision runs on one axis — charge or discharge. `control_util.py`
bundles it into `Direction` (an enum) with the values it derives:

* `Direction.CHARGE` / `Direction.DISCHARGE`
* `.key` — the device limit key (`inputLimit` / `outputLimit`)
* `.ac_mode` — the `acMode` the device expects
* `.pick(charge_value, discharge_value)` — one of two settings, chosen by the
  direction, so the argument order cannot be swapped by mistake.

Methods take a `Direction` rather than a bare `charging` bool; a bool survives
only where it is genuinely a sign (e.g. `_battery_power`, which reads whether
the pack is physically charging).

## Invariants that must not change

These are the load-bearing rules; a refactor is correct only if each still holds:

* **SOC protection outranks the mode.** A pack below its floor charges whatever
  the strategy prefers — except under `manual`/`quick_discharge`/`standby`,
  where the operator's intent wins.
* **One battery steers on the grid.** `_claim_grid` gives the grid to the first
  controller in a smart mode; any other stops (`_stand_aside`). Two loops both
  tracking the same grid oscillate.
* **Standby writes once, then is passive.** Repeatedly forcing zero fights an
  on-device energy manager into a square wave.
* **Rest hands the flash flag back once.** `smartMode=0` is written a single
  time after two polls at zero, never held down.
* **The trim loop never reverses.** It is only ever entered while
  `trim_state.direction` is set, and it can only move the running limit, never
  start or flip a direction.
* **A meter that stops reporting stops the battery** (`_fail_safe`). A closed
  loop with no feedback is worse than none.

## Where to add a new decision

* A decision that needs the battery to be believed (mode, direction, SOC,
  ceilings) → the **mode loop**, `controller.py` (or `protection.py` if it is
  about bounds/SOC).
* A per-sample correction within a running direction → the **trim loop**,
  `trim.py`.
* A wait that holds a start, a stop, or a rise → `lowdemand.py`.
* A *reading* of the device → `controller.py` "Readings" section, not the loop.
* Something to *observe*, never steer → `measure.py` (via `trace`/`measure`).

The tests build the controller with `ZendureController.__new__` and set fields
directly (`tests/helpers.py`), so a controller must keep working without
`__init__` — the class-level defaults exist for exactly that reason.
