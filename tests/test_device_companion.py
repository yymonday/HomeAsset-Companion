"""Regression tests for HomeAsset Companion v1.2.0."""

import asyncio
import json
from datetime import date
from types import SimpleNamespace
from pathlib import Path
from io import BytesIO

import aiohttp
import pytest
import voluptuous as vol
from PIL import Image
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import ATTR_ENTITY_ID, STATE_UNAVAILABLE
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.device_companion import (
    MAX_UPLOAD_BYTES,
    _handle_legacy_quick_action,
    _handle_replace_consumable,
    _handle_renew_service,
    _handle_service_charge,
    DeviceCompanionUploadView,
    RENEW_SCHEMA,
    REPLACE_SCHEMA,
    SERVICE_CHARGE_SCHEMA,
    async_migrate_entry,
)
from custom_components.device_companion.config_flow import DeviceCompanionConfigFlow
from custom_components.device_companion.const import (
    CONF_ACCESSORIES_LIST,
    CONF_AUTO_RECORD_REPLACEMENT,
    CONF_CONSUMABLES_LIST,
    CONF_CURRENT_PERIOD_COST,
    CONF_EXPIRATION_DATE,
    CONF_PLAN_MONTHLY_PRICE,
    CONF_SERVICE_CHARGES,
    CONF_SERVICE_PAYMENTS,
    CONF_SERVICE_PERIOD_MONTHS,
    CONF_CATEGORY,
    CONF_DEVICE_NAME,
    CONF_KIND,
    CONF_LINKED_ENTITY,
    CONF_PURCHASE_DATE,
    CONF_SUB_PERIOD,
    CONF_TRACKING_MODE,
    CONF_TOTAL_PRICE,
    DOMAIN,
    KIND_SERVICE,
    TRACKING_MODE_SMART,
)
from custom_components.device_companion.sensor import DeviceCompanionSensor
from custom_components.device_companion.helpers import today_local


class FakeConfigEntries:
    """Small Config Entry manager for service and migration unit tests."""

    def __init__(self, entry):
        self.entry = entry

    def async_get_entry(self, entry_id):
        return self.entry if entry_id == self.entry.entry_id else None

    def async_update_entry(self, entry, **changes):
        for key, value in changes.items():
            setattr(entry, key, value)


@pytest.mark.asyncio
async def test_service_config_records_actual_prepaid_coverage(monkeypatch):
    monkeypatch.setattr(
        "custom_components.device_companion.config_flow.today_local",
        lambda: date(2026, 6, 28),
    )
    flow = DeviceCompanionConfigFlow()
    flow._init_data = {CONF_CATEGORY: "虚拟服务", CONF_KIND: KIND_SERVICE}

    result = await flow.async_step_setup_service(
        {
            CONF_DEVICE_NAME: "Chat-GPT Plus",
            CONF_PURCHASE_DATE: "2026-06-28",
            CONF_TOTAL_PRICE: 280.0,
            CONF_PLAN_MONTHLY_PRICE: 140.0,
            CONF_SUB_PERIOD: "1个月",
            CONF_SERVICE_PERIOD_MONTHS: 2,
            CONF_EXPIRATION_DATE: "2026-09-29",
        }
    )

    assert result["type"] == "create_entry"
    payment = result["options"][CONF_SERVICE_PAYMENTS][0]
    assert payment["amount"] == 280.0
    assert payment["months_covered"] == 2
    assert payment["period_end"] == "2026-08-28"
    assert result["options"][CONF_EXPIRATION_DATE] == "2026-09-29"


@pytest.mark.asyncio
async def test_service_config_defaults_coverage_to_standard_period(monkeypatch):
    monkeypatch.setattr(
        "custom_components.device_companion.config_flow.today_local",
        lambda: date(2026, 6, 28),
    )
    flow = DeviceCompanionConfigFlow()
    flow._init_data = {CONF_CATEGORY: "虚拟服务", CONF_KIND: KIND_SERVICE}

    result = await flow.async_step_setup_service(
        {
            CONF_DEVICE_NAME: "年度服务",
            CONF_PURCHASE_DATE: "2026-06-28",
            CONF_TOTAL_PRICE: 1680.0,
            CONF_PLAN_MONTHLY_PRICE: 140.0,
            CONF_SUB_PERIOD: "1年",
        }
    )

    options = result["options"]
    assert options[CONF_SERVICE_PERIOD_MONTHS] == 12
    assert options[CONF_EXPIRATION_DATE] == "2027-06-28"
    assert options[CONF_SERVICE_PAYMENTS][0]["period_end"] == "2027-06-28"


def _hass_for_entry(entry):
    return SimpleNamespace(
        data={DOMAIN: {"entry_locks": {}}},
        config_entries=FakeConfigEntries(entry),
    )


def _async_return(value):
    async def resolver(_hass, _entity_id):
        return value

    return resolver


@pytest.mark.asyncio
async def test_v1_service_entry_migrates_without_losing_price():
    entry = SimpleNamespace(
        entry_id="legacy-service",
        version=1,
        data={"category": "虚拟服务", "total_price": 88.0},
        options={"sub_period": "1个月"},
    )

    assert await async_migrate_entry(_hass_for_entry(entry), entry)

    assert entry.version == 2
    assert entry.data[CONF_KIND] == KIND_SERVICE
    assert entry.options[CONF_CURRENT_PERIOD_COST] == 88.0
    assert entry.options["schema_version"] == 2


@pytest.mark.asyncio
async def test_renew_service_records_current_period_cost(monkeypatch):
    entry = SimpleNamespace(
        entry_id="service-entry",
        data={CONF_KIND: KIND_SERVICE, "total_price": 99.0},
        options={
            CONF_SUB_PERIOD: "1个月",
            CONF_EXPIRATION_DATE: "2026-08-30",
            "accumulated_cost": 99.0,
            "status": "active",
        },
    )
    hass = _hass_for_entry(entry)
    monkeypatch.setattr(
        "custom_components.device_companion._resolve_target_entry",
        _async_return(entry),
    )

    await _handle_renew_service(
        hass,
        SimpleNamespace(
            data={ATTR_ENTITY_ID: "sensor.service", "cost": 25.0, "months": 1}
        ),
    )

    assert entry.options[CONF_CURRENT_PERIOD_COST] == 25.0
    assert entry.options["accumulated_cost"] == 124.0


