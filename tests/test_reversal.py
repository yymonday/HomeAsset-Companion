"""Append-only reversals through Home Assistant's actual service registry."""

import asyncio
from copy import deepcopy
from datetime import date
from decimal import Decimal

import pytest
import voluptuous as vol
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

import custom_components.device_companion as integration
from custom_components.device_companion.const import DOMAIN

PREVIEW = "preview_adjustment_reversal"
REVERSE = "reverse_service_adjustment"


@pytest.fixture
async def subscription(hass, enable_custom_integrations, monkeypatch):
    for module in ("", "sensor."):
        monkeypatch.setattr(f"custom_components.device_companion.{module}today_local",
                            lambda: date(2026, 12, 13))
    gift = {"id": "gift", "name": "随主订阅", "price": 0, "status": "active",
            "purchase_date": "2026-12-02", "service_period_start": "2026-12-02",
            "expiration_date": "2027-01-09", "follow_main_renewal": True}
    entry = MockConfigEntry(
        domain=DOMAIN, version=2, title="测试订阅",
        data={"kind": "service", "device_name": "测试订阅", "category": "虚拟服务",
              "purchase_date": "2026-12-01", "total_price": 100},
        options={
            "status": "active", "sync_to_calendar": False, "service_period_months": 1,
            "service_period_start": "2026-12-01", "expiration_date": "2027-01-09",
            "current_period_cost": 100, "plan_monthly_price": 100, "accumulated_cost": 0,
            "service_payments": [{
                "id": "first", "payment_type": "initial", "amount": 100, "months_covered": 1,
                "paid_at": "2026-12-01", "period_start": "2026-12-01", "period_end": "2027-01-01",
            }],
            "accessories_list": [
                gift, {**gift, "id": "solo", "name": "独立", "follow_main_renewal": False},
                {**gift, "id": "ended", "name": "已停", "status": "canceled"},
            ],
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    entity = er.async_get(hass).async_get_entity_id("sensor", DOMAIN, f"companion_{entry.entry_id}")
    assert entity
    yield entry, entity
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def action(hass, entity, name, **data):
    response = await hass.services.async_call(
        DOMAIN, name, {"entity_id": entity, **data}, return_response=name == PREVIEW, blocking=True
    )
    await hass.async_block_till_done()
    return response


async def adjust(hass, subscription, op, cost, key, bill_id="first", **extra):
    entry, entity = subscription
    await action(hass, entity, "adjust_service_bill", operation=op, cost=cost, bill_id=bill_id,
                 request_id=key, description="核对", **extra)
    return deepcopy(entry.options["service_adjustments"][-1])


async def preview(hass, subscription, row, key="undo"):
    entry, entity = subscription
    original = deepcopy(dict(entry.options))
    ids = {"bill_id": row["bill_id"], "adjustment_id": row["id"]}
    plan = await action(hass, entity, PREVIEW, **ids)
    assert dict(entry.options) == original
    assert len(plan["expected_revision"]) == 64
    return plan, {**ids, "expected_revision": plan["expected_revision"],
                  "description": "重复登记", "request_id": key}


async def test_reverse_refund_then_correction_with_retries_and_limits(hass, subscription):
    entry, entity = subscription
    reg = er.async_get(hass)
    identity = reg.async_get(entity)
    data = deepcopy(dict(entry.data))
    bills = deepcopy(entry.options["service_payments"])
    correction = await adjust(hass, subscription, "correction", 120, "c")
    refund = await adjust(hass, subscription, "refund", 10, "r")
    with pytest.raises(ServiceValidationError, match="最近"):
        await preview(hass, subscription, correction)
    plan, submit = await preview(hass, subscription, refund)
    assert Decimal(plan["previous_amount"]) == 110 and Decimal(plan["restored_amount"]) == 120
    await asyncio.gather(*(action(hass, entity, REVERSE, **submit) for _ in range(2)))
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    await action(hass, entity, REVERSE, **submit)
    rows = entry.options["service_adjustments"]
    assert rows[:2] == [correction, refund] and len(rows) == 3
    assert rows[2]["operation"] == "reversal" and rows[2]["reverses_id"] == refund["id"]
    assert rows[2]["amount"] == 10
    assert hass.states.get(entity).attributes["current_monthly_cost"] == 120
    with pytest.raises(ServiceValidationError, match="另一笔"):
        await action(hass, entity, REVERSE, **{**submit, "description": "另一原因"})
    for invalid in (rows[-1], refund):
        with pytest.raises(ServiceValidationError, match="最近"):
            await preview(hass, subscription, invalid)
    _, submit = await preview(hass, subscription, correction, "undo-c")
    await action(hass, entity, REVERSE, **submit)
    state = hass.states.get(entity).attributes
    assert state["net_investment"] == state["current_period_cost"] == 100
    assert state["service_adjustment_total"] == 0
    assert [item["amount"] for item in state["service_adjustments"]] == [20, -10, 10, -20]
    assert entry.data == data and entry.options["service_payments"] == bills
    after = reg.async_get(entity)
    assert after.id == identity.id and after.unique_id == identity.unique_id
    assert after.device_id == identity.device_id and after.device_id
    await adjust(hass, subscription, "correction", 90, "recorrect")
    with pytest.raises(ServiceValidationError, match="剩余净额"):
        await adjust(hass, subscription, "refund", 91, "over")
    await adjust(hass, subscription, "refund", 90, "full")
    assert hass.states.get(entity).attributes["net_investment"] == 0


async def test_one_winner_and_stale_preview_after_intervening_adjustments(hass, subscription):
    entry, entity = subscription
    refund = await adjust(hass, subscription, "refund", 25, "r1")
    _, old = await preview(hass, subscription, refund)
    second = await adjust(hass, subscription, "refund", 15, "r2")
    _, submit = await preview(hass, subscription, second, "u2")
    results = await asyncio.gather(*(
        action(hass, entity, REVERSE, **{**submit, "request_id": key}) for key in ("a", "b")
    ), return_exceptions=True)
    assert sum(result is None for result in results) == 1
    assert sum(isinstance(result, ServiceValidationError) for result in results) == 1
    prior = deepcopy(dict(entry.options))
    with pytest.raises(ServiceValidationError, match="重新预览"):
        await action(hass, entity, REVERSE, **old)
    assert entry.options == prior
    assert len(entry.options["payment_requests"]) == 3
    assert hass.states.get(entity).attributes["net_investment"] == 75


async def test_restore_corrected_period_and_gifts_without_touching_unrelated_edits(hass, subscription):
    entry, entity = subscription
    before = deepcopy(dict(entry.options))
    row = await adjust(hass, subscription, "correction", 125, "new-date", corrected_paid_at="2026-12-09")
    assert entry.options["expiration_date"] == "2027-01-09"
    assert entry.options["accessories_list"][0]["service_period_start"] == "2026-12-09"
    plan, submit = await preview(hass, subscription, row)
    assert plan["changed_perks"] == 1 and plan["restored_paid_at"] == "2026-12-01"
    options = deepcopy(dict(entry.options))
    options["accessories_list"][0]["name"] = "新名称"
    hass.config_entries.async_update_entry(entry, options=options)
    await hass.async_block_till_done()
    await action(hass, entity, REVERSE, **submit)
    restored = entry.options
    for key in ("current_period_cost", "expiration_date", "service_period_start",
                "service_period_months", "service_period_days", "service_payments"):
        assert restored.get(key) == before.get(key)
    assert restored["accessories_list"][1:] == before["accessories_list"][1:]
    gift = restored["accessories_list"][0]
    assert gift["name"] == "新名称" and gift["service_period_start"] == "2026-12-02"
    assert [h["source"] for h in gift["renewal_history"]] == ["main_date_correction", "main_date_reversal"]
    assert restored["service_adjustments"][0] == row
    attrs = hass.states.get(entity).attributes
    assert attrs["service_payments"] == before["service_payments"]
    assert attrs["net_investment"] == 100 and "payment_requests" not in attrs


async def test_later_renewal_cannot_be_overwritten_by_old_date_reversal(hass, subscription):
    entry, entity = subscription
    row = await adjust(hass, subscription, "correction", 100, "date", corrected_paid_at="2026-12-10")
    plan, stale = await preview(hass, subscription, row)
    assert plan["previous_expiration"] == "2027-01-10" and plan["expiration_date"] == "2027-01-09"
    await action(hass, entity, "renew_service", request_id="renew", months=1, cost=80)
    after_renew = deepcopy(dict(entry.options))
    with pytest.raises(ServiceValidationError, match="重新预览"):
        await action(hass, entity, REVERSE, **stale)
    assert entry.options == after_renew
    plan, submit = await preview(hass, subscription, row)
    assert plan["expiration_date"] == plan["previous_expiration"] == after_renew["expiration_date"]
    await action(hass, entity, REVERSE, **submit)
    for key in ("service_payments", "expiration_date", "service_period_start", "accessories_list"):
        assert entry.options[key] == after_renew[key]
    assert hass.states.get(entity).attributes["service_payments"][0]["paid_at"] == "2026-12-01"


@pytest.mark.parametrize("changed", ["expiry", "benefit", "missing_receipt", "corrupt_snapshot"])
async def test_date_reversal_requires_proof_and_never_partially_updates(hass, subscription, changed):
    entry, entity = subscription
    row = await adjust(hass, subscription, "correction", 110, "fix", corrected_paid_at="2026-12-08")
    _, submit = await preview(hass, subscription, row)
    options = deepcopy(dict(entry.options))
    if changed == "expiry":
        options["expiration_date"] = "2027-05-01"
    elif changed == "benefit":
        options["accessories_list"][0].update(follow_main_renewal=False, expiration_date="2028-01-01")
    elif changed == "missing_receipt":
        options["payment_requests"][0].pop("result")
    else:
        options["payment_requests"][0]["result"]["before"]["main"]["current_period_cost"] = -20
    hass.config_entries.async_update_entry(entry, options=options)
    await hass.async_block_till_done()
    before = deepcopy(dict(entry.options))
    with pytest.raises(ServiceValidationError):
        await action(hass, entity, REVERSE, **submit)
    assert entry.options == before


async def test_legacy_subcent_reversal_restores_exact_original_and_confirmation(hass, subscription):
    entry, entity = subscription
    charge = {"id": "addon", "charge_type": "extra_quota", "cost": 12.345,
              "paid_at": "2026-12-03", "period_start": "2026-12-01", "period_end": "2026-12-31"}
    options = {**entry.options, "service_charges": [charge], "accumulated_cost": 12.345}
    hass.config_entries.async_update_entry(entry, options=options)
    await hass.async_block_till_done()
    initial = hass.states.get(entity).attributes
    row = await adjust(hass, subscription, "correction", 10, "fix", "addon",
                       confirmed_original_amount="12.345", corrected_paid_at="2026-12-06")
    plan, submit = await preview(hass, subscription, row)
    assert plan["restored_amount"] == "12.345" and plan["delta"] == "2.345"
    assert plan["previous_expiration"] == plan["expiration_date"]
    await action(hass, entity, REVERSE, **submit)
    assert entry.options["service_adjustments"][-1]["amount"] == 2.345
    state = hass.states.get(entity).attributes
    assert state["service_charges"] == [charge]
    for key in ("current_period_total_cost", "current_month_extra_cost", "net_investment"):
        assert state[key] == initial[key]
    with pytest.raises(ServiceValidationError, match="核对原值"):
        await adjust(hass, subscription, "refund", 1, "no-confirm", "addon")
    await adjust(hass, subscription, "correction", 11, "fix-again", "addon",
                 confirmed_original_amount="12.345")
    await adjust(hass, subscription, "refund", 11, "refund", "addon")
    assert hass.states.get(entity).attributes["net_investment"] == 100


async def test_unknown_ids_invalid_input_and_corrupted_ledger(hass, subscription):
    entry, entity = subscription
    row = await adjust(hass, subscription, "refund", 1, "refund")
    _, payload = await preview(hass, subscription, row)
    before = deepcopy(dict(entry.options))
    for change in ({"bill_id": "wrong"}, {"adjustment_id": "missing"}, {"expected_revision": "a"*64}):
        with pytest.raises(ServiceValidationError):
            await action(hass, entity, REVERSE, **{**payload, **change})
    with pytest.raises(ServiceValidationError):
        await action(hass, "sensor.unknown_companion", REVERSE, **payload)
    for change in ({"cost": 20}, {"description": "  "}, {"expected_revision": "bad"},
                   {"request_id": "   "}, {"bill_id": False}):
        with pytest.raises(vol.Invalid):
            integration.REVERSE_ADJUSTMENT_SCHEMA({"entity_id": entity, **payload, **change})
    assert entry.options == before
    await action(hass, entity, REVERSE, **payload)
    damaged = deepcopy(dict(entry.options))
    damaged["service_adjustments"][-1]["amount"] = 99
    hass.config_entries.async_update_entry(entry, options=damaged)
    await hass.async_block_till_done()
    with pytest.raises(ServiceValidationError, match="撤销记录"):
        await adjust(hass, subscription, "refund", 5, "next")
    assert entry.options == damaged


async def test_two_date_changes_reverse_in_order_with_calendar_and_reminder_reset(
    hass, subscription, monkeypatch
):
    from custom_components.device_companion.calendar import DeviceCompanionCalendar

    entry, entity = subscription
    first = await adjust(hass, subscription, "correction", 130, "date1", corrected_paid_at="2026-12-11")
    second = await adjust(hass, subscription, "correction", 125, "date2", corrected_paid_at="2026-12-12")
    dismissed = []
    monkeypatch.setattr(integration.persistent_notification, "async_dismiss",
                        lambda _hass, name: dismissed.append(name))
    sent = {"expiration": "2027-01-12", "thresholds": [7]}
    assert DeviceCompanionCalendar(entry)._build_events(date(2027, 1, 1), date(2027, 1, 31)) == []
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, "expiry_reminder_sent": sent, "sync_to_calendar": True}
    )
    await hass.async_block_till_done()
    for row, net, end in [(second, 130, "2027-01-11"), (first, 100, "2027-01-09")]:
        plan, payload = await preview(hass, subscription, row, "undo-" + row["id"])
        assert plan["expiration_date"] == end
        await action(hass, entity, REVERSE, **payload)
        assert "expiry_reminder_sent" not in entry.options
        assert entry.options["expiration_date"] == end
        assert entry.options["accessories_list"][0]["expiration_date"] == end
        assert hass.states.get(entity).attributes["net_investment"] == net
        events = DeviceCompanionCalendar(entry)._build_events(date(2027, 1, 1), date(2027, 1, 31))
        assert [event.start for event in events] == sorted(
            [date.fromisoformat(end), date.fromisoformat(end), date(2027, 1, 9)]
        )
        assert all(event.end.toordinal() == event.start.toordinal() + 1 for event in events)
    assert dismissed == [f"device_companion_expiry_{entry.entry_id}"]


async def test_reversal_is_scoped_to_its_entry_and_rejects_other_kinds(hass, subscription):
    source, _ = subscription
    row = await adjust(hass, subscription, "refund", 10, "refund")
    _, payload = await preview(hass, subscription, row)
    for kind in ("asset", "service"):
        other = MockConfigEntry(
            domain=DOMAIN, version=2, title="其他条目",
            data={**source.data, "kind": kind, "device_name": "其他条目"},
            options=deepcopy(dict(source.options)),
        )
        other.add_to_hass(hass)
        assert await hass.config_entries.async_setup(other.entry_id)
        await hass.async_block_till_done()
        entity = er.async_get(hass).async_get_entity_id("sensor", DOMAIN, f"companion_{other.entry_id}")
        before = deepcopy(dict(other.options))
        with pytest.raises(ServiceValidationError, match="虚拟服务|重新预览"):
            await action(hass, entity, REVERSE, **payload)
        assert other.options == before
        assert await hass.config_entries.async_unload(other.entry_id)
        await hass.async_block_till_done()
    assert len(source.options["service_adjustments"]) == 1
