"""Read-only diagnostics on stored values, including values hidden by platform defaults."""

from copy import deepcopy
from datetime import date
import json
from types import SimpleNamespace

import pytest
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.device_companion import diagnostics
from custom_components.device_companion.const import DOMAIN, INTEGRATION_VERSION


BASE = {"device_name": "私密名称", "purchase_date": "2024-02-29", "total_price": 0,
        "category": "数码产品", "kind": "asset"}
BILL = {"id": "original", "payment_type": "initial", "paid_at": "2024-02-29",
        "period_start": "2024-02-29", "period_end": "2024-03-29", "amount": 0}


async def report(options, data=BASE, states=None):
    entry = SimpleNamespace(data=deepcopy(data), options=deepcopy(options))
    hass = SimpleNamespace(states={key: SimpleNamespace(state=value) for key, value in (states or {}).items()})
    result = await diagnostics.async_get_config_entry_diagnostics(hass, entry)
    assert entry.data == data and entry.options == options
    assert result["errors"] + result["warnings"] == len(result["issues"])
    assert result["version"] == INTEGRATION_VERSION
    return result


def codes(result):
    return {item["code"] for item in result["issues"]}


@pytest.mark.parametrize("amount", [None, False, -0.01, "NaN", "Infinity", "1e5000", "私密备注", [], {}])
async def test_damaged_amount_and_nonleap_date_are_located_without_echoing_values(amount):
    result = await report({"location": "私密位置", "payment_requests": [{"id": "私密回执"}]},
                          {**BASE, "total_price": amount, "purchase_date": "2025-02-29"})
    assert {issue["path"] for issue in result["issues"]} == {"data.total_price", "data.purchase_date"}
    assert result["errors"] == 2 and "私密" not in json.dumps(result, ensure_ascii=False)


async def test_no_false_alarm_on_legacy_zero_signed_snapshots_or_archived_repair():
    repair = {"id": "r", "repair_id": "r", "operation": "record", "accessory_id": "removed",
              "repaired_on": "2024-05-01", "recorded_at": "2024-05-01", "covered": True, "cost": 0,
              "fault": "私密原因", "work": "私密记录"}
    options = {"status": "sold", "recovery_amount": 9000, "repair_history": [repair],
               "removed_repair_targets": {"removed": {"name": "旧配件", "closed_on": "2024-05-02"}},
               "lifecycle_cost_history": [
                   {"id": "old", "legacy": True, "changed_at": "", "historical_daily_cost": None, "to_status": "idle"},
                   {"id": "new", "changed_at": "2025-01-01", "historical_daily_cost": -2.25, "to_status": "sold"}],
               "consumables_list": [{"id": "manual", "tracking_mode": "manual", "linked_entity": "sensor.stale",
                                     "cycle": 15, "last_replace": "2024-03-01", "price": 0}]}
    assert not (await report(options))["issues"]
    del options["removed_repair_targets"]
    assert codes(await report(options)) == {"orphan_repair"}
    repair.update(operation="void", previous_id="orphan")
    options["lifecycle_cost_history"][1].update(historical_daily_cost=False, changed_at="bad")
    assert codes(await report(options)) == {"invalid_repairs", "orphan_repair", "invalid_daily_cost", "invalid_date"}
    assert not (await report({}, {"category": "纪念事件", "purchase_date": "2032-02-29"}))["issues"]
    assert not (await report({}, {"category": "虚拟服务", "purchase_date": "2024-01-01", "total_price": 0}))["issues"]


@pytest.mark.parametrize(("reading", "expected"), [
    ("on", None), ("off", None), ("0", None), ("100", None), ("0.01", None),
    ("NaN", "invalid_reading"), ("-1", "invalid_reading"), ("101", "invalid_reading"),
    ("unknown", "unavailable_entity"), ("unavailable", "unavailable_entity"), (None, "missing_entity"),
])
async def test_smart_and_legacy_linked_consumables(reading, expected):
    item = {"id": "private-id", "price": 0, "linked_entity": "sensor.private", "show_on_card": False}
    states = {item["linked_entity"]: reading} if reading is not None else {}
    result = await report({"consumables_list": [item]}, states=states)
    assert codes(result) == ({expected} if expected else set())
    assert "private" not in json.dumps(result)
    if expected:
        assert result["issues"][0]["path"] == "options.consumables_list[0].linked_entity"