@pytest.mark.asyncio
async def test_renew_service_uses_current_period_cost_when_cost_is_omitted(monkeypatch):
    entry = SimpleNamespace(
        entry_id="service-default-cost",
        data={CONF_KIND: KIND_SERVICE, "total_price": 99.0},
        options={
            CONF_SUB_PERIOD: "1个月",
            CONF_EXPIRATION_DATE: "2026-08-30",
            CONF_CURRENT_PERIOD_COST: 25.0,
            "accumulated_cost": 124.0,
            "status": "active",
        },
    )
    hass = _hass_for_entry(entry)
    monkeypatch.setattr(
        "custom_components.device_companion._resolve_target_entry",
        _async_return(entry),
    )

    await _handle_renew_service(
        hass,
        SimpleNamespace(data={ATTR_ENTITY_ID: "sensor.service", "months": 1}),
    )

    assert entry.options[CONF_CURRENT_PERIOD_COST] == 25.0
    assert entry.options["accumulated_cost"] == 149.0


@pytest.mark.asyncio
async def test_service_charge_records_paid_extra_quota_without_extending_service(
    monkeypatch,
):
    monkeypatch.setattr(
        "custom_components.device_companion.today_local",
        lambda: date(2026, 9, 12),
    )
    entry = SimpleNamespace(
        entry_id="service-charge",
        data={CONF_KIND: KIND_SERVICE, CONF_TOTAL_PRICE: 99.0},
        options={
            CONF_SUB_PERIOD: "1个月",
            CONF_EXPIRATION_DATE: "2099-01-01",
            "service_period_start": "2026-09-01",
            "current_period_cost": 25.0,
            "accumulated_cost": 124.0,
        },
    )
    hass = _hass_for_entry(entry)
    monkeypatch.setattr(
        "custom_components.device_companion._resolve_target_entry",
        _async_return(entry),
    )

    await _handle_service_charge(
        hass,
        SimpleNamespace(
            data={
                ATTR_ENTITY_ID: "sensor.service",
                "charge_type": "extra_quota",
                "cost": 10.0,
                "description": "本月额外额度",
            }
        ),
    )

    assert entry.options["accumulated_cost"] == 134.0
    assert entry.options[CONF_EXPIRATION_DATE] == "2099-01-01"
    charge = entry.options[CONF_SERVICE_CHARGES][0]
    assert charge["charge_type"] == "extra_quota"
    assert charge["cost"] == 10.0
    assert charge["description"] == "本月额外额度"
    assert charge["period_start"] == "2026-09-01"
    assert charge["period_end"] == "2026-09-30"


@pytest.mark.asyncio
async def test_renew_service_uses_monthly_price_for_multiple_prepaid_months(
    monkeypatch,
):
    entry = SimpleNamespace(
        entry_id="service-prepaid-two-months",
        data={CONF_KIND: KIND_SERVICE, CONF_TOTAL_PRICE: 140.0},
        options={
            CONF_SUB_PERIOD: "1个月",
            CONF_EXPIRATION_DATE: "2026-08-30",
            CONF_CURRENT_PERIOD_COST: 140.0,
            CONF_PLAN_MONTHLY_PRICE: 140.0,
            CONF_SERVICE_PERIOD_MONTHS: 1,
            "accumulated_cost": 140.0,
        },
    )
    hass = _hass_for_entry(entry)
    monkeypatch.setattr(
        "custom_components.device_companion._resolve_target_entry",
        _async_return(entry),
    )

    await _handle_renew_service(
        hass,
        SimpleNamespace(
            data={ATTR_ENTITY_ID: "sensor.service", "months": 2}
        ),
    )

    assert entry.options["accumulated_cost"] == 420.0
    assert entry.options[CONF_CURRENT_PERIOD_COST] == 280.0
    assert entry.options[CONF_SERVICE_PERIOD_MONTHS] == 2
    assert entry.options[CONF_PLAN_MONTHLY_PRICE] == 140.0
    assert entry.options[CONF_SERVICE_PAYMENTS][-1]["amount"] == 280.0
    assert entry.options[CONF_SERVICE_PAYMENTS][-1]["months_covered"] == 2


@pytest.mark.asyncio
async def test_service_upgrade_can_update_future_monthly_price(monkeypatch):
    entry = SimpleNamespace(
        entry_id="service-upgrade",
        data={CONF_KIND: KIND_SERVICE, CONF_TOTAL_PRICE: 140.0},
        options={
            CONF_SUB_PERIOD: "1个月",
            CONF_EXPIRATION_DATE: "2099-01-01",
            CONF_PLAN_MONTHLY_PRICE: 140.0,
            CONF_SERVICE_PERIOD_MONTHS: 1,
            "service_period_start": "2026-09-01",
            "accumulated_cost": 140.0,
        },
    )
    hass = _hass_for_entry(entry)
    monkeypatch.setattr(
        "custom_components.device_companion._resolve_target_entry",
        _async_return(entry),
    )

    await _handle_service_charge(
        hass,
        SimpleNamespace(
            data={
                ATTR_ENTITY_ID: "sensor.service",
                "charge_type": "upgrade",
                "cost": 50.0,
                "new_monthly_price": 200.0,
            }
        ),
    )

    assert entry.options["accumulated_cost"] == 190.0
    assert entry.options[CONF_PLAN_MONTHLY_PRICE] == 200.0
    assert entry.options[CONF_EXPIRATION_DATE] == "2099-01-01"
    assert entry.options[CONF_SERVICE_CHARGES][-1]["new_monthly_price"] == 200.0


def test_service_charge_schema_requires_non_negative_paid_amount():
    with pytest.raises(vol.Invalid):
        SERVICE_CHARGE_SCHEMA(
            {
                ATTR_ENTITY_ID: "sensor.service",
                "charge_type": "extra_quota",
                "cost": -1,
            }
        )


def test_service_charge_schema_allows_new_monthly_price_for_upgrade():
    data = SERVICE_CHARGE_SCHEMA(
        {
            ATTR_ENTITY_ID: "sensor.service",
            "charge_type": "upgrade",
            "cost": 50,
            "new_monthly_price": 200,
        }
    )
    assert data["new_monthly_price"] == 200.0


@pytest.mark.asyncio
async def test_service_charge_rejects_new_monthly_price_for_extra_quota(monkeypatch):
    entry = SimpleNamespace(
        entry_id="service-charge-invalid-price",
        data={CONF_KIND: KIND_SERVICE, CONF_TOTAL_PRICE: 99.0},
        options={CONF_EXPIRATION_DATE: "2099-01-01"},
    )
    hass = _hass_for_entry(entry)
    monkeypatch.setattr(
        "custom_components.device_companion._resolve_target_entry",
        _async_return(entry),
    )

    with pytest.raises(ServiceValidationError, match="只有升级订阅"):
        await _handle_service_charge(
            hass,
            SimpleNamespace(
                data={
                    ATTR_ENTITY_ID: "sensor.service",
                    "charge_type": "extra_quota",
                    "cost": 10.0,
                    "new_monthly_price": 200.0,
                }
            ),
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("expiration", "status", "message"),
    [
        ("2026-09-01", "active", "服务已到期"),
        ("2099-01-01", "canceled", "服务已取消"),
    ],
)
async def test_service_charge_requires_a_live_service(
    monkeypatch, expiration, status, message
):
    monkeypatch.setattr(
        "custom_components.device_companion.today_local",
        lambda: date(2026, 9, 12),
    )
    entry = SimpleNamespace(
        entry_id="service-charge-not-live",
        data={CONF_KIND: KIND_SERVICE, CONF_TOTAL_PRICE: 99.0},
        options={CONF_EXPIRATION_DATE: expiration, "status": status},
    )
    hass = _hass_for_entry(entry)
    monkeypatch.setattr(
        "custom_components.device_companion._resolve_target_entry",
        _async_return(entry),
    )

    with pytest.raises(ServiceValidationError, match=message):
        await _handle_service_charge(
            hass,
            SimpleNamespace(
                data={
                    ATTR_ENTITY_ID: "sensor.service",
                    "charge_type": "extra_quota",
                    "cost": 10.0,
                }
            ),
        )


