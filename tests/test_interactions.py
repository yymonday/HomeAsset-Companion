"""Progressive forms must not change fields that were not edited."""

import asyncio
from copy import deepcopy
from datetime import date
import json
from pathlib import Path

import pytest
import voluptuous as vol
import voluptuous_serialize
from homeassistant.helpers import config_validation as cv, entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry
import custom_components.device_companion.config_flow as flow_module
from custom_components.device_companion.calendar import DeviceCompanionCalendar
from custom_components.device_companion.const import TRACKING_MODE_SMART
from custom_components.device_companion.reminders import async_check_expiry
from custom_components.device_companion.sensor import _consumable_metrics


@pytest.fixture
async def asset_entry(hass, enable_custom_integrations, monkeypatch):
    monkeypatch.setattr(flow_module, "today_local", lambda: date(2026, 10, 20))
    entry = MockConfigEntry(domain="device_companion", version=2, title="手机",
        data={"kind":"asset", "category":"数码产品", "device_name":"手机", "purchase_date":"2026-10-01",
              "total_price":12000, "is_installment":True, "installment_months":24, "installment_interest":120},
        options={"status":"active", "early_payoff":True, "early_payoff_fee":30, "sync_to_calendar":False,
                 "accessories_list":[{"id":"case", "name":"手机壳", "price":220, "purchase_date":"2026-10-01",
                     "is_installment":True, "installment_months":3, "installment_interest":5,
                     "early_payoff":True, "early_payoff_fee":2, "status":"active", "compat_field":"keep"}],
                 "consumables_list":[{"id":"filter", "name":"滤芯", "price":100, "cycle":90, "last_replace":"2026-10-01",
                     "tracking_mode":"manual", "accumulated_cost":300, "compat_field":"keep"}]})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    yield entry
    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def options_step(hass, entry, step):
    result = await hass.config_entries.options.async_init(entry.entry_id)
    return await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id":step})


@pytest.mark.asyncio
async def test_main_lifecycle_snapshots_latest_cost_and_survives_reload(hass, asset_entry):
    entry = asset_entry
    data, before = deepcopy(dict(entry.data)), deepcopy(dict(entry.options))
    flow = await options_step(hass, entry, "manage_lifecycle")
    # An open form must observe a later cost edit, not its old form snapshot.
    updated = deepcopy(dict(entry.options))
    updated["consumables_list"][0]["accumulated_cost"] = 500
    hass.config_entries.async_update_entry(entry, options=updated)
    await hass.config_entries.options.async_configure(flow["flow_id"], {"status":"idle"})
    await hass.async_block_till_done()
    history = deepcopy(entry.options["lifecycle_cost_history"])
    assert history[0]["historical_daily_cost"] == round((12150 + 500 + 227) / 19, 2)
    assert history[0]["changed_at"] == "2026-10-20"
    assert entry.data == data and entry.options["accessories_list"] == before["accessories_list"]
    registry = er.async_get(hass)
    entity_id = registry.async_get_entity_id("sensor", "device_companion", f"companion_{entry.entry_id}")
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.options["lifecycle_cost_history"] == history
    assert registry.async_get_entity_id("sensor", "device_companion", f"companion_{entry.entry_id}") == entity_id
    flow = await options_step(hass, entry, "manage_lifecycle")
    await hass.config_entries.options.async_configure(flow["flow_id"], {"status":"idle"})
    await hass.async_block_till_done()
    assert entry.options["lifecycle_cost_history"] == history
    flow = await options_step(hass, entry, "manage_lifecycle")
    await hass.config_entries.options.async_configure(flow["flow_id"], {"status":"active"})
    await hass.async_block_till_done()
    assert len(entry.options["lifecycle_cost_history"]) == 2
    assert entry.options["lifecycle_cost_history"][0] == history[0]
    await hass.services.async_call("device_companion", "set_lifecycle", {
        "entity_id":entity_id, "status":"idle"}, blocking=True)
    await hass.async_block_till_done()
    await hass.services.async_call("device_companion", "quick_action", {
        "entity_id":entity_id, "action":"set_lifecycle", "status":"active"}, blocking=True)
    await hass.async_block_till_done()
    assert len(entry.options["lifecycle_cost_history"]) == 4
    assert entry.options["lifecycle_cost_history"][0] == history[0]


@pytest.mark.asyncio
async def test_main_lifecycle_day_is_read_after_lock_not_before_midnight(hass, asset_entry, monkeypatch):
    entry = asset_entry
    flow = await options_step(hass, entry, "manage_lifecycle")
    lock = hass.data["device_companion"]["entry_locks"].setdefault(entry.entry_id, asyncio.Lock())
    await lock.acquire()
    task = asyncio.create_task(hass.config_entries.options.async_configure(flow["flow_id"], {"status":"idle"}))
    try:
        await asyncio.sleep(0)
        monkeypatch.setattr(flow_module, "today_local", lambda: date(2026,10,21))
    finally:
        lock.release()
    await task
    await hass.async_block_till_done()
    node = entry.options["lifecycle_cost_history"][0]
    assert node["changed_at"] == "2026-10-21"
    assert node["historical_daily_cost"] == round((12150 + 300 + 227) / 20, 2)


@pytest.mark.asyncio
async def test_basic_name_edit_preserves_hidden_payment_fields(hass, asset_entry):
    entry = asset_entry
    data, options = deepcopy(dict(entry.data)), deepcopy(dict(entry.options))
    flow = await options_step(hass, entry, "edit_basic")
    await hass.config_entries.options.async_configure(flow["flow_id"], {
        "device_name":"新名称", "purchase_date":"2026-10-01", "category":"数码产品", "total_price":12000,
    })
    await hass.async_block_till_done()
    assert entry.data == {**data, "device_name":"新名称"}
    assert entry.options == options


@pytest.mark.asyncio
async def test_accessory_edit_schema_has_no_payment_state_or_delete(hass, asset_entry):
    flow = await options_step(hass, asset_entry, "manage_acc_select")
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"selected_item":"case"})
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"next_step_id":"manage_acc_edit"})
    fields = {key.schema for key in flow["data_schema"].schema}
    assert not fields.intersection({"installment_months", "early_payoff", "recovery_amount", "delete_this", "status"})


async def child_action(hass, entry, action, *, consumable=False):
    flow = await options_step(hass, entry, "manage_consumables" if consumable else "manage_acc_select")
    flow = await hass.config_entries.options.async_configure(flow["flow_id"],
        {"selected_consumable":"filter"} if consumable else {"selected_item":"case"})
    return await hass.config_entries.options.async_configure(flow["flow_id"], {"next_step_id":action})


def fields(flow):
    return {key.schema for key in flow["data_schema"].schema}


def frontend_initial_values(schema):
    """Model HA's serialized initial-data contract, not a native browser render.

    HA checks the outer default before recursing into an expandable section:
    frontend/src/components/ha-form/compute-initial-ha-form-data.ts.
    """
    result = {}
    for field in schema:
        suggested = field.get("description", {}).get("suggested_value")
        if suggested is not None:
            result[field["name"]] = deepcopy(suggested)
        elif "default" in field:
            result[field["name"]] = deepcopy(field["default"])
        elif field.get("type") == "expandable":
            result[field["name"]] = frontend_initial_values(field["schema"])
    return result


def serialized_initial_values(flow):
    rendered = voluptuous_serialize.convert(
        flow["data_schema"], custom_serializer=cv.custom_serializer
    )
    return frontend_initial_values(rendered)


