"""Exercise live subscription states and HA's in-memory SQLite history."""

from copy import deepcopy
from datetime import date
import json
from types import SimpleNamespace

import pytest
from homeassistant.components.recorder.db_schema import (
    MAX_STATE_ATTRS_BYTES,
    StateAttributes,
)
from homeassistant.components.recorder.history import get_last_state_changes
from homeassistant.core import State
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.json import json_bytes
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.components.recorder.common import (
    async_wait_recording_done,
)

from custom_components.device_companion.const import DOMAIN
from custom_components.device_companion.helpers import add_months_to_date

LISTS = {"service_payments", "service_charges", "service_adjustments"}


def subscription(count):
    start = date(1980, 1, 1)
    payments = []
    for i in range(count):
        paid = str(add_months_to_date(start, i))
        payments.append({
            "id": f"payment_{i:012d}", "payment_type": "renewal" if i else "initial",
            "amount": 10.0, "paid_at": paid, "months_covered": 1, "period_start": paid,
            "period_end": str(add_months_to_date(start, i + 1)), "description": "续订服务",
        })
    return MockConfigEntry(
        domain=DOMAIN, version=2, title="模拟订阅",
        data={"kind": "service", "device_name": "模拟订阅", "category": "虚拟服务",
              "purchase_date": str(start), "total_price": 10},
        options={"status": "active", "service_period_start": payments[-1]["period_start"],
                 "expiration_date": payments[-1]["period_end"], "service_payments": payments,
                 "service_period_months": 1, "accumulated_cost": 10 * (count - 1),
                 "sync_to_calendar": False},
    )


async def setup_sensor(hass, entry):
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return er.async_get(hass).async_get_entity_id("sensor", DOMAIN, f"companion_{entry.entry_id}")


async def last_history(hass, recorder, entity_id):
    await async_wait_recording_done(hass)
    history = await recorder.async_add_executor_job(get_last_state_changes, hass, 1, entity_id)
    return history[entity_id][-1].attributes


def encoded(state):
    event = SimpleNamespace(data={"new_state": state})
    return StateAttributes.shared_attrs_bytes_from_event(event, None)