@pytest.mark.asyncio
async def test_renew_service_rejects_expired_explicit_date(monkeypatch):
    entry = SimpleNamespace(
        entry_id="service-expired-date",
        data={CONF_KIND: KIND_SERVICE, CONF_TOTAL_PRICE: 99.0},
        options={
            CONF_SUB_PERIOD: "1个月",
            CONF_EXPIRATION_DATE: "2099-01-01",
            CONF_CURRENT_PERIOD_COST: 25.0,
            "accumulated_cost": 124.0,
        },
    )
    hass = _hass_for_entry(entry)
    monkeypatch.setattr(
        "custom_components.device_companion._resolve_target_entry",
        _async_return(entry),
    )

    with pytest.raises(ServiceValidationError, match="晚于今天"):
        await _handle_renew_service(
            hass,
            SimpleNamespace(
                data={
                    ATTR_ENTITY_ID: "sensor.service",
                    CONF_EXPIRATION_DATE: str(today_local()),
                }
            ),
        )

    assert entry.options["accumulated_cost"] == 124.0


def test_service_schemas_reject_negative_costs():
    with pytest.raises(vol.Invalid):
        RENEW_SCHEMA({ATTR_ENTITY_ID: "sensor.service", "cost": -1})
    with pytest.raises(vol.Invalid):
        REPLACE_SCHEMA(
            {ATTR_ENTITY_ID: "sensor.asset", "cons_id": "filter", "cost": -1}
        )


@pytest.mark.parametrize(
    ("old_value", "new_value", "expected"),
    [
        ("on", "off", True),
        ("10", "95", True),
        ("unknown", "95", False),
        ("unavailable", "95", False),
        ("95", "10", False),
    ],
)
def test_replacement_reset_transition_boundaries(old_value, new_value, expected):
    assert DeviceCompanionSensor._is_replacement_reset(
        old_value, new_value
    ) is expected


@pytest.mark.asyncio
async def test_legacy_quick_action_still_routes_renewal(monkeypatch):
    entry = SimpleNamespace(
        entry_id="legacy-action",
        data={CONF_KIND: KIND_SERVICE, "total_price": 40.0},
        options={CONF_SUB_PERIOD: "1个月", CONF_EXPIRATION_DATE: "2026-08-30"},
    )
    hass = _hass_for_entry(entry)
    monkeypatch.setattr(
        "custom_components.device_companion._resolve_target_entry",
        _async_return(entry),
    )

    async def async_call(_domain, service, data, blocking=False):
        assert service == "renew_service"
        await _handle_renew_service(hass, SimpleNamespace(data=data))

    hass.services = SimpleNamespace(async_call=async_call)
    await _handle_legacy_quick_action(
        hass,
        SimpleNamespace(
            data={
                ATTR_ENTITY_ID: "sensor.service",
                "action": "renew_service",
                "cost": 15.0,
            }
        ),
    )

    assert entry.options[CONF_CURRENT_PERIOD_COST] == 15.0


@pytest.mark.asyncio
async def test_replace_consumable_records_actual_cost(monkeypatch):
    entry = SimpleNamespace(
        entry_id="asset-entry",
        data={CONF_KIND: "asset"},
        options={
            CONF_CONSUMABLES_LIST: [
                {"id": "filter", "price": 10.0, "accumulated_cost": 10.0}
            ]
        },
    )
    hass = _hass_for_entry(entry)
    monkeypatch.setattr(
        "custom_components.device_companion._resolve_target_entry",
        _async_return(entry),
    )

    await _handle_replace_consumable(
        hass,
        SimpleNamespace(
            data={ATTR_ENTITY_ID: "sensor.asset", "cons_id": "filter", "cost": 12.5}
        ),
    )

    item = entry.options[CONF_CONSUMABLES_LIST][0]
    assert item["accumulated_cost"] == 22.5
    assert item["last_replace"] == str(today_local())


def test_current_monthly_cost_uses_latest_service_price():
    entry = SimpleNamespace(
        entry_id="cost-entry",
        data={
            CONF_KIND: KIND_SERVICE,
            "device_name": "订阅",
            "category": "虚拟服务",
            "purchase_date": "2026-01-01",
            "total_price": 100.0,
        },
        options={
            CONF_SUB_PERIOD: "1个月",
            CONF_EXPIRATION_DATE: "2099-01-01",
            "service_period_start": "2098-12-01",
            "service_period_days": 31,
            CONF_CURRENT_PERIOD_COST: 25.0,
            "status": "active",
        },
    )
    entity = DeviceCompanionSensor(entry)
    entity.hass = SimpleNamespace(states=SimpleNamespace(get=lambda _entity_id: None))

    _state, attributes = entity._compute()

    assert attributes["service_monthly_cost"] == 25.0
    assert attributes["current_monthly_cost"] == 25.0
    assert attributes["renewal_price"] == 25.0


def test_current_monthly_cost_includes_current_period_extra_charge(monkeypatch):
    monkeypatch.setattr(
        "custom_components.device_companion.sensor.today_local",
        lambda: date(2026, 9, 12),
    )
    entry = SimpleNamespace(
        entry_id="cost-extra-entry",
        data={
            CONF_KIND: KIND_SERVICE,
            "device_name": "订阅",
            "category": "虚拟服务",
            "purchase_date": "2026-01-01",
            CONF_TOTAL_PRICE: 100.0,
        },
        options={
            CONF_SUB_PERIOD: "1个月",
            CONF_EXPIRATION_DATE: "2099-01-01",
            "service_period_start": "2098-12-01",
            "service_period_days": 31,
            CONF_CURRENT_PERIOD_COST: 25.0,
            CONF_PLAN_MONTHLY_PRICE: 25.0,
            CONF_SERVICE_PERIOD_MONTHS: 1,
            CONF_SERVICE_CHARGES: [
                {
                    "id": "charge-1",
                    "charge_type": "extra_quota",
                    "cost": 10.0,
                    "period_start": "2026-01-01",
                    "period_end": "2099-01-01",
                },
                {
                    "id": "charge-old",
                    "charge_type": "upgrade",
                    "cost": 99.0,
                    "period_start": "2026-01-01",
                    "period_end": "2026-08-31",
                },
            ],
            "status": "active",
        },
    )
    entity = DeviceCompanionSensor(entry)
    entity.hass = SimpleNamespace(states=SimpleNamespace(get=lambda _entity_id: None))

    _state, attributes = entity._compute()

    assert attributes["current_period_cost"] == 25.0
    assert attributes["current_period_extra_cost"] == 10.0
    assert attributes["current_month_extra_cost"] == 10.0
    assert attributes["current_period_total_cost"] == 35.0
    assert attributes["service_monthly_cost"] == 35.0
    assert attributes["current_monthly_cost"] == 35.0