@pytest.mark.asyncio
@pytest.mark.parametrize("consumable", [False, True])
@pytest.mark.parametrize("shown", [None, False, True])
async def test_collapsed_child_section_initializes_saved_image_and_visibility(
    hass, asset_entry, consumable, shown
):
    entry = asset_entry
    key = "consumables_list" if consumable else "accessories_list"
    options = deepcopy(dict(entry.options))
    item = options[key][0]
    item["image"] = "/local/device_companion/original.png"
    if shown is not None:
        item["show_on_card"] = shown
    hass.config_entries.async_update_entry(entry, options=options)
    await hass.async_block_till_done()
    before = deepcopy(dict(entry.options))
    flow = await child_action(hass, entry,
        "edit_consumable_form" if consumable else "manage_acc_edit",
        consumable=consumable)
    initial = serialized_initial_values(flow)
    assert initial["appearance"] == {
        "image": item["image"], "show_on_card": True if shown is None else shown
    }
    # No expansion or switch click: submit the browser's initial values as-is.
    result = await hass.config_entries.options.async_configure(flow["flow_id"], initial)
    assert result["reason"] == "settings_saved"
    await hass.async_block_till_done()
    expected = deepcopy(before)
    expected[key][0]["show_on_card"] = True if shown is None else shown
    assert entry.options == expected


@pytest.mark.asyncio
async def test_new_child_sections_have_explicit_visible_default(hass, asset_entry):
    flow = await options_step(hass, asset_entry, "manage_acc_select")
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"selected_item":"ADD_NEW"})
    assert serialized_initial_values(flow)["appearance"] == {"show_on_card": True}
    hass.config_entries.options.async_abort(flow["flow_id"])
    flow = await options_step(hass, asset_entry, "manage_consumables")
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"selected_consumable":"ADD_NEW"})
    assert serialized_initial_values(flow)["appearance"] == {"show_on_card": True}


@pytest.mark.asyncio
async def test_collapsed_main_section_initializes_existing_image(hass, asset_entry):
    hass.config_entries.async_update_entry(asset_entry,
        data={**asset_entry.data, "device_image":"/local/device_companion/main.png"})
    await hass.async_block_till_done()
    flow = await options_step(hass, asset_entry, "edit_basic")
    assert serialized_initial_values(flow)["appearance"] == {
        "device_image":"/local/device_companion/main.png"
    }


def test_native_menu_titles_do_not_require_description_placeholders():
    base = Path(__file__).parents[1] / "custom_components/device_companion"
    for file in (base / "strings.json", base / "translations/zh-Hans.json"):
        steps = json.loads(file.read_text())["options"]["step"]
        for key in ("accessory_actions", "consumable_actions"):
            assert "{" not in steps[key]["title"]
            assert "{item_name}" in steps[key]["description"]


@pytest.mark.parametrize("value", [float("nan"), float("inf"), -1, True, False, "not a number"])
def test_financial_box_rejects_invalid_values(value):
    with pytest.raises(vol.Invalid):
        flow_module._number()(value)


def test_number_and_appearance_schema_use_native_box_and_collapsed_section():
    schema = vol.Schema({vol.Required("amount"):flow_module._number(),
                         vol.Required("months"):flow_module._number(minimum=1,maximum=240,step=1),
                         vol.Required("appearance"):flow_module._appearance({}, child=True)})
    rendered = voluptuous_serialize.convert(schema, custom_serializer=cv.custom_serializer)
    assert rendered[0]["selector"]["number"]["mode"] == "box"
    assert rendered[1]["selector"]["number"]["mode"] == "box"
    assert rendered[2]["type"] == "expandable" and not rendered[2]["expanded"]
    for value in (0, 1.5, 241):
        with pytest.raises(vol.Invalid):
            schema.schema[next(key for key in schema.schema if key.schema == "months")](value)


@pytest.mark.asyncio
async def test_accessory_hide_preserves_costs_ids_and_compatibility(hass, asset_entry):
    entry = asset_entry
    registry = er.async_get(hass)
    main_id = registry.async_get_entity_id("sensor", "device_companion", f"companion_{entry.entry_id}")
    child_id = registry.async_get_entity_id("sensor", "device_companion", f"acc_{entry.entry_id}_case")
    registry_before = registry.async_get(child_id)
    before = deepcopy(entry.options["accessories_list"][0])
    costs = {key:hass.states.get(main_id).attributes[key] for key in ("net_investment", "total_accessory_net", "historical_daily_cost")}
    flow = await child_action(hass, entry, "manage_acc_edit")
    result = await hass.config_entries.options.async_configure(flow["flow_id"], {
        "name":"新手机壳", "price":220, "purchase_date":"2026-10-01", "appearance":{"show_on_card":False},
    })
    assert result["reason"] == "settings_saved"
    await hass.async_block_till_done()
    assert entry.options["accessories_list"][0] == {**before, "name":"新手机壳", "show_on_card":False}
    state = hass.states.get(main_id)
    assert {key:state.attributes[key] for key in costs} == costs
    assert state.attributes["accessories_list"][0]["show_on_card"] is False
    assert registry.async_get_entity_id("sensor", "device_companion", f"acc_{entry.entry_id}_case") == child_id
    assert registry.async_get(child_id).device_id == registry_before.device_id


@pytest.mark.asyncio
async def test_consumable_basic_edit_does_not_replace_or_reset_history(hass, asset_entry):
    before = deepcopy(asset_entry.options["consumables_list"][0])
    flow = await child_action(hass, asset_entry, "edit_consumable_form", consumable=True)
    assert fields(flow) == {"edit_name", "edit_price", "appearance"}
    await hass.config_entries.options.async_configure(flow["flow_id"], {
        "edit_name":"静音滤芯", "edit_price":100, "appearance":{"show_on_card":False},
    })
    await hass.async_block_till_done()
    assert asset_entry.options["consumables_list"][0] == {**before, "name":"静音滤芯", "show_on_card":False}


@pytest.mark.asyncio
async def test_finance_branches_cancel_without_writing_and_payoff_only_when_chosen(hass, asset_entry):
    data, options = deepcopy(dict(asset_entry.data)), deepcopy(dict(asset_entry.options))
    flow = await options_step(hass, asset_entry, "edit_payment")
    assert fields(flow) == {"is_installment"}
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"is_installment":True})
    assert fields(flow) == {"installment_months", "installment_interest", "early_payoff"}
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"installment_months":12,"installment_interest":50,"early_payoff":True})
    assert fields(flow) == {"early_payoff_fee"}
    assert asset_entry.data == data and asset_entry.options == options
    hass.config_entries.options.async_abort(flow["flow_id"])
    assert asset_entry.data == data and asset_entry.options == options
    flow = await options_step(hass, asset_entry, "edit_payment")
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"is_installment":True})
    result = await hass.config_entries.options.async_configure(flow["flow_id"], {"installment_months":12,"installment_interest":50,"early_payoff":False})
    assert result["reason"] == "settings_saved"
    await hass.async_block_till_done()
    assert asset_entry.data["installment_months"] == 12 and asset_entry.data["installment_interest"] == 50
    assert asset_entry.options["early_payoff"] is False and asset_entry.options["early_payoff_fee"] == 30


@pytest.mark.asyncio
async def test_disable_accessory_installment_preserves_dormant_parameters(hass, asset_entry):
    before = deepcopy(asset_entry.options["accessories_list"][0])
    flow = await child_action(hass, asset_entry, "accessory_payment")
    await hass.config_entries.options.async_configure(flow["flow_id"], {"is_installment":False})
    await hass.async_block_till_done()
    assert asset_entry.options["accessories_list"][0] == {**before,"is_installment":False}
    main_id = er.async_get(hass).async_get_entity_id("sensor", "device_companion", f"companion_{asset_entry.entry_id}")
    assert hass.states.get(main_id).attributes["total_accessory_net"] == 220


