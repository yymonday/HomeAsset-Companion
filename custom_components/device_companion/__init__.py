"""The HomeAsset Companion integration."""

from __future__ import annotations

import asyncio
from copy import deepcopy
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import hashlib
import json
import logging
import math
from pathlib import Path
from typing import NamedTuple
import uuid

from aiohttp import web
import voluptuous as vol

from homeassistant.components import persistent_notification
from homeassistant.components.http import HomeAssistantView, StaticPathConfig
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_ENTITY_ID, Platform
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_registry as er

from .archive_view import RecordArchiveView, RestoreTasksView
from .billing import (
    bill_money as _bill_money,
    check_total,
    checked_adjustments,
    period_snapshot,
    prepare_reversal,
    resolve_bill,
    save_period_change,
    signed_amount,
)
from .const import (
    CONF_ACCESSORIES_LIST,
    CONF_AUTO_RECORD_REPLACEMENT,
    CONF_CONSUMABLES_LIST,
    CONF_CURRENT_PERIOD_COST,
    CONF_EXPIRATION_DATE,
    CONF_FOLLOW_MAIN_RENEWAL,
    CONF_KIND,
    CONF_PLAN_MONTHLY_PRICE,
    CONF_RECOVERY_AMOUNT,
    CONF_SCHEMA_VERSION,
    CONF_SERVICE_CHARGES,
    CONF_SERVICE_PAYMENTS,
    CONF_SERVICE_PERIOD_MONTHS,
    CONF_STATUS,
    CONF_STATUS_CHANGED_AT,
    CONF_TOTAL_PRICE,
    DATA_LOCKS,
    DOMAIN,
    INTEGRATION_VERSION,
    KIND_SERVICE,
    STATUS_ACTIVE,
    STATUS_CANCELED,
    STATUS_LABELS,
)
from .consumables import mark_manual_replacement, set_reminder
from .helpers import (
    add_months_to_date,
    configured_months,
    money_amount,
    effective_service_records,
    history_for_append,
    infer_kind,
    is_terminal_status,
    legacy_status,
    normalize_status_record,
    record_replacement,
    renew_perk_record,
    safe_date,
    safe_float,
    safe_int,
    safe_record_list,
    status_label,
    today_local,
    allowed_statuses,
)
from .images import (
    ImageCleanupView,
    ImageError,
    ImageManager,
    PrivateImageView,
    async_prepare_images,
    private_name,
    private_url,
    ImageManageView,
    MAX_UPLOAD_BYTES,
    image_lock,
    image_processing,
    prepare_image,
    read_upload,
    write_image,
)
from .diagnostics import async_get_config_entry_diagnostics, forget_record_issues, log_record_issues
from .lifecycle import record_lifecycle_change
from .maintenance import apply_maintenance

_LOGGER = logging.getLogger(__name__)
PLATFORMS: list[Platform] = [Platform.SENSOR, Platform.CALENDAR]
FRONTEND_DIR = Path(__file__).parent / "frontend"
ALLOWED_STATUS_VALUES = list(STATUS_LABELS)

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

SERVICE_DIAGNOSE = "diagnose_record"
SERVICE_RENEW = "renew_service"
SERVICE_PREVIEW_RENEWAL = "preview_renewal"
SERVICE_RENEW_PERK = "renew_service_perk"
SERVICE_RECORD_CHARGE = "record_service_charge"
SERVICE_ADJUST_BILL = "adjust_service_bill"
SERVICE_PREVIEW_REVERSAL = "preview_adjustment_reversal"
SERVICE_REVERSE_ADJUSTMENT = "reverse_service_adjustment"
SERVICE_REPLACE = "replace_consumable"
SERVICE_CONSUMABLE_REMINDER = "set_consumable_reminder"
SERVICE_SET_LIFECYCLE = "set_lifecycle"
SERVICE_UPDATE_IMAGE = "update_item_image"
SERVICE_QUICK_ACTION = "quick_action"  # Backward compatibility for V153 cards.

TARGET_SCHEMA = vol.Schema({vol.Required(ATTR_ENTITY_ID): cv.entity_id})


def _finite_amount(value) -> float:
    """Validate user input before HA coerces strings to floats."""
    try:
        return float(money_amount(value))
    except ValueError as err:
        raise vol.Invalid(str(err)) from err


def _maintenance_date(value) -> date:
    """Reject timestamps instead of comparing a datetime with an HA local day."""
    if isinstance(value, datetime):
        raise vol.Invalid("请输入日期，不要包含时间")
    return cv.date(value)


_MAINTENANCE_ID = vol.All(str, vol.Strip, vol.Length(min=1, max=100))
_MAINTENANCE_TEXT = vol.All(str, vol.Strip, vol.Length(min=1, max=200))
_REPAIR_FIELDS = {
    vol.Required("repaired_on"): _maintenance_date,
    vol.Required("fault"): _MAINTENANCE_TEXT,
    vol.Required("work"): _MAINTENANCE_TEXT,
    vol.Required("cost"): _finite_amount,
    vol.Optional("covered", default=False): cv.boolean,
}
_MAINTENANCE_TARGET = TARGET_SCHEMA.extend({
    vol.Required("request_id"): _MAINTENANCE_ID,
})
_REPAIR_EDIT = _MAINTENANCE_TARGET.extend({
    vol.Required("repair_id"): _MAINTENANCE_ID,
    vol.Required("expected_revision"): _MAINTENANCE_ID,
    vol.Required("reason"): _MAINTENANCE_TEXT,
})
MAINTENANCE_SCHEMAS = {
    "record_repair": _MAINTENANCE_TARGET.extend({
        **_REPAIR_FIELDS,
        vol.Optional("accessory_id"): _MAINTENANCE_ID,
        vol.Optional("expected_revision"): _MAINTENANCE_ID,
    }),
    "correct_repair": _REPAIR_EDIT.extend(_REPAIR_FIELDS),
    "void_repair": _REPAIR_EDIT,
    "set_warranty": _MAINTENANCE_TARGET.extend({
        vol.Optional("accessory_id"): _MAINTENANCE_ID,
        vol.Required("expected_revision"): _MAINTENANCE_ID,
        vol.Optional("expires_on"): _maintenance_date,
        vol.Optional("reminders"): cv.boolean,
        vol.Optional("clear", default=False): cv.boolean,
    }),
}


def _renewal_months(value) -> int:
    """Keep numeric YAML strings, reject fractional periods and boolean values."""
    try:
        months = Decimal(str(value))
        if not months.is_finite() or not 1 <= months <= 120 or months != int(months):
            raise ValueError
        return int(months)
    except (InvalidOperation, ValueError, TypeError) as err:
        raise vol.Invalid("覆盖月数必须是 1 至 120 的整数") from err