def test_two_month_prepaid_cost_uses_actual_coverage_months(monkeypatch):
    monkeypatch.setattr(
        "custom_components.device_companion.sensor.today_local",
        lambda: date(2026, 9, 12),
    )
    entry = SimpleNamespace(
        entry_id="cost-two-month-entry",
        data={
            CONF_KIND: KIND_SERVICE,
            "device_name": "订阅",
            "category": "虚拟服务",
            "purchase_date": "2026-06-28",
            CONF_TOTAL_PRICE: 140.0,
        },
        options={
            CONF_SUB_PERIOD: "1个月",
            CONF_EXPIRATION_DATE: "2026-10-28",
            "service_period_start": "2026-08-28",
            "service_period_days": 61,
            CONF_SERVICE_PERIOD_MONTHS: 2,
            CONF_PLAN_MONTHLY_PRICE: 140.0,
            CONF_CURRENT_PERIOD_COST: 280.0,
            CONF_SERVICE_PAYMENTS: [
                {
                    "id": "payment-1",
                    "payment_type": "initial",
                    "amount": 280.0,
                    "paid_at": "2026-08-28",
                    "period_start": "2026-08-28",
                    "period_end": "2026-10-28",
                    "months_covered": 2,
                }
            ],
            "status": "active",
        },
    )
    entity = DeviceCompanionSensor(entry)
    entity.hass = SimpleNamespace(states=SimpleNamespace(get=lambda _entity_id: None))

    _state, attributes = entity._compute()

    assert attributes["plan_monthly_price"] == 140.0
    assert attributes["service_period_months"] == 2
    assert attributes["current_period_base_monthly_cost"] == 140.0
    assert attributes["service_monthly_cost"] == 140.0
    assert attributes["payment_coverage_status"] == "ok"


def test_prepaid_extra_quota_is_counted_in_the_current_month_only(monkeypatch):
    monkeypatch.setattr(
        "custom_components.device_companion.sensor.today_local",
        lambda: date(2026, 9, 12),
    )
    entry = SimpleNamespace(
        entry_id="cost-two-month-extra-entry",
        data={
            CONF_KIND: KIND_SERVICE,
            "device_name": "订阅",
            "category": "虚拟服务",
            "purchase_date": "2026-08-28",
            CONF_TOTAL_PRICE: 280.0,
        },
        options={
            CONF_SUB_PERIOD: "1个月",
            CONF_EXPIRATION_DATE: "2026-10-28",
            "service_period_start": "2026-08-28",
            "service_period_days": 61,
            CONF_SERVICE_PERIOD_MONTHS: 2,
            CONF_PLAN_MONTHLY_PRICE: 140.0,
            CONF_CURRENT_PERIOD_COST: 280.0,
            CONF_SERVICE_CHARGES: [
                {
                    "id": "charge-current",
                    "charge_type": "extra_quota",
                    "cost": 10.0,
                    "period_start": "2026-08-28",
                    "period_end": "2026-10-28",
                }
            ],
            "status": "active",
        },
    )
    entity = DeviceCompanionSensor(entry)
    entity.hass = SimpleNamespace(states=SimpleNamespace(get=lambda _entity_id: None))

    _state, attributes = entity._compute()

    assert attributes["current_period_base_monthly_cost"] == 140.0
    assert attributes["current_period_total_cost"] == 290.0
    assert attributes["current_month_extra_cost"] == 10.0
    assert attributes["service_monthly_cost"] == 150.0
    assert attributes["current_monthly_cost"] == 150.0


def test_previous_month_extra_quota_is_not_repeated_in_current_month(monkeypatch):
    monkeypatch.setattr(
        "custom_components.device_companion.sensor.today_local",
        lambda: date(2026, 10, 1),
    )
    entry = SimpleNamespace(
        entry_id="cost-previous-month-extra-entry",
        data={
            CONF_KIND: KIND_SERVICE,
            "device_name": "订阅",
            "category": "虚拟服务",
            "purchase_date": "2026-08-28",
            CONF_TOTAL_PRICE: 280.0,
        },
        options={
            CONF_SUB_PERIOD: "1个月",
            CONF_EXPIRATION_DATE: "2026-10-28",
            "service_period_start": "2026-08-28",
            "service_period_days": 61,
            CONF_SERVICE_PERIOD_MONTHS: 2,
            CONF_PLAN_MONTHLY_PRICE: 140.0,
            CONF_CURRENT_PERIOD_COST: 280.0,
            CONF_SERVICE_CHARGES: [
                {
                    "id": "charge-september",
                    "charge_type": "extra_quota",
                    "cost": 10.0,
                    "period_start": "2026-09-01",
                    "period_end": "2026-09-30",
                }
            ],
            "status": "active",
        },
    )
    entity = DeviceCompanionSensor(entry)
    entity.hass = SimpleNamespace(states=SimpleNamespace(get=lambda _entity_id: None))

    _state, attributes = entity._compute()

    assert attributes["current_period_extra_cost"] == 10.0
    assert attributes["current_month_extra_cost"] == 0.0
    assert attributes["service_monthly_cost"] == 140.0


def test_payment_coverage_mismatch_is_visible(monkeypatch):
    monkeypatch.setattr(
        "custom_components.device_companion.sensor.today_local",
        lambda: date(2026, 9, 12),
    )
    entry = SimpleNamespace(
        entry_id="payment-gap-entry",
        data={
            CONF_KIND: KIND_SERVICE,
            "device_name": "订阅",
            "purchase_date": "2026-06-28",
            CONF_TOTAL_PRICE: 140.0,
        },
        options={
            CONF_SUB_PERIOD: "1个月",
            CONF_EXPIRATION_DATE: "2026-09-29",
            CONF_SERVICE_PERIOD_MONTHS: 1,
            CONF_CURRENT_PERIOD_COST: 140.0,
            CONF_PLAN_MONTHLY_PRICE: 140.0,
            CONF_SERVICE_PAYMENTS: [
                {
                    "id": "payment-1",
                    "payment_type": "initial",
                    "amount": 280.0,
                    "period_start": "2026-06-28",
                    "period_end": "2026-08-28",
                    "months_covered": 2,
                }
            ],
            "status": "active",
        },
    )
    entity = DeviceCompanionSensor(entry)
    entity.hass = SimpleNamespace(states=SimpleNamespace(get=lambda _entity_id: None))

    _state, attributes = entity._compute()

    assert attributes["payment_coverage_end"] == "2026-08-28"
    assert attributes["payment_coverage_status"] == "mismatch"
    assert any(badge["label"] == "付款覆盖需核对" for badge in attributes["badges"])


