"""Repair accounting, native warranty forms, calendar and local reminder delivery."""

import asyncio
from copy import deepcopy
from datetime import UTC, date, datetime, timedelta

import pytest
import voluptuous as vol
from homeassistant.components import persistent_notification
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed

from custom_components.device_companion import MAINTENANCE_SCHEMAS
from custom_components.device_companion.calendar import DeviceCompanionCalendar
from custom_components.device_companion.const import DOMAIN
from custom_components.device_companion.maintenance import (
    RepairLedger, apply_maintenance, warranty_state,
)
from custom_components.device_companion.reminders import async_check_warranty

TODAY = date(2026, 12, 13)
JOB = {"repaired_on": "2026-12-12", "fault": "接口松动", "work": "重新焊接", "cost": "20.10"}


def make_entry(**changes):
    return MockConfigEntry(
        domain=DOMAIN, version=2, title="电脑",
        data={"kind": "asset", "device_name": "电脑", "category": "数码产品",
              "purchase_date": "2026-12-03", "total_price": 100, "is_installment": True,
              "installment_months": 10, "installment_interest": 10},
        options={"status": "active", "sync_to_calendar": True,
                 "accessories_list": [{"id": "case", "name": "扩展坞", "purchase_date": "2026-12-08",
                                       "price": 50, "status": "active", "legacy": 1}],
                 "consumables_list": [{"id": "filter", "name": "滤芯", "last_replace": "2026-12-03",
                                       "price": 10, "cycle": 90, "accumulated_cost": 30}],
                 **changes},
    )


def ids(hass, entry):
    registry = er.async_get(hass)
    return [registry.async_get_entity_id("sensor", DOMAIN, key) for key in (
        f"companion_{entry.entry_id}", f"acc_{entry.entry_id}_case")]


@pytest.fixture
async def asset(hass, enable_custom_integrations, freezer):
    await hass.config.async_set_time_zone("Asia/Shanghai")
    freezer.move_to(datetime(2026, 12, 13, 8, 55, tzinfo=dt_util.DEFAULT_TIME_ZONE))
    entry = make_entry()
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert all(ids(hass, entry))
    yield entry
    if hass.config_entries.async_get_entry(entry.entry_id) and entry.state.value == "loaded":
        assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def call(hass, entry, action, request, **fields):
    payload = {"entity_id": ids(hass, entry)[0], **fields}
    if action in MAINTENANCE_SCHEMAS:
        payload["request_id"] = request
    await hass.services.async_call(DOMAIN, action, payload, blocking=True)
    await hass.async_block_till_done()


async def form(hass, entry, step, *, child=False):
    flow = await hass.config_entries.options.async_init(entry.entry_id)
    if child:
        for patch in ({"next_step_id": "manage_acc_select"}, {"selected_item": "case"}):
            flow = await hass.config_entries.options.async_configure(flow["flow_id"], patch)
    assert step in flow["menu_options"]
    return await hass.config_entries.options.async_configure(flow["flow_id"], {"next_step_id": step})


async def test_repairs_count_actual_cash_once_and_preserve_identity(hass, asset):
    main, child = ids(hass, asset)
    registry = er.async_get(hass)
    identity = [(registry.async_get(i).unique_id, registry.async_get(i).device_id) for i in (main, child)]
    assert identity[0][1] == identity[1][1]
    original = deepcopy(dict(asset.data))
    before = hass.states.get(main).attributes
    assert before["repair_count"] == 0 and before["net_investment"] == 190
    assert "repair_history" not in asset.options and "warranty" not in asset.options
    await call(hass, asset, "record_repair", "a", **JOB, expected_revision="0")
    await call(hass, asset, "record_repair", "a", **JOB, expected_revision="0")
    await call(hass, asset, "record_repair", "b", **dict(JOB, cost="5.20"), accessory_id="case")
    await call(hass, asset, "record_repair", "c", **dict(JOB, cost=0, covered=True))
    assert await hass.config_entries.async_reload(asset.entry_id)
    await hass.async_block_till_done()
    assert ids(hass, asset) == [main, child]
    assert identity == [(registry.async_get(i).unique_id, registry.async_get(i).device_id) for i in (main, child)]
    a = hass.states.get(main).attributes
    b = hass.states.get(child).attributes
    assert a["repair_count"] == 3 and a["repair_cost"] == 25.3 and len(a["repair_history"]) == 3
    assert a["main_repair_cost"] == 20.1 and a["main_net_investment"] == 130.1
    assert a["total_accessory_net"] == b["net_investment"] == 55.2
    assert b["repair_cost"] == a["accessories_list"][0]["repair_cost"] == 5.2 and b["repair_count"] == 1
    assert a["gross_investment"] == a["net_investment"] == 215.3
    assert a["historical_daily_cost"] == round((130.10 + 30) / 10 + 55.20 / 5, 2)
    for name in ("total_consumable_cost", "outstanding_balance", "current_monthly_cost"):
        assert a[name] == before[name]
    assert asset.data == original and asset.options["accessories_list"][0]["legacy"] == 1
    assert len(asset.options["payment_requests"]) == 3


