"""Exercise midnight updates through HA timers, including reload and unload."""

import asyncio
from collections import Counter
from copy import deepcopy
from datetime import datetime, timedelta
import threading

import pytest
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import callback
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.device_companion.const import DOMAIN
from custom_components.device_companion.sensor import (
    AccessorySensor,
    ConsumableSensor,
    DeviceCompanionSensor,
)


def make_entry(*, kind="asset", status="active"):
    return MockConfigEntry(
        domain=DOMAIN,
        version=2,
        title="午夜回归",
        data={
            "kind": kind,
            "category": "虚拟服务" if kind == "service" else "数码产品",
            "device_name": "午夜回归",
            "purchase_date": "2026-10-01",
            "total_price": 1200,
        },
        options={
            "sync_to_calendar": False,
            "status": "active",
            "expiration_date": "2026-10-21",
            "accessories_list": [{
                "id": "case",
                "name": "附件",
                "price": 120,
                "purchase_date": "2026-10-01",
                "status": status,
                "status_changed_at": "2026-10-20",
                "expiration_date": "2026-10-21",
                "follow_main_renewal": False,
            }],
            "consumables_list": [{
                "id": "filter",
                "name": "滤芯",
                "price": 30,
                "cycle": 30,
                "last_replace": "2026-10-01",
                "tracking_mode": "manual",
                "accumulated_cost": 30,
            }],
        },
    )


def entity_ids(hass, entry):
    registry = er.async_get(hass)
    return {
        name: registry.async_get_entity_id("sensor", DOMAIN, unique)
        for name, unique in {
            "main": f"companion_{entry.entry_id}",
            "accessory": f"acc_{entry.entry_id}_case",
            "consumable": f"cons_{entry.entry_id}_filter",
        }.items()
    }


def observe_writes(monkeypatch):
    """Observe real writes without changing how HA classifies the timer callback."""
    writes = []
    loop = asyncio.get_running_loop()
    loop_thread = threading.get_ident()
    for cls in (DeviceCompanionSensor, ConsumableSensor, AccessorySensor):
        original = cls.async_write_ha_state

        @callback
        def record(self, _original=original):
            writes.append((self.entity_id, threading.get_ident()))
            assert threading.get_ident() == loop_thread, "state write outside HA loop"
            assert asyncio.get_running_loop() is loop
            return _original(self)

        monkeypatch.setattr(cls, "async_write_ha_state", record)
    return writes


async def advance(hass, freezer, moment):
    freezer.move_to(moment)
    async_fire_time_changed(hass, moment)
    await hass.async_block_till_done(wait_background_tasks=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("zone", ["Asia/Shanghai", "America/New_York"])
@pytest.mark.parametrize("status", ["active", "idle", "sold"])
async def test_local_midnight_updates_on_loop_without_changing_records(
    hass, enable_custom_integrations, freezer, monkeypatch, caplog, zone, status
):
    await hass.config.async_set_time_zone(zone)
    start = datetime(2026, 10, 21, 23, 59, 50, tzinfo=dt_util.DEFAULT_TIME_ZONE)
    freezer.move_to(start)
    writes = observe_writes(monkeypatch)
    entry = make_entry(status=status)
    before = deepcopy((dict(entry.data), dict(entry.options)))
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    ids = entity_ids(hass, entry)
    assert all(ids.values())
    assert hass.states.get(ids["accessory"]).state == ("19" if status == "sold" else "20")
    writes.clear()

    await advance(hass, freezer, start + timedelta(seconds=25))

    assert Counter(entity_id for entity_id, _ in writes) == Counter(ids.values())
    assert len({thread for _, thread in writes}) == 1
    assert hass.states.get(ids["main"]).state == "21"
    assert hass.states.get(ids["accessory"]).state == ("19" if status == "sold" else "21")
    assert hass.states.get(ids["consumable"]).state == "30"
    assert hass.states.get(ids["accessory"]).attributes["net_investment"] == 120
    assert (dict(entry.data), dict(entry.options)) == before
    assert "state write outside HA loop" not in caplog.text
    assert "Error doing job" not in caplog.text
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.asyncio
async def test_midnight_perk_expiry_refreshes_without_mutating_stored_status(
    hass, enable_custom_integrations, freezer, monkeypatch, caplog
):
    await hass.config.async_set_time_zone("Asia/Shanghai")
    start = datetime(2026, 10, 21, 23, 59, 50, tzinfo=dt_util.DEFAULT_TIME_ZONE)
    freezer.move_to(start)
    observe_writes(monkeypatch)
    entry = make_entry(kind="service")
    before = deepcopy((dict(entry.data), dict(entry.options)))
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    accessory = entity_ids(hass, entry)["accessory"]
    assert hass.states.get(accessory).attributes["status"] == "active"

    await advance(hass, freezer, start + timedelta(seconds=25))

    state = hass.states.get(accessory)
    assert state.state == "20"
    assert state.attributes["status"] == "expired"
    assert state.attributes["stored_status"] == "active"
    assert (dict(entry.data), dict(entry.options)) == before
    assert "Error doing job" not in caplog.text
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.asyncio
async def test_midnight_reload_unload_and_setup_keep_one_listener_and_identity(
    hass, enable_custom_integrations, freezer, monkeypatch, caplog
):
    await hass.config.async_set_time_zone("Asia/Shanghai")
    start = datetime(2026, 10, 21, 23, 59, 50, tzinfo=dt_util.DEFAULT_TIME_ZONE)
    freezer.move_to(start)
    writes = observe_writes(monkeypatch)
    first, second = make_entry(), make_entry()
    for entry in (first, second):
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    first_ids, second_ids = entity_ids(hass, first), entity_ids(hass, second)
    registry = er.async_get(hass)
    identities = {
        entity_id: (registry.async_get(entity_id).unique_id, registry.async_get(entity_id).device_id)
        for entity_id in (*first_ids.values(), *second_ids.values())
    }
    before = deepcopy([(dict(e.data), dict(e.options)) for e in (first, second)])
    for _ in range(3):
        assert await hass.config_entries.async_reload(first.entry_id)
        await hass.async_block_till_done()
    writes.clear()
    await advance(hass, freezer, start + timedelta(seconds=25))
    assert Counter(entity_id for entity_id, _ in writes) == Counter(identities.keys())

    assert await hass.config_entries.async_unload(first.entry_id)
    await hass.async_block_till_done()
    writes.clear()
    await advance(hass, freezer, start + timedelta(days=1, seconds=25))
    assert Counter(entity_id for entity_id, _ in writes) == Counter(second_ids.values())
    assert all(hass.states.get(entity_id).state == STATE_UNAVAILABLE for entity_id in first_ids.values())

    assert await hass.config_entries.async_setup(first.entry_id)
    await hass.async_block_till_done()
    assert entity_ids(hass, first) == first_ids
    assert hass.states.get(first_ids["accessory"]).state == "22"
    writes.clear()
    await advance(hass, freezer, start + timedelta(days=2, seconds=25))
    assert Counter(entity_id for entity_id, _ in writes) == Counter(identities.keys())
    assert hass.states.get(first_ids["accessory"]).state == "23"
    assert [(dict(e.data), dict(e.options)) for e in (first, second)] == before
    assert {
        entity_id: (registry.async_get(entity_id).unique_id, registry.async_get(entity_id).device_id)
        for entity_id in identities
    } == identities
    assert "Error doing job" not in caplog.text
    for entry in (first, second):
        assert await hass.config_entries.async_unload(entry.entry_id)