@pytest.mark.asyncio
async def test_replace_consumable_rejects_unknown_id(monkeypatch):
    entry = SimpleNamespace(
        entry_id="asset-entry",
        data={CONF_KIND: "asset"},
        options={CONF_CONSUMABLES_LIST: []},
    )
    hass = _hass_for_entry(entry)
    monkeypatch.setattr(
        "custom_components.device_companion._resolve_target_entry",
        _async_return(entry),
    )

    with pytest.raises(ServiceValidationError):
        await _handle_replace_consumable(
            hass,
            SimpleNamespace(
                data={ATTR_ENTITY_ID: "sensor.asset", "cons_id": "missing"}
            ),
        )


def _real_service_entry(*, device_name: str = "真实订阅") -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        title="真实服务测试",
        version=2,
        data={
            CONF_KIND: KIND_SERVICE,
            CONF_CATEGORY: "虚拟服务",
            "device_name": device_name,
            CONF_PURCHASE_DATE: "2026-01-01",
            CONF_TOTAL_PRICE: 99.0,
        },
        options={
            CONF_SUB_PERIOD: "1个月",
            CONF_EXPIRATION_DATE: "2099-01-01",
            CONF_CURRENT_PERIOD_COST: 25.0,
            "accumulated_cost": 124.0,
            "status": "active",
        },
    )


@pytest.mark.asyncio
async def test_real_refund_service_reload_preserves_entity_and_receipt(hass, enable_custom_integrations):
    entry = _real_service_entry()
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    registry = er.async_get(hass)
    entity_id = registry.async_get_entity_id("sensor", DOMAIN, f"companion_{entry.entry_id}")
    await hass.services.async_call(DOMAIN, "renew_service", {ATTR_ENTITY_ID: entity_id, "months": 1, "cost": 25}, blocking=True)
    await hass.async_block_till_done()
    bill = dict(entry.options["service_payments"][-1])
    expiration = entry.options[CONF_EXPIRATION_DATE]
    payload = {ATTR_ENTITY_ID: entity_id, "bill_id": bill["id"], "operation": "refund", "cost": 5,
               "request_id": "real-refund", "description": "实测冲销"}
    await hass.services.async_call(DOMAIN, "adjust_service_bill", payload, blocking=True)
    await hass.async_block_till_done()
    assert entry.options["service_payments"][-1] == bill
    assert entry.options[CONF_EXPIRATION_DATE] == expiration
    assert hass.states.get(entity_id).attributes["service_adjustment_total"] == -5
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    await hass.services.async_call(DOMAIN, "adjust_service_bill", payload, blocking=True)
    await hass.async_block_till_done()
    assert len(entry.options["service_adjustments"]) == 1
    assert registry.async_get_entity_id("sensor", DOMAIN, f"companion_{entry.entry_id}") == entity_id


@pytest.mark.asyncio
async def test_real_entry_setup_service_and_unload(hass, enable_custom_integrations):
    entry = _real_service_entry()
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    registry = er.async_get(hass)
    entity_id = registry.async_get_entity_id(
        "sensor", DOMAIN, f"companion_{entry.entry_id}"
    )
    assert entity_id is not None
    assert hass.states.get(entity_id) is not None

    await hass.services.async_call(
        DOMAIN,
        "renew_service",
        {ATTR_ENTITY_ID: entity_id, "months": 1},
        blocking=True,
    )
    await hass.async_block_till_done()

    assert entry.options[CONF_CURRENT_PERIOD_COST] == 25.0
    assert entry.options["accumulated_cost"] == 149.0

    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(entity_id) is not None

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.NOT_LOADED
    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE


@pytest.mark.asyncio
async def test_real_entry_setup_tolerates_invalid_child_lists(
    hass, enable_custom_integrations
):
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="异常列表测试",
        version=2,
        data={
            CONF_KIND: KIND_SERVICE,
            CONF_CATEGORY: "虚拟服务",
            "device_name": "列表异常服务",
            CONF_PURCHASE_DATE: "2026-01-01",
            CONF_TOTAL_PRICE: 99.0,
        },
        options={
            CONF_CONSUMABLES_LIST: None,
            CONF_ACCESSORIES_LIST: None,
            CONF_SUB_PERIOD: "1个月",
            CONF_EXPIRATION_DATE: "2099-01-01",
            "status": "active",
        },
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    registry = er.async_get(hass)
    entity_id = registry.async_get_entity_id(
        "sensor", DOMAIN, f"companion_{entry.entry_id}"
    )
    assert entity_id is not None
    assert hass.states.get(entity_id).state not in {"unknown", STATE_UNAVAILABLE}


@pytest.mark.asyncio
async def test_service_invalid_idle_status_is_treated_as_active(
    hass, enable_custom_integrations
):
    entry = _real_service_entry()
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, "status": "idle"}
    )

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    registry = er.async_get(hass)
    entity_id = registry.async_get_entity_id(
        "sensor", DOMAIN, f"companion_{entry.entry_id}"
    )
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.attributes["status"] == "active"
    assert state.attributes["current_monthly_cost"] == 25.0
    assert not any(
        badge["label"] == "闲置持有" for badge in state.attributes["badges"]
    )