@pytest.mark.asyncio
@pytest.mark.parametrize("smart", [False, True])
async def test_new_consumable_only_saves_at_last_branch(hass, asset_entry, smart):
    before = deepcopy(dict(asset_entry.options))
    flow = await options_step(hass, asset_entry, "manage_consumables")
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"selected_consumable":"ADD_NEW"})
    assert not fields(flow).intersection({"new_cycle", "linked_entity", "auto_record_replacement"})
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {
        "new_name":"新滤网", "new_price":80, "tracking_mode":TRACKING_MODE_SMART if smart else "manual",
    })
    assert fields(flow) == ({"start_date","linked_entity","auto_record_replacement"} if smart else {"start_date","cycle"})
    assert asset_entry.options == before
    values = {"start_date":"2026-10-20", **({"linked_entity":"sensor.filter_life","auto_record_replacement":False} if smart else {"cycle":180})}
    await hass.config_entries.options.async_configure(flow["flow_id"], values)
    await hass.async_block_till_done()
    new = asset_entry.options["consumables_list"][-1]
    assert new["id"].startswith("cons_") and new["accumulated_cost"] == 80 and new["last_replace"] == "2026-10-20"
    assert asset_entry.options["consumables_list"][0] == before["consumables_list"][0]


@pytest.mark.asyncio
async def test_manual_switch_retains_old_entity_but_never_automatically_bills(hass, asset_entry):
    item = {**asset_entry.options["consumables_list"][0], "tracking_mode":TRACKING_MODE_SMART, "linked_entity":"sensor.old_filter", "auto_record_replacement":True}
    hass.config_entries.async_update_entry(asset_entry, options={**asset_entry.options,"consumables_list":[item]})
    await hass.async_block_till_done()
    flow = await child_action(hass, asset_entry, "consumable_tracking", consumable=True)
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"tracking_mode":"manual"})
    assert "linked_entity" not in fields(flow)
    await hass.config_entries.options.async_configure(flow["flow_id"], {"start_date":"2026-10-01","cycle":120})
    await hass.async_block_till_done()
    saved = deepcopy(asset_entry.options["consumables_list"][0])
    assert saved == {**item,"tracking_mode":"manual","cycle":120}
    assert not _consumable_metrics(hass, saved, date(2026,10,20))["is_smart"]
    assert _consumable_metrics(hass, {k:v for k,v in item.items() if k!="tracking_mode"}, date(2026,10,20))["is_smart"]
    hass.states.async_set("sensor.old_filter", "10")
    await hass.async_block_till_done()
    hass.states.async_set("sensor.old_filter", "100")
    await hass.async_block_till_done()
    assert asset_entry.options["consumables_list"][0] == saved


@pytest.mark.asyncio
async def test_sold_recovery_is_a_separate_confirmation_and_cancel_is_safe(hass, asset_entry):
    before = deepcopy(dict(asset_entry.options))
    flow = await child_action(hass, asset_entry, "accessory_status")
    assert fields(flow) == {"status"}
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"status":"sold"})
    assert fields(flow) == {"recovery_amount"} and asset_entry.options == before
    await hass.config_entries.options.async_configure(flow["flow_id"], {"recovery_amount":100})
    await hass.async_block_till_done()
    item = asset_entry.options["accessories_list"][0]
    assert item["status"] == "sold" and item["recovery_amount"] == 100 and item["id"] == "case"
    flow = await child_action(hass, asset_entry, "accessory_status")
    await hass.config_entries.options.async_configure(flow["flow_id"], {"status":"active"})
    await hass.async_block_till_done()
    assert not asset_entry.options["accessories_list"][0].get("retirement_date")


@pytest.mark.asyncio
async def test_delete_requires_explicit_confirmation_and_preserves_other_records(hass, asset_entry):
    before = deepcopy(dict(asset_entry.options))
    flow = await child_action(hass, asset_entry, "delete_accessory")
    result = await hass.config_entries.options.async_configure(flow["flow_id"], {"confirm_delete":False})
    assert result["errors"]["base"] == "confirmation_required" and asset_entry.options == before
    await hass.config_entries.options.async_configure(flow["flow_id"], {"confirm_delete":True})
    await hass.async_block_till_done()
    assert asset_entry.options == {**before,"accessories_list":[]}


@pytest.mark.asyncio
async def test_open_edit_merges_latest_concurrent_cost_without_overwriting(hass, asset_entry):
    flow = await child_action(hass, asset_entry, "edit_consumable_form", consumable=True)
    item = {**asset_entry.options["consumables_list"][0],"accumulated_cost":400,"last_replace":"2026-10-19","audit_marker":"concurrent"}
    hass.config_entries.async_update_entry(asset_entry, options={**asset_entry.options,"consumables_list":[item],"compat_root":"preserve"})
    await hass.async_block_till_done()
    await hass.config_entries.options.async_configure(flow["flow_id"], {"edit_name":"更新名称","edit_price":100})
    await hass.async_block_till_done()
    assert asset_entry.options["compat_root"] == "preserve"
    assert asset_entry.options["consumables_list"][0] == {**item,"name":"更新名称","show_on_card":True}


