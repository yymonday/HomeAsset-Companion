"""Real HA service, state-change, timer, form and reload paths for low consumables."""

import asyncio
from copy import deepcopy
from datetime import date, datetime, timedelta
import json
from types import SimpleNamespace

import pytest
import voluptuous as vol
from homeassistant.components import persistent_notification
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed

from custom_components.device_companion import CONSUMABLE_REMINDER_SCHEMA, _entry_lock
from custom_components.device_companion.const import DOMAIN
from custom_components.device_companion.consumable_reminders import SENT, async_check_consumables
from custom_components.device_companion.consumables import (
    LOW_REMINDER, PENDING_SOURCE, consumable_metrics, reminder_preferences, set_reminder,
)
from custom_components.device_companion.sensor import DeviceCompanionSensor

TODAY = date(2026, 12, 13)
SOURCE = "sensor.filter_remaining"
ACTION = "set_consumable_reminder"


def manual(**changes):
    return {"id": "paper", "name": "滤纸", "tracking_mode": "manual", "cycle": 100,
            "last_replace": str(TODAY - timedelta(days=90)), "price": 10,
            "accumulated_cost": 30, "compat": "keep", **changes}


def smart(**changes):
    return {**manual(), "id": "ro", "name": "RO 滤芯", "tracking_mode": "smart_percent",
            "linked_entity": SOURCE, **changes}


def ids(hass, entry):
    registry = er.async_get(hass)
    return [registry.async_get_entity_id("sensor", DOMAIN, unique) for unique in (
        f"companion_{entry.entry_id}", f"cons_{entry.entry_id}_paper", f"cons_{entry.entry_id}_ro")]


def attrs(hass, entry):
    return hass.states.get(ids(hass, entry)[0]).attributes


def item(entry, pos=1):
    return entry.options["consumables_list"][pos]


def at(day=0, hour=9):
    return datetime(2026, 12, 13, hour, tzinfo=dt_util.DEFAULT_TIME_ZONE) + timedelta(days=day)