async def test_correction_and_void_leave_complete_chain_and_enforce_latest(hass, asset):
    await call(hass, asset, "record_repair", "origin", **JOB)
    original = deepcopy(asset.options["repair_history"][0])
    change = {"repair_id": original["repair_id"], "expected_revision": original["id"], "reason": "发票更正"}
    await call(hass, asset, "correct_repair", "correct", **dict(JOB, cost=12.12), **change)
    revised = asset.options["repair_history"][-1]
    assert revised["previous_id"] == original["id"] and revised["repair_id"] == original["id"]
    assert RepairLedger(asset.options).attributes()["repair_cost"] == 12.12
    with pytest.raises(ServiceValidationError):
        await call(hass, asset, "void_repair", "old", **change)
    change["expected_revision"] = revised["id"]
    await call(hass, asset, "void_repair", "cancel", **change)
    await call(hass, asset, "void_repair", "cancel", **change)
    with pytest.raises(ServiceValidationError):
        await call(hass, asset, "correct_repair", "after", **JOB, **change)
    a = hass.states.get(ids(hass, asset)[0]).attributes
    assert a["repair_history"][0] == original
    assert [r["operation"] for r in a["repair_history"]] == ["record", "correct", "void"]
    assert a["repair_cost"] == a["repair_count"] == 0 and a["net_investment"] == 190
    assert len(asset.options["payment_requests"]) == 3


async def test_guard_concurrent_writes_and_changed_request(hass, asset):
    results = await asyncio.gather(*[
        call(hass, asset, "record_repair", key, expected_revision="0", **JOB) for key in ("x", "y")
    ], return_exceptions=True)
    assert sum(isinstance(result, ServiceValidationError) for result in results) == 1
    assert len(asset.options["repair_history"]) == 1
    request = asset.options["payment_requests"][0]["id"]
    with pytest.raises(ServiceValidationError):
        await call(hass, asset, "record_repair", request, expected_revision="0", **dict(JOB, cost=9))
    await asyncio.gather(*[call(hass, asset, "record_repair", "same", **JOB) for _ in range(2)])
    assert len(asset.options["repair_history"]) == len(asset.options["payment_requests"]) == 2


@pytest.mark.parametrize("changes", [
    {"cost": -1}, {"cost": True}, {"cost": 1.001}, {"cost": "inf"}, {"cost": "NaN"},
    {"accessory_id": ""}, {"fault": "  "}, {"work": "a" * 201}, {"request_id": " "},
    {"repaired_on": "2026-02-29"}, {"repaired_on": datetime(2026, 12, 11, 12)}, {"unexpected": True},
])
def test_bad_service_input_rejected_before_write(changes):
    with pytest.raises(vol.Invalid):
        MAINTENANCE_SCHEMAS["record_repair"]({"entity_id": "sensor.pc", "request_id": "1", **JOB, **changes})


async def test_invalid_targets_dates_and_payment_do_not_leave_receipts(hass, asset):
    original = deepcopy(dict(asset.options))
    for patch in ({"accessory_id": "missing"}, {"entity_id": "sensor.no_such_sensor"},
                  {"entity_id": ids(hass, asset)[1]}, {"covered": True},
                  {"repaired_on": "2026-12-14"}, {"repaired_on": "2026-12-02"},
                  {"accessory_id": "case", "repaired_on": "2026-12-05"}):
        with pytest.raises(ServiceValidationError):
            await call(hass, asset, "record_repair", "invalid", **{**JOB, **patch})
    for patch in ({"expires_on": "2026-11-10"}, {"expires_on": "9999-12-31"}, {"clear": True, "reminders": True},
                  {"clear": True, "expires_on": "2028-01-01"}, {"reminders": True}):
        with pytest.raises(ServiceValidationError):
            await call(hass, asset, "set_warranty", "invalid", expected_revision="0", **patch)
    assert asset.options == original