@pytest.mark.asyncio
async def test_edit_target_removed_while_open_does_not_recreate_it(hass, asset_entry):
    flow = await child_action(hass, asset_entry, "manage_acc_edit")
    hass.config_entries.async_update_entry(asset_entry, options={**asset_entry.options,"accessories_list":[]})
    await hass.async_block_till_done()
    result = await hass.config_entries.options.async_configure(flow["flow_id"], {"name":"ghost","price":10,"purchase_date":"2026-10-01"})
    assert result["reason"] == "item_not_found" and asset_entry.options["accessories_list"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize("smart", [False,True])
async def test_initial_device_consumable_flow_is_conditional_and_flattens_sections(hass, enable_custom_integrations, smart):
    flow = await hass.config_entries.flow.async_init("device_companion", context={"source":"user"})
    flow = await hass.config_entries.flow.async_configure(flow["flow_id"], {"category":"生活家电"})
    flow = await hass.config_entries.flow.async_configure(flow["flow_id"], {"device_name":"净水器","purchase_date":"2026-10-01","total_price":1000,"has_consumable":True,"has_installment":False,"appearance":{"device_image":"/local/filter.png"}})
    assert fields(flow) == {"consumable_name","consumable_price","tracking_mode","appearance"}
    assert serialized_initial_values(flow)["appearance"] == {"show_on_card": True}
    flow = await hass.config_entries.flow.async_configure(flow["flow_id"], {"consumable_name":"滤芯","consumable_price":50,"tracking_mode":TRACKING_MODE_SMART if smart else "manual"})
    assert len(hass.config_entries.async_entries("device_companion")) == 0
    result = await hass.config_entries.flow.async_configure(flow["flow_id"], {"start_date":"2026-10-01",**({"linked_entity":"sensor.life","auto_record_replacement":False} if smart else {"cycle":90})})
    entry = result["result"]
    await hass.async_block_till_done()
    assert entry.data["device_image"] == "/local/filter.png" and "appearance" not in entry.data
    item = entry.options["consumables_list"][0]
    assert item["cycle"] == (0 if smart else 90) and item["accumulated_cost"] == 50
    assert "appearance" not in item
    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


def test_interaction_translations_have_all_new_steps_and_sections():
    base = Path(__file__).parents[1] / "custom_components/device_companion"
    strings = json.loads((base/"strings.json").read_text())
    assert strings == json.loads((base / "translations/en.json").read_text())
    assert strings["config"]["step"]["user"]["title"] == "Add a record"
    for step in ("edit_payment","accessory_payment","payment_installment","payment_payoff","accessory_actions","consumable_actions","manage_consumables","consumable_tracking","consumable_manual","consumable_smart","accessory_status","lifecycle_recovery","delete_accessory","delete_consumable","perk_expiration"):
        assert strings["options"]["step"][step]["title"]
    for step in ("edit_consumable_form","manage_acc_edit","manage_perk_add"):
        assert strings["options"]["step"][step]["sections"]["appearance"]["data"]["show_on_card"]


@pytest.fixture
async def monthly_subscription(hass, enable_custom_integrations, monkeypatch):
    for module in ("", "sensor.", "config_flow."):
        monkeypatch.setattr(f"custom_components.device_companion.{module}today_local", lambda: date(2026, 12, 12))
    flow = await hass.config_entries.flow.async_init("device_companion", context={"source": "user"})
    flow = await hass.config_entries.flow.async_configure(flow["flow_id"], {"category": "虚拟服务"})
    result = await hass.config_entries.flow.async_configure(flow["flow_id"], {
        "device_name": "家庭订阅", "purchase_date": "2026-12-01", "total_price": 100,
        "plan_monthly_price": 100, "sub_period": "1个月", "service_period_months": 1,
    })
    entry = result["result"]
    await hass.async_block_till_done()
    entity_id = er.async_get(hass).async_get_entity_id("sensor", "device_companion", f"companion_{entry.entry_id}")
    yield entry, entity_id
    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def renew_during_edit(hass, entity_id):
    await hass.services.async_call("device_companion", "renew_service", {
        "entity_id": entity_id, "paid_at": "2026-12-12", "cost": 100, "months": 1,
        "request_id": "during-edit",
    }, blocking=True)
    await hass.async_block_till_done()


async def test_basic_rename_after_renewal_keeps_latest_data_and_options(hass, monthly_subscription, monkeypatch):
    entry, entity_id = monthly_subscription
    flow = await options_step(hass, entry, "edit_basic")
    form = serialized_initial_values(flow)
    assert form["expiration_date"] == "2027-01-01"
    await renew_during_edit(hass, entity_id)
    hass.config_entries.async_update_entry(
        entry, data={**entry.data, "device_image": "/local/new.png"},
        options={**entry.options, "expiry_reminders": True, "plan_monthly_price": 150},
    )
    expected = deepcopy(dict(entry.options))
    result = await hass.config_entries.options.async_configure(
        flow["flow_id"], {**form, "device_name": "改名"}
    )
    await hass.async_block_till_done()
    assert result["reason"] == "settings_saved"
    assert entry.title == entry.data["device_name"] == "改名"
    assert entry.data["device_image"] == "/local/new.png"
    assert entry.options == expected
    attrs = hass.states.get(entity_id).attributes
    assert attrs["expiration_date"] == attrs["payment_coverage_end"] == "2027-01-12"
    assert attrs["expiry_reminders"] and len(attrs["service_payments"]) == 2
    assert attrs["payment_coverage_status"] == "ok"
    events = DeviceCompanionCalendar(entry)._build_events(date(2027, 1, 1), date(2027, 2, 1))
    assert [(event.start, event.end) for event in events] == [(date(2027, 1, 12), date(2027, 1, 13))]
    monkeypatch.setattr("custom_components.device_companion.reminders.today_local", lambda: date(2027, 1, 5))
    await async_check_expiry(hass, entry)
    assert entry.options["expiry_reminder_sent"] == {"expiration": "2027-01-12", "thresholds": [7]}


@pytest.mark.parametrize("resolution", ["latest", "mine", "cancel"])
async def test_concurrent_period_edit_requires_choice_before_any_write(hass, monthly_subscription, resolution):
    entry, entity_id = monthly_subscription
    flow = await options_step(hass, entry, "edit_basic")
    form = serialized_initial_values(flow)
    await renew_during_edit(hass, entity_id)
    expected = deepcopy(dict(entry.options))
    result = await hass.config_entries.options.async_configure(
        flow["flow_id"], {**form, "device_name": "改名", "expiration_date": "2027-01-16"}
    )
    assert result["step_id"] == "resolve_basic_conflict"
    assert "2027-01-12" in str(result["description_placeholders"])
    assert "2027-01-16" in str(result["description_placeholders"])
    assert entry.title == "家庭订阅" and entry.options == expected
    if resolution == "cancel":
        hass.config_entries.options.async_abort(result["flow_id"])
        assert entry.title == "家庭订阅" and entry.options == expected
        return
    saved = await hass.config_entries.options.async_configure(result["flow_id"], {"resolution": resolution})
    assert saved["reason"] == "settings_saved"
    assert entry.title == "改名"
    assert entry.options["service_payments"] == expected["service_payments"]
    assert entry.options["expiration_date"] == ("2027-01-12" if resolution == "latest" else "2027-01-16")
    assert entry.options["service_period_start"] == expected["service_period_start"]


async def test_initial_payment_locked_and_adjusted_through_bills(hass, monthly_subscription):
    entry, entity_id = monthly_subscription
    original = deepcopy(entry.options["service_payments"][0])
    flow = await options_step(hass, entry, "edit_basic")
    form = serialized_initial_values(flow)
    result = await hass.config_entries.options.async_configure(
        flow["flow_id"], {**form, "total_price": 120, "device_name": "不应写入"}
    )
    assert result["reason"] == "initial_payment_locked"
    assert entry.title == "家庭订阅" and entry.data["total_price"] == 100
    for operation, cost, expected in [("correction", 120, 120), ("refund", 10, 110)]:
        await hass.services.async_call("device_companion", "adjust_service_bill", {
            "entity_id": entity_id, "bill_id": original["id"], "operation": operation,
            "cost": cost, "description": "核对首笔", "request_id": operation,
        }, blocking=True)
        await hass.async_block_till_done()
        assert entry.data["total_price"] == 100 and entry.options["service_payments"] == [original]
        attrs = hass.states.get(entity_id).attributes
        assert attrs["net_investment"] == attrs["current_period_total_cost"] == expected
    assert [item["amount"] for item in entry.options["service_adjustments"]] == [20, -10]
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).attributes["net_investment"] == 110


async def test_historical_subscription_without_initial_bill_remains_editable(hass, monthly_subscription):
    entry, entity_id = monthly_subscription
    await renew_during_edit(hass, entity_id)
    history = entry.options["service_payments"][1:]
    hass.config_entries.async_update_entry(entry, options={**entry.options, "service_payments": history})
    flow = await options_step(hass, entry, "edit_basic")
    assert "仅有历史累计" in str(flow["description_placeholders"])
    result = await hass.config_entries.options.async_configure(
        flow["flow_id"], {**serialized_initial_values(flow), "total_price": 125}
    )
    assert result["reason"] == "settings_saved"
    assert entry.data["total_price"] == 125 and entry.options["service_payments"] == history