async def test_manual_mode_boundaries_and_malformed_lists(monkeypatch):
    monkeypatch.setattr(diagnostics, "today_local", lambda: date(2026, 12, 13))
    result = await report({"consumables_list": [
        None, {"id": [], "cycle": False, "price": 0, "last_replace": "2026-12-14", "low_reminder": 42},
        {"id": "x", "price": 0, "tracking_mode": "smart_percent"},
        {"id": "x", "price": 0, "cycle": 1.5, "last_replace": "2026-12-13"}],
        "accessories_list": {}, "warranty": {"expires_on": "9999-12-31"}})
    assert codes(result) == {"invalid_row", "missing_id", "invalid_cycle", "future_start",
                              "invalid_reminder", "invalid_link", "duplicate_id", "invalid_list", "invalid_warranty"}
    assert result["warnings"] == 1
    assert any(i["path"] == "options.consumables_list[3].id" and i["label"] == "耗材 4" for i in result["issues"])


async def test_memorial_factor_is_not_a_percent_or_a_raw_value_in_report():
    data = {**BASE, "kind": "memorial", "category": "纪念珍藏"}
    options = {"linked_price_entity": "sensor.private", "story": "private story"}
    assert not (await report(options, data, {"sensor.private": "102.45"}))["issues"]
    assert codes(await report(options, data, {"sensor.private": "-1"})) == {"invalid_valuation"}
    options["linked_price_entity"] = ["sensor.private"]
    assert codes(await report(options, data)) == {"invalid_link"}
    assert (await report({}, {**data, "category": "虚拟服务"}))["issues"][0]["code"] == "category_conflict"
    result = await report({}, {**data, "kind": "private"})
    assert result["kind"] == "unknown" and "private" not in json.dumps(result)


async def test_bill_identity_dates_and_reversal_integrity_without_rounding_legacy_precision():
    data = {**BASE, "kind": "service", "category": "虚拟服务", "total_price": 12.345}
    options = {"service_payments": [{**BILL, "amount": 12.345}], "service_adjustments": [
        {"id": "fix", "bill_id": "original", "amount": -0.005, "legacy_original": 12.345,
         "corrected_amount": 12.34, "paid_at": "2024-03-01", "operation": "correction"},
        {"id": "undo", "bill_id": "original", "reverses_id": "fix", "amount": 0.005,
         "paid_at": "2024-03-02", "operation": "reversal"}]}
    result = await report(options, data)
    assert result["errors"] == 0 and codes(result) == {"legacy_precision"}
    options["service_adjustments"][1]["bill_id"] = "missing"
    options["service_charges"] = [{**BILL, "payment_type": None, "cost": 5, "period_end": "2024-01-01"}]
    options["service_payments"][0].update(amount=42, paid_at="wrong")
    assert codes(await report(options, data)) == {
        "duplicate_id", "invalid_date", "initial_mismatch", "legacy_precision",
        "orphan_adjustment", "invalid_adjustments", "reversed_period"}