@pytest.mark.parametrize("kind", ["event", "memorial", "service"])
def test_nonphysical_records_cannot_acquire_repairs_or_warranties(kind):
    options = {}
    for action in ("set_warranty", "record_repair"):
        with pytest.raises(ServiceValidationError):
            apply_maintenance({"kind": kind}, options, action, {}, TODAY)
    assert options == {}


def test_duplicate_child_corrupt_history_and_termination_are_safe():
    data = {"kind": "asset", "purchase_date": "2020-02-29"}
    job = dict(JOB, repaired_on=TODAY, cost=0.1, covered=False)
    for options in ({"repair_history": [None]}, {"repair_history": [{"id": "bad"}]},
                    {"status": "sold", "status_changed_at": "2026-12-01"}):
        with pytest.raises(ServiceValidationError):
            apply_maintenance(data, options, "record_repair", job, TODAY)
    with pytest.raises(ServiceValidationError):
        apply_maintenance(data, {"accessories_list": [{"id": "c"}] * 2}, "record_repair",
                          dict(job, accessory_id="c"), TODAY)
    options = {}
    for amount in (0.1, 0.2):
        apply_maintenance(data, options, "record_repair", dict(job, cost=amount), TODAY)
    assert RepairLedger(options).attributes()["repair_cost"] == 0.3
    options["repair_history"].append(options["repair_history"][0])
    assert RepairLedger(options).invalid


async def test_options_edit_extend_clear_and_old_form_conflict(hass, asset):
    first = await form(hass, asset, "edit_warranty")
    flow_id = first["flow_id"]
    save = hass.config_entries.options.async_configure
    invalid = await save(flow_id, {"expires_on": "2026-12-01"})
    assert invalid["errors"]["base"] == "invalid_warranty"
    result = await save(flow_id, {"expires_on": "2027-01-01"})
    await hass.async_block_till_done()
    assert result["reason"] == "settings_saved"
    policy = asset.options["warranty"]
    assert policy["expires_on"] == "2027-01-01" and not policy["reminders"]
    child = await form(hass, asset, "accessory_warranty", child=True)
    assert (await save(child["flow_id"], {"expires_on": "2028-02-29"}))["reason"] == "settings_saved"
    await hass.async_block_till_done()
    original_child = deepcopy(asset.options["accessories_list"][0])
    assert original_child["warranty"]["expires_on"] == "2028-02-29" and original_child["legacy"] == 1
    old = await form(hass, asset, "edit_warranty")
    await call(hass, asset, "set_warranty", "extend", expected_revision=policy["revision"], expires_on="2028-12-01")
    conflict = await save(old["flow_id"], {"expires_on": "2027-12-01"})
    assert conflict["reason"] == "warranty_changed"
    assert asset.options["warranty"]["expires_on"] == "2028-12-01"
    clear = await form(hass, asset, "edit_warranty")
    await save(clear["flow_id"], {"clear": True})
    await hass.async_block_till_done()
    assert asset.options["warranty"]["expires_on"] == "" and asset.options["warranty"]["revision"] != "0"
    assert asset.options["accessories_list"][0] == original_child
    with pytest.raises(ServiceValidationError):
        await call(hass, asset, "set_warranty", "stale", expected_revision="0", expires_on="2027-01-02")


async def test_removing_accessory_freezes_only_its_repair_history(hass, asset, freezer):
    await call(hass, asset, "record_repair", "a", accessory_id="case", **dict(JOB, cost=10))
    original = asset.options["repair_history"][0]
    delete = await form(hass, asset, "delete_accessory", child=True)
    result = await hass.config_entries.options.async_configure(delete["flow_id"], {"confirm_delete": True})
    assert result["reason"] == "settings_saved"
    await hass.async_block_till_done()
    assert not asset.options["accessories_list"]
    a = hass.states.get(ids(hass, asset)[0]).attributes
    assert a["repair_count"] == 1 and a["net_investment"] == 150 and a["historical_daily_cost"] == 16
    freezer.move_to(datetime(2026, 12, 23, 8, tzinfo=dt_util.DEFAULT_TIME_ZONE))
    change = {"repair_id": original["id"], "expected_revision": original["id"], "reason": "发票"}
    with pytest.raises(ServiceValidationError):
        await call(hass, asset, "correct_repair", "late", **dict(JOB, repaired_on="2026-12-14"), **change)
    await call(hass, asset, "correct_repair", "adjust", **dict(JOB, cost=15), **change)
    a = hass.states.get(ids(hass, asset)[0]).attributes
    assert a["historical_daily_cost"] == 140 / 20 + 15 / 5 and a["total_accessory_net"] == 15
    change["expected_revision"] = a["repair_history"][-1]["id"]
    await call(hass, asset, "void_repair", "cancel", **change)
    assert hass.states.get(ids(hass, asset)[0]).attributes["net_investment"] == 140