async def test_concurrent_photo_and_price_resolutions_recheck_latest_before_writing(hass, asset_entry):
    entry = asset_entry
    hass.config_entries.async_update_entry(entry, data={**entry.data, "device_image": "/local/old.png"})
    flow = await options_step(hass, entry, "edit_basic")
    form = serialized_initial_values(flow)
    form.update(total_price=10000, appearance={"device_image": "/local/mine.png"})
    hass.config_entries.async_update_entry(entry, title="新名称", data={
        **entry.data, "device_name": "新名称", "device_image": "/local/theirs.png", "total_price": 11000,
    })
    result = await hass.config_entries.options.async_configure(flow["flow_id"], form)
    assert result["step_id"] == "resolve_basic_conflict"
    assert "11000" in result["description_placeholders"]["values"]
    hass.config_entries.async_update_entry(entry, data={**entry.data, "total_price": 11500})
    result = await hass.config_entries.options.async_configure(flow["flow_id"], {"resolution": "mine"})
    assert "11500" in result["description_placeholders"]["values"]
    result = await hass.config_entries.options.async_configure(flow["flow_id"], {"resolution": "latest"})
    assert "/local/theirs.png" in result["description_placeholders"]["values"]
    assert "/local/mine.png" in result["description_placeholders"]["values"]
    assert entry.data["device_image"] == "/local/theirs.png" and entry.data["total_price"] == 11500
    result = await hass.config_entries.options.async_configure(flow["flow_id"], {"resolution": "mine"})
    assert result["reason"] == "settings_saved"
    assert entry.data["device_image"] == "/local/mine.png" and entry.data["total_price"] == 11500
    assert entry.title == entry.data["device_name"] == "新名称"


async def test_same_edit_both_sides_and_unedited_collapsed_photo(hass, asset_entry):
    entry = asset_entry
    hass.config_entries.async_update_entry(entry, data={**entry.data, "device_image": "/local/old.png"})
    flow = await options_step(hass, entry, "edit_basic")
    form = serialized_initial_values(flow)
    hass.config_entries.async_update_entry(entry, data={
        **entry.data, "device_image": "/local/new.png", "total_price": 10000,
    })
    result = await hass.config_entries.options.async_configure(
        flow["flow_id"], {**form, "total_price": 10000, "sync_to_calendar": True}
    )
    assert result["reason"] == "settings_saved"
    assert entry.data["device_image"] == "/local/new.png" and entry.options["sync_to_calendar"]


async def test_period_group_conflict_and_invalid_date_can_be_fixed_without_partial_write(hass, monthly_subscription):
    entry, entity_id = monthly_subscription
    flow = await options_step(hass, entry, "edit_basic")
    form = serialized_initial_values(flow)
    await renew_during_edit(hass, entity_id)
    result = await hass.config_entries.options.async_configure(
        flow["flow_id"], {**form, "service_period_months": 2, "device_name": "改名"}
    )
    assert result["step_id"] == "resolve_basic_conflict"
    assert "2027-01-12" in result["description_placeholders"]["values"]
    hass.config_entries.options.async_abort(result["flow_id"])
    flow = await options_step(hass, entry, "edit_basic")
    result = await hass.config_entries.options.async_configure(flow["flow_id"], {
        **serialized_initial_values(flow), "expiration_date": "2026-12-05", "device_name": "改名",
    })
    assert result["errors"] == {"expiration_date": "expiration_before_start"}
    assert entry.title == "家庭订阅" and entry.options["expiration_date"] == "2027-01-12"
    result = await hass.config_entries.options.async_configure(flow["flow_id"], {
        **serialized_initial_values(result), "expiration_date": "2027-02-01",
    })
    assert result["reason"] == "settings_saved"
    assert entry.title == "改名" and entry.options["service_period_start"] == "2026-12-12"
    assert entry.options["service_period_days"] == 51


async def test_earlier_bill_adjustment_survives_rename_during_new_period(hass, monthly_subscription):
    entry, entity_id = monthly_subscription
    flow = await options_step(hass, entry, "edit_basic")
    price = next(field for field in voluptuous_serialize.convert(
        flow["data_schema"], custom_serializer=cv.custom_serializer
    ) if field["name"] == "total_price")
    assert len(price["selector"]["select"]["options"]) == 1
    assert "账单明细" in flow["description_placeholders"]["billing_note"]
    await renew_during_edit(hass, entity_id)
    bill_id = entry.options["service_payments"][0]["id"]
    await hass.services.async_call("device_companion", "adjust_service_bill", {
        "entity_id": entity_id, "bill_id": bill_id, "operation": "correction",
        "cost": 120, "description": "核对上期", "request_id": "older",
    }, blocking=True)
    await hass.config_entries.options.async_configure(flow["flow_id"], {
        **serialized_initial_values(flow), "device_name": "改名",
    })
    await hass.async_block_till_done()
    attrs = hass.states.get(entity_id).attributes
    assert attrs["net_investment"] == 220 and attrs["current_period_total_cost"] == 100
    assert attrs["service_adjustments"][0]["bill_id"] == bill_id
    assert entry.data["total_price"] == 100 and entry.options["expiration_date"] == "2027-01-12"


async def test_no_bill_no_expiration_legacy_and_late_initial_bill(hass, monthly_subscription):
    entry, _ = monthly_subscription
    original = deepcopy(dict(entry.options))
    legacy = {**original, "service_payments": []}
    legacy.pop("expiration_date")
    hass.config_entries.async_update_entry(entry, options=legacy)
    flow = await options_step(hass, entry, "edit_basic")
    result = await hass.config_entries.options.async_configure(flow["flow_id"], {
        **serialized_initial_values(flow), "total_price": 110,
    })
    assert result["reason"] == "settings_saved"
    assert entry.data["total_price"] == 110 and entry.options == legacy
    flow = await options_step(hass, entry, "edit_basic")
    hass.config_entries.async_update_entry(entry, options=original)
    result = await hass.config_entries.options.async_configure(flow["flow_id"], {
        **serialized_initial_values(flow), "total_price": 120,
    })
    assert result["reason"] == "initial_payment_locked"
    assert entry.data["total_price"] == 110 and entry.options == original
    flow = await options_step(hass, entry, "edit_basic")
    assert "不一致" in flow["description_placeholders"]["billing_note"]
    result = await hass.config_entries.options.async_configure(flow["flow_id"], {
        **serialized_initial_values(flow), "device_name": "改名",
    })
    assert result["reason"] == "settings_saved"
    assert entry.data["total_price"] == 110 and entry.options == original


@pytest.mark.parametrize("changed_date", [False, True])
async def test_open_tracking_form_cannot_undo_a_confirmed_replacement(hass, asset_entry, monkeypatch, changed_date):
    entry = asset_entry
    monkeypatch.setattr("custom_components.device_companion.today_local", lambda: date(2026, 10, 20))
    flow = await child_action(hass, entry, "consumable_tracking", consumable=True)
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"tracking_mode":"manual"})
    form = serialized_initial_values(flow)
    assert form["start_date"] == "2026-10-01"
    entity_id = er.async_get(hass).async_get_entity_id("sensor", "device_companion", f"companion_{entry.entry_id}")
    await hass.services.async_call("device_companion", "replace_consumable", {
        "entity_id": entity_id, "cons_id": "filter", "cost": 100, "request_id": "confirmed",
    }, blocking=True)
    await hass.async_block_till_done()
    confirmed = deepcopy(entry.options["consumables_list"][0])
    assert confirmed["last_replace"] == "2026-10-20"
    if changed_date:
        form["start_date"] = "2026-10-02"
    result = await hass.config_entries.options.async_configure(flow["flow_id"], {**form, "cycle": 120})
    assert result["reason"] == ("replacement_changed" if changed_date else "settings_saved")
    assert entry.options["consumables_list"][0] == (confirmed if changed_date else {**confirmed, "cycle": 120})


