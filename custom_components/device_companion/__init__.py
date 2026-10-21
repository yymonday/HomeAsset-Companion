"""The HomeAsset Companion integration."""

from __future__ import annotations

import asyncio
from copy import deepcopy
from datetime import timedelta
from decimal import Decimal, InvalidOperation
import logging
import math
from pathlib import Path
import uuid

from aiohttp import web
import voluptuous as vol

from homeassistant.components import persistent_notification
from homeassistant.components.http import HomeAssistantView, StaticPathConfig
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_ENTITY_ID, Platform
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_registry as er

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
    CONF_SUB_PERIOD,
    CONF_TOTAL_PRICE,
    DATA_LOCKS,
    DOMAIN,
    INTEGRATION_VERSION,
    KIND_SERVICE,
    STATUS_ACTIVE,
    STATUS_CANCELED,
    STATUS_LABELS,
    SUB_PERIOD_MONTHS,
)
from .helpers import (
    add_months_to_date,
    effective_service_records,
    infer_kind,
    is_terminal_status,
    legacy_status,
    normalize_status_record,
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
    ImageManageView,
    MAX_UPLOAD_BYTES,
    image_lock,
    image_processing,
    prepare_image,
    read_upload,
    write_image,
)
from .lifecycle import record_lifecycle_change

_LOGGER = logging.getLogger(__name__)
PLATFORMS: list[Platform] = [Platform.SENSOR, Platform.CALENDAR]
FRONTEND_DIR = Path(__file__).parent / "frontend"
ALLOWED_STATUS_VALUES = list(STATUS_LABELS)

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

SERVICE_RENEW = "renew_service"
SERVICE_RENEW_PERK = "renew_service_perk"
SERVICE_RECORD_CHARGE = "record_service_charge"
SERVICE_ADJUST_BILL = "adjust_service_bill"
SERVICE_REPLACE = "replace_consumable"
SERVICE_SET_LIFECYCLE = "set_lifecycle"
SERVICE_UPDATE_IMAGE = "update_item_image"
SERVICE_QUICK_ACTION = "quick_action"  # Backward compatibility for V153 cards.

TARGET_SCHEMA = vol.Schema({vol.Required(ATTR_ENTITY_ID): cv.entity_id})


def _finite_amount(value) -> float:
    """Validate finite nonnegative service amounts before any write."""
    try:
        value = float(value)
    except (ValueError, TypeError, OverflowError) as err:
        raise vol.Invalid("金额必须是有限的非负数") from err
    if not math.isfinite(value) or value < 0:
        raise vol.Invalid("金额必须是有限的非负数")
    return value