@pytest.mark.parametrize("days, status", [
    (31, "covered"), (30, "expiring"), (1, "expiring"), (0, "due_today"), (-1, "expired"),
])
def test_expiry_inclusive(days, status):
    policy = {"warranty": {"expires_on": str(TODAY + timedelta(days=days))}}
    state = warranty_state(policy, TODAY)
    assert (state["days_left"], state["status"]) == (days, status)
    assert warranty_state({}, TODAY)["status"] == "unset"
    assert warranty_state({"warranty": {"expires_on": "破损"}}, TODAY)["status"] == "invalid"


async def test_calendar_uses_local_leap_day_and_exclusive_midnight(hass, asset):
    for key, patch in (("a", {}), ("b", {"accessory_id": "case"})):
        await call(hass, asset, "set_warranty", key, expires_on="2028-02-29", expected_revision="0", **patch)
    calendar = DeviceCompanionCalendar(asset)
    start = datetime(2028, 2, 28, 16, tzinfo=UTC)
    assert not await calendar.async_get_events(hass, start - timedelta(hours=3), start)
    events = await calendar.async_get_events(hass, start, start + timedelta(minutes=5))
    assert len(events) == 2 and any("扩展坞" in e.summary for e in events)
    assert all(e.start == date(2028, 2, 29) and e.end == date(2028, 3, 1) for e in events)
    assert all("保修到期" in e.summary for e in events)
    assert not await calendar.async_get_events(hass, start + timedelta(days=1), start + timedelta(days=2))
    options = deepcopy(dict(asset.options))
    options["accessories_list"][0]["status"] = "sold"
    hass.config_entries.async_update_entry(asset, options=options)
    await hass.async_block_till_done()
    assert len(await calendar.async_get_events(hass, start, start + timedelta(hours=1))) == 1
    hass.config_entries.async_update_entry(asset, options={**asset.options, "sync_to_calendar": False})
    await hass.async_block_till_done()
    assert not await calendar.async_get_events(hass, start, start + timedelta(hours=1))


@pytest.fixture
def notices(monkeypatch):
    delivered, dismissed = [], []
    monkeypatch.setattr(persistent_notification, "async_create",
                        lambda h, message, **kw: delivered.append((kw["notification_id"], message)))
    monkeypatch.setattr(persistent_notification, "async_dismiss", lambda h, key: dismissed.append(key))
    return delivered, dismissed


async def test_daily_local_reminders_reload_restart_catch_up_and_expire(hass, asset, freezer, notices):
    delivered, dismissed = notices
    await call(hass, asset, "set_warranty", "one", expected_revision="0",
               expires_on="2027-01-12", reminders=True)
    assert not delivered
    now = datetime(2026, 12, 13, 9, tzinfo=dt_util.DEFAULT_TIME_ZONE)
    freezer.move_to(now)
    async_fire_time_changed(hass, now)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert len(delivered) == 1 and "30 天" in delivered[0][1]
    for _ in range(2):
        assert await hass.config_entries.async_reload(asset.entry_id)
        await hass.async_block_till_done()
    assert len(delivered) == 1
    # Simulate an outage on day 7, a restart and repeated checks at each threshold.
    for left, threshold, count in ((5, 7, 2), (4, 7, 2), (1, 1, 3), (0, 0, 4)):
        freezer.move_to(now + timedelta(days=30 - left))
        await asyncio.gather(async_check_warranty(hass, asset), async_check_warranty(hass, asset))
        await hass.async_block_till_done()
        assert asset.options["warranty_reminders_sent"]["main"]["threshold"] == threshold
        assert len(delivered) == count
    assert "今天" in delivered[-1][1] and len({key for key, _ in delivered}) == 1
    freezer.move_to(now + timedelta(days=31))
    await async_check_warranty(hass, asset)
    await hass.async_block_till_done()
    assert "warranty_reminders_sent" not in asset.options and dismissed == [delivered[0][0]]