@pytest.mark.asyncio
async def test_multiple_entries_keep_shared_services_and_isolated_entities(
    hass, enable_custom_integrations
):
    first = _real_service_entry(device_name="第一条订阅")
    second = _real_service_entry(device_name="第二条订阅")
    first.add_to_hass(hass)
    second.add_to_hass(hass)

    assert await hass.config_entries.async_setup(first.entry_id)
    if second.state is ConfigEntryState.NOT_LOADED:
        assert await hass.config_entries.async_setup(second.entry_id)
    await hass.async_block_till_done()

    registry = er.async_get(hass)
    first_entity = registry.async_get_entity_id(
        "sensor", DOMAIN, f"companion_{first.entry_id}"
    )
    second_entity = registry.async_get_entity_id(
        "sensor", DOMAIN, f"companion_{second.entry_id}"
    )
    assert first_entity is not None
    assert second_entity is not None
    assert first_entity != second_entity
    assert hass.states.get(first_entity) is not None
    assert hass.states.get(second_entity) is not None
    assert hass.services.has_service(DOMAIN, "renew_service")
    upload_routes = [
        resource
        for resource in hass.http.app.router.resources()
        if resource.canonical == "/api/device_companion/upload"
    ]
    assert len(upload_routes) == 1

    assert await hass.config_entries.async_unload(first.entry_id)
    await hass.async_block_till_done()
    assert first.state is ConfigEntryState.NOT_LOADED
    assert second.state is ConfigEntryState.LOADED
    assert hass.services.has_service(DOMAIN, "renew_service")

    await hass.services.async_call(
        DOMAIN,
        "renew_service",
        {ATTR_ENTITY_ID: second_entity, "months": 1},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert second.options["accumulated_cost"] == 149.0

    assert await hass.config_entries.async_unload(second.entry_id)
    await hass.async_block_till_done()
    assert second.state is ConfigEntryState.NOT_LOADED
    assert hass.services.has_service(DOMAIN, "renew_service")
    assert len(upload_routes) == 1


async def _setup_upload_endpoint(hass, entry: MockConfigEntry) -> None:
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


def _upload_form(payload: bytes) -> aiohttp.FormData:
    form = aiohttp.FormData()
    form.add_field(
        "file",
        payload,
        filename="upload.bin",
        content_type="application/octet-stream",
    )
    return form


def _valid_png():
    buffer = BytesIO()
    Image.new("RGB", (32, 24), "blue").save(buffer, format="PNG")
    return buffer.getvalue()


def test_upload_requires_authentication():
    assert DeviceCompanionUploadView.requires_auth is True


@pytest.mark.asyncio
@pytest.mark.enable_socket
async def test_upload_accepts_signed_png_and_writes_random_file(
    hass, hass_client, enable_custom_integrations, monkeypatch
):
    await _setup_upload_endpoint(hass, _real_service_entry())
    monkeypatch.setattr("aiohttp.connector.DefaultResolver", aiohttp.ThreadedResolver)
    client = await hass_client()
    payload = _valid_png()

    response = await client.post(
        "/api/device_companion/upload", data=_upload_form(payload)
    )

    assert response.status == 200
    result = await response.json()
    assert result["success"] is True
    assert result["url"].startswith("/api/device_companion/image/dc_img_")
    assert result["url"].endswith("_display.webp")
    filename = result["url"].rsplit("/", maxsplit=1)[-1]
    uploaded = Path(hass.config.path("device_companion_images")) / filename
    assert Image.open(uploaded).format == "WEBP"
    assert Image.open(uploaded).size == (32, 24)
    assert (uploaded.parent / result["thumbnail_url"].rsplit("/", 1)[-1]).is_file()


@pytest.mark.asyncio
@pytest.mark.enable_socket
async def test_upload_rejects_empty_unsupported_and_oversized_files(
    hass, hass_client, enable_custom_integrations, monkeypatch
):
    await _setup_upload_endpoint(hass, _real_service_entry())
    monkeypatch.setattr("aiohttp.connector.DefaultResolver", aiohttp.ThreadedResolver)
    client = await hass_client()

    empty_response = await client.post(
        "/api/device_companion/upload", data=_upload_form(b"")
    )
    unsupported_response = await client.post(
        "/api/device_companion/upload", data=_upload_form(b"not-an-image")
    )
    oversized_response = await client.post(
        "/api/device_companion/upload",
        data=_upload_form(b"\x89PNG\r\n\x1a\n" + b"x" * MAX_UPLOAD_BYTES),
    )

    assert empty_response.status == 400
    assert (await empty_response.json())["error"] == "empty_file"
    assert unsupported_response.status == 415
    assert (await unsupported_response.json())["error"] == "unsupported_image"
    assert oversized_response.status == 413
    assert (await oversized_response.json())["error"] == "file_too_large"


@pytest.mark.asyncio
@pytest.mark.enable_socket
async def test_upload_reports_disk_write_failure(
    hass, hass_client, enable_custom_integrations, monkeypatch
):
    await _setup_upload_endpoint(hass, _real_service_entry())
    monkeypatch.setattr("aiohttp.connector.DefaultResolver", aiohttp.ThreadedResolver)

    def fail_write(_path, _payload):
        raise OSError("disk full")

    monkeypatch.setattr("custom_components.device_companion.write_image", fail_write)
    client = await hass_client()

    response = await client.post(
        "/api/device_companion/upload",
        data=_upload_form(_valid_png()),
    )

    assert response.status == 500
    assert (await response.json())["error"] == "upload_failed"


def _real_smart_consumable_entry(*, auto_record: bool) -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        title="智能耗材测试",
        version=2,
        data={
            CONF_KIND: "asset",
            CONF_CATEGORY: "家用电器",
            "device_name": "智能设备",
            CONF_PURCHASE_DATE: "2026-01-01",
            CONF_TOTAL_PRICE: 100.0,
        },
        options={
            CONF_CONSUMABLES_LIST: [
                {
                    "id": "filter",
                    "name": "滤芯",
                    "price": 10.0,
                    "cycle": 30,
                    CONF_TRACKING_MODE: TRACKING_MODE_SMART,
                    CONF_LINKED_ENTITY: "sensor.filter_remaining",
                    CONF_AUTO_RECORD_REPLACEMENT: auto_record,
                    "last_replace": "2026-08-01",
                    "last_detected_reset": "",
                    "accumulated_cost": 10.0,
                }
            ]
        },
    )


async def _setup_smart_consumable(hass, entry: MockConfigEntry) -> str:
    hass.states.async_set("sensor.filter_remaining", "10")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    registry = er.async_get(hass)
    entity_id = registry.async_get_entity_id(
        "sensor", DOMAIN, f"companion_{entry.entry_id}"
    )
    assert entity_id is not None
    return entity_id


@pytest.mark.asyncio
async def test_smart_consumable_manual_detection_is_persisted_and_deduplicated(
    hass, enable_custom_integrations
):
    entry = _real_smart_consumable_entry(auto_record=False)
    entity_id = await _setup_smart_consumable(hass, entry)
    detections = []
    hass.bus.async_listen(
        "device_companion_consumable_replacement_detected",
        lambda event: detections.append(event),
    )

    hass.states.async_set("sensor.filter_remaining", "95")
    await hass.async_block_till_done()

    assert entry.options[CONF_CONSUMABLES_LIST][0]["last_detected_reset"] == str(
        today_local()
    )
    assert len(detections) == 1

    hass.states.async_set("sensor.filter_remaining", "10")
    hass.states.async_set("sensor.filter_remaining", "95")
    await hass.async_block_till_done()

    assert len(detections) == 1
    assert entry.options[CONF_CONSUMABLES_LIST][0]["accumulated_cost"] == 10.0