@pytest.mark.parametrize("count", [10, 100, 500])
async def test_long_payment_history_stays_live(
    recorder_mock, hass, enable_custom_integrations, monkeypatch, count
):
    """Read the committed row as well as the state visible to the card."""
    monkeypatch.setattr("custom_components.device_companion.sensor.today_local",
                        lambda: date(2026, 12, 13))
    entry = subscription(count)
    original = deepcopy(dict(entry.options))
    entity_id = await setup_sensor(hass, entry)
    live = hass.states.get(entity_id)
    recorded = await last_history(hass, recorder_mock, entity_id)
    assert live.attributes["service_payments"] == original["service_payments"]
    assert entry.options == original
    assert live.attributes["net_investment"] == count * 10
    control = State(entity_id, live.state, dict(live.attributes))
    stored = encoded(live)
    print(f"bills={count} raw={len(json_bytes(live.attributes))} "
          f"control={len(encoded(control))} stored={len(stored)} history_keys={len(recorded)}")
    assert json.loads(stored) == recorded
    assert recorded["net_investment"] == count * 10
    assert recorded["expiration_date"] == original["expiration_date"]
    if count == 10:
        assert recorded["service_payments"] == original["service_payments"]
        assert stored == encoded(control)
    else:
        assert encoded(control) == b"{}"
        assert not LISTS.intersection(recorded)
        assert recorded["service_payment_count"] == count
        assert recorded["service_history_mode"] == "summary"
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_cross_history_limit_via_service(recorder_mock, hass, enable_custom_integrations, monkeypatch):
    """An exact fit stays intact. A charge and refund trigger reloads, not ID changes."""
    for module in ("", "sensor."):
        monkeypatch.setattr(f"custom_components.device_companion.{module}today_local",
                            lambda: date(1985, 12, 15))
    entry = subscription(72)
    entity_id = await setup_sensor(hass, entry)
    registry = er.async_get(hass)
    original = registry.async_get(entity_id)
    initial = hass.states.get(entity_id)
    padding = MAX_STATE_ATTRS_BYTES - len(json_bytes(initial.attributes))
    assert padding > 0
    options = deepcopy(dict(entry.options))
    options["service_payments"][0]["description"] += "账" * (padding // 3) + "A" * (padding % 3)
    hass.config_entries.async_update_entry(entry, options=options)
    await hass.async_block_till_done()
    boundary = hass.states.get(entity_id)
    assert len(encoded(boundary)) == MAX_STATE_ATTRS_BYTES
    recorded = await last_history(hass, recorder_mock, entity_id)
    assert recorded["service_payments"] == options["service_payments"]

    # One extra encoded byte flips only this sensor, in both directions.
    over = deepcopy(options)
    over["service_payments"][0]["description"] += "A"
    hass.config_entries.async_update_entry(entry, options=over)
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).attributes["service_history_mode"] == "summary"
    assert (await last_history(hass, recorder_mock, entity_id))["service_payment_count"] == 72
    hass.config_entries.async_update_entry(entry, options=options)
    await hass.async_block_till_done()
    assert "service_history_mode" not in hass.states.get(entity_id).attributes
    assert len(encoded(hass.states.get(entity_id))) == MAX_STATE_ATTRS_BYTES

    charge = {"entity_id": entity_id, "charge_type": "extra_quota", "cost": 12.5,
              "paid_at": "1985-12-15", "request_id": "at-limit"}
    for _ in range(2):
        await hass.services.async_call(DOMAIN, "record_service_charge", charge, blocking=True)
        await hass.async_block_till_done()
    assert len(entry.options["service_charges"]) == 1
    recorded = await last_history(hass, recorder_mock, entity_id)
    assert not LISTS.intersection(recorded)
    assert recorded["service_payment_count"] == 72
    assert recorded["service_charge_count"] == 1
    assert recorded["service_adjustment_count"] == 0
    assert recorded["net_investment"] == 732.5

    await hass.services.async_call(DOMAIN, "adjust_service_bill", {
        "entity_id": entity_id, "bill_id": entry.options["service_charges"][0]["id"],
        "operation": "refund", "cost": 2.5, "description": "部分退款", "request_id": "refund",
    }, blocking=True)
    await hass.async_block_till_done()
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    recorded = await last_history(hass, recorder_mock, entity_id)
    live = hass.states.get(entity_id).attributes
    assert recorded["net_investment"] == live["net_investment"] == 730
    assert recorded["service_adjustment_total"] == -2.5
    assert recorded["service_adjustment_count"] == 1
    assert not LISTS.intersection(recorded)
    assert live["service_payments"] == options["service_payments"]
    assert all(live[key] == entry.options[key] for key in LISTS)
    assert "payment_requests" not in live
    current = registry.async_get(entity_id)
    assert current.unique_id == original.unique_id == f"companion_{entry.entry_id}"
    assert current.id == original.id and current.device_id == original.device_id
    assert current.device_id is not None
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.parametrize("field", ["service_charges", "service_adjustments"])
async def test_history_uses_bytes_and_filters_invalid_rows(
    hass, enable_custom_integrations, field
):
    """A single long list can overflow even with very few primary payments."""
    base = subscription(1)
    rows = [{
        "id": f"bill_{i}", "bill_id": "payment_000000000000", "amount": 0, "cost": 0,
        "paid_at": "1980-01-01", "description": "中文" * 65,
    } for i in range(40)]
    entry = MockConfigEntry(
        domain=DOMAIN, version=2, title=base.title, data=dict(base.data),
        options={**base.options, field: [None, 1, [], *rows]},
    )
    entity_id = await setup_sensor(hass, entry)
    live = hass.states.get(entity_id)
    assert live.attributes[field] == rows
    assert len(json.dumps(dict(live.attributes), ensure_ascii=False)) < MAX_STATE_ATTRS_BYTES
    assert len(json_bytes(live.attributes)) > MAX_STATE_ATTRS_BYTES
    history = json.loads(encoded(live))
    assert history[field[:-1] + "_count"] == len(rows)
    assert not LISTS.intersection(history)
    assert entry.options[field][:3] == [None, 1, []]
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_history_policy_is_per_entry_and_restored(recorder_mock, hass, enable_custom_integrations):
    """No global exclusion, no edits to records, and re-evaluate after a reload."""
    long = subscription(100)
    short = subscription(10)
    long_id = await setup_sensor(hass, long)
    short_id = await setup_sensor(hass, short)
    assert long_id != short_id
    long_history = await last_history(hass, recorder_mock, long_id)
    short_history = await last_history(hass, recorder_mock, short_id)
    assert long_history["service_payment_count"] == 100
    assert not LISTS.intersection(long_history)
    assert short_history["service_payments"] == short.options["service_payments"]
    assert "service_history_mode" not in short_history
    original = deepcopy(dict(short.options))
    # Even the reduced attributes would be too large. Do not truncate other data.
    story = "超长历史备注" * 1200
    hass.config_entries.async_update_entry(short, options={**original, "story": story})
    await hass.async_block_till_done()
    huge = hass.states.get(short_id)
    assert huge.attributes["service_history_mode"] == "oversized"
    assert huge.attributes["story"] == story
    assert huge.attributes["service_payments"] == original["service_payments"]
    assert encoded(huge) == b"{}"
    hass.config_entries.async_update_entry(short, options=original)
    await hass.async_block_till_done()
    restored = await last_history(hass, recorder_mock, short_id)
    assert restored["service_payments"] == original["service_payments"]
    assert "service_history_mode" not in restored
    assert (await last_history(hass, recorder_mock, long_id)) == long_history
    for entry in (long, short):
        assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_repairs_keep_summary_in_recorder_and_details_live(
    recorder_mock, hass, enable_custom_integrations, monkeypatch
):
    """An expanding repair log must not evict unrelated history attributes."""
    monkeypatch.setattr("custom_components.device_companion.sensor.today_local",
                        lambda: date(2026, 12, 13))
    rows = [
        {"id": f"r{i}", "repair_id": f"r{i}", "accessory_id": "", "target_name": "设备",
         "operation": "record", "repaired_on": "2026-12-01", "recorded_at": "2026-12-13",
         "work": "上门检修" * 30, "fault": "接口故障", "cost": 1.23, "covered": False}
        for i in range(100)
    ]
    entry = MockConfigEntry(
        domain=DOMAIN, version=2, title="设备",
        data={"kind": "asset", "device_name": "设备", "purchase_date": "2026-11-01", "total_price": 100},
        options={"repair_history": rows, "warranty": {"expires_on": "2027-01-01"}},
    )
    entity_id = await setup_sensor(hass, entry)
    live = hass.states.get(entity_id)
    assert live.attributes["repair_history"] == rows
    assert len(json_bytes(live.attributes)) > MAX_STATE_ATTRS_BYTES
    stored = await last_history(hass, recorder_mock, entity_id)
    assert stored == json.loads(encoded(live)) and "repair_history" not in stored
    assert stored["repair_count"] == 100 and stored["repair_cost"] == 123
    assert stored["warranty"]["days_left"] == 19 and stored["net_investment"] == 223
    assert await hass.config_entries.async_unload(entry.entry_id)