async def test_warranties_independent_and_stale_notices_cleaned(hass, asset, freezer, notices):
    delivered, dismissed = notices
    freezer.move_to(datetime(2026, 12, 13, 10, tzinfo=dt_util.DEFAULT_TIME_ZONE))
    hass.config_entries.async_update_entry(asset, options={**asset.options, "sync_to_calendar": False})
    await hass.async_block_till_done()
    for key, patch in (("a", {}), ("b", {"accessory_id": "case"})):
        await call(hass, asset, "set_warranty", key, expected_revision="0", reminders=True,
                   expires_on="2026-12-14", **patch)
    assert len(delivered) == 2 and delivered[0][0] != delivered[1][0]
    assert "扩展坞" in delivered[1][1]
    rev = asset.options["warranty"]["revision"]
    await call(hass, asset, "set_warranty", "extend", expected_revision=rev, expires_on="2028-12-14")
    assert asset.options["warranty"]["reminders"] is True
    assert dismissed == [delivered[0][0]] and len(delivered) == 2
    assert set(asset.options["warranty_reminders_sent"]) == {"acc:case"}
    await hass.config_entries.async_remove(asset.entry_id)
    await hass.async_block_till_done()
    assert dismissed == [key for key, _ in delivered]


async def test_disable_before_nine_dismisses_without_sending_again(hass, asset, notices):
    delivered, dismissed = notices
    await call(hass, asset, "set_warranty", "new", expected_revision="0", reminders=True, expires_on=str(TODAY))
    await async_check_warranty(hass, asset)
    await hass.async_block_till_done()
    await call(hass, asset, "set_warranty", "clear", expected_revision=asset.options["warranty"]["revision"], clear=True)
    assert len(delivered) == 1 and dismissed == [delivered[0][0]]
    assert "warranty_reminders_sent" not in asset.options


async def test_lifecycle_snapshot_preserves_past_daily_cost_and_stops_warranty(hass, asset, freezer, notices):
    delivered, dismissed = notices
    freezer.move_to(datetime(2026, 12, 13, 10, tzinfo=dt_util.DEFAULT_TIME_ZONE))
    await call(hass, asset, "record_repair", "part", accessory_id="case", **dict(JOB, cost=10))
    await call(hass, asset, "set_warranty", "new", expected_revision="0", reminders=True, expires_on=str(TODAY))
    await call(hass, asset, "set_lifecycle", "idle", status="idle")
    assert asset.options["lifecycle_cost_history"][0]["historical_daily_cost"] == 26
    await call(hass, asset, "record_repair", "body", **dict(JOB, cost=20))
    assert hass.states.get(ids(hass, asset)[0]).attributes["historical_daily_cost"] == 28
    assert asset.options["lifecycle_cost_history"][0]["historical_daily_cost"] == 26
    await call(hass, asset, "set_lifecycle", "sold", status="sold", recovery_amount=123)
    assert len(delivered) == len(dismissed) == 1
    assert "warranty_reminders_sent" not in asset.options
    assert hass.states.get(ids(hass, asset)[0]).attributes["net_investment"] == 97
    assert not DeviceCompanionCalendar(asset)._build_events(TODAY, TODAY + timedelta(days=1))


async def test_unload_cancels_queued_notice_and_setup_recovers_once(hass, asset, freezer, notices):
    delivered, _ = notices
    await call(hass, asset, "set_warranty", "due", expected_revision="0", reminders=True, expires_on=str(TODAY))
    lock = hass.data[DOMAIN]["entry_locks"][asset.entry_id]
    now = datetime(2026, 12, 13, 9, tzinfo=dt_util.DEFAULT_TIME_ZONE)
    async with lock:
        freezer.move_to(now)
        async_fire_time_changed(hass, now)
        await asyncio.sleep(0)
        assert await hass.config_entries.async_unload(asset.entry_id)
    await hass.async_block_till_done()
    assert not delivered and "warranty_reminders_sent" not in asset.options
    assert await hass.config_entries.async_setup(asset.entry_id)
    await hass.async_block_till_done()
    assert len(delivered) == 1
    assert asset.options["warranty_reminders_sent"]["main"]["threshold"] == 0