@pytest.mark.asyncio
async def test_smart_consumable_auto_detection_records_once(
    hass, enable_custom_integrations
):
    entry = _real_smart_consumable_entry(auto_record=True)
    await _setup_smart_consumable(hass, entry)

    hass.states.async_set("sensor.filter_remaining", "95")
    await hass.async_block_till_done()

    assert entry.options[CONF_CONSUMABLES_LIST][0]["last_detected_reset"] == str(
        today_local()
    )
    assert entry.options[CONF_CONSUMABLES_LIST][0]["accumulated_cost"] == 20.0

    hass.states.async_set("sensor.filter_remaining", "10")
    hass.states.async_set("sensor.filter_remaining", "95")
    await hass.async_block_till_done()

    assert entry.options[CONF_CONSUMABLES_LIST][0]["accumulated_cost"] == 20.0


async def test_replace_replay_reload_conflict_and_legacy_calls(hass, enable_custom_integrations):
    entry = _real_smart_consumable_entry(auto_record=True)
    entity_id = await _setup_smart_consumable(hass, entry)
    payload = {"entity_id": entity_id, "cons_id": "filter", "cost": 10,
               "request_id": "replace-1", "expected_revision": "0"}

    async def replace(**changes):
        await hass.services.async_call(DOMAIN, "replace_consumable", {**payload, **changes}, blocking=True)

    await replace()
    saved = entry.options[CONF_CONSUMABLES_LIST][0]
    assert saved["accumulated_cost"] == 20
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    await replace()
    with pytest.raises(ServiceValidationError):
        await replace(cost=20)
    with pytest.raises(ServiceValidationError):
        await replace(request_id="replace-2")
    assert entry.options[CONF_CONSUMABLES_LIST][0] == saved
    assert len(entry.options["payment_requests"]) == 1
    hass.states.async_set("sensor.filter_remaining", "98")
    await hass.async_block_till_done()
    attrs = hass.states.get(entity_id).attributes["consumables_list"][0]
    assert attrs["accumulated_cost"] == 20
    await replace(request_id="replace-2", expected_revision=attrs["replacement_revision"])
    await replace()
    assert entry.options[CONF_CONSUMABLES_LIST][0]["accumulated_cost"] == 30
    previous = entry.options[CONF_CONSUMABLES_LIST][0]["replacement_revision"]
    await replace(request_id="free", expected_revision=previous, cost=0)
    assert entry.options[CONF_CONSUMABLES_LIST][0]["replacement_revision"] != previous
    assert entry.options[CONF_CONSUMABLES_LIST][0]["accumulated_cost"] == 30
    await hass.services.async_call(DOMAIN, "quick_action", {
        "action": "replace_consumable", "entity_id": entity_id, "cons_id": "filter"
    }, blocking=True)
    assert entry.options[CONF_CONSUMABLES_LIST][0]["accumulated_cost"] == 40


async def test_smart_reset_invalidates_stale_manual_replacement(hass, enable_custom_integrations):
    entry = _real_smart_consumable_entry(auto_record=True)
    entity_id = await _setup_smart_consumable(hass, entry)
    old = hass.states.get(entity_id).attributes["consumables_list"][0]
    hass.states.async_set("sensor.filter_remaining", "95")
    await hass.async_block_till_done()
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(DOMAIN, "replace_consumable", {
            "entity_id": entity_id, "cons_id": "filter", "cost": 10,
            "request_id": "manual", "expected_revision": old["replacement_revision"],
        }, blocking=True)
    assert entry.options[CONF_CONSUMABLES_LIST][0]["accumulated_cost"] == 20
    assert not entry.options.get("payment_requests")


@pytest.mark.parametrize("auto_first", [True, False])
async def test_manual_and_detected_reset_serialize_on_same_lock(monkeypatch, auto_first):
    entry = _real_smart_consumable_entry(auto_record=True)
    record = SimpleNamespace(entry_id=entry.entry_id, data=dict(entry.data), options=dict(entry.options))
    hass = _hass_for_entry(record)
    monkeypatch.setattr("custom_components.device_companion._resolve_target_entry", _async_return(record))
    sensor = DeviceCompanionSensor(record)
    sensor.hass = hass
    observed = record.options[CONF_CONSUMABLES_LIST][0]
    manual = _handle_replace_consumable(hass, SimpleNamespace(data={
        ATTR_ENTITY_ID: "sensor.purifier", "cons_id": "filter", "cost": 10,
        "request_id": "race", "expected_revision": "0",
    }))
    automatic = sensor._async_handle_detected_reset(observed)
    lock = hass.data[DOMAIN]["entry_locks"].setdefault(entry.entry_id, asyncio.Lock())
    async with lock:
        tasks = [asyncio.create_task(job) for job in (
            (automatic, manual) if auto_first else (manual, automatic)
        )]
        await asyncio.sleep(0)
        assert all(not task.done() for task in tasks)
    results = await asyncio.gather(*tasks, return_exceptions=True)
    if auto_first:
        assert results[0] is None and isinstance(results[1], ServiceValidationError)
        assert not record.options.get("payment_requests")
    else:
        assert results == [None, None]
        assert len(record.options["payment_requests"]) == 1
    assert record.options[CONF_CONSUMABLES_LIST][0]["accumulated_cost"] == 20


async def test_replace_concurrent_replay_and_restored_legacy_cost(monkeypatch):
    entry = SimpleNamespace(entry_id="asset", data={CONF_KIND: "asset"}, options={
        CONF_CONSUMABLES_LIST: [{"id": "filter", "price": 0.1}, None, {"id": "other", "price": 8}]
    })
    hass = _hass_for_entry(entry)
    monkeypatch.setattr("custom_components.device_companion._resolve_target_entry", _async_return(entry))
    payload = {ATTR_ENTITY_ID: "sensor.purifier", "cons_id": "filter", "cost": 0.2, "request_id": "same"}
    call = SimpleNamespace(data=REPLACE_SCHEMA(payload))
    await asyncio.gather(*(_handle_replace_consumable(hass, call) for _ in range(3)))
    assert len(entry.options["payment_requests"]) == 1
    receipt = entry.options["payment_requests"][0]
    assert receipt["result"]["cost"] == 0.2 and receipt["result"]["accumulated_cost"] == 0.3
    assert entry.options[CONF_CONSUMABLES_LIST][1:] == [None, {"id": "other", "price": 8}]
    restored = SimpleNamespace(entry_id="asset", data=entry.data, options=json.loads(json.dumps(entry.options)))
    monkeypatch.setattr("custom_components.device_companion._resolve_target_entry", _async_return(restored))
    await _handle_replace_consumable(_hass_for_entry(restored), call)
    assert restored.options == entry.options
    with pytest.raises(ServiceValidationError):
        await _handle_replace_consumable(
            _hass_for_entry(restored), SimpleNamespace(data=REPLACE_SCHEMA({**payload, "cons_id": "other"}))
        )
    assert restored.options == entry.options