@pytest.fixture
async def asset(hass, freezer, enable_custom_integrations, monkeypatch):
    await hass.config.async_set_time_zone("Asia/Shanghai")
    freezer.move_to(at(hour=8))
    issued, removed = [], []

    def notify(_hass, message, **kw):
        if kw["notification_id"].startswith(f"{DOMAIN}_low_"):
            issued.append({**kw, "message": message})

    monkeypatch.setattr(persistent_notification, "async_create", notify)
    monkeypatch.setattr(persistent_notification, "async_dismiss", lambda h, key: removed.append(key))
    hass.states.async_set(SOURCE, "60")
    entry = MockConfigEntry(
        domain=DOMAIN, title="净水器", version=2,
        data={"kind": "asset", "category": "生活家电", "device_name": "净水器",
              "purchase_date": "2026-01-01", "total_price": 900},
        options={"consumables_list": [manual(), smart()], "status": "active", "sync_to_calendar": False},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert all(ids(hass, entry))
    yield entry, issued, removed
    if hass.config_entries.async_get_entry(entry.entry_id) and entry.state.value == "loaded":
        assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def call(hass, entry, action, **data):
    await hass.services.async_call(DOMAIN, action, {"entity_id": ids(hass, entry)[0], **data}, blocking=True)
    await hass.async_block_till_done()


async def configure(hass, entry, cons_id="ro", threshold=10, enabled=True, **overrides):
    target = next(it for it in entry.options["consumables_list"] if it["id"] == cons_id)
    payload = {"cons_id": cons_id, "threshold": threshold, "enabled": enabled,
               "expected_revision": reminder_preferences(target)["revision"]}
    await call(hass, entry, ACTION, **{**payload, **overrides})


async def read(hass, value):
    if value is None:
        hass.states.async_remove(SOURCE)
    else:
        hass.states.async_set(SOURCE, value)
    await hass.async_block_till_done()


async def tick(hass, freezer, when):
    freezer.move_to(when)
    async_fire_time_changed(hass, when)
    await hass.async_block_till_done(wait_background_tasks=True)


async def menu(hass, entry, action):
    flow = await hass.config_entries.options.async_init(entry.entry_id)
    for step in ({"next_step_id": "manage_consumables"},
                 {"selected_consumable": "ro"}, {"next_step_id": action}):
        flow = await hass.config_entries.options.async_configure(flow["flow_id"], step)
    return flow


async def test_opt_in_only_reload_and_manual_nine_local(hass, asset, freezer):
    entry, issued, removed = asset
    before = deepcopy(dict(entry.options))
    source = deepcopy(dict(entry.data))
    original = ids(hass, entry)
    registry = er.async_get(hass)
    identity = [(registry.async_get(key).unique_id, registry.async_get(key).device_id) for key in original]
    assert len({row[1] for row in identity}) == 1
    await read(hass, "0")
    assert entry.options == before and not issued and not removed
    assert LOW_REMINDER not in item(entry)
    await configure(hass, entry, "paper")
    assert not issued and SENT not in entry.options
    await tick(hass, freezer, at())
    assert len(issued) == 1 and "净水器" in issued[0]["message"] and "10 天" in issued[0]["message"]
    assert entry.options[SENT]["paper"]["stage"] == "low"
    for _ in range(2):
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
    await tick(hass, freezer, at(1))
    assert len(issued) == 1
    await tick(hass, freezer, at(10))
    assert len(issued) == 2 and issued[0]["notification_id"] == issued[1]["notification_id"]
    assert "周期已到" in issued[-1]["title"]
    await tick(hass, freezer, at(11))
    assert len(issued) == 2
    assert entry.data == source and entry.version == 2
    assert original == ids(hass, entry)
    assert identity == [(registry.async_get(key).unique_id, registry.async_get(key).device_id) for key in original]
    assert item(entry) == before["consumables_list"][1]
    assert item(entry, 0)["accumulated_cost"] == 30 and item(entry, 0)["compat"] == "keep"
    await call(hass, entry, "replace_consumable", cons_id="paper", cost=0, request_id="free")
    assert SENT not in entry.options and removed == [issued[0]["notification_id"]]
    assert attrs(hass, entry)["consumables_list"][0]["percent"] == 100
    await tick(hass, freezer, at(101))
    assert len(issued) == 3 and item(entry, 0)["accumulated_cost"] == 30


async def test_startup_after_nine_and_shared_sources_are_independent(hass, asset, freezer):
    entry, issued, removed = asset
    freezer.move_to(at(hour=14))
    await configure(hass, entry, "paper", threshold=11)
    assert len(issued) == 1
    settings = {"enabled": True, "threshold": 30, "revision": "one"}
    options = deepcopy(dict(entry.options))
    options["consumables_list"].append(smart(id="carbon", name="炭滤芯", low_reminder=settings, show_on_card=False))
    hass.config_entries.async_update_entry(entry, options=options)
    await hass.async_block_till_done()
    await configure(hass, entry, threshold=15)
    await read(hass, "29")
    assert len(issued) == 2 and "炭滤芯" in issued[-1]["message"]
    await read(hass, "15")
    assert len(issued) == 3 and "RO" in issued[-1]["message"]
    assert len({message["notification_id"] for message in issued}) == 3
    await configure(hass, entry, enabled=False)
    assert removed == [issued[-1]["notification_id"]]
    assert set(entry.options[SENT]) == {"paper", "carbon"}
    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert sorted(removed) == sorted(n["notification_id"] for n in issued)


async def test_smart_noise_unavailable_escalation_and_recovery(hass, asset):
    entry, issued, removed = asset
    await configure(hass, entry, threshold=20)
    await read(hass, "20.1")
    assert not issued
    await read(hass, "20")
    assert len(issued) == 1 and "20%" in issued[0]["message"]
    assert hass.states.get(ids(hass, entry)[2]).attributes[LOW_REMINDER]["status"] == "low"
    for value in ("19", "unknown", "unavailable", "nan", "bad", None, "17", "21", "19", "20"):
        await read(hass, value)
    assert len(issued) == 1
    assert removed == [issued[0]["notification_id"]]
    await read(hass, "0")
    assert len(issued) == 2 and "耗尽" in issued[-1]["title"]
    assert issued[-1]["notification_id"] == issued[0]["notification_id"]
    for value in ("0.2", "0", "unknown", "0"):
        await read(hass, value)
    assert len(issued) == 2
    await read(hass, "25")
    assert SENT not in entry.options
    await read(hass, "20")
    assert len(issued) == 3 and item(entry)["accumulated_cost"] == 30
    assert "payment_requests" not in entry.options


@pytest.mark.parametrize("value", ["-1", "101", "nan", "inf", "bad", "unknown", "unavailable", None])
async def test_invalid_smart_reading_is_not_empty_or_a_reset(hass, asset, value):
    entry, issued, _ = asset
    await configure(hass, entry)
    await read(hass, value)
    main = attrs(hass, entry)["consumables_list"][1]
    assert not main["tracking_available"] and main["percent"] is None and main["current_daily_cost"] == 0
    assert not main["replacement_due"] and main[LOW_REMINDER]["status"] == "unavailable"
    assert hass.states.get(ids(hass, entry)[2]).state == "unavailable"
    assert not issued and SENT not in entry.options
    assert not DeviceCompanionSensor._is_replacement_reset("0", value)
    assert not DeviceCompanionSensor._is_replacement_reset(value, "98")
    await read(hass, "0")
    assert len(issued) == 1 and item(entry)["accumulated_cost"] == 30


@pytest.mark.parametrize("value", ["on", "0"])
async def test_explicit_replacement_waits_for_live_sensor_across_midnight(hass, asset, value, freezer):
    entry, issued, removed = asset
    options = deepcopy(dict(entry.options))
    options["consumables_list"][1]["auto_record_replacement"] = True
    hass.config_entries.async_update_entry(entry, options=options)
    await hass.async_block_till_done()
    await configure(hass, entry, threshold=0)
    await read(hass, "1")
    assert not issued and not attrs(hass, entry)["consumables_list"][1]["replacement_due"]
    await read(hass, value)
    assert len(issued) == 1
    for _ in range(2):
        await call(hass, entry, "replace_consumable", cons_id="ro", cost=8, request_id="paid")
    assert item(entry)["accumulated_cost"] == 38
    assert removed == [issued[0]["notification_id"]] and SENT not in entry.options
    assert attrs(hass, entry)["consumables_list"][1][LOW_REMINDER]["status"] == "waiting"
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    await read(hass, "unavailable")
    await read(hass, value)
    assert len(issued) == 1
    freezer.move_to(at(1))
    await read(hass, "off" if value == "on" else "98")
    assert item(entry)["accumulated_cost"] == 38 and PENDING_SOURCE not in item(entry)
    await read(hass, value)
    assert len(issued) == 2 and item(entry)["accumulated_cost"] == 38


async def test_real_auto_reset_keeps_its_own_one_time_charge(hass, asset):
    entry, issued, removed = asset
    options = deepcopy(dict(entry.options))
    options["consumables_list"][1]["auto_record_replacement"] = True
    hass.config_entries.async_update_entry(entry, options=options)
    await hass.async_block_till_done()
    await configure(hass, entry)
    await read(hass, "5")
    await read(hass, "95")
    assert "自动记账" in issued[0]["message"]
    assert item(entry)["accumulated_cost"] == 40 and item(entry)["last_replace"] == str(TODAY)
    assert len(issued) == 1 and len(removed) == 1
    assert SENT not in entry.options
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert item(entry)["accumulated_cost"] == 40


async def test_native_form_merges_replacement_and_detects_stale_settings(hass, asset):
    entry, issued, _ = asset
    form = await menu(hass, entry, "consumable_reminder")
    defaults = {k.schema: k.default() for k in form["data_schema"].schema}
    assert defaults == {"enabled": False, "threshold": 10}
    for invalid in (True, -1, 100, 3.14, "nan"):
        with pytest.raises(vol.Invalid):
            form["data_schema"]({"threshold": invalid})
    await call(hass, entry, "replace_consumable", cons_id="ro", cost=23, request_id="renew")
    original = deepcopy(item(entry))
    save = hass.config_entries.options.async_configure
    result = await save(form["flow_id"], {"enabled": True, "threshold": 25})
    assert result["reason"] == "settings_saved"
    await hass.async_block_till_done()
    assert item(entry)[LOW_REMINDER]["threshold"] == 25
    assert {k:v for k,v in item(entry).items() if k != LOW_REMINDER} == original
    stale = await menu(hass, entry, "consumable_reminder")
    await configure(hass, entry, threshold=40)
    result = await save(stale["flow_id"], {"enabled": True, "threshold": 35})
    assert result["reason"] == "consumable_reminder_changed"
    assert not issued and item(entry)[LOW_REMINDER]["threshold"] == 40
    assert item(entry)["accumulated_cost"] == 53 and len(entry.options["payment_requests"]) == 1


async def test_service_retry_and_competing_changes_use_reminder_revision(hass, asset):
    entry, _, _ = asset
    results = await asyncio.gather(*[
        configure(hass, entry, threshold=value, expected_revision="0") for value in (11, 17)
    ], return_exceptions=True)
    assert sum(isinstance(result, ServiceValidationError) for result in results) == 1
    stored = deepcopy(dict(entry.options))
    threshold = item(entry)[LOW_REMINDER]["threshold"]
    await configure(hass, entry, threshold=threshold, expected_revision="0")
    assert stored == entry.options
    for patch in ({"cons_id": "other"}, {"entity_id": ids(hass, entry)[2]},
                  {"entity_id": "sensor.unknown_asset"}, {"expected_revision": "not_current"}):
        with pytest.raises(ServiceValidationError):
            await call(hass, entry, ACTION, **{"cons_id":"ro", "enabled":True, "threshold":99,
                                               "expected_revision":"0", **patch})
    assert stored == entry.options
    assert "payment_requests" not in entry.options


@pytest.mark.parametrize("patch", [
    {"threshold": -1}, {"threshold": 100}, {"threshold": False}, {"threshold": 2.1},
    {"threshold": "Infinity"}, {"threshold": "NaN"}, {"threshold": None},
    {"cons_id": " "}, {"expected_revision": ""}, {"enabled": "maybe"}, {"other": 23},
])
def test_settings_schema_rejects_bad_values(patch):
    with pytest.raises(vol.Invalid):
        CONSUMABLE_REMINDER_SCHEMA({"entity_id":"sensor.pc", "cons_id":"test", "enabled": True,
                                    "threshold": 10, "expected_revision":"0", **patch})


def test_non_assets_and_ambiguous_targets_are_rejected():
    for kind, records in (("service",[smart()]), ("event",[smart()]), ("memorial",[smart()]),
                          ("asset",[smart(), smart()]), ("asset",[None])):
        with pytest.raises(ServiceValidationError):
            set_reminder({"kind":kind}, {"consumables_list":records}, cons_id="ro",
                         enabled=True, threshold=20, expected_revision="0")
    assert not reminder_preferences({"low_reminder":{"enabled":True,"threshold":"bad"}})["enabled"]


async def test_unload_cancels_old_queued_check_and_rechecks_latest_data(hass, asset):
    entry, issued, _ = asset
    await configure(hass, entry)
    async with _entry_lock(hass, entry.entry_id):
        hass.states.async_set(SOURCE, "9")
        await asyncio.sleep(0)
        assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert not issued
    await read(hass, "5")
    assert not issued
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert len(issued) == 1 and "5%" in issued[0]["message"]
    async with _entry_lock(hass, entry.entry_id):
        hass.states.async_set(SOURCE, "0")
        await asyncio.sleep(0)
        hass.states.async_set(SOURCE, "35")
    await hass.async_block_till_done()
    assert len(issued) == 1 and SENT not in entry.options


@pytest.mark.parametrize("status", ["idle", "sold", "archived"])
async def test_inactive_and_deleted_targets_remove_stale_notices(hass, asset, status):
    entry, issued, removed = asset
    await configure(hass, entry)
    await read(hass, "9")
    await call(hass, entry, "set_lifecycle", status=status)
    assert len(issued) == 1 and removed == [issued[0]["notification_id"]]
    await read(hass, "0")
    assert len(issued) == 1 and SENT not in entry.options
    await call(hass, entry, "set_lifecycle", status="active")
    assert len(issued) == 2 and "耗尽" in issued[-1]["title"]
    form = await menu(hass, entry, "delete_consumable")
    result = await hass.config_entries.options.async_configure(form["flow_id"], {"confirm_delete": True})
    await hass.async_block_till_done()
    assert result["reason"] == "settings_saved"
    assert len(removed) == 2 and SENT not in entry.options
    await read(hass, "4")
    assert len(issued) == 2


async def test_relink_after_confirming_removes_wait_and_old_listener(hass, asset):
    entry, issued, _ = asset
    await configure(hass, entry)
    await read(hass, "unavailable")
    await hass.services.async_call(DOMAIN, "quick_action", {"entity_id": ids(hass, entry)[0],
        "cons_id":"ro", "action":"replace_consumable", "cost":0}, blocking=True)
    await hass.async_block_till_done()
    assert item(entry)[PENDING_SOURCE] == SOURCE
    hass.states.async_set("sensor.relinked", "8")
    form = await menu(hass, entry, "consumable_tracking")
    save = hass.config_entries.options.async_configure
    await save(form["flow_id"], {"tracking_mode":"smart_percent"})
    result = await save(form["flow_id"], {"linked_entity":"sensor.relinked","start_date":str(TODAY),
                                          "auto_record_replacement":False})
    await hass.async_block_till_done()
    assert result["reason"] == "settings_saved"
    assert PENDING_SOURCE not in item(entry)
    assert len(issued) == 1 and "8%" in issued[0]["message"]
    await read(hass, "0")
    assert len(issued) == 1 and item(entry)["accumulated_cost"] == 30


async def test_concurrent_checks_and_two_entries_do_not_cross_deduplication(hass, asset):
    entry, issued, removed = asset
    await configure(hass, entry)
    second = MockConfigEntry(domain=DOMAIN, title="第二台", version=2,
        data={**entry.data, "device_name":"第二台"}, options=deepcopy(dict(entry.options)))
    second.add_to_hass(hass)
    assert await hass.config_entries.async_setup(second.entry_id)
    await hass.async_block_till_done()
    hass.states.async_set(SOURCE, "2")
    await asyncio.gather(*(async_check_consumables(hass, entry) for _ in range(4)))
    await hass.async_block_till_done()
    assert len(issued) == 2 and issued[0]["notification_id"] != issued[1]["notification_id"]
    await configure(hass, second, enabled=False)
    assert len(removed) == 1 and SENT in entry.options and SENT not in second.options
    assert await hass.config_entries.async_unload(second.entry_id)


@pytest.mark.parametrize("cycle, elapsed, status", [
    (1,0,"normal"), (1,1,"empty"), (1,2,"empty"), (10,9,"low"), (1000,899,"normal"),
    (1000,999,"low"), (0,1,"unavailable"), (90,-1,"unavailable"),
    (1.5,1,"unavailable"), (True,1,"unavailable"),
])
def test_manual_day_boundaries_use_real_days_not_rounded_percent(cycle, elapsed, status):
    original = manual(cycle=cycle,last_replace=str(TODAY - timedelta(days=elapsed)))
    metrics = consumable_metrics(None, original, TODAY)
    assert metrics[LOW_REMINDER]["status"] == status
    assert metrics["replacement_due"] == (status in ("low","empty"))
    assert metrics["tracking_available"] == (status != "unavailable")
    if status == "low":
        assert metrics["percent"] > 0
    if not elapsed:
        assert metrics["percent"] == 100
    assert original["accumulated_cost"] == 30 and LOW_REMINDER not in original


def test_legacy_tracking_and_unknown_dates_do_not_become_empty():
    hass = SimpleNamespace(states={SOURCE: SimpleNamespace(state="0")})
    linked = smart()
    del linked["tracking_mode"]
    assert consumable_metrics(hass, linked, TODAY)[LOW_REMINDER]["status"] == "empty"
    explicit = manual(linked_entity=SOURCE,last_replace=str(TODAY))
    assert consumable_metrics(hass, explicit, TODAY)[LOW_REMINDER]["status"] == "normal"
    for value in ("bad", None):
        metrics = consumable_metrics(hass, manual(last_replace=value), TODAY)
        assert not metrics["tracking_available"] and not metrics["replacement_due"]


async def test_transient_reset_rechecks_current_reading_under_write_lock(hass, asset):
    entry, issued, _ = asset
    options = deepcopy(dict(entry.options))
    options["consumables_list"][1]["auto_record_replacement"] = True
    hass.config_entries.async_update_entry(entry, options=options)
    await hass.async_block_till_done()
    await configure(hass, entry)
    await read(hass, "5")
    async with _entry_lock(hass, entry.entry_id):
        hass.states.async_set(SOURCE, "99")
        await asyncio.sleep(0)
        hass.states.async_set(SOURCE, "unavailable")
    await hass.async_block_till_done()
    assert item(entry)["accumulated_cost"] == 30
    assert "replacement_revision" not in item(entry)
    await read(hass, "4")
    assert len(issued) == 1


async def test_small_rebound_after_manual_replace_does_not_charge_when_real_reset_arrives(hass, asset, freezer):
    entry, issued, _ = asset
    options = deepcopy(dict(entry.options))
    options["consumables_list"][1]["auto_record_replacement"] = True
    hass.config_entries.async_update_entry(entry, options=options)
    await hass.async_block_till_done()
    await configure(hass, entry, threshold=0)
    await read(hass, "0")
    await call(hass, entry, "replace_consumable", cons_id="ro", cost=9, request_id="paid")
    await read(hass, "1")
    freezer.move_to(at(1))
    await read(hass, "99")
    assert item(entry)["accumulated_cost"] == 39
    assert len(issued) == 1 and PENDING_SOURCE not in item(entry)


async def test_restart_from_serialized_options_preserves_delivery_and_other_reminders(hass, asset, freezer):
    entry, issued, _ = asset
    freezer.move_to(at(hour=12))
    await configure(hass, entry, "paper")
    await configure(hass, entry)
    await read(hass, "1")
    await call(hass, entry, "set_warranty", expected_revision="0", expires_on=str(TODAY),
               reminders=True, request_id="warranty")
    assert len(issued) == 2 and entry.options["warranty_reminders_sent"]["main"]["threshold"] == 0
    saved = json.loads(json.dumps(dict(entry.options)))
    before = ids(hass, entry)
    assert await hass.config_entries.async_unload(entry.entry_id)
    hass.config_entries.async_update_entry(entry, options={})
    hass.config_entries.async_update_entry(entry, options=saved)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert len(issued) == 2 and ids(hass, entry) == before
    assert entry.options == saved
    await read(hass, "0")
    assert len(issued) == 3 and entry.options[SENT]["ro"]["stage"] == "empty"
    assert entry.options["warranty_reminders_sent"] == saved["warranty_reminders_sent"]


async def test_switching_off_notifications_does_not_cancel_pending_charge_protection(hass, asset, freezer):
    entry, issued, _ = asset
    options = deepcopy(dict(entry.options))
    options["consumables_list"][1]["auto_record_replacement"] = True
    hass.config_entries.async_update_entry(entry, options=options)
    await hass.async_block_till_done()
    await configure(hass, entry)
    await read(hass, "5")
    await call(hass, entry, "replace_consumable", cons_id="ro", cost=4, request_id="manual")
    await configure(hass, entry, enabled=False)
    assert item(entry)[PENDING_SOURCE] == SOURCE
    freezer.move_to(at(1))
    await read(hass, "93")
    await read(hass, "2")
    assert item(entry)["accumulated_cost"] == 34 and PENDING_SOURCE not in item(entry)
    assert len(issued) == 1 and SENT not in entry.options


async def test_threshold_change_reconciles_low_without_double_delivery(hass, asset):
    entry, issued, removed = asset
    await configure(hass, entry, threshold=5)
    await read(hass, "9")
    assert not issued
    await configure(hass, entry, threshold=10)
    await configure(hass, entry, threshold=15)
    assert len(issued) == 1
    await configure(hass, entry, threshold=0)
    assert removed == [issued[0]["notification_id"]] and SENT not in entry.options
    await read(hass, "0")
    assert len(issued) == 2 and "耗尽" in issued[-1]["title"]
