"""Idle boundaries observe the existing cost calculation, never replace it."""

import asyncio
from copy import deepcopy
from datetime import date
from types import SimpleNamespace

import pytest

import custom_components.device_companion as integration
from custom_components.device_companion.const import CONF_LIFECYCLE_COST_HISTORY as HISTORY
from custom_components.device_companion.lifecycle import record_lifecycle_change
from custom_components.device_companion.sensor import DeviceCompanionSensor


@pytest.fixture
def asset(monkeypatch):
    entry = SimpleNamespace(entry_id="phone", data={
        "kind": "asset", "device_name": "手机", "category": "数码产品",
        "purchase_date": "2026-10-01", "total_price": 12000,
        "is_installment": True, "installment_months": 24, "installment_interest": 120,
    }, options={"status": "active", "early_payoff": True, "early_payoff_fee": 30,
        "consumables_list": [{"id": "film", "name": "贴膜", "price": 100,
            "accumulated_cost": 300, "cycle": 90, "last_replace": "2026-10-01"}],
        "accessories_list": [{"id": "case", "name": "壳", "price": 220,
            "purchase_date": "2026-10-10", "status": "active", "compat": "keep"}],
        "unknown_field": {"keep": True}})

    class Entries:
        def async_get_entry(self, entry_id):
            return entry if entry_id == entry.entry_id else None

        def async_update_entry(self, target, **changes):
            for key, value in changes.items():
                setattr(target, key, value)

    hass = SimpleNamespace(data={"device_companion":{"entry_locks":{}}}, states={}, config_entries=Entries())

    async def service_call(domain, service, data, *, blocking):
        assert domain == "device_companion" and service == "set_lifecycle" and blocking
        await integration._handle_set_lifecycle(hass, SimpleNamespace(data=data))

    hass.services = SimpleNamespace(async_call=service_call)

    async def resolve(_hass, _entity_id):
        return entry

    monkeypatch.setattr(integration, "_resolve_target_entry", resolve)
    monkeypatch.setattr(integration, "today_local", lambda: date(2026, 10, 21))
    return hass, entry


def compute(hass, entry, day):
    sensor = DeviceCompanionSensor(entry)
    sensor.hass = hass
    return sensor._compute(today=day)


def change(hass, entry, status, day):
    entry.options = record_lifecycle_change(hass, entry, entry.options, status, changed_at=day)
    return entry.options.get(HISTORY, [])


def test_snapshot_uses_original_component_divisors_and_is_a_copy(asset):
    hass, entry = asset
    before = deepcopy(entry.options)
    result = record_lifecycle_change(hass, entry, entry.options, "idle", changed_at=date(2026, 10, 21))
    assert entry.options == before
    assert result[HISTORY][0]["historical_daily_cost"] == round(12450 / 20 + 220 / 11, 2)
    assert result["accessories_list"] == before["accessories_list"]
    assert result["consumables_list"] == before["consumables_list"]
    assert result["unknown_field"] == before["unknown_field"]


def test_idle_continues_and_future_edits_never_recompute_nodes(asset):
    hass, entry = asset
    nodes = deepcopy(change(hass, entry, "idle", date(2026, 10, 21)))
    now = compute(hass, entry, date(2026, 10, 21))[1]["historical_daily_cost"]
    later = compute(hass, entry, date(2026, 11, 20))[1]["historical_daily_cost"]
    assert later < now and entry.options[HISTORY] == nodes
    entry.data["total_price"] += 100
    entry.options["consumables_list"][0]["accumulated_cost"] += 100
    compute(hass, entry, date(2026, 11, 20))
    assert entry.options[HISTORY] == nodes
    restored = change(hass, entry, "active", date(2026, 11, 20))
    assert restored[0] == nodes[0] and len(restored) == 2
    assert restored[1]["from_status"] == "idle" and restored[1]["to_status"] == "active"
    assert restored[1]["historical_daily_cost"] == compute(hass, entry, date(2026, 11, 20))[1]["historical_daily_cost"]
    assert entry.data["purchase_date"] == "2026-10-01"


@pytest.mark.parametrize("day,purchase", [("2026-10-21", "2026-10-21"),
    ("2026-10-21", "2026-11-01"), ("2024-02-29", "2024-02-28"),
    ("2025-03-01", "2024-02-29")])
def test_date_boundaries_preserve_calculation(asset, day, purchase):
    hass, entry = asset
    entry.data["purchase_date"] = purchase
    parsed = date.fromisoformat(day)
    expected = compute(hass, entry, parsed)[1]["historical_daily_cost"]
    assert change(hass, entry, "idle", parsed)[0]["historical_daily_cost"] == expected


def test_repeated_same_day_transitions_have_stable_unique_ids(asset):
    hass, entry = asset
    day = date(2026, 10, 21)
    original = deepcopy(change(hass, entry, "idle", day))
    assert change(hass, entry, "idle", day) == original
    change(hass, entry, "active", day)
    nodes = change(hass, entry, "idle", day)
    assert len(nodes) == 3 and len({node["id"] for node in nodes}) == 3
    assert nodes[0] == original[0]
    # Reading attributes, re-instantiating after restart, or normalizing the
    # same current state may not write/duplicate historical observations.
    published = compute(hass, entry, day)[1][HISTORY]
    published[0]["historical_daily_cost"] = 0
    assert entry.options[HISTORY][0] == original[0]
    assert change(hass, entry, "idle", day) == nodes