async def test_renew_preview_service_is_read_only_and_rechecked_under_entry_lock(hass, monthly_subscription):
    from homeassistant.exceptions import ServiceValidationError
    entry, entity = monthly_subscription
    data = {"entity_id":entity, "paid_at":"2026-12-12", "months":1}
    initial = deepcopy(dict(entry.options))
    preview = await hass.services.async_call("device_companion", "preview_renewal", data, blocking=True, return_response=True)
    assert preview["expiration_date"] == "2027-01-12" and preview["overlap_days"] == 20
    assert entry.options == initial
    await renew_during_edit(hass, entity)
    latest = deepcopy(dict(entry.options))
    with pytest.raises(ServiceValidationError, match="重新预览"):
        await hass.services.async_call("device_companion", "renew_service", {
            **data, "request_id":"stale", "expected_renewal":preview["expected_renewal"]
        }, blocking=True)
    assert entry.options == latest
    assert len(entry.options["service_payments"]) == 2
    assert len(entry.options["payment_requests"]) == 1


async def category_edit(hass, entry, target="生活家电"):
    flow = await options_step(hass, entry, "edit_basic")
    values = {**serialized_initial_values(flow), "category": target, "device_name": "改名并换分类"}
    return await hass.config_entries.options.async_configure(flow["flow_id"], values)


async def test_category_confirmation_is_atomic_and_merges_latest_children(hass, asset_entry):
    entry = asset_entry
    registry = er.async_get(hass)

    def identities():
        return {(item.entity_id, item.unique_id, item.device_id)
                for item in er.async_entries_for_config_entry(registry, entry.entry_id)}

    data = {**entry.data, "device_image": "/local/device_companion/test.png", "old_field": "keep"}
    options = {**entry.options, "sync_to_calendar": True, "warranty": {"expires_on": "2029-01-01"},
               "legacy": {"notes": ["kept"]}, "repair_history": []}
    hass.config_entries.async_update_entry(entry, data=data, options=options)
    await hass.async_block_till_done()
    old_ids = identities()
    assert len(old_ids) == 4
    flow = await category_edit(hass, entry)
    assert flow["step_id"] == "confirm_category"
    assert flow["description_placeholders"] == {"previous": "数码产品", "next": "生活家电"}
    assert entry.data == data and entry.options == options
    canceled = await hass.config_entries.options.async_configure(flow["flow_id"], {"confirm": False})
    assert canceled["reason"] == "category_canceled"
    assert entry.data == data and entry.options == options and entry.title == "手机"
    flow = await category_edit(hass, entry)
    target = registry.async_get_entity_id("sensor", "device_companion", f"companion_{entry.entry_id}")
    await hass.services.async_call("device_companion", "replace_consumable", {
        "entity_id": target, "cons_id": "filter", "cost": 10,
    }, blocking=True)
    await hass.async_block_till_done()
    updated = deepcopy(dict(entry.options))
    assert updated["consumables_list"][0]["accumulated_cost"] == 310
    result = await hass.config_entries.options.async_configure(flow["flow_id"], {"confirm": True})
    await hass.async_block_till_done()
    assert result["reason"] == "settings_saved"
    assert entry.data == {**data, "category": "生活家电", "device_name": "改名并换分类"}
    assert entry.title == "改名并换分类" and entry.options == updated
    assert identities() == old_ids


@pytest.mark.parametrize("changed", [{"category": "交通出行"}, {"kind": "service", "category": "虚拟服务"}])
async def test_category_confirmation_refuses_changed_source_without_saving_other_fields(hass, asset_entry, changed):
    flow = await category_edit(hass, asset_entry)
    data = {**asset_entry.data, **changed}
    before = deepcopy(dict(asset_entry.options))
    hass.config_entries.async_update_entry(asset_entry, data=data)
    await hass.async_block_till_done()
    result = await hass.config_entries.options.async_configure(flow["flow_id"], {"confirm": True})
    await hass.async_block_till_done()
    assert result["reason"] == "category_changed"
    assert asset_entry.data == data and asset_entry.title == "手机" and asset_entry.options == before


async def test_confirmed_category_rechecks_other_field_conflicts(hass, asset_entry):
    flow = await category_edit(hass, asset_entry)
    hass.config_entries.async_update_entry(asset_entry, data={**asset_entry.data, "device_name": "较新名称"},
                                           title="较新名称")
    await hass.async_block_till_done()
    result = await hass.config_entries.options.async_configure(flow["flow_id"], {"confirm": True})
    assert result["step_id"] == "resolve_basic_conflict" and asset_entry.data["category"] == "数码产品"
    saved = await hass.config_entries.options.async_configure(result["flow_id"], {"resolution": "latest"})
    await hass.async_block_till_done()
    assert saved["reason"] == "settings_saved"
    assert asset_entry.title == asset_entry.data["device_name"] == "较新名称"
    assert asset_entry.data["category"] == "生活家电"


async def test_legacy_category_and_unknown_options_survive_unrelated_edit(hass, asset_entry):
    entry = asset_entry
    data = {**entry.data, "category": "旧相机器材"}
    del data["kind"]
    before = deepcopy(dict(entry.options))
    hass.config_entries.async_update_entry(entry, data=data)
    await hass.async_block_till_done()
    flow = await options_step(hass, entry, "edit_basic")
    values = serialized_initial_values(flow)
    assert values["category"] == "旧相机器材"
    for target in ["虚拟服务", "纪念事件", "纪念珍藏"]:
        with pytest.raises(vol.Invalid):
            flow["data_schema"]({**values, "category": target})
    result = await hass.config_entries.options.async_configure(
        flow["flow_id"], {**values, "device_name": "镜头"})
    await hass.async_block_till_done()
    assert result["reason"] == "settings_saved" and entry.options == before
    assert entry.data == {**data, "device_name": "镜头"}


@pytest.mark.parametrize(("field", "value", "action"), [
    ("service_payments", [False], "renew_service"),
    ("service_charges", ["unreadable"], "record_service_charge"),
    ("service_period_snapshots", {}, "renew_service"),
    ("payment_requests", [17], "renew_service"),
    ("accumulated_cost", "not-money", "record_service_charge"),
])
async def test_append_refuses_to_erase_malformed_history(hass, monthly_subscription, field, value, action):
    from homeassistant.exceptions import ServiceValidationError

    entry, entity_id = monthly_subscription
    before = {**entry.options, field: value}
    hass.config_entries.async_update_entry(entry, options=before)
    await hass.async_block_till_done()
    payload = {"entity_id": entity_id, "cost": 0, "request_id": "test-preserve"}
    if action == "record_service_charge":
        payload["charge_type"] = "extra_quota"
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call("device_companion", action, payload, blocking=True)
    await hass.async_block_till_done()
    assert entry.options == before
    result = await hass.services.async_call("device_companion", "diagnose_record", {"entity_id": entity_id},
                                            blocking=True, return_response=True)
    assert any(item["path"].startswith("options." + field) for item in result["issues"])


async def test_malformed_idle_history_blocks_transition_but_not_rename(hass, asset_entry):
    before = {**asset_entry.options, "lifecycle_cost_history": [False]}
    hass.config_entries.async_update_entry(asset_entry, options=before)
    await hass.async_block_till_done()
    flow = await options_step(hass, asset_entry, "manage_lifecycle")
    result = await hass.config_entries.options.async_configure(flow["flow_id"], {"status": "idle"})
    assert result["reason"] == "invalid_history"
    assert asset_entry.options == before
    flow = await options_step(hass, asset_entry, "edit_basic")
    changed = {**serialized_initial_values(flow), "device_name": "保留原记录"}
    result = await hass.config_entries.options.async_configure(flow["flow_id"], changed)
    await hass.async_block_till_done()
    assert result["reason"] == "settings_saved" and asset_entry.options == before