PAYMENT_FIELDS = {
    vol.Optional("request_id"): vol.All(cv.string, vol.Length(min=1, max=100)),
    vol.Optional("paid_at"): cv.date,
}
RENEW_SCHEMA = TARGET_SCHEMA.extend(
    {
        **PAYMENT_FIELDS,
        vol.Optional("cost"): _finite_amount,
        vol.Optional("months"): vol.All(vol.Coerce(int), vol.Range(min=1, max=120)),
        vol.Optional(CONF_EXPIRATION_DATE): cv.date,
    }
)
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
    vol.Required("description"): vol.All(cv.string, vol.Length(min=1, max=200)),
})
REPLACE_SCHEMA = TARGET_SCHEMA.extend(
    {
        vol.Required("cons_id"): cv.string,
        vol.Optional("cost"): _finite_amount,
    }
)
LIFECYCLE_SCHEMA = TARGET_SCHEMA.extend(
    {
        vol.Required(CONF_STATUS): vol.In(ALLOWED_STATUS_VALUES),
        vol.Optional(CONF_RECOVERY_AMOUNT): vol.All(vol.Coerce(float), vol.Range(min=0)),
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
        vol.Optional("cons_id"): cv.string,
        vol.Optional("cost"): vol.All(vol.Coerce(float), vol.Range(min=0)),
        vol.Optional("image_url"): cv.string,
        vol.Optional("status"): cv.string,
        vol.Optional(CONF_RECOVERY_AMOUNT, default=0.0): vol.Coerce(float),
    }
)


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    """Set up shared HTTP routes, frontend assets, and service actions."""
    hass.data.setdefault(DOMAIN, {})
    hass.data[DOMAIN].setdefault(DATA_LOCKS, {})

    upload_dir = Path(hass.config.path("www", DOMAIN))
    await hass.async_add_executor_job(upload_dir.mkdir, 0o777, True, True)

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
    hass.http.register_view(ImageManageView(manager))
    hass.http.register_view(ImageCleanupView(manager))
    _register_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up HomeAsset Companion from a config entry."""
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    from .reminders import async_setup_reminders

    async_setup_reminders(hass, entry)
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
        months = {"1个月": 1, "3个月": 3, "半年": 6, "1年": 12}.get(options.get(CONF_SUB_PERIOD))
        if expiration:
            period_start = add_months_to_date(expiration, -months) if months else safe_date(data.get("purchase_date"), expiration)
            options.setdefault("service_period_start", str(period_start))
            options.setdefault("service_period_days", max(1, (expiration - period_start).days))
    if data[CONF_KIND] == KIND_SERVICE:
        options.setdefault(
            CONF_CURRENT_PERIOD_COST,
            max(0.0, safe_float(data.get(CONF_TOTAL_PRICE))),
        )
        if not isinstance(options.get(CONF_SERVICE_CHARGES), list):
            options[CONF_SERVICE_CHARGES] = []
        if not isinstance(options.get(CONF_SERVICE_PAYMENTS), list):
            options[CONF_SERVICE_PAYMENTS] = []
        period_months = max(
            1,
            safe_int(
                options.get(CONF_SERVICE_PERIOD_MONTHS),
                SUB_PERIOD_MONTHS.get(options.get(CONF_SUB_PERIOD), 1),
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

    migrated_consumables: list[dict] = []
    for consumable in safe_record_list(options.get(CONF_CONSUMABLES_LIST)):
        item = deepcopy(consumable)
        item.setdefault(CONF_AUTO_RECORD_REPLACEMENT, False)
        item.setdefault("last_detected_reset", "")
        migrated_consumables.append(item)
    options[CONF_CONSUMABLES_LIST] = migrated_consumables

    migrated_accessories: list[dict] = []
    for accessory in safe_record_list(options.get(CONF_ACCESSORIES_LIST)):
        item = deepcopy(accessory)
        item_status = legacy_status(item)
        migrated_accessories.append(
            normalize_status_record(
                item,
                item_status,
                changed_at=safe_date(
                    item.get(CONF_STATUS_CHANGED_AT) or item.get("retirement_date")
                ),
                recovery_amount=safe_float(item.get(CONF_RECOVERY_AMOUNT)),
            )
        )
    options[CONF_ACCESSORIES_LIST] = migrated_accessories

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

    async def handle_renew(call: ServiceCall) -> None:
        await _handle_renew_service(hass, call)

    async def handle_charge(call: ServiceCall) -> None:
        await _handle_service_charge(hass, call)

    async def handle_perk(call: ServiceCall) -> None:
        await _handle_renew_perk(hass, call)

    async def handle_adjust(call: ServiceCall) -> None:
        await _handle_adjust_bill(hass, call)

    async def handle_replace(call: ServiceCall) -> None:
        await _handle_replace_consumable(hass, call)

    async def handle_lifecycle(call: ServiceCall) -> None:
        await _handle_set_lifecycle(hass, call)

    async def handle_image(call: ServiceCall) -> None:
        await _handle_update_item_image(hass, call)

    async def handle_legacy(call: ServiceCall) -> None:
        await _handle_legacy_quick_action(hass, call)

    hass.services.async_register(DOMAIN, SERVICE_RENEW, handle_renew, schema=RENEW_SCHEMA)
    hass.services.async_register(DOMAIN, SERVICE_RENEW_PERK, handle_perk, schema=RENEW_PERK_SCHEMA)
    hass.services.async_register(
        DOMAIN, SERVICE_RECORD_CHARGE, handle_charge, schema=SERVICE_CHARGE_SCHEMA
    )
    hass.services.async_register(DOMAIN, SERVICE_ADJUST_BILL, handle_adjust, schema=ADJUST_BILL_SCHEMA)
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
            SUB_PERIOD_MONTHS.get(options.get(CONF_SUB_PERIOD), 1),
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


def _payment_request(options: dict, call: ServiceCall, action: str) -> bool:
    """Persist retry receipts, rejecting reuse with different payloads."""
    request_id = call.data.get("request_id")
    if not request_id:
        return True
    payload = {key: str(value) for key, value in call.data.items() if key != "request_id"}
    receipts = safe_record_list(options.get("payment_requests"))
    for receipt in receipts:
        if receipt.get("id") == request_id:
            if receipt.get("action") != action or receipt.get("payload") != payload:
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


async def _handle_renew_service(hass: HomeAssistant, call: ServiceCall) -> None:
    entry = await _resolve_target_entry(hass, call.data[ATTR_ENTITY_ID])
    if infer_kind(dict(entry.data)) != KIND_SERVICE:
        raise ServiceValidationError("只有虚拟服务记录可以续订")

    def mutate(options: dict) -> None:
        if not _payment_request(options, call, SERVICE_RENEW):
            return False
        today = today_local()
        paid_at = _paid_date(call, today)
        if paid_at < safe_date(entry.data.get("purchase_date"), paid_at):
            raise ServiceValidationError("付款日期不能早于服务起始日期")
        explicit_expiration = safe_date(call.data.get(CONF_EXPIRATION_DATE))
        date_anchor = paid_at if "paid_at" in call.data else today
        if explicit_expiration and explicit_expiration <= date_anchor:
            raise ServiceValidationError("新的到期日必须晚于账期起始日期" if "paid_at" in call.data else "新的到期日必须晚于今天")

        requested_months = call.data.get("months")
        if requested_months is None:
            requested_months = SUB_PERIOD_MONTHS.get(
                options.get(CONF_SUB_PERIOD, "1个月"), 1
            )
        coverage_months = max(1, int(requested_months))
        period_start = date_anchor
        if explicit_expiration:
            new_expiration = explicit_expiration
            period_days = max(1, (new_expiration - period_start).days)
            # The date does not prove how many months the payment purchased.
        else:
            current_expiration = safe_date(options.get(CONF_EXPIRATION_DATE), today)
            # Explicit actual-payment dates start that paid period. Keep the
            # extension behavior for legacy calls that omit the date entirely.
            base_date = paid_at if "paid_at" in call.data else (
                current_expiration if current_expiration and current_expiration > today else today
            )
            period_start = base_date
            new_expiration = add_months_to_date(base_date, coverage_months)
            period_days = max(1, (new_expiration - period_start).days)

        monthly_price = _service_monthly_price(entry, options)
        price = max(
            0.0,
            safe_float(
                call.data.get("cost"), monthly_price * coverage_months
            ),
        )
        if period_start > today:
            snapshots = safe_record_list(options.get("service_period_snapshots"))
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
        options["accumulated_cost"] = safe_float(options.get("accumulated_cost")) + price
        if safe_float(options.get(CONF_PLAN_MONTHLY_PRICE)) <= 0:
            options[CONF_PLAN_MONTHLY_PRICE] = monthly_price
        options[CONF_EXPIRATION_DATE] = str(new_expiration)
        options[CONF_CURRENT_PERIOD_COST] = price
        options[CONF_SERVICE_PERIOD_MONTHS] = coverage_months
        options["service_period_start"] = str(period_start)
        options["service_period_days"] = period_days
        payments = safe_record_list(options.get(CONF_SERVICE_PAYMENTS))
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
    cost = max(0.0, safe_float(call.data.get("cost")))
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
        charges = safe_record_list(options.get(CONF_SERVICE_CHARGES))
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
            options[CONF_PLAN_MONTHLY_PRICE] = max(
                0.0, safe_float(new_monthly_price)
            )
            charges[-1]["new_monthly_price"] = options[CONF_PLAN_MONTHLY_PRICE]
        options[CONF_SERVICE_CHARGES] = charges
        options["accumulated_cost"] = safe_float(options.get("accumulated_cost")) + cost

    await _update_options(hass, entry, mutate)


def _bill_money(value) -> Decimal:
    """Reject corrupt and sub-cent amounts instead of silently rounding bills."""
    try:
        if isinstance(value, bool):
            raise ValueError
        amount = Decimal(str(value))
        if not amount.is_finite() or amount < 0 or amount != amount.quantize(Decimal("0.01")):
            raise ValueError
        return amount
    except (InvalidOperation, ValueError, TypeError) as err:
        raise ServiceValidationError("账单金额必须是非负数，最多两位小数") from err


async def _handle_adjust_bill(hass: HomeAssistant, call: ServiceCall) -> None:
    """Append a linked amount/date revision and replace superseded coverage."""
    entry = await _resolve_target_entry(hass, call.data[ATTR_ENTITY_ID])
    if infer_kind(dict(entry.data)) != KIND_SERVICE:
        raise ServiceValidationError("只有虚拟服务账单可以退款或更正")

    def mutate(options):
        if not _payment_request(options, call, SERVICE_ADJUST_BILL):
            return False
        bill_id = call.data["bill_id"]
        matches = [(bill, key) for field, key in ((CONF_SERVICE_PAYMENTS, "amount"), (CONF_SERVICE_CHARGES, "cost"))
                   for bill in effective_service_records(options, field) if bill.get("id") == bill_id]
        if len(matches) != 1:
            raise ServiceValidationError("找不到唯一原账单；旧未追踪费用不能直接调整")
        bill, amount_key = matches[0]
        original = _bill_money(bill.get(amount_key))
        today = today_local()
        paid_at = _paid_date(call, today)
        original_date = safe_date(bill.get("paid_at"))
        has_date_correction = call.data["operation"] == "correction" and "corrected_paid_at" in call.data
        if not has_date_correction and (original_date is None or paid_at < original_date):
            raise ServiceValidationError("调整日期不能早于原付款日期；缺失付款日期需先核对")
        description = str(call.data.get("description", "")).strip()
        if not description:
            raise ServiceValidationError("请填写退款或更正原因")
        adjustments = safe_record_list(options.get("service_adjustments"))
        related = [item for item in adjustments if item.get("bill_id") == bill_id]
        def signed_amount(item):
            try:
                amount = Decimal(str(item.get("amount")))
                _bill_money(abs(amount))
                return amount
            except InvalidOperation as err:
                raise ServiceValidationError("调整流水金额损坏，请先核对") from err

        corrections = sum((signed_amount(item)
                           for item in related if item.get("operation") == "correction"), Decimal(0))
        refunds = sum((-signed_amount(item) for item in related if item.get("operation") == "refund"), Decimal(0))
        if any((day := safe_date(item.get("paid_at"))) is None or paid_at < day for item in related):
            raise ServiceValidationError("调整日期不能早于该账单已有调整日期")
        requested = _bill_money(call.data["cost"])
        operation = call.data["operation"]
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
        total_delta = sum((signed_amount(item) for item in adjustments), Decimal(0)) + delta
        gross = Decimal(str(safe_float(entry.data.get(CONF_TOTAL_PRICE)))) + Decimal(str(safe_float(options.get("accumulated_cost"))))
        if gross + total_delta < 0:
            raise ServiceValidationError("调整将使累计净投入为负，请先核对原始账单")
        revision = {"id": f"adjust_{uuid.uuid4().hex[:12]}", "bill_id": bill_id,
                    "operation": operation, "amount": float(delta), "paid_at": str(paid_at),
                    "description": description}
        if date_correction:
            revision["date_correction"] = date_correction
            payments = effective_service_records(options, CONF_SERVICE_PAYMENTS)
            owner = next((item for item in reversed(payments)
                          if item.get("period_start") == options.get("service_period_start")),
                         payments[-1] if payments else None)
            if amount_key == "amount" and owner and owner.get("id") == bill_id:
                options["service_period_start"] = str(new_start)
                options[CONF_EXPIRATION_DATE] = str(new_end)
                options["service_period_days"] = (new_end - new_start).days
                options[CONF_SERVICE_PERIOD_MONTHS] = months
                options[CONF_CURRENT_PERIOD_COST] = float(requested)
                options.pop("expiry_reminder_sent", None)
                _renew_following_perks(options, new_start, new_end, today, "main_date_correction")
        adjustments.append(revision)
        options["service_adjustments"] = adjustments

    await _update_options(hass, entry, mutate)


async def _handle_replace_consumable(hass: HomeAssistant, call: ServiceCall) -> None:
    entry = await _resolve_target_entry(hass, call.data[ATTR_ENTITY_ID])
    cons_id = call.data["cons_id"]
    requested_cost = max(0.0, safe_float(call.data.get("cost")))

    def mutate(options: dict) -> None:
        consumables = deepcopy(options.get(CONF_CONSUMABLES_LIST, []))
        target = next((item for item in consumables if item.get("id") == cons_id), None)
        if target is None:
            raise ServiceValidationError(f"找不到耗材：{cons_id}")
        cost = requested_cost if "cost" in call.data else safe_float(target.get("price"))
        target["accumulated_cost"] = safe_float(target.get("accumulated_cost")) + cost
        target["last_replace"] = str(today_local())
        target["last_detected_reset"] = str(today_local())
        options[CONF_CONSUMABLES_LIST] = consumables

    await _update_options(hass, entry, mutate)


async def _handle_set_lifecycle(hass: HomeAssistant, call: ServiceCall) -> None:
    entry = await _resolve_target_entry(hass, call.data[ATTR_ENTITY_ID])
    status = call.data[CONF_STATUS]
    kind = infer_kind(dict(entry.data))
    if status not in allowed_statuses(kind):
        raise ServiceValidationError(f"{status_label(status)} 不适用于当前记录类型")
    recovery = max(0.0, safe_float(call.data.get(CONF_RECOVERY_AMOUNT)))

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
    if not image_url.startswith(("/local/", "http://", "https://")):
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
        if "cost" in call.data:
            payload["cost"] = call.data["cost"]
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
