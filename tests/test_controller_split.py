"""The device/controller split (v1.10.0): migration and the controller flow.

The migration turns a battery entry into a device entry and schedules a
regulation entry carrying the controller settings. The controller flow adds a
regulation entry for a battery that has none.
"""

import asyncio
from types import SimpleNamespace
from unittest.mock import MagicMock

import custom_components.zendure_restapi as I
from custom_components.zendure_restapi import config_flow as F
from custom_components.zendure_restapi.const import (
    CONF_DEVICE_ENTRY,
    CONF_DEVICE_TYPE,
    CONF_SCAN_INTERVAL,
    CONTROLLER_MODEL,
    DEVICE_TYPE_BATTERY,
    DEVICE_TYPE_CONTROLLER,
    DEVICE_TYPE_METER,
    DOMAIN,
    MODE_SMART_CHARGE,
    OPT_CHARGE_BUFFER,
    OPT_CREATE_DASHBOARD,
    OPT_OPERATION_MODE,
)
from custom_components.zendure_restapi.entity import controller_device_id
from custom_components.zendure_restapi.sensor import CONTROLLER_DESCRIPTION, ZendureControllerSensor
from tests.helpers import make_coordinator


def test_migration_splits_a_battery_entry():
    updates = {}
    entry = SimpleNamespace(
        version=1,
        entry_id="battery1",
        title="Battery",
        data={CONF_DEVICE_TYPE: DEVICE_TYPE_BATTERY},
        options={
            CONF_SCAN_INTERVAL: 10,
            OPT_CREATE_DASHBOARD: False,
            OPT_OPERATION_MODE: MODE_SMART_CHARGE,
            OPT_CHARGE_BUFFER: 20,
        },
    )
    hass = MagicMock()

    def update(_entry, **kwargs):
        updates.update(kwargs)

    hass.config_entries.async_update_entry = update
    hass.config_entries.flow.async_init.return_value = "flow"
    hass.async_create_task = lambda task: task

    assert asyncio.run(I.async_migrate_entry(hass, entry)) is True

    # The device entry keeps its own options and its version is raised.
    assert updates["version"] == 2
    assert CONF_SCAN_INTERVAL in updates["options"]
    assert OPT_CREATE_DASHBOARD in updates["options"]
    assert OPT_OPERATION_MODE not in updates["options"]
    assert OPT_CHARGE_BUFFER not in updates["options"]

    # The regulation entry is created with the moved controller settings.
    data = hass.config_entries.flow.async_init.call_args.kwargs["data"]
    assert data[CONF_DEVICE_TYPE] == DEVICE_TYPE_CONTROLLER
    assert data[CONF_DEVICE_ENTRY] == "battery1"
    assert data["options"][OPT_OPERATION_MODE] == MODE_SMART_CHARGE
    assert data["options"][OPT_CHARGE_BUFFER] == 20


def test_migration_leaves_a_meter_entry_alone():
    updates = {}
    entry = SimpleNamespace(
        version=1, entry_id="meter1", title="Meter",
        data={CONF_DEVICE_TYPE: DEVICE_TYPE_METER}, options={},
    )
    hass = MagicMock()
    hass.config_entries.async_update_entry = lambda e, **kw: updates.update(kw)

    assert asyncio.run(I.async_migrate_entry(hass, entry)) is False
    assert updates["version"] == 2
    hass.config_entries.flow.async_init.assert_not_called()


def test_controller_flow_adds_a_regulation(monkeypatch):
    battery = SimpleNamespace(entry_id="battery1", title="Battery", data={"sn": "SERIAL"}, options={})
    flow = F.ZendureConfigFlow()
    flow.hass = MagicMock()
    flow._controller_targets = lambda: [battery]

    unique = {}
    created = {}

    async def set_unique_id(identity):
        unique["id"] = identity

    flow.async_set_unique_id = set_unique_id
    flow._abort_if_unique_id_configured = lambda: None
    flow.async_create_entry = lambda **kwargs: created.setdefault("entry", kwargs)

    result = asyncio.run(flow.async_step_controller({CONF_DEVICE_ENTRY: "battery1"}))
    assert result is created["entry"]
    assert unique["id"] == "controller_battery1"
    entry = created["entry"]
    assert entry["data"][CONF_DEVICE_TYPE] == DEVICE_TYPE_CONTROLLER
    assert entry["data"][CONF_DEVICE_ENTRY] == "battery1"
    assert entry["title"] == "Regulation (Battery)"


def test_controller_flow_needs_a_battery_without_a_regulation(monkeypatch):
    flow = F.ZendureConfigFlow()
    flow.hass = MagicMock()
    flow._controller_targets = lambda: []
    flow.async_abort = lambda **kwargs: kwargs

    result = asyncio.run(flow.async_step_controller(None))
    assert result == {"reason": "no_battery"}


def test_a_controller_entity_keeps_the_battery_unique_id():
    """The controller keeps the battery's id, so its history survives the move."""
    coordinator = make_coordinator()
    coordinator.firmware = None
    serial = coordinator.identity  # "test"
    ctrl_id = controller_device_id(serial)

    entity = ZendureControllerSensor(
        coordinator, CONTROLLER_DESCRIPTION, ctrl_id, CONTROLLER_MODEL,
        MagicMock(), device_name="Regulation test",
    )

    assert entity.unique_id == f"{serial}_controller_status"
    assert entity.device_info["identifiers"] == {(DOMAIN, ctrl_id)}