async def test_record_navigation_goes_straight_to_picker_and_back_without_writes(hass, asset_entry):
    entry = asset_entry
    manager = hass.config_entries.options
    before = deepcopy(dict(entry.options))
    flow = await manager.async_init(entry.entry_id)
    assert flow["menu_options"] == [
        "edit_basic", "manage_consumables", "manage_acc_select", "edit_payment",
        "edit_warranty", "manage_lifecycle",
    ]
    assert "耗材 1 项" in flow["description_placeholders"]["summary"]
    fid = flow["flow_id"]
    steps = json.loads((Path(flow_module.__file__).parent / "strings.json").read_text())["options"]["step"]

    def check_labels(menu):
        assert set(menu["menu_options"]) <= steps[menu["step_id"]]["menu_options"].keys()

    check_labels(flow)
    for route, field, item, name, delete in (
        ("manage_consumables", "selected_consumable", "filter", "滤芯", "delete_consumable"),
        ("manage_acc_select", "selected_item", "case", "手机壳", "delete_accessory"),
    ):
        picker = await manager.async_configure(fid, {"next_step_id": route})
        assert fields(picker) == {field} and not serialized_initial_values(picker)
        selector = next(iter(picker["data_schema"].schema.values()))
        assert selector.config["mode"] == "list"
        assert [row["value"] for row in selector.config["options"]] == [item, "ADD_NEW", "BACK"]
        actions = await manager.async_configure(fid, {field: item})
        check_labels(actions)
        assert actions["description_placeholders"]["item_name"] == name
        assert actions["menu_options"][-3:] == [route, "init", delete]
        again = await manager.async_configure(fid, {"next_step_id": route})
        assert again["step_id"] == picker["step_id"]
        root = await manager.async_configure(fid, {field: "BACK"})
        assert root["step_id"] == "init"
        await manager.async_configure(fid, {"next_step_id": route})
        await manager.async_configure(fid, {field: item})
        root = await manager.async_configure(fid, {"next_step_id": "init"})
        assert root["menu_options"] == flow["menu_options"]
    manager.async_abort(fid)
    assert entry.options == before


@pytest.mark.parametrize("kind, add", [
    ("asset", "manage_acc_add"), ("asset", "manage_consumable"),
    ("service", "manage_perk_add"), ("memorial", "manage_mem_add"), ("event", "edit_basic"),
])
async def test_first_child_starts_at_add_and_events_skip_the_menu(hass, asset_entry, kind, add):
    entry = asset_entry
    hass.config_entries.async_update_entry(entry, data={**entry.data, "kind": kind},
        options={**entry.options, "accessories_list": [], "consumables_list": []})
    await hass.async_block_till_done()
    manager = hass.config_entries.options
    flow = await manager.async_init(entry.entry_id)
    if kind != "event":
        assert add in flow["menu_options"]
        assert not any(step.endswith("_select") for step in flow["menu_options"])
        assert ("edit_payment" in flow["menu_options"]) == (kind != "service")
        assert ("edit_warranty" in flow["menu_options"]) == (kind == "asset")
        flow = await manager.async_configure(flow["flow_id"], {"next_step_id": add})
    assert flow["step_id"] == add
    manager.async_abort(flow["flow_id"])
    assert not entry.options["accessories_list"] and not entry.options["consumables_list"]


async def test_picker_legacy_command_ids_names_and_ambiguous_children(hass, asset_entry):
    entry = asset_entry
    base = entry.options["accessories_list"][0]
    rows = [{**base, "id": key, "show_on_card": key != "BACK"} for key in
            ("ADD_NEW", "BACK", "a", "b", "c", "d", "duplicate", "duplicate", "")]
    hass.config_entries.async_update_entry(entry, options={**entry.options, "accessories_list": rows})
    await hass.async_block_till_done()
    manager = hass.config_entries.options
    flow = await options_step(hass, entry, "manage_acc_select")
    fid = flow["flow_id"]
    root = await manager.async_init(entry.entry_id)
    assert "配件 6 项" in root["description_placeholders"]["summary"]
    assert "异常项目" in root["description_placeholders"]["summary"]
    manager.async_abort(root["flow_id"])
    selector = next(iter(flow["data_schema"].schema.values()))
    assert selector.config["mode"] == "dropdown"
    choices = {r["value"]: r["label"] for r in selector.config["options"]}
    assert set(choices) == {"ADD_NEW", "BACK", "a", "b", "c", "d", "_ADD_NEW", "_BACK"}
    assert "BACK" in choices["BACK"] and "已隐藏" in choices["BACK"]
    assert "ADD_NEW" in choices["ADD_NEW"]
    for key in ("ADD_NEW", "BACK"):
        action = await manager.async_configure(fid, {"selected_item": key})
        assert action["step_id"] == "accessory_actions"
        assert key in action["description_placeholders"]["item_name"]
        await manager.async_configure(fid, {"next_step_id": "manage_acc_select"})
    hass.config_entries.async_update_entry(entry, options={**entry.options, "accessories_list": []})
    result = await manager.async_configure(fid, {"selected_item": "ADD_NEW"})
    assert result["reason"] == "item_not_found"


@pytest.mark.parametrize("supply", [True, False])
async def test_confirmed_delete_rechecks_changed_item_inside_lock(hass, asset_entry, supply):
    entry = asset_entry
    field = "consumables_list" if supply else "accessories_list"
    action = "delete_consumable" if supply else "delete_accessory"
    flow = await child_action(hass, entry, action, consumable=supply)
    lock = hass.data["device_companion"]["entry_locks"].setdefault(entry.entry_id, asyncio.Lock())
    async with lock:
        task = asyncio.create_task(hass.config_entries.options.async_configure(
            flow["flow_id"], {"confirm_delete": True}
        ))
        await asyncio.sleep(0)
        latest = deepcopy(dict(entry.options))
        latest[field][0].update(name="改名", price=456)
        hass.config_entries.async_update_entry(entry, options=latest)
    result = await task
    await hass.async_block_till_done()
    assert result["reason"] == "delete_target_changed" and entry.options == latest


@pytest.mark.parametrize("child", [True, False])
async def test_sale_form_cannot_overwrite_another_status_change(hass, asset_entry, child):
    entry = asset_entry
    flow = (await child_action(hass, entry, "accessory_status") if child
            else await options_step(hass, entry, "manage_lifecycle"))
    manager = hass.config_entries.options
    flow = await manager.async_configure(flow["flow_id"], {"status": "sold"})
    assert flow["step_id"] == "lifecycle_recovery"
    latest = deepcopy(dict(entry.options))
    target = latest["accessories_list"][0] if child else latest
    target.update(status="lost", status_changed_at="2026-10-19")
    hass.config_entries.async_update_entry(entry, options=latest)
    result = await manager.async_configure(flow["flow_id"], {"recovery_amount": 9})
    assert result["reason"] == "lifecycle_changed"
    assert entry.options == latest