PAYMENT_FIELDS = {
    vol.Optional("request_id"): vol.All(cv.string, vol.Length(min=1, max=100)),
    vol.Optional("paid_at"): cv.date,
}
PREVIEW_RENEWAL_SCHEMA = TARGET_SCHEMA.extend({
    vol.Optional("paid_at"): cv.date,
    vol.Optional("months"): _renewal_months,
    vol.Optional(CONF_EXPIRATION_DATE): cv.date,
})
RENEW_SCHEMA = PREVIEW_RENEWAL_SCHEMA.extend({
    vol.Optional("request_id"): vol.All(cv.string, vol.Length(min=1, max=100)),
    vol.Optional("cost"): _finite_amount,
    vol.Optional("expected_renewal"): vol.All(str, vol.Match(r"^[0-9a-f]{64}$")),
    vol.Optional("confirm_shortening"): cv.boolean,
})
RENEW_PERK_SCHEMA = TARGET_SCHEMA.extend({
    vol.Required("perk_id"): vol.All(cv.string, vol.Length(min=1, max=100)),
    vol.Optional("request_id"): vol.All(cv.string, vol.Length(min=1, max=100)),
    vol.Optional(CONF_FOLLOW_MAIN_RENEWAL, default=True): cv.boolean,
    vol.Optional("start_date"): cv.date,
    vol.Optional(CONF_EXPIRATION_DATE): cv.date,
})
SERVICE_CHARGE_SCHEMA = TARGET_SCHEMA.extend(
    {
        **PAYMENT_FIELDS,
        vol.Required("charge_type"): vol.In(("upgrade", "extra_quota", "other")),
        vol.Required("cost"): _finite_amount,
        vol.Optional("new_monthly_price"): _finite_amount,
        vol.Optional("description", default=""): vol.All(
            cv.string, vol.Length(max=200)
        ),
    }
)
ADJUST_BILL_SCHEMA = TARGET_SCHEMA.extend({
    vol.Required("request_id"): vol.All(cv.string, vol.Length(min=1, max=100)),
    vol.Required("bill_id"): vol.All(cv.string, vol.Length(min=1, max=100)),
    vol.Required("operation"): vol.In(("refund", "correction")),
    vol.Required("cost"): _finite_amount,
    vol.Optional("paid_at"): cv.date,
    vol.Optional("corrected_paid_at"): cv.date,
    vol.Optional("confirmed_original_amount"): vol.All(str, vol.Length(min=1, max=50)),
    vol.Required("description"): vol.All(cv.string, vol.Length(min=1, max=200)),
})
PREVIEW_REVERSAL_SCHEMA = TARGET_SCHEMA.extend({
    vol.Required("bill_id"): vol.All(str, vol.Strip, vol.Length(min=1, max=100)),
    vol.Required("adjustment_id"): vol.All(str, vol.Strip, vol.Length(min=1, max=100)),
})
REVERSE_ADJUSTMENT_SCHEMA = PREVIEW_REVERSAL_SCHEMA.extend({
    vol.Required("expected_revision"): vol.All(str, vol.Match(r"^[0-9a-f]{64}\Z")),
    vol.Required("request_id"): vol.All(str, vol.Strip, vol.Length(min=1, max=100)),
    vol.Required("description"): vol.All(str, vol.Strip, vol.Length(min=1, max=200)),
})
REPLACEMENT_FIELDS = {
    vol.Optional("request_id"): vol.All(str, vol.Strip, vol.Length(min=1, max=100)),
    vol.Optional("expected_revision"): vol.All(str, vol.Strip, vol.Length(min=1, max=100)),
}


def _replacement_cost(value) -> float:
    if isinstance(value, bool):
        raise vol.Invalid("请填写有效的换新费用")
    return _finite_amount(value)


def _consumable_threshold(value) -> int:
    try:
        number = Decimal(str(value))
        if not number.is_finite() or not 0 <= number <= 99 or number != int(number):
            raise ValueError
        return int(number)
    except (InvalidOperation, ValueError, TypeError) as err:
        raise vol.Invalid("提醒阈值必须是 0 至 99 的整数") from err


CONSUMABLE_REMINDER_SCHEMA = TARGET_SCHEMA.extend({
    vol.Required("cons_id"): vol.All(str, vol.Strip, vol.Length(min=1, max=100)),
    vol.Required("enabled"): cv.boolean,
    vol.Required("threshold"): _consumable_threshold,
    vol.Required("expected_revision"): vol.All(str, vol.Strip, vol.Length(min=1, max=100)),
})
REPLACE_SCHEMA = TARGET_SCHEMA.extend(
    {
        **REPLACEMENT_FIELDS,
        vol.Required("cons_id"): vol.All(cv.string, vol.Length(min=1)),
        vol.Optional("cost"): _replacement_cost,
    }
)
LIFECYCLE_SCHEMA = TARGET_SCHEMA.extend(
    {
        vol.Required(CONF_STATUS): vol.In(ALLOWED_STATUS_VALUES),
        vol.Optional(CONF_RECOVERY_AMOUNT): _finite_amount,
    }
)
IMAGE_SCHEMA = TARGET_SCHEMA.extend(
    {
        vol.Required("item_id"): cv.string,
        vol.Required("image_url"): vol.All(cv.string, vol.Length(min=1, max=1024)),
    }
)
QUICK_ACTION_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_ENTITY_ID): cv.entity_id,
        vol.Required("action"): cv.string,
        **REPLACEMENT_FIELDS,
        vol.Optional("cons_id"): cv.string,
        vol.Optional("cost"): _replacement_cost,
        vol.Optional("image_url"): cv.string,
        vol.Optional("status"): cv.string,
        vol.Optional(CONF_RECOVERY_AMOUNT, default=0.0): _finite_amount,
    }
)


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    """Set up shared HTTP routes, frontend assets, and service actions."""
    hass.data.setdefault(DOMAIN, {})
    hass.data[DOMAIN].setdefault(DATA_LOCKS, {})

    upload_dir = await async_prepare_images(hass)

    await hass.http.async_register_static_paths(
        [
            StaticPathConfig(
                "/device_companion/device-companion-card.js",
                str(FRONTEND_DIR / "device-companion-card.js"),
                True,
            ),
            StaticPathConfig(
                "/device_companion/device-companion-summary.js",
                str(FRONTEND_DIR / "device-companion-summary.js"),
                True,
            ),
            StaticPathConfig(
                "/device_companion/device-companion-compact-card.js",
                str(FRONTEND_DIR / "device-companion-compact-card.js"),
                True,
            ),
            StaticPathConfig(
                "/device_companion/device-companion-maintenance.js",
                str(FRONTEND_DIR / "device-companion-maintenance.js"),
                False,
            ),
            StaticPathConfig(
                "/device_companion/device-companion-images.js",
                str(FRONTEND_DIR / "device-companion-images.js"),
                False,
            ),
        ]
    )
    hass.http.register_view(DeviceCompanionUploadView(hass, upload_dir))
    manager = ImageManager(hass, upload_dir, _resolve_target_entry, _entry_lock)
    await manager.async_load()
    hass.data[DOMAIN]["image_manager"] = manager
    hass.http.register_view(PrivateImageView(hass, upload_dir))
    hass.http.register_view(ImageManageView(manager))
    hass.http.register_view(ImageCleanupView(manager))
    hass.http.register_view(RecordArchiveView(manager))
    hass.http.register_view(RestoreTasksView(hass))
    _register_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up HomeAsset Companion from a config entry."""
    log_record_issues(hass, entry)
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    from .consumable_reminders import async_setup_consumable_reminders
    from .reminders import async_setup_reminders

    async_setup_reminders(hass, entry)
    async_setup_consumable_reminders(hass, entry)
    return True


async def _async_update_listener(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload an entry after its data or options change."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    # Keep locks across reloads: queued writes must share the same lock.
    return unload_ok


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Release the shared write lock only when the record is deleted."""
    from .consumable_reminders import dismiss_consumables
    from .reminders import dismiss_warranties

    forget_record_issues(hass, entry)
    dismiss_warranties(hass, entry)
    dismiss_consumables(hass, entry)
    hass.data.get(DOMAIN, {}).get(DATA_LOCKS, {}).pop(entry.entry_id, None)