@pytest.mark.parametrize("bad", [
    {"cost": ""}, {"cost": True}, {"cost": -1}, {"cost": float("nan")}, {"cost": float("inf")},
    {"request_id": "  "}, {"request_id": "x" * 101}, {"expected_revision": ""}, {"cons_id": ""},
])
def test_replace_invalid_payload_rejected(bad):
    with pytest.raises(vol.Invalid):
        REPLACE_SCHEMA({ATTR_ENTITY_ID: "sensor.purifier", "cons_id": "filter", **bad})


@pytest.mark.parametrize("items,cost", [
    ([{"id": "filter", "price": 10}], 1.234),
    ([{"id": "filter", "price": 10, "accumulated_cost": "unavailable"}], 50),
    ([{"id": "filter", "price": 10}, {"id": "filter", "price": 50}], 10),
    ([], 10),
])
async def test_failed_replace_never_leaves_a_receipt_or_partial_write(monkeypatch, items, cost):
    entry = SimpleNamespace(entry_id="asset", data={CONF_KIND: "asset"}, options={CONF_CONSUMABLES_LIST: items})
    before = json.loads(json.dumps(entry.options))
    monkeypatch.setattr("custom_components.device_companion._resolve_target_entry", _async_return(entry))
    with pytest.raises(ServiceValidationError):
        await _handle_replace_consumable(_hass_for_entry(entry), SimpleNamespace(data={
            ATTR_ENTITY_ID:"sensor.purifier", "cons_id":"filter", "cost":cost, "request_id":"failed",
        }))
    assert entry.options == before


@pytest.mark.parametrize("raw", ["nan", "NaN", "inf", "-inf", "Infinity", "-Infinity", "unknown", "unavailable", "bad"])
def test_invalid_smart_reading_never_charges_or_triggers_reset(raw):
    from custom_components.device_companion.sensor import _consumable_metrics
    item = {"id": "filter", "price": 100, "linked_entity": "sensor.filter",
            "tracking_mode": TRACKING_MODE_SMART, "last_replace": "2026-12-01"}
    hass = SimpleNamespace(states={"sensor.filter": SimpleNamespace(state=raw)})
    metrics = _consumable_metrics(hass, item, date(2026, 12, 13))
    assert metrics["percent"] is None and not metrics["tracking_available"]
    assert not metrics["replacement_due"] and metrics["current_daily_cost"] == 0
    assert not DeviceCompanionSensor._is_replacement_reset(raw, "98")
    assert not DeviceCompanionSensor._is_replacement_reset("0", raw)
    hass.states["sensor.filter"].state = "0"
    zero = _consumable_metrics(hass, item, date(2026, 12, 13))
    assert zero["tracking_available"] and zero["percent"] == 0 and zero["replacement_due"]
    assert zero["current_daily_cost"] > 0 and DeviceCompanionSensor._is_replacement_reset("0", "98")


@pytest.mark.parametrize("status,day,phase", [
    ("active", 1, "active"), ("active", 8, "expiring"), ("active", 10, "due_today"),
    ("active", 11, "expired"), ("canceled", 9, "canceled"), ("canceled", 11, "canceled"),
])
def test_service_phase_has_no_conflicting_expiry_warning(status, day, phase):
    entry = SimpleNamespace(entry_id="service", data={"kind":"service","device_name":"会员",
        "category":"虚拟服务","purchase_date":"2026-11-10","total_price":100},
        options={"status":status, "expiration_date":"2026-12-10", "service_period_days":30})
    sensor = DeviceCompanionSensor(entry)
    sensor.hass = SimpleNamespace(states={})
    attrs = sensor._compute(today=date(2026,12,day))[1]
    assert attrs["service_phase"] == phase
    labels = [b["label"] for b in attrs["badges"]]
    assert ("即将到期" in labels) == (phase == "expiring")
    assert ("今日到期" in labels) == (phase == "due_today")
    if phase in ("expired", "canceled"):
        assert attrs["status"] == phase and attrs["current_monthly_cost"] == 0


async def test_replace_receipt_survives_reload_with_unchanged_registry(hass, enable_custom_integrations):
    from homeassistant.helpers import device_registry as dr

    entry = MockConfigEntry(
        domain=DOMAIN, version=2, title="净水器",
        data={"device_name": "净水器", "kind": "asset", "category": "生活家电",
              "purchase_date": "2026-01-01", "total_price": 1000},
        options={"status": "active", "sync_to_calendar": False, "consumables_list": [{
            "id": "filter", "name": "滤芯", "price": 100, "cycle": 90, "tracking_mode": "manual",
            "last_replace": "2026-03-01", "accumulated_cost": 100,
        }]},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    registry = er.async_get(hass)
    main = registry.async_get_entity_id("sensor", DOMAIN, f"companion_{entry.entry_id}")

    def identity():
        rows = er.async_entries_for_config_entry(registry, entry.entry_id)
        return sorted((row.entity_id, row.unique_id, row.device_id) for row in rows)

    def attrs():
        return hass.states.get(main).attributes

    before = identity()
    device = dr.async_get(hass).async_get_device(identifiers={(DOMAIN, entry.entry_id)})
    assert device and before and all(row[2] == device.id for row in before)
    totals = [attrs()["total_consumable_cost"]]
    for request, cost in [("first", 100), ("first", 100), ("second", 100), ("free", 0)]:
        if len(totals) == 2:
            assert await hass.config_entries.async_reload(entry.entry_id)
            await hass.async_block_till_done()
        else:
            revision = attrs()["consumables_list"][0]["replacement_revision"]
        await hass.services.async_call(DOMAIN, "replace_consumable", {
            "entity_id": main, "cons_id": "filter", "request_id": request,
            "expected_revision": revision, "cost": cost,
        }, blocking=True)
        await hass.async_block_till_done()
        totals.append(attrs()["total_consumable_cost"])
        assert attrs()["consumables_list"][0]["id"] == "filter"
        assert identity() == before
    assert totals == [100, 200, 200, 300, 300]
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.parametrize("expiration,phase", [(None, "no_expiry"), ("永久", "permanent")])
def test_no_expiration_service_phase_never_warns(expiration, phase):
    entry = SimpleNamespace(entry_id="service", data={"kind": "service", "device_name": "会员",
        "category": "虚拟服务", "purchase_date": "2026-11-10", "total_price": 100},
        options={"status": "active", "expiration_date": expiration})
    sensor = DeviceCompanionSensor(entry)
    sensor.hass = SimpleNamespace(states={})
    attrs = sensor._compute(today=date(2026, 12, 13))[1]
    assert attrs["service_phase"] == phase
    assert not any(b["label"] in ("即将到期", "今日到期") for b in attrs["badges"])