@pytest.mark.parametrize("choice", ["active", "canceled"])
async def test_legacy_idle_subscription_requires_explicit_status(hass, monthly_subscription, choice):
    entry, entity = monthly_subscription
    manager = hass.config_entries.options
    original = deepcopy(dict(entry.options))
    original["status"] = "idle"
    hass.config_entries.async_update_entry(entry, options=original)
    await hass.async_block_till_done()
    assert hass.states.get(entity).attributes["status"] == "active"
    root = await manager.async_init(entry.entry_id)
    assert "旧状态待核对" in root["description_placeholders"]["summary"]
    flow = await manager.async_configure(root["flow_id"], {"next_step_id": "manage_lifecycle"})
    assert "status" not in serialized_initial_values(flow)
    assert "未自动修改" in flow["description_placeholders"]["hint"]
    for bad in ({}, {"status": "idle"}):
        with pytest.raises(vol.Invalid):
            flow["data_schema"](bad)
    manager.async_abort(flow["flow_id"])
    assert entry.options == original
    flow = await options_step(hass, entry, "manage_lifecycle")
    result = await manager.async_configure(flow["flow_id"], {"status": choice})
    await hass.async_block_till_done()
    assert result["reason"] == "settings_saved"
    assert entry.options["status"] == choice
    assert entry.options["service_payments"] == original["service_payments"]
    assert entry.options["expiration_date"] == original["expiration_date"]
    assert hass.states.get(entity).attributes["status"] == choice


async def test_notification_form_is_independent_of_renewal(hass, monthly_subscription):
    entry, entity = monthly_subscription
    manager = hass.config_entries.options
    basic = await options_step(hass, entry, "edit_basic")
    assert not fields(basic).intersection({"sync_to_calendar", "expiry_reminders"})
    manager.async_abort(basic["flow_id"])
    notices = await options_step(hass, entry, "service_notifications")
    assert fields(notices) == {"sync_to_calendar", "expiry_reminders"}
    assert serialized_initial_values(notices) == {"sync_to_calendar": True, "expiry_reminders": False}
    await renew_during_edit(hass, entity)
    latest = deepcopy(dict(entry.options))
    result = await manager.async_configure(notices["flow_id"], {
        "sync_to_calendar": False, "expiry_reminders": True,
    })
    await hass.async_block_till_done()
    assert result["reason"] == "settings_saved"
    assert entry.options == {**latest, "sync_to_calendar": False, "expiry_reminders": True}


async def test_cancel_form_rechecks_expiration_after_renewal(hass, monthly_subscription):
    entry, entity = monthly_subscription
    flow = await options_step(hass, entry, "manage_lifecycle")
    await renew_during_edit(hass, entity)
    latest = deepcopy(dict(entry.options))
    result = await hass.config_entries.options.async_configure(flow["flow_id"], {"status": "canceled"})
    assert result["reason"] == "lifecycle_changed" and entry.options == latest


@pytest.mark.parametrize("supply", [False, True])
async def test_same_name_id_visible_through_delete_confirmation(hass, asset_entry, supply):
    entry = asset_entry
    field = "consumables_list" if supply else "accessories_list"
    item = entry.options[field][0]
    rows = [item, {**item, "id": "second", "show_on_card": False}]
    hass.config_entries.async_update_entry(entry, options={**entry.options, field: rows})
    await hass.async_block_till_done()
    flow = await child_action(hass, entry, "delete_consumable" if supply else "delete_accessory",
                              consumable=supply)
    assert flow["description_placeholders"]["item_name"] == f"{item['name']} · {item['id']}"
    assert serialized_initial_values(flow)["confirm_delete"] is False
    hass.config_entries.options.async_abort(flow["flow_id"])
    assert entry.options[field] == rows


async def test_accessory_sale_records_confirmation_day_and_retains_latest_price(hass, asset_entry, monkeypatch):
    entry = asset_entry
    flow = await child_action(hass, entry, "accessory_status")
    manager = hass.config_entries.options
    flow = await manager.async_configure(flow["flow_id"], {"status": "sold"})
    assert flow["description_placeholders"]["item_name"] == "手机壳"
    lock = hass.data["device_companion"]["entry_locks"].setdefault(entry.entry_id, asyncio.Lock())
    async with lock:
        task = asyncio.create_task(manager.async_configure(flow["flow_id"], {"recovery_amount": 80}))
        await asyncio.sleep(0)
        latest = deepcopy(dict(entry.options))
        latest["accessories_list"][0]["price"] = 223
        hass.config_entries.async_update_entry(entry, options=latest)
        monkeypatch.setattr(flow_module, "today_local", lambda: date(2026, 10, 21))
    assert (await task)["reason"] == "settings_saved"
    await hass.async_block_till_done()
    item = entry.options["accessories_list"][0]
    assert item["status"] == "sold" and item["recovery_amount"] == 80
    assert item["retirement_date"] == "2026-10-21" and item["price"] == 223
    assert item["compat_field"] == "keep" and item["id"] == "case"


async def test_service_and_memorial_child_menus_have_no_asset_actions(hass, asset_entry):
    entry = asset_entry
    manager = hass.config_entries.options
    for kind, stem in (("service", "perk"), ("memorial", "mem")):
        hass.config_entries.async_update_entry(entry, data={**entry.data, "kind": kind})
        await hass.async_block_till_done()
        picker = f"manage_{stem}_select"
        flow = await options_step(hass, entry, picker)
        flow = await manager.async_configure(flow["flow_id"], {"selected_item": "case"})
        assert flow["menu_options"] == [
            f"manage_{stem}_edit", "accessory_status", picker, "init", "delete_accessory",
        ]
        flow = await manager.async_configure(flow["flow_id"], {"next_step_id": "delete_accessory"})
        assert "维修" not in flow["description_placeholders"]["effect"]
        manager.async_abort(flow["flow_id"])



def test_english_fallback_matches_chinese_keys_and_placeholders():
    import re
    from string import Formatter

    folder = Path(__file__).parents[1] / "custom_components/device_companion/translations"

    def fields(text):
        return sorted(name for _, name, _, _ in Formatter().parse(text) if name is not None)

    def compare(en, zh):
        if isinstance(zh, dict):
            assert en.keys() == zh.keys()
            for key in zh:
                compare(en[key], zh[key])
        else:
            assert en.strip() and not re.search(r"[\u3400-\u9fff]", en)
            assert fields(en) == fields(zh)

    compare(json.loads((folder / "en.json").read_text()),
            json.loads((folder / "zh-Hans.json").read_text()))


async def test_memorial_unset_select_clear_and_resave(hass, enable_custom_integrations):
    flow = await hass.config_entries.flow.async_init("device_companion", context={"source": "user"})
    configure = hass.config_entries.flow.async_configure
    flow = await configure(flow["flow_id"], {"category": "纪念珍藏"})
    fields = {"device_name": "Synthetic", "purchase_date": "2026-01-01", "total_price": 1}
    entry = (await configure(flow["flow_id"], fields))["result"]
    await hass.async_block_till_done()
    key = "linked_price_entity"
    for i, value in enumerate([None, "sensor.synthetic_price", None, None]):
        flow = await options_step(hass, entry, "edit_basic")
        marker = next(k for k in flow["data_schema"].schema if k == key)
        assert marker.default is vol.UNDEFINED
        assert marker.description.get("suggested_value") == entry.options.get(key)
        submitted = {**fields, "device_name": f"Test {i}"}
        if value:
            submitted[key] = value
        result = await hass.config_entries.options.async_configure(flow["flow_id"], submitted)
        await hass.async_block_till_done()
        assert result["reason"] == "settings_saved"
        assert entry.options.get(key) == value
        assert entry.data["device_name"] == submitted["device_name"]
