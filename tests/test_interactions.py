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
from custom_components.device_companion.const import TRACKING_MODE_SMART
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
    if consumable:
        flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"next_step_id":"edit_consumable_select"})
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
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"next_step_id":"manage_consumable"})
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
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"next_step_id":"manage_consumable"})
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
    assert strings == json.loads((base/"translations/zh-Hans.json").read_text())
    for step in ("edit_payment","accessory_payment","payment_installment","payment_payoff","accessory_actions","consumable_actions","manage_consumables","consumable_tracking","consumable_manual","consumable_smart","accessory_status","lifecycle_recovery","delete_accessory","delete_consumable","perk_expiration"):
        assert strings["options"]["step"][step]["title"]
    for step in ("edit_consumable_form","manage_acc_edit","manage_perk_add"):
        assert strings["options"]["step"][step]["sections"]["appearance"]["data"]["show_on_card"]