@pytest.mark.parametrize("old_date,expected", [("2026-09-10", "2026-09-10"),
    ("bad", ""), (None, "")])
def test_legacy_idle_never_invents_historical_money(asset, old_date, expected):
    hass, entry = asset
    entry.options.update(status="idle", status_changed_at=old_date)
    compute(hass, entry, date(2026, 10, 21))
    assert HISTORY not in entry.options
    nodes = change(hass, entry, "active", date(2026, 10, 21))
    assert len(nodes) == 2 and nodes[0]["changed_at"] == expected
    assert nodes[0]["historical_daily_cost"] is None
    assert nodes[0]["legacy"] is True and nodes[1]["historical_daily_cost"] is not None


@pytest.mark.parametrize("price", [0, -20])
def test_zero_and_existing_negative_daily_cost_are_not_missing(asset, price):
    hass, entry = asset
    entry.data.update(total_price=0, is_installment=False)
    entry.options.update(accessories_list=[], consumables_list=[])
    if price < 0:
        # Preserve the established negative net accessory contribution when
        # recovery exceeds original investment; do not clamp or alter money.
        entry.options["accessories_list"] = [{"id":"sold", "price":0, "status":"sold",
            "recovery_amount":20, "purchase_date":"2026-10-01", "status_changed_at":"2026-10-21"}]
    amount = change(hass, entry, "idle", date(2026, 10, 21))[0]["historical_daily_cost"]
    assert amount == (0 if price == 0 else -1)


def test_no_history_for_non_asset_or_non_idle_boundary(asset):
    hass, entry = asset
    assert not change(hass, entry, "sold", date(2026, 10, 21))
    entry.data["kind"] = "memorial"
    assert not change(hass, entry, "idle", date(2026, 10, 22))
    assert HISTORY not in entry.options


@pytest.mark.asyncio
async def test_service_serializes_retries_and_legacy_restore(asset):
    hass, entry = asset
    call = SimpleNamespace(data={"entity_id":"sensor.phone", "status":"idle"})
    await asyncio.gather(*(integration._handle_set_lifecycle(hass, call) for _ in range(3)))
    assert len(entry.options[HISTORY]) == 1
    first = deepcopy(entry.options[HISTORY][0])
    await integration._handle_legacy_quick_action(hass, SimpleNamespace(data={
        "entity_id":"sensor.phone", "action":"set_lifecycle", "status":"active"}))
    assert len(entry.options[HISTORY]) == 2 and entry.options[HISTORY][0] == first


@pytest.mark.asyncio
async def test_service_snapshot_uses_fresh_data_after_waiting_for_lock(asset):
    hass, entry = asset
    lock = asyncio.Lock()
    hass.data["device_companion"] = {"entry_locks": {entry.entry_id:lock}}
    await lock.acquire()
    task = asyncio.create_task(integration._handle_set_lifecycle(hass,
        SimpleNamespace(data={"entity_id":"sensor.phone", "status":"idle"})))
    await asyncio.sleep(0)
    entry.data = {**entry.data, "total_price":15000}
    entry.options = {**entry.options, "concurrent_field":"kept"}
    lock.release()
    await task
    assert entry.options["concurrent_field"] == "kept"
    assert entry.options[HISTORY][0]["historical_daily_cost"] == compute(hass, entry, date(2026,10,21))[1]["historical_daily_cost"]


@pytest.mark.asyncio
async def test_snapshot_failure_is_atomic_and_retry_is_safe(asset, monkeypatch):
    hass, entry = asset
    before = deepcopy(entry.options)
    original = DeviceCompanionSensor._compute

    def failed(*args, **kwargs):
        raise ValueError("synthetic calculator failure")

    monkeypatch.setattr(DeviceCompanionSensor, "_compute", failed)
    call = SimpleNamespace(data={"entity_id":"sensor.phone", "status":"idle"})
    with pytest.raises(ValueError, match="synthetic"):
        await integration._handle_set_lifecycle(hass, call)
    assert entry.options == before
    monkeypatch.setattr(DeviceCompanionSensor, "_compute", original)
    await integration._handle_set_lifecycle(hass, call)
    assert len(entry.options[HISTORY]) == 1


def test_legacy_unknown_fields_and_prior_nodes_survive_later_changes(asset):
    hass, entry = asset
    entry.options[HISTORY] = [{"id":"old", "changed_at":"2026-09-01", "to_status":"idle",
        "historical_daily_cost":42, "future_compat":{"keep":True}}]
    old = deepcopy(entry.options[HISTORY][0])
    nodes = change(hass, entry, "idle", date(2026,10,21))
    assert nodes[0] == old and len(nodes) == 2