async def test_action_matches_ha_download_is_read_only_and_isolated_across_reload(
        hass, enable_custom_integrations, caplog):
    options = {"consumables_list": [None, {"price": 1}, {"id": "valid", "price": 0,
                "linked_entity": "sensor.private", "tracking_mode": "smart_percent"}],
               "accessories_list": [{"id": "dup"}, {"id": "dup"}, {"id": []}]}
    entry = MockConfigEntry(domain=DOMAIN, title="Private", version=2, data=BASE, options=deepcopy(options))
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    registry = er.async_get(hass)

    def sensor(uid):
        return registry.async_get_entity_id("sensor", DOMAIN, uid)

    entity = sensor("companion_" + entry.entry_id)
    child = sensor(f"cons_{entry.entry_id}_valid")
    assert entity and child and not sensor(f"acc_{entry.entry_id}_dup") and not sensor(f"cons_{entry.entry_id}_")

    async def check(entity_id):
        return await hass.services.async_call(DOMAIN, "diagnose_record", {"entity_id": entity_id},
                                              blocking=True, return_response=True)

    result = await check(entity)
    assert result == await diagnostics.async_get_config_entry_diagnostics(hass, entry)
    assert {"missing_entity", "duplicate_id", "missing_id", "invalid_row"} <= codes(result)
    for target in (child, "sensor.not_registered"):
        with pytest.raises(ServiceValidationError):
            await check(target)
    hass.states.async_set("sensor.private", "0")
    await hass.async_block_till_done()
    assert "missing_entity" not in codes(await check(entity))
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.data == BASE and entry.options == options
    assert sensor("companion_" + entry.entry_id) == entity and sensor(f"cons_{entry.entry_id}_valid") == child
    assert "missing_entity" not in codes(await check(entity))
    warnings = [r.getMessage() for r in caplog.records if r.name == diagnostics.__name__]
    assert len(warnings) == 1 and "missing_entity" not in warnings[0] and "Private" not in warnings[0]
    assert "私密" not in warnings[0] and "private" not in warnings[0]
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_v1_migration_preserves_positions_and_unreadable_values_for_diagnosis(hass):
    from custom_components.device_companion import async_migrate_entry

    entry = MockConfigEntry(domain=DOMAIN, version=1, title="历史记录",
        data={"category": "虚拟服务", "total_price": 3, "purchase_date": "2022-01-01"},
        options={"accessories_list": [None, {"id": "a", "price": 2, "purchase_date": "2022-01-01"}],
                 "consumables_list": ["private row", {"id": "c"}], "service_payments": {"private": 9}})
    entry.add_to_hass(hass)
    assert await async_migrate_entry(hass, entry)
    assert entry.version == 2 and entry.data["kind"] == "service"
    assert entry.options["accessories_list"][0] is None and entry.options["accessories_list"][1]["id"] == "a"
    assert entry.options["consumables_list"][0] == "private row"
    assert entry.options["consumables_list"][1]["auto_record_replacement"] is False
    assert entry.options["service_payments"] == {"private": 9}
    result = await diagnostics.async_get_config_entry_diagnostics(hass, entry)
    assert {"invalid_list", "invalid_row"} <= codes(result)
    assert "private" not in json.dumps(result)


async def test_receipts_snapshots_recovery_and_service_overrefund():
    data = {**BASE, "kind": "service", "category": "虚拟服务"}
    options = {"service_payments": [BILL], "service_adjustments": [
        {"id": "a", "bill_id": "original", "operation": "refund", "amount": -0.01, "paid_at": "2024-02-29"}],
        "service_period_snapshots": [{"period_start": "2024-02-29", "period_end": "2024-03-31", "amount": 0}],
        "payment_requests": [{"id": "r", "payload": {"notes": "private"}}]}
    assert codes(await report(options, data)) == {"negative_bill"}
    options["service_adjustments"].append({"id": "b", "bill_id": "original", "operation": "reversal",
        "amount": 0.01, "paid_at": "2024-03-01", "reverses_id": "a"})
    assert not (await report(options, data))["issues"]
    options.update(payment_requests=[None], status="idle")
    options["service_period_snapshots"][0]["amount"] = -1
    checked = await report(options, data)
    assert codes(checked) == {"invalid_row", "invalid_amount", "invalid_status"}
    assert "不能据此判断是否已取消" in json.dumps(checked["issues"], ensure_ascii=False)


@pytest.mark.parametrize("period", [[], {}, "无法识别的周期"])
async def test_malformed_period_is_reported_without_losing_the_sensor(period):
    from custom_components.device_companion.sensor import DeviceCompanionSensor

    data = {**BASE, "kind": "service", "category": "虚拟服务"}
    options = {"sub_period": period, "plan_monthly_price": 10}
    sensor = DeviceCompanionSensor(SimpleNamespace(entry_id="legacy", data=data, options=options))
    sensor.hass = SimpleNamespace(states={})
    _, attributes = sensor._compute(today=date(2026, 12, 13))
    assert attributes["renewal_months"] == 1 and attributes["renewal_price"] == 10
    assert codes(await report(options, data)) == {"invalid_period"}
    assert options["sub_period"] == period


async def test_no_alert_for_500_well_formed_payments_and_legacy_snapshot():
    data = {**BASE, "kind": "service", "category": "虚拟服务"}
    options = {"sub_period": "自定义", "service_payments": [
        {**BILL, "id": str(i), "payment_type": "renewal"} for i in range(500)],
        "service_period_snapshots": [{"period_start": "2024-02-29", "period_end": "2024-03-29", "amount": 0}]}
    assert not (await report(options, data))["issues"]