async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Migrate legacy V1 entries to the V2 lifecycle schema."""
    if entry.version >= 2:
        return True

    _LOGGER.info("Migrating HomeAsset Companion entry %s to schema V2", entry.entry_id)
    data = deepcopy(dict(entry.data))
    options = deepcopy(dict(entry.options))

    data[CONF_KIND] = infer_kind(data)
    options[CONF_SCHEMA_VERSION] = 2
    options.setdefault("sync_to_calendar", True)
    if data[CONF_KIND] == KIND_SERVICE and options.get(CONF_EXPIRATION_DATE):
        expiration = safe_date(options.get(CONF_EXPIRATION_DATE))
        months = configured_months(options)
        if expiration:
            period_start = safe_date(data.get("purchase_date"), expiration)
            if months and (expiration.year > 1 or expiration.month > months):
                period_start = add_months_to_date(expiration, -months)
            options.setdefault("service_period_start", str(period_start))
            options.setdefault("service_period_days", max(1, (expiration - period_start).days))
    if data[CONF_KIND] == KIND_SERVICE:
        options.setdefault(
            CONF_CURRENT_PERIOD_COST,
            max(0.0, safe_float(data.get(CONF_TOTAL_PRICE))),
        )
        options.setdefault(CONF_SERVICE_CHARGES, [])
        options.setdefault(CONF_SERVICE_PAYMENTS, [])
        period_months = max(
            1,
            safe_int(
                options.get(CONF_SERVICE_PERIOD_MONTHS),
                configured_months(options) or 1,
            ),
        )
        if safe_int(options.get(CONF_SERVICE_PERIOD_MONTHS)) < 1:
            options[CONF_SERVICE_PERIOD_MONTHS] = period_months
        if safe_float(options.get(CONF_PLAN_MONTHLY_PRICE)) < 0:
            options[CONF_PLAN_MONTHLY_PRICE] = 0.0
        options.setdefault(
            CONF_PLAN_MONTHLY_PRICE,
            safe_float(options.get(CONF_CURRENT_PERIOD_COST)) / period_months,
        )

    main_status = legacy_status(options)
    options = normalize_status_record(
        options,
        main_status,
        changed_at=safe_date(
            options.get(CONF_STATUS_CHANGED_AT) or options.get("retirement_date")
        ),
        recovery_amount=safe_float(options.get(CONF_RECOVERY_AMOUNT)),
    )

    # options is already a private deep copy. Keep unknown rows and their positions.
    for item in safe_record_list(options.setdefault(CONF_CONSUMABLES_LIST, [])):
        item.setdefault(CONF_AUTO_RECORD_REPLACEMENT, False)
        item.setdefault("last_detected_reset", "")

    accessories = options.setdefault(CONF_ACCESSORIES_LIST, [])
    for index, item in enumerate(accessories if isinstance(accessories, list) else []):
        if isinstance(item, dict):
            accessories[index] = normalize_status_record(
                item, legacy_status(item),
                changed_at=safe_date(item.get(CONF_STATUS_CHANGED_AT) or item.get("retirement_date")),
                recovery_amount=safe_float(item.get(CONF_RECOVERY_AMOUNT)),
            )

    hass.config_entries.async_update_entry(
        entry,
        data=data,
        options=options,
        version=2,
        minor_version=0,
    )
    return True


def _register_services(hass: HomeAssistant) -> None:
    """Register integration service actions once."""
    if hass.services.has_service(DOMAIN, SERVICE_RENEW):
        return

    async def diagnose_record(call: ServiceCall) -> dict:
        entity_id = call.data[ATTR_ENTITY_ID]
        entry = await _resolve_target_entry(hass, entity_id)
        async with _entry_lock(hass, entry.entry_id):
            latest = hass.config_entries.async_get_entry(entry.entry_id)
            main = er.async_get(hass).async_get_entity_id("sensor", DOMAIN, f"companion_{entry.entry_id}")
            if latest is None or main != entity_id:
                raise ServiceValidationError("请重新选择要检查的主体陪伴传感器")
            return await async_get_config_entry_diagnostics(hass, latest)

    async def preview_renewal(call: ServiceCall) -> dict:
        return await _handle_preview_renewal(hass, call)

    async def handle_renew(call: ServiceCall) -> None:
        await _handle_renew_service(hass, call)

    async def handle_charge(call: ServiceCall) -> None:
        await _handle_service_charge(hass, call)

    async def handle_perk(call: ServiceCall) -> None:
        await _handle_renew_perk(hass, call)

    async def handle_adjust(call: ServiceCall) -> None:
        await _handle_adjust_bill(hass, call)

    async def preview_reversal(call: ServiceCall) -> dict:
        return await _handle_preview_reversal(hass, call)

    async def handle_reversal(call: ServiceCall) -> None:
        await _handle_reverse_adjustment(hass, call)

    async def handle_maintenance(call: ServiceCall) -> None:
        await _handle_maintenance(hass, call)

    async def handle_consumable_reminder(call: ServiceCall) -> None:
        entity_id = call.data[ATTR_ENTITY_ID]
        entry = await _resolve_target_entry(hass, entity_id)
        main = er.async_get(hass).async_get_entity_id("sensor", DOMAIN, f"companion_{entry.entry_id}")
        if entity_id != main:
            raise ServiceValidationError("请选择主体陪伴传感器，并填写耗材 ID")

        def mutate(options):
            return set_reminder(
                entry.data, options, cons_id=call.data["cons_id"], enabled=call.data["enabled"],
                threshold=call.data["threshold"], expected_revision=call.data["expected_revision"],
            )

        await _update_options(hass, entry, mutate)

    async def handle_replace(call: ServiceCall) -> None:
        await _handle_replace_consumable(hass, call)

    async def handle_lifecycle(call: ServiceCall) -> None:
        await _handle_set_lifecycle(hass, call)

    async def handle_image(call: ServiceCall) -> None:
        await _handle_update_item_image(hass, call)

    async def handle_legacy(call: ServiceCall) -> None:
        await _handle_legacy_quick_action(hass, call)

    hass.services.async_register(
        DOMAIN, SERVICE_DIAGNOSE, diagnose_record,
        schema=TARGET_SCHEMA, supports_response=SupportsResponse.ONLY,
    )
    hass.services.async_register(
        DOMAIN, SERVICE_PREVIEW_RENEWAL, preview_renewal,
        schema=PREVIEW_RENEWAL_SCHEMA, supports_response=SupportsResponse.ONLY,
    )
    hass.services.async_register(DOMAIN, SERVICE_RENEW, handle_renew, schema=RENEW_SCHEMA)
    hass.services.async_register(DOMAIN, SERVICE_RENEW_PERK, handle_perk, schema=RENEW_PERK_SCHEMA)
    hass.services.async_register(
        DOMAIN, SERVICE_RECORD_CHARGE, handle_charge, schema=SERVICE_CHARGE_SCHEMA
    )
    hass.services.async_register(DOMAIN, SERVICE_ADJUST_BILL, handle_adjust, schema=ADJUST_BILL_SCHEMA)
    hass.services.async_register(
        DOMAIN, SERVICE_PREVIEW_REVERSAL, preview_reversal, schema=PREVIEW_REVERSAL_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )
    hass.services.async_register(
        DOMAIN, SERVICE_REVERSE_ADJUSTMENT, handle_reversal, schema=REVERSE_ADJUSTMENT_SCHEMA
    )
    for action, schema in MAINTENANCE_SCHEMAS.items():
        hass.services.async_register(DOMAIN, action, handle_maintenance, schema=schema)
    hass.services.async_register(
        DOMAIN, SERVICE_CONSUMABLE_REMINDER, handle_consumable_reminder,
        schema=CONSUMABLE_REMINDER_SCHEMA,
    )
    hass.services.async_register(DOMAIN, SERVICE_REPLACE, handle_replace, schema=REPLACE_SCHEMA)
    hass.services.async_register(DOMAIN, SERVICE_SET_LIFECYCLE, handle_lifecycle, schema=LIFECYCLE_SCHEMA)
    hass.services.async_register(DOMAIN, SERVICE_UPDATE_IMAGE, handle_image, schema=IMAGE_SCHEMA)
    hass.services.async_register(DOMAIN, SERVICE_QUICK_ACTION, handle_legacy, schema=QUICK_ACTION_SCHEMA)


async def _resolve_target_entry(
    hass: HomeAssistant, entity_id: str
) -> ConfigEntry:
    """Resolve and validate a HomeAsset Companion entity target."""
    registry = er.async_get(hass)
    entity = registry.async_get(entity_id)
    if entity is None or entity.config_entry_id is None:
        raise ServiceValidationError(f"找不到实体或配置条目：{entity_id}")

    entry = hass.config_entries.async_get_entry(entity.config_entry_id)
    if entry is None or entry.domain != DOMAIN:
        raise ServiceValidationError(f"实体不属于 HomeAsset Companion：{entity_id}")
    return entry


def _entry_lock(hass: HomeAssistant, entry_id: str) -> asyncio.Lock:
    """Return a per-entry write lock."""
    locks: dict[str, asyncio.Lock] = hass.data[DOMAIN][DATA_LOCKS]
    return locks.setdefault(entry_id, asyncio.Lock())


async def _update_options(
    hass: HomeAssistant,
    entry: ConfigEntry,
    mutator,
) -> None:
    """Safely mutate a fresh options snapshot under a per-entry lock."""
    async with _entry_lock(hass, entry.entry_id):
        latest = hass.config_entries.async_get_entry(entry.entry_id)
        if latest is None:
            raise ServiceValidationError("目标配置条目已经不存在")
        options = deepcopy(dict(latest.options))
        old_expiration = latest.options.get(CONF_EXPIRATION_DATE)
        old_reminder = latest.options.get("expiry_reminder_sent")
        changed = mutator(options)
        if changed is False:
            return
        hass.config_entries.async_update_entry(latest, options=options)
        if old_reminder and old_expiration != options.get(CONF_EXPIRATION_DATE):
            persistent_notification.async_dismiss(hass, f"{DOMAIN}_expiry_{entry.entry_id}")


def _service_standard_months(options: dict) -> int:
    """Return the configured renewal cycle in months."""
    return max(
        1,
        safe_int(
            options.get(CONF_SERVICE_PERIOD_MONTHS),
            configured_months(options) or 1,
        ),
    )


def _service_monthly_price(entry: ConfigEntry, options: dict) -> float:
    """Return the monthly reference price, with a legacy-safe fallback."""
    configured = max(0.0, safe_float(options.get(CONF_PLAN_MONTHLY_PRICE)))
    if configured > 0:
        return configured
    period_months = _service_standard_months(options)
    current_period = safe_float(
        options.get(CONF_CURRENT_PERIOD_COST),
        safe_float(entry.data.get(CONF_TOTAL_PRICE)),
    )
    return max(0.0, current_period / period_months)


def _accumulate_service_cost(options: dict, cost: float) -> None:
    """Do not replace an unreadable total with just the latest payment."""
    previous = _bill_money(options.get("accumulated_cost", 0), historical=True)
    total = float(previous) + cost
    if not math.isfinite(total):
        raise ServiceValidationError("累计费用超出有效范围，请核对原始记录")
    options["accumulated_cost"] = total


def _payment_request(options: dict, call: ServiceCall, action: str) -> bool:
    """Persist retry receipts, rejecting reuse with different payloads."""
    request_id = call.data.get("request_id")
    if not request_id:
        return True
    # Retrying after a lost response can produce a fresh preview of the same
    # payment. Its preconditions must not change the identity of that payment.
    skip = {"request_id"}
    if action == SERVICE_RENEW:
        skip.update(("expected_renewal", "confirm_shortening"))
    payload = {key: str(value) for key, value in call.data.items() if key not in skip}
    receipts = history_for_append(options, "payment_requests")
    for receipt in receipts:
        if receipt.get("id") == request_id:
            if receipt.get("action") != action or receipt.get("payload") != payload:
                if action in MAINTENANCE_SCHEMAS:
                    raise ServiceValidationError("请求编号已被其他操作使用，请核对维修或保修记录")
                if action == SERVICE_REPLACE:
                    raise ServiceValidationError("该请求编号已用于另一笔记录，请核对耗材和金额")
                raise ServiceValidationError("该请求编号已用于另一笔付款")
            return False
    options["payment_requests"] = receipts + [
        {"id": request_id, "action": action, "payload": payload}
    ]
    return True


def _paid_date(call, today):
    paid = safe_date(call.data.get("paid_at"), today)
    if paid > today:
        raise ServiceValidationError("付款日期不能晚于今天")
    return paid


def _renew_following_perks(options: dict, start, end, today, source: str) -> None:
    """Renew eligible gifts atomically with their parent; never restore canceled items."""
    accessories = options.get(CONF_ACCESSORIES_LIST)
    if not isinstance(accessories, list):
        return
    for index, item in enumerate(accessories):
        if not isinstance(item, dict) or not item.get("id"):
            continue
        if not item.get(CONF_FOLLOW_MAIN_RENEWAL, True) or is_terminal_status(legacy_status(item)):
            continue
        purchase = safe_date(item.get("purchase_date"), start)
        perk_start = max(start, purchase)
        if perk_start >= end:
            continue
        accessories[index] = renew_perk_record(
            item, perk_start, end, follow_main=True, changed_at=today, source=source
        )


async def _handle_renew_perk(hass: HomeAssistant, call: ServiceCall) -> None:
    """Sync or independently renew a free benefit without adding a parent payment."""
    entry = await _resolve_target_entry(hass, call.data[ATTR_ENTITY_ID])
    if infer_kind(dict(entry.data)) != KIND_SERVICE:
        raise ServiceValidationError("只有虚拟服务的赠送权益可以续订")

    def mutate(options: dict):
        if not _payment_request(options, call, SERVICE_RENEW_PERK):
            return False
        if is_terminal_status(legacy_status(options)):
            raise ServiceValidationError("主服务已停止，请先恢复主服务")
        accessories = options.get(CONF_ACCESSORIES_LIST)
        matches = [(index, item) for index, item in enumerate(accessories if isinstance(accessories, list) else [])
                   if isinstance(item, dict) and item.get("id") == call.data["perk_id"]]
        if len(matches) != 1:
            raise ServiceValidationError("找不到唯一的赠送权益，请刷新后重试")
        index, item = matches[0]
        if is_terminal_status(legacy_status(item)):
            raise ServiceValidationError("该权益已取消或停止，请先在集成设置中恢复")
        today = today_local()
        follow = call.data.get(CONF_FOLLOW_MAIN_RENEWAL, True)
        purchase = safe_date(item.get("purchase_date"))
        if follow:
            if "start_date" in call.data or CONF_EXPIRATION_DATE in call.data:
                raise ServiceValidationError("跟随主服务时无需填写独立日期")
            start = safe_date(options.get("service_period_start"), safe_date(entry.data.get("purchase_date")))
            end = safe_date(options.get(CONF_EXPIRATION_DATE))
            if purchase and start:
                start = max(start, purchase)
        else:
            start = safe_date(call.data.get("start_date"))
            end = safe_date(call.data.get(CONF_EXPIRATION_DATE))
        if start is None or end is None or end <= start or end <= today:
            raise ServiceValidationError("请填写有效的权益账期，到期日须晚于起始日和今天；跟随模式请先续订主服务")
        if purchase and start < purchase:
            raise ServiceValidationError("权益账期不能早于首次生效日期")
        updated = renew_perk_record(item, start, end, follow_main=follow,
                                   changed_at=today, source="sync_main" if follow else "manual")
        if updated == item and not call.data.get("request_id"):
            return False
        accessories[index] = updated

    await _update_options(hass, entry, mutate)


class _RenewalPeriod(NamedTuple):
    paid_at: date
    period_start: date
    expiration: date
    months: int


def _renewal_period(entry, options, call, today: date) -> _RenewalPeriod:
    """Keep explicit payment dates and legacy extensions on the same calendar path."""
    paid_at = _paid_date(call, today)
    if paid_at < safe_date(entry.data.get("purchase_date"), paid_at):
        raise ServiceValidationError("付款日期不能早于服务起始日期")
    months = call.data.get("months") or configured_months(options) or 1
    months = max(1, int(months))
    start = paid_at
    end = safe_date(call.data.get(CONF_EXPIRATION_DATE))
    if end:
        if end <= start:
            raise ServiceValidationError("新的到期日必须晚于账期起始日期" if "paid_at" in call.data else "新的到期日必须晚于今天")
    else:
        if "paid_at" not in call.data:
            start = max(today, safe_date(options.get(CONF_EXPIRATION_DATE), today))
        try:
            end = add_months_to_date(start, months)
        except (ValueError, OverflowError) as err:
            raise ServiceValidationError("续订日期超出有效范围") from err
    return _RenewalPeriod(paid_at, start, end, months)


def _renewal_preview(entry, options, period: _RenewalPeriod) -> dict:
    previous = safe_date(options.get(CONF_EXPIRATION_DATE))
    old_start = safe_date(options.get("service_period_start"), safe_date(entry.data.get("purchase_date")))
    overlap = 0
    if previous:
        start = max(period.period_start, old_start or period.period_start)
        overlap = max(0, (min(previous, period.expiration) - start).days)
    payments = safe_record_list(options.get(CONF_SERVICE_PAYMENTS))
    # Detect a new payment even when it happens to leave the expiry unchanged.
    identity = [entry.entry_id, legacy_status(options), str(previous), str(old_start),
                len(payments), payments[-1].get("id") if payments else None,
                str(period.paid_at), str(period.period_start), str(period.expiration), period.months]
    return {
        "previous_expiration": str(previous) if previous else "",
        "period_start": str(period.period_start),
        "expiration_date": str(period.expiration),
        "overlap_days": overlap,
        "shortens": bool(previous and period.expiration < previous),
        "expected_renewal": hashlib.sha256(json.dumps(identity).encode()).hexdigest(),
    }


async def _handle_preview_renewal(hass: HomeAssistant, call: ServiceCall) -> dict:
    """Read one snapshot without registering a receipt, payment or reminder."""
    entry = await _resolve_target_entry(hass, call.data[ATTR_ENTITY_ID])
    if infer_kind(dict(entry.data)) != KIND_SERVICE:
        raise ServiceValidationError("只有虚拟服务记录可以预览续订")
    period = _renewal_period(entry, entry.options, call, today_local())
    return _renewal_preview(entry, entry.options, period)


async def _handle_renew_service(hass: HomeAssistant, call: ServiceCall) -> None:
    entry = await _resolve_target_entry(hass, call.data[ATTR_ENTITY_ID])
    if infer_kind(dict(entry.data)) != KIND_SERVICE:
        raise ServiceValidationError("只有虚拟服务记录可以续订")

    def mutate(options: dict) -> bool | None:
        if not _payment_request(options, call, SERVICE_RENEW):
            return False
        today = today_local()
        period = _renewal_period(entry, options, call, today)
        if "expected_renewal" in call.data:
            preview = _renewal_preview(entry, options, period)
            if preview["expected_renewal"] != call.data["expected_renewal"]:
                raise ServiceValidationError("账期或付款已变化，请重新预览后再确认")
            if preview["shortens"] and not call.data.get("confirm_shortening"):
                raise ServiceValidationError("新到期日早于原到期日，请先确认缩短有效期")
        paid_at, period_start, new_expiration, coverage_months = period
        period_days = (new_expiration - period_start).days
        monthly_price = _service_monthly_price(entry, options)
        if "cost" in call.data:
            price = float(_bill_money(call.data["cost"]))
        else:
            try:
                calculated = Decimal(str(monthly_price)) * coverage_months
                price = float(_bill_money(calculated.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)))
            except InvalidOperation as err:
                raise ServiceValidationError("请核对套餐月费或填写实付金额") from err
        if period_start > today:
            snapshots = history_for_append(options, "service_period_snapshots")
            old_start = safe_date(
                options.get("service_period_start"),
                safe_date(entry.data.get("purchase_date"), today),
            )
            old_end = safe_date(options.get(CONF_EXPIRATION_DATE))
            if old_end and not any(item.get("period_start") == str(old_start) for item in snapshots):
                snapshots.append(
                    {
                        "period_start": str(old_start),
                        "period_end": str(old_end),
                        "amount": safe_float(
                            options.get(CONF_CURRENT_PERIOD_COST),
                            safe_float(entry.data.get(CONF_TOTAL_PRICE)),
                        ),
                        "months_covered": _service_standard_months(options),
                    }
                )
                options["service_period_snapshots"] = snapshots
        _accumulate_service_cost(options, price)
        if safe_float(options.get(CONF_PLAN_MONTHLY_PRICE)) <= 0:
            options[CONF_PLAN_MONTHLY_PRICE] = monthly_price
        options[CONF_EXPIRATION_DATE] = str(new_expiration)
        options[CONF_CURRENT_PERIOD_COST] = price
        options[CONF_SERVICE_PERIOD_MONTHS] = coverage_months
        options["service_period_start"] = str(period_start)
        options["service_period_days"] = period_days
        payments = history_for_append(options, CONF_SERVICE_PAYMENTS)
        payments.append(
            {
                "id": f"payment_{uuid.uuid4().hex[:12]}",
                "payment_type": "renewal",
                "amount": price,
                "paid_at": str(paid_at),
                "period_start": str(period_start),
                "period_end": str(new_expiration),
                "months_covered": coverage_months,
                "description": "续订服务",
            }
        )
        options[CONF_SERVICE_PAYMENTS] = payments
        options.update(normalize_status_record(options, STATUS_ACTIVE, changed_at=today))
        _renew_following_perks(options, period_start, new_expiration, today, "main_renewal")

    await _update_options(hass, entry, mutate)


async def _handle_service_charge(hass: HomeAssistant, call: ServiceCall) -> None:
    """Record a paid upgrade or extra quota without changing the expiry date."""
    entry = await _resolve_target_entry(hass, call.data[ATTR_ENTITY_ID])
    if infer_kind(dict(entry.data)) != KIND_SERVICE:
        raise ServiceValidationError("只有虚拟服务记录可以记录订阅附加支出")

    charge_type = call.data["charge_type"]
    if charge_type not in ("upgrade", "extra_quota", "other"):
        raise ServiceValidationError("不支持的订阅附加支出类型")
    cost = float(_bill_money(call.data["cost"]))
    description = str(call.data.get("description", "")).strip()
    new_monthly_price = call.data.get("new_monthly_price")
    if charge_type != "upgrade" and new_monthly_price is not None:
        raise ServiceValidationError("只有升级订阅可以填写升级后的套餐月费")

    def mutate(options: dict) -> None:
        if not _payment_request(options, call, SERVICE_RECORD_CHARGE):
            return False
        today = today_local()
        # Revalidate inside the lock, after any concurrent lifecycle update.
        expiration = safe_date(options.get(CONF_EXPIRATION_DATE))
        if legacy_status(options) == STATUS_CANCELED:
            raise ServiceValidationError("服务已取消，请先续订后再记录附加支出")
        if expiration and expiration < today:
            raise ServiceValidationError("服务已到期，请先续订后再记录附加支出")
        paid_at = _paid_date(call, today)
        if paid_at < safe_date(entry.data.get("purchase_date"), paid_at):
            raise ServiceValidationError("付款日期不能早于服务起始日期")
        period_start = paid_at.replace(day=1)
        month_end = add_months_to_date(period_start, 1) - timedelta(days=1)
        expiration = safe_date(options.get(CONF_EXPIRATION_DATE))
        period_end = (
            min(expiration, month_end)
            if expiration and expiration >= period_start
            else month_end
        )
        charges = history_for_append(options, CONF_SERVICE_CHARGES)
        charges.append(
            {
                "id": f"charge_{uuid.uuid4().hex[:12]}",
                "charge_type": charge_type,
                "cost": cost,
                "description": description,
                "paid_at": str(paid_at),
                "period_start": str(period_start),
                "period_end": str(period_end),
            }
        )
        if charge_type == "upgrade" and new_monthly_price is not None:
            options[CONF_PLAN_MONTHLY_PRICE] = float(_bill_money(new_monthly_price))
            charges[-1]["new_monthly_price"] = options[CONF_PLAN_MONTHLY_PRICE]
        options[CONF_SERVICE_CHARGES] = charges
        _accumulate_service_cost(options, cost)

    await _update_options(hass, entry, mutate)


async def _handle_preview_reversal(hass: HomeAssistant, call: ServiceCall) -> dict:
    """Calculate the effect without creating a request receipt or touching a record."""
    entry = await _resolve_target_entry(hass, call.data[ATTR_ENTITY_ID])
    if infer_kind(dict(entry.data)) != KIND_SERVICE:
        raise ServiceValidationError("只有虚拟服务账单可以撤销调整")
    preview, _ = prepare_reversal(
        entry, deepcopy(dict(entry.options)), call.data["bill_id"], call.data["adjustment_id"], today_local()
    )
    return preview


async def _handle_reverse_adjustment(hass: HomeAssistant, call: ServiceCall) -> None:
    """Append one opposite entry using the same preconditions shown in the preview."""
    entry = await _resolve_target_entry(hass, call.data[ATTR_ENTITY_ID])
    if infer_kind(dict(entry.data)) != KIND_SERVICE:
        raise ServiceValidationError("只有虚拟服务账单可以撤销调整")

    def mutate(options):
        if not _payment_request(options, call, SERVICE_REVERSE_ADJUSTMENT):
            return False
        preview, reversal = prepare_reversal(
            entry, options, call.data["bill_id"], call.data["adjustment_id"], today_local()
        )
        if preview["expected_revision"] != call.data["expected_revision"]:
            raise ServiceValidationError("账单或账期已变化，请重新预览后再确认")
        reversal.update(id=f"adjust_{uuid.uuid4().hex[:12]}", description=call.data["description"])
        options["service_adjustments"].append(reversal)

    await _update_options(hass, entry, mutate)


async def _handle_adjust_bill(hass: HomeAssistant, call: ServiceCall) -> None:
    """Append a linked amount/date revision and replace superseded coverage."""
    entry = await _resolve_target_entry(hass, call.data[ATTR_ENTITY_ID])
    if infer_kind(dict(entry.data)) != KIND_SERVICE:
        raise ServiceValidationError("只有虚拟服务账单可以退款或更正")

    def mutate(options):
        if not _payment_request(options, call, SERVICE_ADJUST_BILL):
            return False
        bill_id = call.data["bill_id"]
        bill, amount_key = resolve_bill(options, bill_id)
        original = _bill_money(bill.get(amount_key), historical=True)
        today = today_local()
        paid_at = _paid_date(call, today)
        original_date = safe_date(bill.get("paid_at"))
        has_date_correction = call.data["operation"] == "correction" and "corrected_paid_at" in call.data
        if not has_date_correction and (original_date is None or paid_at < original_date):
            raise ServiceValidationError("调整日期不能早于原付款日期；缺失付款日期需先核对")
        description = str(call.data.get("description", "")).strip()
        if not description:
            raise ServiceValidationError("请填写退款或更正原因")
        adjustments, active = checked_adjustments(options)
        related = [item for item in active if item.get("bill_id") == bill_id]
        corrections = sum((signed_amount(item)
                           for item in related if item.get("operation") == "correction"), Decimal(0))
        refunds = sum((-signed_amount(item) for item in related if item.get("operation") == "refund"), Decimal(0))
        if any((day := safe_date(item.get("paid_at"))) is None or paid_at < day
               for item in adjustments if item.get("bill_id") == bill_id):
            raise ServiceValidationError("调整日期不能早于该账单已有调整日期")
        requested = _bill_money(call.data["cost"])
        operation = call.data["operation"]
        # Old versions accepted sub-cent charges. A first correction must explicitly
        # quote the original value. Never silently round it or overwrite the source.
        legacy = original.normalize().as_tuple().exponent < -2 and not any(
            "legacy_original" in row for row in related
        )
        if legacy:
            if operation != "correction" or "confirmed_original_amount" not in call.data:
                raise ServiceValidationError("原付款超过两位小数，请先核对原值并更正为整分金额")
            if _bill_money(call.data["confirmed_original_amount"], historical=True) != original or related:
                raise ServiceValidationError("原金额与确认信息不一致，请重新核对")
        elif "confirmed_original_amount" in call.data:
            raise ServiceValidationError("账单已变化，请重新核对原金额")
        date_correction = None
        corrected_date = safe_date(call.data.get("corrected_paid_at"))
        if "corrected_paid_at" in call.data:
            if operation != "correction":
                raise ServiceValidationError("只有更正账单可以修改实际付款日期")
            if corrected_date is None or corrected_date > today:
                raise ServiceValidationError("更正后的实际付款日期必须有效，且不能晚于今天")
            if corrected_date < safe_date(entry.data.get("purchase_date"), corrected_date):
                raise ServiceValidationError("实际付款日期不能早于服务起始日期")
            if corrected_date > paid_at:
                raise ServiceValidationError("更正记录日期不能早于实际付款日期")
            if corrected_date != original_date:
                if amount_key == "amount":
                    months = safe_int(bill.get("months_covered"))
                    if not 1 <= months <= 120:
                        raise ServiceValidationError("原账单缺少有效覆盖月数，不能推算更正后的到期日")
                    new_start = corrected_date
                    new_end = add_months_to_date(new_start, months)
                else:
                    new_start = corrected_date.replace(day=1)
                    new_end = add_months_to_date(new_start, 1) - timedelta(days=1)
                    expiration = safe_date(options.get(CONF_EXPIRATION_DATE))
                    if expiration and expiration >= corrected_date:
                        new_end = min(new_end, expiration)
                date_correction = {
                    "before": {key: bill.get(key) for key in ("paid_at", "period_start", "period_end")},
                    "after": {"paid_at": str(corrected_date), "period_start": str(new_start), "period_end": str(new_end)},
                }
        if operation == "refund":
            if requested <= 0 or requested > original + corrections - refunds:
                raise ServiceValidationError("退款金额必须大于零，且不能超过原账单剩余净额")
            delta = -requested
        elif operation == "correction":
            if refunds:
                raise ServiceValidationError("该账单已有退款，不能再更正原账单")
            delta = requested - original - corrections
            if delta == 0 and date_correction is None:
                raise ServiceValidationError("更正后金额和实际付款日期均未发生变化")
        else:
            raise ServiceValidationError("不支持的账单调整类型")
        check_total(entry.data, options, active, delta)
        revision = {"id": f"adjust_{uuid.uuid4().hex[:12]}", "bill_id": bill_id,
                    "operation": operation, "amount": float(delta), "paid_at": str(paid_at),
                    "description": description}
        if legacy:
            if Decimal(str(float(delta))) != delta:
                raise ServiceValidationError("原金额精度过高，无法无损记录更正差额")
            revision.update(legacy_original=str(original), corrected_amount=str(requested))
        if date_correction:
            revision["date_correction"] = date_correction
            payments = effective_service_records(options, CONF_SERVICE_PAYMENTS)
            owner = next((item for item in reversed(payments)
                          if item.get("period_start") == options.get("service_period_start")),
                         payments[-1] if payments else None)
            before = None
            if amount_key == "amount" and owner and owner.get("id") == bill_id:
                before = period_snapshot(options)
                options["service_period_start"] = str(new_start)
                options[CONF_EXPIRATION_DATE] = str(new_end)
                options["service_period_days"] = (new_end - new_start).days
                options[CONF_SERVICE_PERIOD_MONTHS] = months
                options[CONF_CURRENT_PERIOD_COST] = float(requested)
                options.pop("expiry_reminder_sent", None)
                _renew_following_perks(options, new_start, new_end, today, "main_date_correction")
            save_period_change(options, revision["id"], before)
        adjustments.append(revision)
        options["service_adjustments"] = adjustments

    await _update_options(hass, entry, mutate)


async def _handle_maintenance(hass: HomeAssistant, call: ServiceCall) -> None:
    """Write a repair or warranty on the chosen asset, never on a child entity by mistake."""
    entity_id = call.data[ATTR_ENTITY_ID]
    entry = await _resolve_target_entry(hass, entity_id)
    main_id = er.async_get(hass).async_get_entity_id("sensor", DOMAIN, f"companion_{entry.entry_id}")
    if entity_id != main_id:
        raise ServiceValidationError("请选择主体陪伴传感器，配件请另填配件 ID")

    def mutate(options):
        if not _payment_request(options, call, call.service):
            return False
        apply_maintenance(entry.data, options, call.service, call.data, today_local())

    await _update_options(hass, entry, mutate)


async def _handle_replace_consumable(hass: HomeAssistant, call: ServiceCall) -> None:
    entry = await _resolve_target_entry(hass, call.data[ATTR_ENTITY_ID])
    cons_id = call.data["cons_id"]

    def mutate(options: dict) -> bool:
        # A successful retry necessarily refers to an older revision. Check its
        # receipt first. A rejected mutation discards the entire options copy.
        if not _payment_request(options, call, SERVICE_REPLACE):
            return False
        matches = [
            item for item in safe_record_list(options.get(CONF_CONSUMABLES_LIST))
            if item.get("id") == cons_id
        ]
        if len(matches) != 1:
            raise ServiceValidationError(f"找不到唯一的耗材：{cons_id}")
        target = matches[0]
        expected = call.data.get("expected_revision")
        if expected is not None and expected != target.get("replacement_revision", "0"):
            raise ServiceValidationError("该耗材已有新的换新记录，请先核对日期和累计费用")
        cost = _bill_money(call.data["cost"]) if "cost" in call.data else target.get("price", 0)
        request_id = call.data.get("request_id", "")
        try:
            record_replacement(target, cost, today_local(), request_id)
            mark_manual_replacement(target)
        except ValueError as err:
            raise ServiceValidationError(str(err)) from err
        if request_id:
            options["payment_requests"][-1]["result"] = {
                "cost": float(cost), "last_replace": target["last_replace"],
                "accumulated_cost": target["accumulated_cost"],
                "replacement_revision": target["replacement_revision"],
            }
        return True

    await _update_options(hass, entry, mutate)


async def _handle_set_lifecycle(hass: HomeAssistant, call: ServiceCall) -> None:
    entry = await _resolve_target_entry(hass, call.data[ATTR_ENTITY_ID])
    status = call.data[CONF_STATUS]
    kind = infer_kind(dict(entry.data))
    if status not in allowed_statuses(kind):
        raise ServiceValidationError(f"{status_label(status)} 不适用于当前记录类型")
    recovery = float(_bill_money(call.data.get(CONF_RECOVERY_AMOUNT, 0)))

    def mutate(options: dict) -> None:
        latest = hass.config_entries.async_get_entry(entry.entry_id)
        options.update(
            record_lifecycle_change(
                hass, latest, options, status,
                changed_at=today_local(),
                recovery_amount=recovery,
            )
        )
        # update() alone would retain the old terminal freeze date on restore.
        if not options.get("is_retired"):
            options.pop("retirement_date", None)

    await _update_options(hass, entry, mutate)


async def _handle_update_item_image(hass: HomeAssistant, call: ServiceCall) -> None:
    entry = await _resolve_target_entry(hass, call.data[ATTR_ENTITY_ID])
    item_id = call.data["item_id"]
    image_url = call.data["image_url"].strip()
    image_url = private_url(image_url)
    if not private_name(image_url) and not image_url.startswith(("/local/", "http://", "https://")):
        raise ServiceValidationError("图片地址必须是 /local/、http:// 或 https://")

    def mutate(options: dict) -> None:
        matches = []
        for list_key in (CONF_CONSUMABLES_LIST, CONF_ACCESSORIES_LIST):
            items = deepcopy(options.get(list_key, []))
            for item in items if isinstance(items, list) else []:
                if isinstance(item, dict) and item.get("id") == item_id:
                    matches.append((list_key, items, item))
        if len(matches) != 1:
            raise ServiceValidationError(f"找不到唯一的耗材、配件或权益：{item_id}")
        list_key, items, item = matches[0]
        item["image"] = image_url
        options[list_key] = items

    async with image_lock(hass):
        await _update_options(hass, entry, mutate)


async def _handle_legacy_quick_action(hass: HomeAssistant, call: ServiceCall) -> None:
    """Translate V153 quick_action calls without leaking unrelated fields."""
    action = call.data["action"]
    entity_id = call.data[ATTR_ENTITY_ID]

    if action == "renew_service":
        payload: dict[str, object] = {ATTR_ENTITY_ID: entity_id}
        if "cost" in call.data:
            payload["cost"] = call.data["cost"]
        service = SERVICE_RENEW
    elif action == "replace_consumable":
        payload = {ATTR_ENTITY_ID: entity_id, "cons_id": call.data.get("cons_id", "")}
        for key in ("cost", "request_id", "expected_revision"):
            if key in call.data:
                payload[key] = call.data[key]
        service = SERVICE_REPLACE
    elif action == "update_image":
        payload = {
            ATTR_ENTITY_ID: entity_id,
            "item_id": call.data.get("cons_id", ""),
            "image_url": call.data.get("image_url", ""),
        }
        service = SERVICE_UPDATE_IMAGE
    elif action == "set_lifecycle":
        payload = {
            ATTR_ENTITY_ID: entity_id,
            CONF_STATUS: call.data.get(CONF_STATUS, STATUS_ACTIVE),
        }
        if CONF_RECOVERY_AMOUNT in call.data:
            payload[CONF_RECOVERY_AMOUNT] = call.data[CONF_RECOVERY_AMOUNT]
        service = SERVICE_SET_LIFECYCLE
    else:
        raise ServiceValidationError(f"不支持的旧版 quick_action：{action}")

    await hass.services.async_call(DOMAIN, service, payload, blocking=True)


class DeviceCompanionUploadView(HomeAssistantView):
    """Authenticated image upload endpoint."""

    url = "/api/device_companion/upload"
    name = "api:device_companion:upload"
    requires_auth = True

    def __init__(self, hass: HomeAssistant, upload_dir: Path) -> None:
        self._hass = hass
        self._upload_dir = upload_dir

    async def post(self, request: web.Request) -> web.Response:
        """Validate and store one supported image."""
        try:
            data = await read_upload(request, legacy=True)
            async with image_processing(self._hass):
                prepared = await self._hass.async_add_executor_job(prepare_image, data["file"])
                async with image_lock(self._hass):
                    result = await self._hass.async_add_executor_job(write_image, self._upload_dir, prepared)
            return web.json_response(
                {
                    "success": True,
                    **result,
                    "version": INTEGRATION_VERSION,
                }
            )
        except ImageError as err:
            return web.json_response({"error": err.code}, status=err.status)
        except (ValueError, AssertionError):
            return web.json_response({"error": "invalid_request"}, status=400)
        except Exception:  # noqa: BLE001 - HTTP boundary must not expose internals.
            _LOGGER.exception("Unable to upload HomeAsset Companion image")
            return web.json_response({"error": "upload_failed"}, status=500)


def _detect_image_extension(payload: bytes) -> str | None:
    """Return an extension from trusted file signatures."""
    if payload.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if payload.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if len(payload) >= 12 and payload[:4] == b"RIFF" and payload[8:12] == b"WEBP":
        return ".webp"
    return None
