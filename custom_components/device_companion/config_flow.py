"""Config flow for HomeAsset Companion."""

from __future__ import annotations

import asyncio
from collections import Counter
from contextlib import AsyncExitStack
from copy import deepcopy
from datetime import date
import math
from typing import Any
import uuid

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.config_entries import ConfigEntry, ConfigFlowResult
from homeassistant.core import callback
from homeassistant.data_entry_flow import section
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import selector

from .const import (
    ASSET_CATEGORIES,
    CONF_ACCESSORIES_LIST,
    CONF_AUTO_RECORD_REPLACEMENT,
    CONF_CATEGORY,
    CONF_CONSUMABLE_NAME,
    CONF_CONSUMABLE_PRICE,
    CONF_CONSUMABLES_LIST,
    CONF_CURRENT_PERIOD_COST,
    CONF_DEVICE_IMAGE,
    CONF_DEVICE_NAME,
    CONF_EARLY_PAYOFF,
    CONF_EARLY_PAYOFF_FEE,
    CONF_EXPIRATION_DATE,
    CONF_FOLLOW_MAIN_RENEWAL,
    CONF_INSTALLMENT_INTEREST,
    CONF_INSTALLMENT_MONTHS,
    CONF_IS_EVENT,
    CONF_IS_INSTALLMENT,
    CONF_KIND,
    CONF_LINKED_ENTITY,
    CONF_LINKED_PRICE_ENTITY,
    CONF_LOCATION,
    CONF_PLAN_MONTHLY_PRICE,
    CONF_PURCHASE_DATE,
    CONF_RECOVERY_AMOUNT,
    CONF_SCHEMA_VERSION,
    CONF_SERVICE_CHARGES,
    CONF_SERVICE_PAYMENTS,
    CONF_SERVICE_PERIOD_MONTHS,
    CONF_STATUS,
    CONF_STATUS_CHANGED_AT,
    CONF_STORY,
    CONF_SUB_PERIOD,
    CONF_SYNC_TO_CALENDAR,
    CONF_TOTAL_PRICE,
    DATA_LOCKS,
    DOMAIN,
    KIND_ASSET,
    KIND_EVENT,
    KIND_MEMORIAL,
    KIND_SERVICE,
    STATUS_ACTIVE,
    STATUS_IDLE,
    STATUS_SOLD,
    SUB_PERIOD_MONTHS,
    TRACKING_MODE_MANUAL,
    TRACKING_MODE_SMART,
)
from .consumables import PENDING_SOURCE, is_smart, linked_source, reminder_preferences, set_reminder
from .helpers import (
    add_months_to_date,
    allowed_statuses,
    configured_months,
    infer_kind,
    legacy_status,
    money_amount,
    normalize_status_record,
    safe_date,
    safe_float,
    safe_record_list,
    status_label,
    status_selector_options,
    today_local,
    unique_children,
)
from .images import image_lock, private_url
from .lifecycle import record_lifecycle_change
from .maintenance import apply_maintenance, preserve_removed_repairs, warranty_state

CATEGORY_OPTIONS = [*ASSET_CATEGORIES, "虚拟服务", "纪念珍藏", "纪念事件"]
TRACKING_OPTIONS = [
    {"value": TRACKING_MODE_MANUAL, "label": "手动周期"},
    {"value": TRACKING_MODE_SMART, "label": "关联实体"},
]
SUB_PERIODS = ["1个月", "3个月", "半年", "1年", "自定义"]


class _FiniteNumberSelector(selector.NumberSelector):
    """Retain the native number widget while rejecting non-finite and fractional counts."""

    def __init__(self, config, previous=None):
        super().__init__(config)
        self._previous = previous

    def __call__(self, value):
        if isinstance(value, bool):
            raise vol.Invalid("请填写有效数字")
        number = super().__call__(value)
        if not math.isfinite(number):
            raise vol.Invalid("数字必须是有限值")
        if self.config.get("step") == 1 and number != int(number):
            raise vol.Invalid("请填写整数")
        # Preserve unchanged historical prices with extra precision on unrelated edits.
        if self.config.get("step") == 0.01 and str(value) != str(self._previous):
            try:
                money_amount(value)
            except ValueError as err:
                raise vol.Invalid(str(err)) from err
        return number


def _number(*, minimum=0, maximum=None, step=0.01, previous=None):
    """Use a numeric box, never HA's inferred slider for a financial value."""
    config = {"min": minimum, "step": step, "mode": selector.NumberSelectorMode.BOX}
    if maximum is not None:
        config["max"] = maximum
    return _FiniteNumberSelector(config, previous)


def _with_appearance(user_input):
    """Flatten UI-only sections; section names never enter Config Entry storage."""
    values = dict(user_input)
    appearance = values.pop("appearance", {})
    if isinstance(appearance, dict):
        values.update({key: value for key, value in appearance.items() if key in ("image", CONF_DEVICE_IMAGE, "show_on_card")})
    for key in ("image", CONF_DEVICE_IMAGE):
        if key in values:
            values[key] = private_url(values[key])
    return values


def _appearance(current, *, image_key="image", child=False):
    image_field = vol.Optional(image_key, default=current[image_key]) if image_key in current else vol.Optional(image_key)
    fields = {image_field: selector.TextSelector()}
    if child:
        fields[vol.Required("show_on_card", default=current.get("show_on_card", True))] = selector.BooleanSelector()
    return section(vol.Schema(fields), {"collapsed": True})


def _appearance_defaults(current, *, image_key="image", child=False):
    """HA uses an outer section default instead of its children's defaults."""
    values = {image_key: current[image_key]} if image_key in current else {}
    if child:
        values["show_on_card"] = current.get("show_on_card", True)
    return values


def _default_options() -> dict[str, Any]:
    options: dict[str, Any] = {
        CONF_SCHEMA_VERSION: 2,
        CONF_SYNC_TO_CALENDAR: True,
        CONF_CONSUMABLES_LIST: [],
        CONF_ACCESSORIES_LIST: [],
        CONF_SERVICE_PAYMENTS: [],
        CONF_SERVICE_CHARGES: [],
    }
    options.update(normalize_status_record({}, STATUS_ACTIVE))
    return options


def _new_consumable(user_input: dict[str, Any], *, prefix: str = "") -> dict[str, Any]:
    return {
        "id": f"cons_{uuid.uuid4().hex[:12]}",
        "name": user_input[f"{prefix}name"],
        "tracking_mode": user_input["tracking_mode"],
        CONF_LINKED_ENTITY: user_input.get(CONF_LINKED_ENTITY, ""),
        "price": max(0.0, safe_float(user_input[f"{prefix}price"])),
        "cycle": max(0, int(safe_float(user_input.get(f"{prefix}cycle", 0)))),
        "image": user_input.get(f"{prefix}image", ""),
        "last_replace": str(user_input.get(f"{prefix}start_date", today_local())),
        "accumulated_cost": max(0.0, safe_float(user_input[f"{prefix}price"])),
        CONF_AUTO_RECORD_REPLACEMENT: user_input.get(
            CONF_AUTO_RECORD_REPLACEMENT, False
        ),
        "last_detected_reset": "",
    }


def _validate_consumable_input(
    user_input: dict[str, Any], *, prefix: str = ""
) -> dict[str, str]:
    errors: dict[str, str] = {}
    mode = user_input.get("tracking_mode", TRACKING_MODE_MANUAL)
    if mode == TRACKING_MODE_SMART and not user_input.get(CONF_LINKED_ENTITY):
        errors[CONF_LINKED_ENTITY] = "linked_entity_required"
    if mode == TRACKING_MODE_MANUAL and int(
        safe_float(user_input.get(f"{prefix}cycle", 0))
    ) <= 0:
        errors[f"{prefix}cycle"] = "cycle_required"
    return errors


class DeviceCompanionConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a HomeAsset Companion config flow."""

    VERSION = 2
    MINOR_VERSION = 0

    def __init__(self) -> None:
        self._init_data: dict[str, Any] = {}
        self._has_consumable = False
        self._first_consumable: dict[str, Any] = {}

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Select the stable record kind."""
        if user_input is not None:
            category = user_input[CONF_CATEGORY]
            self._init_data[CONF_CATEGORY] = category
            if category == "虚拟服务":
                self._init_data[CONF_KIND] = KIND_SERVICE
                return await self.async_step_setup_service()
            if category == "纪念珍藏":
                self._init_data[CONF_KIND] = KIND_MEMORIAL
                return await self.async_step_setup_memorial()
            if category == "纪念事件":
                self._init_data[CONF_KIND] = KIND_EVENT
                return await self.async_step_setup_event()
            self._init_data[CONF_KIND] = KIND_ASSET
            return await self.async_step_setup_device()

        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_CATEGORY, default="数码产品"): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=CATEGORY_OPTIONS,
                            mode=selector.SelectSelectorMode.LIST,
                        )
                    )
                }
            ),
        )

    async def async_step_setup_device(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Create a physical asset record."""
        if user_input is not None:
            self._init_data.update(_with_appearance(user_input))
            self._has_consumable = user_input.get("has_consumable", False)
            has_installment = user_input.get("has_installment", False)
            self._init_data.pop("has_consumable", None)
            self._init_data.pop("has_installment", None)
            if has_installment:
                return await self.async_step_installment_step()
            self._init_data[CONF_IS_INSTALLMENT] = False
            if self._has_consumable:
                return await self.async_step_consumable_step()
            return self.async_create_entry(
                title=self._init_data[CONF_DEVICE_NAME],
                data=self._init_data,
                options=_default_options(),
            )

        return self.async_show_form(
            step_id="setup_device",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_DEVICE_NAME): str,
                    vol.Required(
                        CONF_PURCHASE_DATE, default=str(today_local())
                    ): selector.DateSelector(),
                    vol.Required(CONF_TOTAL_PRICE, default=0.0): _number(),
                    vol.Required("appearance", default={}): _appearance({}, image_key=CONF_DEVICE_IMAGE),
                    vol.Optional("has_installment", default=False): bool,
                    vol.Optional("has_consumable", default=False): bool,
                }
            ),
        )

    async def async_step_setup_service(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Create a subscription/service record."""
        errors: dict[str, str] = {}
        if user_input is not None:
            self._init_data.update(_with_appearance(user_input))
            start_date = safe_date(user_input[CONF_PURCHASE_DATE], today_local())
            period = user_input[CONF_SUB_PERIOD]
            expiration = safe_date(user_input.get(CONF_EXPIRATION_DATE))
            if period == "自定义" and expiration is None:
                errors[CONF_EXPIRATION_DATE] = "expiration_required"
            else:
                coverage_months = max(
                    1,
                    int(
                        safe_float(
                            user_input.get(
                                CONF_SERVICE_PERIOD_MONTHS,
                                SUB_PERIOD_MONTHS.get(period, 1),
                            )
                        )
                    ),
                )
                payment_coverage_end = add_months_to_date(
                    start_date,
                    coverage_months,
                )
                if expiration is None:
                    expiration = payment_coverage_end
                if expiration < start_date:
                    errors[CONF_EXPIRATION_DATE] = "expiration_before_start"
                else:
                    self._init_data[CONF_IS_INSTALLMENT] = False
                    self._init_data.pop(CONF_SUB_PERIOD, None)
                    self._init_data.pop(CONF_EXPIRATION_DATE, None)
                    self._init_data.pop(CONF_PLAN_MONTHLY_PRICE, None)
                    self._init_data.pop(CONF_SERVICE_PERIOD_MONTHS, None)
                    options = _default_options()
                    options[CONF_SUB_PERIOD] = period
                    options[CONF_PLAN_MONTHLY_PRICE] = max(
                        0.0, safe_float(user_input.get(CONF_PLAN_MONTHLY_PRICE))
                    )
                    options[CONF_SERVICE_PERIOD_MONTHS] = coverage_months
                    options[CONF_CURRENT_PERIOD_COST] = max(
                        0.0, safe_float(self._init_data.get(CONF_TOTAL_PRICE))
                    )
                    options[CONF_EXPIRATION_DATE] = str(expiration)
                    options["service_period_start"] = str(start_date)
                    options["service_period_days"] = max(1, (expiration - start_date).days)
                    options[CONF_SERVICE_PAYMENTS] = [
                        {
                            "id": f"payment_{uuid.uuid4().hex[:12]}",
                            "payment_type": "initial",
                            "amount": options[CONF_CURRENT_PERIOD_COST],
                            "paid_at": str(start_date),
                            "period_start": str(start_date),
                            "period_end": str(payment_coverage_end),
                            "months_covered": coverage_months,
                            "description": "首次订阅",
                        }
                    ]
                    return self.async_create_entry(
                        title=self._init_data[CONF_DEVICE_NAME],
                        data=self._init_data,
                        options=options,
                    )

        return self.async_show_form(
            step_id="setup_service",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_DEVICE_NAME): str,
                    vol.Required(
                        CONF_PURCHASE_DATE, default=str(today_local())
                    ): selector.DateSelector(),
                    vol.Required(CONF_TOTAL_PRICE, default=0.0): _number(),
                    vol.Required(CONF_PLAN_MONTHLY_PRICE, default=0.0): _number(),
                    vol.Required(
                        CONF_SUB_PERIOD, default="1个月"
                    ): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=SUB_PERIODS,
                            mode=selector.SelectSelectorMode.DROPDOWN,
                        )
                    ),
                    vol.Optional(CONF_SERVICE_PERIOD_MONTHS): _number(minimum=1, maximum=120, step=1),
                    vol.Optional(CONF_EXPIRATION_DATE): selector.DateSelector(),
                }
            ),
            errors=errors,
        )

    async def async_step_setup_memorial(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Create a memorial object record."""
        if user_input is not None:
            self._init_data.update(_with_appearance(user_input))
            self._init_data.pop("anniversary_name", None)
            self._init_data.pop("is_wearing", None)
            options = _default_options()
            options.update(
                {
                    "anniversary_name": user_input.get("anniversary_name", ""),
                    "is_wearing": user_input.get("is_wearing", False),
                }
            )
            return self.async_create_entry(
                title=self._init_data[CONF_DEVICE_NAME],
                data=self._init_data,
                options=options,
            )

        return self.async_show_form(
            step_id="setup_memorial",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_DEVICE_NAME): str,
                    vol.Required(
                        CONF_PURCHASE_DATE, default=str(today_local())
                    ): selector.DateSelector(),
                    vol.Required(CONF_TOTAL_PRICE, default=0.0): _number(),
                    vol.Optional("anniversary_name", default=""): str,
                    vol.Optional("is_wearing", default=False): bool,
                    vol.Required("appearance", default={}): _appearance({}, image_key=CONF_DEVICE_IMAGE),
                }
            ),
        )

    async def async_step_setup_event(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Create a pure anniversary/event record."""
        if user_input is not None:
            self._init_data.update(user_input)
            anniversary_name = user_input.get("anniversary_name", "")
            self._init_data.pop("anniversary_name", None)
            self._init_data[CONF_IS_EVENT] = True
            self._init_data[CONF_TOTAL_PRICE] = 0.0
            options = _default_options()
            options["anniversary_name"] = anniversary_name
            return self.async_create_entry(
                title=f"💝 {self._init_data[CONF_DEVICE_NAME]}",
                data=self._init_data,
                options=options,
            )

        return self.async_show_form(
            step_id="setup_event",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_DEVICE_NAME): str,
                    vol.Required(
                        CONF_PURCHASE_DATE, default=str(today_local())
                    ): selector.DateSelector(),
                    vol.Optional("anniversary_name", default=""): str,
                }
            ),
        )

    async def async_step_installment_step(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Collect installment details."""
        if user_input is not None:
            self._init_data[CONF_IS_INSTALLMENT] = True
            self._init_data[CONF_INSTALLMENT_MONTHS] = int(user_input[CONF_INSTALLMENT_MONTHS])
            self._init_data[CONF_INSTALLMENT_INTEREST] = user_input.get(
                CONF_INSTALLMENT_INTEREST, 0.0
            )
            if self._has_consumable:
                return await self.async_step_consumable_step()
            return self.async_create_entry(
                title=self._init_data[CONF_DEVICE_NAME],
                data=self._init_data,
                options=_default_options(),
            )

        return self.async_show_form(
            step_id="installment_step",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_INSTALLMENT_MONTHS, default=1): _number(minimum=1, maximum=240, step=1),
                    vol.Required(CONF_INSTALLMENT_INTEREST, default=0.0): _number(),
                }
            ),
        )

    async def async_step_consumable_step(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose a mode before asking for mode-specific settings."""
        if user_input is not None:
            if not user_input.get(CONF_CONSUMABLE_NAME):
                return self.async_create_entry(
                    title=self._init_data[CONF_DEVICE_NAME],
                    data=self._init_data,
                    options=_default_options(),
                )
            values = _with_appearance(user_input)
            self._first_consumable = {
                "name": user_input[CONF_CONSUMABLE_NAME],
                "price": user_input.get(CONF_CONSUMABLE_PRICE, 0.0),
                "image": values.get("image", ""),
                "show_on_card": values.get("show_on_card", True),
                "tracking_mode": user_input["tracking_mode"],
            }
            if user_input["tracking_mode"] == TRACKING_MODE_SMART:
                return await self.async_step_first_consumable_smart()
            return await self.async_step_first_consumable_manual()

        return self.async_show_form(
            step_id="consumable_step",
            data_schema=vol.Schema(
                {
                    vol.Optional(CONF_CONSUMABLE_NAME, default=""): str,
                    vol.Required(
                        "tracking_mode", default=TRACKING_MODE_MANUAL
                    ): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=TRACKING_OPTIONS,
                            mode=selector.SelectSelectorMode.LIST,
                        )
                    ),
                    vol.Required(CONF_CONSUMABLE_PRICE, default=0.0): _number(),
                    vol.Required("appearance", default=_appearance_defaults({}, child=True)): _appearance({}, child=True),
                }
            ),
            last_step=False,
        )

    async def async_step_first_consumable_manual(self, user_input=None):
        return await self._first_consumable_details("first_consumable_manual", user_input, smart=False)

    async def async_step_first_consumable_smart(self, user_input=None):
        return await self._first_consumable_details("first_consumable_smart", user_input, smart=True)

    async def _first_consumable_details(self, step_id, user_input, *, smart):
        errors = {}
        if user_input is not None:
            values = {**self._first_consumable, **user_input}
            errors = _validate_consumable_input(values)
            if not errors:
                item = _new_consumable(values)
                item["show_on_card"] = values["show_on_card"]
                options = _default_options()
                options[CONF_CONSUMABLES_LIST] = [item]
                return self.async_create_entry(title=self._init_data[CONF_DEVICE_NAME], data=self._init_data, options=options)
        schema = {vol.Required("start_date", default=str(today_local())): selector.DateSelector()}
        if smart:
            schema[vol.Required(CONF_LINKED_ENTITY)] = selector.EntitySelector()
            schema[vol.Required(CONF_AUTO_RECORD_REPLACEMENT, default=False)] = selector.BooleanSelector()
        else:
            schema[vol.Required("cycle", default=90)] = _number(minimum=1, step=1)
        return self.async_show_form(step_id=step_id, data_schema=vol.Schema(schema), errors=errors, last_step=True)

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry):
        """Create the options flow."""
        return DeviceCompanionOptionsFlowHandler()


_CHILD_GROUPS = {
    KIND_ASSET: ("配件", "manage_acc_select", "manage_acc_add", "manage_acc_edit"),
    KIND_SERVICE: ("附加权益", "manage_perk_select", "manage_perk_add", "manage_perk_edit"),
    KIND_MEMORIAL: ("纪念单品", "manage_mem_select", "manage_mem_add", "manage_mem_edit"),
}


def _status_note(record, kind, *, child=False):
    status = legacy_status(record)
    if status not in allowed_statuses(kind, child=child):
        return "旧状态待核对" + ("（原为闲置持有）" if status == STATUS_IDLE else "")
    if kind == KIND_SERVICE and not child and status == STATUS_ACTIVE:
        end = safe_date(record.get(CONF_EXPIRATION_DATE))
        return "已到期" if end and end < today_local() else "未取消"
    return status_label(status)


def _status_snapshot(record):
    return (legacy_status(record), record.get(CONF_STATUS_CHANGED_AT), record.get("retirement_date"),
            record.get(CONF_RECOVERY_AMOUNT), record.get(CONF_EXPIRATION_DATE))


def _child_count(options, key, label):
    raw = options.get(key, [])
    count = len(unique_children(raw))
    text = f"{label} {count} 项"
    if not isinstance(raw, list) or count != len(raw):
        text += "（另有异常项目，请查看数据检查）"
    return count, text


def _notice_schema(options):
    return vol.Schema({
        vol.Required(CONF_SYNC_TO_CALENDAR, default=options.get(CONF_SYNC_TO_CALENDAR, True)): bool,
        vol.Required("expiry_reminders", default=options.get("expiry_reminders", False)): bool,
    })


_BASIC_DATA_FIELDS = {
    CONF_DEVICE_NAME, CONF_PURCHASE_DATE, CONF_DEVICE_IMAGE, CONF_CATEGORY, CONF_TOTAL_PRICE,
}
_PERIOD_FIELDS = (
    CONF_PURCHASE_DATE, CONF_SUB_PERIOD, CONF_SERVICE_PERIOD_MONTHS,
    CONF_EXPIRATION_DATE, "service_period_start", "service_period_days",
)
_BASIC_LABELS = {
    CONF_DEVICE_NAME: "名称", CONF_PURCHASE_DATE: "起始日期", CONF_DEVICE_IMAGE: "主图地址",
    CONF_CATEGORY: "分类", CONF_TOTAL_PRICE: "金额", CONF_SYNC_TO_CALENDAR: "同步日历",
    CONF_SUB_PERIOD: "续订周期", CONF_SERVICE_PERIOD_MONTHS: "覆盖月数",
    CONF_EXPIRATION_DATE: "到期日", "service_period_start": "当前账期起始日",
    "service_period_days": "账期天数", CONF_PLAN_MONTHLY_PRICE: "套餐月费",
    "expiry_reminders": "到期提醒", "anniversary_name": "纪念日名称", CONF_STORY: "背后故事",
    CONF_LOCATION: "存放位置", "is_wearing": "正在佩戴", CONF_LINKED_PRICE_ENTITY: "参考价格实体",
}


def _initial_payment(options):
    """Only an identifiable initial bill has a corresponding correction action."""
    return next((
        bill for bill in safe_record_list(options.get(CONF_SERVICE_PAYMENTS))
        if bill.get("payment_type") == "initial" and bill.get("id")
    ), None)


class _RecordedPrice(selector.SelectSelector):
    """A single fixed choice. Accept numeric submissions from previously opened forms."""

    def __init__(self, price, bill):
        amount = safe_float(bill.get("amount"))
        self._price = price
        display = f"{amount:.2f}" if round(amount, 2) == amount else str(amount)
        super().__init__({
            "options": [{"value": str(price), "label": f"首笔原始付款 {display} 元（已记账）"}],
            "mode": selector.SelectSelectorMode.LIST,
        })

    def __call__(self, value):
        # A changed amount is rejected with a translated explanation under the entry lock.
        return _number(previous=self._price)(value)


def _basic_snapshot(schema, options):
    """Use the defaults HA displayed, including collapsed fields and legacy fallbacks."""
    values = _with_appearance({
        field.schema: field.default() for field in schema.schema if field.default is not vol.UNDEFINED
    })
    if CONF_LINKED_PRICE_ENTITY in schema.schema and options.get(CONF_LINKED_PRICE_ENTITY):
        values[CONF_LINKED_PRICE_ENTITY] = options[CONF_LINKED_PRICE_ENTITY]
    if CONF_TOTAL_PRICE in values:
        values[CONF_TOTAL_PRICE] = safe_float(values[CONF_TOTAL_PRICE])
    if CONF_SUB_PERIOD in values:
        for key in ("service_period_start", "service_period_days"):
            values[key] = options.get(key)
    return values


class DeviceCompanionOptionsFlowHandler(config_entries.OptionsFlow):
    """Manage an existing HomeAsset Companion record."""

    def __init__(self) -> None:
        self._edit_cons_id: str | None = None
        self._edit_acc_id: str | None = None
        self._draft: dict[str, Any] = {}
        self._picker_commands: dict[str, str] = {}
        self._delete_origin: dict[str, Any] | None = None
        self._status_origin: tuple | None = None
        self._payment_acc_id: str | None = None
        self._basic_kind: str | None = None
        self._approved_category: str | None = None
        self._basic_original: dict[str, Any] = {}
        self._basic_pending: dict[str, Any] = {}
        self._conflict_group: tuple[str, ...] = ()
        self._conflict_latest: dict[str, Any] = {}
        self._tracking_origin: tuple[str | None, str | None] | None = None
        self._tracking_start = ""
        self._warranty_origin: tuple[str, str] | None = None
        self._reminder_origin: tuple[str, str] | None = None

    async def _save_changes(
        self, *, data_patch=None, options_patch=None, item_change=None, lifecycle_change=None,
        basic_patch=None, warranty_patch=None, reminder_patch=None,
    ):
        """Merge only explicitly edited fields into the latest entry under its write lock."""
        entry_id = self.config_entry.entry_id
        locks = self.hass.data.setdefault(DOMAIN, {}).setdefault(DATA_LOCKS, {})
        async with AsyncExitStack() as stack:
            # Image binding and reference cleanup share one lock order.
            await stack.enter_async_context(image_lock(self.hass))
            await stack.enter_async_context(locks.setdefault(entry_id, asyncio.Lock()))
            latest = self.hass.config_entries.async_get_entry(entry_id)
            if latest is None:
                return self.async_abort(reason="item_not_found")
            data = deepcopy(dict(latest.data))
            options = deepcopy(dict(latest.options))
            title = None
            if basic_patch is not None:
                failure = self._merge_basic(data, options, basic_patch)
                if failure is not None:
                    return failure
                if CONF_DEVICE_NAME in basic_patch:
                    prefix = "💝 " if self._kind == KIND_EVENT else ""
                    title = f"{prefix}{data[CONF_DEVICE_NAME]}"
            if data_patch:
                data.update(data_patch)
            if options_patch:
                options.update(options_patch)
            if reminder_patch is not None:
                try:
                    set_reminder(data, options, **reminder_patch)
                except ServiceValidationError:
                    return self.async_abort(reason="consumable_reminder_changed")
            if warranty_patch is not None:
                try:
                    apply_maintenance(data, options, "set_warranty", warranty_patch, today_local())
                except ServiceValidationError:
                    return self.async_abort(reason="warranty_changed")
            if lifecycle_change:
                status, recovery = lifecycle_change
                child = self._lifecycle_child
                kind = infer_kind(data)
                target = options
                if child:
                    rows = unique_children(options.get(CONF_ACCESSORIES_LIST))
                    target = next((row for row in rows if row["id"] == self._edit_acc_id), None)
                    if target is None:
                        return self.async_abort(reason="item_not_found")
                if ((kind, _status_snapshot(target)) != self._status_origin
                        or status not in allowed_statuses(kind, child=child)):
                    return self.async_abort(reason="lifecycle_changed")
                if child:
                    # Patch the matching row in the full list, preserving unrelated and legacy rows.
                    normalized = normalize_status_record(
                        target, status, changed_at=today_local(), recovery_amount=recovery,
                    )
                    if not normalized.get("is_retired") and target.get("retirement_date"):
                        normalized["retirement_date"] = ""
                    target.update(normalized)
                else:
                    try:
                        options = record_lifecycle_change(
                            self.hass, latest, options, status,
                            changed_at=today_local(), recovery_amount=recovery,
                        )
                    except ServiceValidationError:
                        return self.async_abort(reason="invalid_history")
            if item_change:
                collection, item_id, patch, delete = item_change
                items = options.get(collection, [])
                if not isinstance(items, list):
                    return self.async_abort(reason="invalid_history")
                if item_id is None:
                    items.append(deepcopy(patch))
                else:
                    matches = [index for index, item in enumerate(items) if isinstance(item, dict) and item.get("id") == item_id]
                    if len(matches) != 1:
                        return self.async_abort(reason="item_not_found")
                    if delete:
                        if items[matches[0]] != self._delete_origin:
                            return self.async_abort(reason="delete_target_changed")
                        if collection == CONF_ACCESSORIES_LIST and self._kind == KIND_ASSET:
                            try:
                                preserve_removed_repairs(options, items[matches[0]], today_local())
                            except ServiceValidationError:
                                return self.async_abort(reason="repair_archive_invalid")
                        items.pop(matches[0])
                    else:
                        target = items[matches[0]]
                        if collection == CONF_CONSUMABLES_LIST and "last_replace" in patch:
                            current = (target.get("last_replace"), target.get("replacement_revision"))
                            if patch["last_replace"] != current[0]:
                                if current != self._tracking_origin:
                                    return self.async_abort(reason="replacement_changed")
                                target["replacement_revision"] = uuid.uuid4().hex
                        if (collection == CONF_CONSUMABLES_LIST and PENDING_SOURCE in target
                                and linked_source(target) != linked_source({**target, **patch})):
                            target.pop(PENDING_SOURCE, None)
                        target.update(deepcopy(patch))
                options[collection] = items
            changes = {"data": data, "options": options}
            if title is not None:
                changes["title"] = title
            self.hass.config_entries.async_update_entry(latest, **changes)
        return self.async_abort(reason="settings_saved")

    def _latest_options(self) -> dict[str, Any]:
        current = self.hass.config_entries.async_get_entry(self.config_entry.entry_id)
        return deepcopy(dict(current.options if current else self.config_entry.options))

    @property
    def _kind(self) -> str:
        return infer_kind(dict(self.config_entry.data))

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Offer the shortest applicable path for this record."""
        self._edit_cons_id = self._edit_acc_id = self._payment_acc_id = None
        self._picker_commands.clear()
        self._draft.clear()
        kind = self._kind
        if kind == KIND_EVENT:
            return await self.async_step_edit_basic()
        if kind not in _CHILD_GROUPS:
            return self.async_abort(reason="category_changed")

        label, select, add, _ = _CHILD_GROUPS[kind]
        options = self._latest_options()
        children, child_count = _child_count(options, CONF_ACCESSORIES_LIST, label)
        summary = [_status_note(options, kind)]
        menu = ["edit_basic"]
        hint = "付款和分期可单独修改。"
        if kind == KIND_ASSET:
            supplies, supply_count = _child_count(options, CONF_CONSUMABLES_LIST, "耗材")
            summary.append(supply_count)
            menu.append("manage_consumables" if supplies else "manage_consumable")
            hint = "登记换新或维修请打开详情卡。"
        elif kind == KIND_SERVICE:
            menu.append("service_notifications")
            hint = "账期在基础资料中修改。续订、退款和更正请打开详情卡。"
            if legacy_status(options) not in allowed_statuses(kind):
                hint = "请在「生命周期」核对订阅是否已取消。原状态会保留到你确认更改。"
        summary.append(child_count)
        menu.append(select if children else add)
        if kind != KIND_SERVICE:
            menu.append("edit_payment")
        if kind == KIND_ASSET:
            menu.append("edit_warranty")
        menu.append("manage_lifecycle")
        return self.async_show_menu(
            step_id="init", menu_options=menu,
            description_placeholders={"item_name": self.config_entry.title,
                                      "summary": " · ".join(summary), "hint": hint},
        )

    async def async_step_service_notifications(self, user_input=None):
        """Edit only notification preferences, independently of billing changes."""
        if self._kind != KIND_SERVICE:
            return self.async_abort(reason="category_changed")
        if user_input is None:
            options = self._latest_options()
            schema = _notice_schema(options)
            self._basic_kind = KIND_SERVICE
            self._basic_original = _basic_snapshot(schema, options)
            return self.async_show_form(step_id="service_notifications", data_schema=schema,
                                        last_step=True)
        patch = {key: value for key, value in user_input.items()
                 if key in self._basic_original and value != self._basic_original[key]}
        return await self._save_changes(basic_patch=patch)

    async def async_step_edit_warranty(self, user_input=None):
        return await self._warranty_form(False, user_input)

    async def async_step_accessory_warranty(self, user_input=None):
        return await self._warranty_form(True, user_input)

    async def _warranty_form(self, child, user_input):
        record = self._accessory_current() if child else self._latest_options()
        if self._kind != KIND_ASSET or record is None or (child and not self._edit_acc_id):
            return self.async_abort(reason="item_not_found")
        target = self._edit_acc_id if child else ""
        state = warranty_state(record, today_local())
        if user_input is None:
            self._warranty_origin = (target, state["revision"])
        elif self._warranty_origin != (target, state["revision"]):
            return self.async_abort(reason="warranty_changed")

        details = record if child else self.config_entry.data
        errors = {}
        if user_input is not None:
            clear = user_input.get("clear", False)
            day = None if clear else safe_date(user_input.get("expires_on"))
            if not clear and (not day or day >= date.max
                              or day < safe_date(details.get(CONF_PURCHASE_DATE), date.min)):
                errors["base"] = "invalid_warranty"
            else:
                return await self._save_changes(warranty_patch={
                    "accessory_id": target, "expected_revision": state["revision"],
                    "expires_on": day, "clear": clear,
                    "reminders": False if clear else user_input.get("reminders", False),
                })

        values = user_input if user_input is not None else state
        default_day = values.get("expires_on") or vol.UNDEFINED
        return self.async_show_form(
            step_id="accessory_warranty" if child else "edit_warranty",
            description_placeholders={
                "item_name": self._item_title(details) if child else str(details.get(CONF_DEVICE_NAME, "设备"))
            },
            data_schema=vol.Schema({
                vol.Optional("expires_on", default=default_day): selector.DateSelector(),
                vol.Required("reminders", default=values.get("reminders", False)): selector.BooleanSelector(),
                vol.Required("clear", default=False): selector.BooleanSelector(),
            }),
            errors=errors,
        )

    async def async_step_edit_basic(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Compare submitted fields with the form as opened, never with a live entry."""
        if user_input is None:
            return self._show_basic(dict(self.config_entry.data), self._latest_options())
        values = _with_appearance(user_input)
        if self._basic_kind == KIND_MEMORIAL and self._basic_original.get(CONF_LINKED_PRICE_ENTITY):
            values.setdefault(CONF_LINKED_PRICE_ENTITY, None)
        if CONF_SERVICE_PERIOD_MONTHS in values:
            values[CONF_SERVICE_PERIOD_MONTHS] = int(values[CONF_SERVICE_PERIOD_MONTHS])
        patch = {key: value for key, value in values.items() if value != self._basic_original.get(key)}
        return await self._save_changes(basic_patch=patch)

    def _show_basic(self, data, options, *, errors=None, edited=None):
        schema = self._basic_schema(data, options)
        self._basic_kind = infer_kind(data)
        self._approved_category = None
        self._basic_original = _basic_snapshot(schema, options)
        if self._basic_kind == KIND_ASSET:
            self._basic_original.setdefault(CONF_CATEGORY, data.get(CONF_CATEGORY))
        note = "分期付款和结清信息请在「付款与分期」管理。"
        if self._kind == KIND_EVENT:
            note = "可修改纪念日名称、起始日期和日历设置。"
        elif self._kind == KIND_SERVICE:
            bill = _initial_payment(options)
            if bill:
                note = "首笔付款已记账。修改金额或实际付款日期，请在详情卡「账单明细」中选择「更正」或「退款」。"
                if safe_float(bill.get("amount")) != self._basic_original[CONF_TOTAL_PRICE]:
                    note += f" 原基础金额 {self._basic_original[CONF_TOTAL_PRICE]:.2f} 元与原账单不一致，请核对历史记录。"
            else:
                note = "首笔付款仅有历史累计，可修改基础金额，保存不会补建账单。"
            note += " 起始日期用于计算陪伴天数，实际付款日期以账单为准。"
        if edited:
            suggested = dict(edited)
            if CONF_DEVICE_IMAGE in suggested:
                suggested["appearance"] = {CONF_DEVICE_IMAGE: suggested.pop(CONF_DEVICE_IMAGE)}
            schema = self.add_suggested_values_to_schema(schema, suggested)
        return self.async_show_form(
            step_id="edit_basic", data_schema=schema, errors=errors or {},
            description_placeholders={"billing_note": note},
        )

    def _merge_basic(self, data, options, patch):
        """Three-way merge into the latest locked copies. Never write a partial edit."""
        if infer_kind(data) != self._basic_kind or CONF_KIND in patch or CONF_IS_EVENT in patch:
            return self.async_abort(reason="category_changed")
        if CONF_CATEGORY in patch and (
            self._basic_kind != KIND_ASSET or patch[CONF_CATEGORY] not in ASSET_CATEGORIES
            or data.get(CONF_CATEGORY, "其他类别") != self._basic_original.get(CONF_CATEGORY)
        ):
            return self.async_abort(reason="category_changed")
        service = self._basic_kind == KIND_SERVICE
        if service and CONF_TOTAL_PRICE in patch and _initial_payment(options):
            return self.async_abort(reason="initial_payment_locked")

        notices = service and patch.keys() <= {CONF_SYNC_TO_CALENDAR, "expiry_reminders"}
        schema = _notice_schema(options) if notices else self._basic_schema(data, options)
        current = _basic_snapshot(schema, options)
        original = self._basic_original
        for key in list(patch):
            if patch[key] == current.get(key):
                del patch[key]
                continue
            group = _PERIOD_FIELDS if service and key in _PERIOD_FIELDS else (key,)
            if any(current.get(k) != original.get(k) for k in group):
                self._basic_pending = patch
                self._conflict_group = group
                self._conflict_latest = current
                return self._show_basic_conflict()

        if CONF_CATEGORY in patch and patch[CONF_CATEGORY] != self._approved_category:
            self._basic_pending = patch.copy()
            return self._show_category_confirmation()

        if service and any(key in patch for key in _PERIOD_FIELDS):
            start = safe_date(patch.get(CONF_PURCHASE_DATE, data.get(CONF_PURCHASE_DATE)), today_local())
            period_start = safe_date(options.get("service_period_start"), start)
            expiration = safe_date(patch.get(CONF_EXPIRATION_DATE, options.get(CONF_EXPIRATION_DATE)))
            period = patch.get(CONF_SUB_PERIOD, options.get(CONF_SUB_PERIOD))
            error = None
            if period == "自定义" and expiration is None:
                error = "expiration_required"
            elif expiration and expiration < max(start, period_start):
                error = "expiration_before_start"
            if error:
                return self._show_basic(data, options, errors={CONF_EXPIRATION_DATE: error}, edited=patch)
            if expiration and CONF_EXPIRATION_DATE in patch:
                options["service_period_start"] = str(period_start)
                options["service_period_days"] = max(1, (expiration - period_start).days)

        for key, value in patch.items():
            target = data if key in _BASIC_DATA_FIELDS else options
            if key == CONF_LINKED_PRICE_ENTITY and value is None:
                target.pop(key, None)
            else:
                target[key] = value
        return None

    def _show_category_confirmation(self):
        origin = self._basic_original[CONF_CATEGORY]
        return self.async_show_form(
            step_id="confirm_category",
            data_schema=vol.Schema({vol.Required("confirm", default=False): selector.BooleanSelector()}),
            description_placeholders={
                "previous": origin if origin in ASSET_CATEGORIES else "原有分类",
                "next": self._basic_pending[CONF_CATEGORY],
            },
            last_step=True,
        )

    async def async_step_confirm_category(self, user_input=None):
        """Re-enter the normal locked merge, including conflicts that arose during confirmation."""
        if user_input is None:
            return self._show_category_confirmation()
        if user_input.get("confirm") is not True:
            return self.async_abort(reason="category_canceled")
        self._approved_category = self._basic_pending[CONF_CATEGORY]
        return await self._save_changes(basic_patch=self._basic_pending.copy())

    def _show_basic_conflict(self):
        current = self._conflict_latest
        pending = self._basic_pending
        lines = []

        def display(value):
            if isinstance(value, bool):
                return "开启" if value else "关闭"
            return str(value if value not in (None, "") else "未填写").replace("`", "｀")

        for key in self._conflict_group:
            if key not in pending and current.get(key) == self._basic_original.get(key):
                continue
            latest = current.get(key)
            mine = pending.get(key, latest)
            label = _BASIC_LABELS[key]
            line = f"{label}　最新 `{display(latest)}`"
            if key in pending:
                line += f"　填写 `{display(mine)}`"
            lines.append(line)
        return self.async_show_form(
            step_id="resolve_basic_conflict",
            data_schema=vol.Schema({
                vol.Required("resolution", default="latest"): selector.SelectSelector({
                    "options": [
                        {"value": "latest", "label": "保留最新值"},
                        {"value": "mine", "label": "采用本次填写的值"},
                    ],
                    "mode": selector.SelectSelectorMode.LIST,
                })
            }),
            description_placeholders={"values": "  \n".join(lines)},
        )

    async def async_step_resolve_basic_conflict(self, user_input=None):
        """Resolve one field or period group, then check again for newer edits."""
        if user_input is None:
            return self._show_basic_conflict()
        patch = self._basic_pending.copy()
        for key in self._conflict_group:
            self._basic_original[key] = self._conflict_latest.get(key)
            if user_input["resolution"] == "latest":
                patch.pop(key, None)
        return await self._save_changes(basic_patch=patch)

    def _basic_schema(self, data, options):
        kind = self._kind
        schema: dict[Any, Any] = {
            vol.Required(
                CONF_DEVICE_NAME, default=data.get(CONF_DEVICE_NAME, "")
            ): str,
            vol.Required(
                CONF_PURCHASE_DATE, default=data.get(CONF_PURCHASE_DATE)
            ): selector.DateSelector(),
        }
        if kind == KIND_ASSET:
            categories = list(ASSET_CATEGORIES)
            current_category = data.get(CONF_CATEGORY, "其他类别")
            if isinstance(current_category, str) and current_category and current_category not in categories:
                categories.append(current_category)
            schema[
                vol.Required(
                    CONF_CATEGORY, default=current_category if current_category in categories else vol.UNDEFINED
                )
            ] = selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=categories,
                    mode=selector.SelectSelectorMode.DROPDOWN,
                )
            )

        if kind != KIND_EVENT:
            price = safe_float(data.get(CONF_TOTAL_PRICE))
            bill = _initial_payment(options) if kind == KIND_SERVICE else None
            if bill:
                schema[vol.Required(CONF_TOTAL_PRICE, default=str(price))] = _RecordedPrice(price, bill)
            else:
                schema[vol.Required(CONF_TOTAL_PRICE, default=price)] = _number(previous=price)

        if kind == KIND_SERVICE:
            period = options.get(CONF_SUB_PERIOD, "1个月")
            schema[
                vol.Required(
                    CONF_SUB_PERIOD,
                    default=period if period in SUB_PERIODS else vol.UNDEFINED,
                )
            ] = selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=SUB_PERIODS,
                    mode=selector.SelectSelectorMode.DROPDOWN,
                )
            )
            schema[
                vol.Required(
                    CONF_PLAN_MONTHLY_PRICE,
                    default=safe_float(options.get(CONF_PLAN_MONTHLY_PRICE)),
                )
            ] = _number(previous=options.get(CONF_PLAN_MONTHLY_PRICE))
            schema[
                vol.Required(
                    CONF_SERVICE_PERIOD_MONTHS,
                    default=max(
                        1,
                        int(
                            safe_float(
                                options.get(
                                    CONF_SERVICE_PERIOD_MONTHS,
                                    configured_months(options) or 1,
                                )
                            )
                        ),
                    ),
                )
            ] = _number(minimum=1, maximum=120, step=1)
            schema[
                vol.Optional(
                    CONF_EXPIRATION_DATE,
                    default=options.get(CONF_EXPIRATION_DATE) or vol.UNDEFINED,
                )
            ] = selector.DateSelector()
        elif kind in (KIND_MEMORIAL, KIND_EVENT):
            schema[
                vol.Optional(
                    "anniversary_name", default=options.get("anniversary_name", "")
                )
            ] = str

        if kind == KIND_MEMORIAL:
            schema[
                vol.Optional(CONF_STORY, default=options.get(CONF_STORY, ""))
            ] = selector.TextSelector(selector.TextSelectorConfig(multiline=True))
            schema[
                vol.Optional(CONF_LOCATION, default=options.get(CONF_LOCATION, ""))
            ] = str
            schema[
                vol.Optional("is_wearing", default=options.get("is_wearing", False))
            ] = bool
            schema[
                vol.Optional(
                    CONF_LINKED_PRICE_ENTITY,
                    description={"suggested_value": options[CONF_LINKED_PRICE_ENTITY]}
                    if options.get(CONF_LINKED_PRICE_ENTITY) else {},
                )
            ] = selector.EntitySelector(
                selector.EntitySelectorConfig(domain="sensor")
            )

        if kind != KIND_SERVICE:
            schema[vol.Optional(CONF_SYNC_TO_CALENDAR, default=options.get(CONF_SYNC_TO_CALENDAR, True))] = bool
        if kind != KIND_EVENT:
            schema[vol.Required("appearance", default=_appearance_defaults(data, image_key=CONF_DEVICE_IMAGE))] = _appearance(data, image_key=CONF_DEVICE_IMAGE)
        return vol.Schema(schema)

    def _accessory_current(self):
        return next((item for item in unique_children(self._latest_options().get(CONF_ACCESSORIES_LIST)) if item.get("id") == self._edit_acc_id), None)

    def _consumable_current(self):
        return next((item for item in unique_children(self._latest_options().get(CONF_CONSUMABLES_LIST)) if item.get("id") == self._edit_cons_id), None)

    def _payment_current(self):
        if self._payment_acc_id:
            return self._accessory_current() or {}
        return {**dict(self.config_entry.data), **self._latest_options()}

    async def async_step_edit_payment(self, user_input=None):
        self._payment_acc_id = None
        return await self._payment_mode("edit_payment", user_input)

    async def async_step_accessory_payment(self, user_input=None):
        self._payment_acc_id = self._edit_acc_id
        return await self._payment_mode("accessory_payment", user_input)

    async def _payment_mode(self, step_id, user_input):
        if self._kind not in (KIND_ASSET, KIND_MEMORIAL):
            return self.async_abort(reason="item_not_found")
        if user_input is not None:
            self._draft = {CONF_IS_INSTALLMENT: user_input[CONF_IS_INSTALLMENT]}
            if self._draft[CONF_IS_INSTALLMENT]:
                return await self.async_step_payment_installment()
            return await self._save_payment()
        return self.async_show_form(step_id=step_id, data_schema=vol.Schema({
            vol.Required(CONF_IS_INSTALLMENT, default=self._payment_current().get(CONF_IS_INSTALLMENT, False)): selector.BooleanSelector(),
        }), last_step=False)

    async def async_step_payment_installment(self, user_input=None):
        current = self._payment_current()
        if user_input is not None:
            self._draft.update(user_input)
            self._draft[CONF_INSTALLMENT_MONTHS] = int(user_input[CONF_INSTALLMENT_MONTHS])
            if user_input[CONF_EARLY_PAYOFF]:
                return await self.async_step_payment_payoff()
            return await self._save_payment()
        return self.async_show_form(step_id="payment_installment", data_schema=vol.Schema({
            vol.Required(CONF_INSTALLMENT_MONTHS, default=int(current.get(CONF_INSTALLMENT_MONTHS, 1))): _number(minimum=1, maximum=240, step=1),
            vol.Required(CONF_INSTALLMENT_INTEREST, default=safe_float(current.get(CONF_INSTALLMENT_INTEREST))): _number(previous=current.get(CONF_INSTALLMENT_INTEREST)),
            vol.Required(CONF_EARLY_PAYOFF, default=current.get(CONF_EARLY_PAYOFF, False)): selector.BooleanSelector(),
        }), last_step=False)

    async def async_step_payment_payoff(self, user_input=None):
        if user_input is not None:
            self._draft[CONF_EARLY_PAYOFF_FEE] = user_input[CONF_EARLY_PAYOFF_FEE]
            return await self._save_payment()
        return self.async_show_form(step_id="payment_payoff", data_schema=vol.Schema({
            vol.Required(CONF_EARLY_PAYOFF_FEE, default=safe_float(self._payment_current().get(CONF_EARLY_PAYOFF_FEE))): _number(previous=self._payment_current().get(CONF_EARLY_PAYOFF_FEE)),
        }), last_step=True)

    async def _save_payment(self):
        if self._payment_acc_id:
            return await self._save_changes(item_change=(CONF_ACCESSORIES_LIST, self._payment_acc_id, self._draft, False))
        data_keys = (CONF_IS_INSTALLMENT, CONF_INSTALLMENT_MONTHS, CONF_INSTALLMENT_INTEREST)
        return await self._save_changes(
            data_patch={key: value for key, value in self._draft.items() if key in data_keys},
            options_patch={key: value for key, value in self._draft.items() if key not in data_keys},
        )

    def _item_title(self, item, collection=CONF_ACCESSORIES_LIST):
        """Disambiguate a selection through the last confirmation, including hidden siblings."""
        name = str(item.get("name") or "未命名")
        siblings = safe_record_list(self._latest_options().get(collection))
        if sum(str(row.get("name") or "未命名") == name for row in siblings) > 1:
            return f"{name} · {item['id']}"
        return name

    async def async_step_manage_acc_select(self, user_input=None):
        return await self._select_child("manage_acc_select", user_input)

    async def async_step_manage_perk_select(self, user_input=None):
        return await self._select_child("manage_perk_select", user_input)

    async def async_step_manage_mem_select(self, user_input=None):
        return await self._select_child("manage_mem_select", user_input)

    async def _select_child(self, step_id, user_input, *, supply=False):
        """Keep existing IDs distinct from navigation, even for legacy records."""
        if self._kind not in _CHILD_GROUPS:
            return self.async_abort(reason="category_changed")
        label, select, add, _ = _CHILD_GROUPS[self._kind]
        if supply:
            if self._kind != KIND_ASSET:
                return self.async_abort(reason="category_changed")
            label, add = "耗材", "manage_consumable"
        elif step_id != select:
            return self.async_abort(reason="category_changed")
        field = "selected_consumable" if supply else "selected_item"
        collection = CONF_CONSUMABLES_LIST if supply else CONF_ACCESSORIES_LIST
        records = self._latest_options().get(collection)
        items = unique_children(records)
        ids = {item["id"] for item in items}
        if user_input is not None:
            value = user_input[field]
            command = self._picker_commands.get(value)
            if command == "back":
                return await self.async_step_init()
            if command == "add":
                return await getattr(self, f"async_step_{add}")()
            if value not in ids:
                return self.async_abort(reason="item_not_found")
            if supply:
                self._edit_cons_id = value
                return await self.async_step_consumable_actions()
            self._edit_acc_id = value
            return await self.async_step_accessory_actions()

        self._edit_cons_id = self._edit_acc_id = None
        self._picker_commands.clear()
        if not items:
            return await getattr(self, f"async_step_{add}")()
        choices = []
        names = Counter(str(item.get("name") or "未命名") for item in safe_record_list(records))
        for item in items:
            name = str(item.get("name") or "未命名")
            parts = [name]
            if names[name] > 1:
                parts.append(item["id"])
            if supply:
                if is_smart(item):
                    parts.append("关联实体" if linked_source(item) else "待关联实体")
                else:
                    parts.append("手动周期")
                price = safe_float(item.get("price"), -1)
                if price >= 0 and not isinstance(item.get("price"), bool):
                    parts.append(f"￥{price:.2f}")
            else:
                parts.append(_status_note(item, self._kind, child=True))
            if item.get("show_on_card") is False:
                parts.append("卡片已隐藏")
            choices.append({"value": item["id"], "label": " · ".join(parts)})
        for key, command, text in (("ADD_NEW", "add", f"＋ 添加{label}"), ("BACK", "back", "返回记录设置")):
            while key in ids:
                key = "_" + key
            self._picker_commands[key] = command
            choices.append({"value": key, "label": text})
        mode = selector.SelectSelectorMode.LIST if len(items) <= 5 else selector.SelectSelectorMode.DROPDOWN
        return self.async_show_form(
            step_id=step_id,
            description_placeholders={"item_name": self.config_entry.title, "count": str(len(items))},
            data_schema=vol.Schema({vol.Required(field): selector.SelectSelector({
                "options": choices, "mode": mode,
            })}),
        )

    async def async_step_accessory_actions(self, user_input=None):
        item = self._accessory_current()
        if item is None:
            return self.async_abort(reason="item_not_found")
        label, select, _, edit = _CHILD_GROUPS[self._kind]
        menu = [edit]
        if self._kind == KIND_ASSET:
            menu.extend(["accessory_payment", "accessory_warranty"])
        menu.extend(["accessory_status", select, "init", "delete_accessory"])
        return self.async_show_menu(
            step_id="accessory_actions", menu_options=menu,
            description_placeholders={"item_name": self._item_title(item),
                                      "group": label, "status": _status_note(item, self._kind, child=True)},
        )

    async def async_step_manage_acc_add(self, user_input=None):
        return await self._accessory_form("manage_acc_add", KIND_ASSET, user_input, add=True)

    async def async_step_manage_acc_edit(self, user_input=None):
        return await self._accessory_form("manage_acc_edit", KIND_ASSET, user_input, add=False)

    async def async_step_manage_perk_add(self, user_input=None):
        return await self._accessory_form("manage_perk_add", KIND_SERVICE, user_input, add=True)

    async def async_step_manage_perk_edit(self, user_input=None):
        return await self._accessory_form("manage_perk_edit", KIND_SERVICE, user_input, add=False)

    async def async_step_manage_mem_add(self, user_input=None):
        return await self._accessory_form("manage_mem_add", KIND_MEMORIAL, user_input, add=True)

    async def async_step_manage_mem_edit(self, user_input=None):
        return await self._accessory_form("manage_mem_edit", KIND_MEMORIAL, user_input, add=False)

    async def _accessory_form(self, step_id: str, kind: str, user_input, *, add: bool):
        options = self._latest_options()
        accessories = unique_children(options.get(CONF_ACCESSORIES_LIST))
        current: dict[str, Any] = {}
        target_idx: int | None = None
        if not add:
            target_idx = next(
                (index for index, item in enumerate(accessories) if item.get("id") == self._edit_acc_id),
                None,
            )
            if target_idx is None:
                return self.async_abort(reason="item_not_found")
            current = accessories[target_idx]

        if user_input is not None:
            values = _with_appearance(user_input)
            patch = {"name": values["name"], "price": values["price"], "purchase_date": str(values["purchase_date"])}
            for key in ("image", "show_on_card", "is_wearing", CONF_FOLLOW_MAIN_RENEWAL, CONF_EXPIRATION_DATE):
                if key in values:
                    patch[key] = str(values[key]) if key == CONF_EXPIRATION_DATE else values[key]
            if add:
                patch = normalize_status_record({"id":f"acc_{uuid.uuid4().hex[:12]}", **patch}, STATUS_ACTIVE, changed_at=today_local())
                if kind == KIND_SERVICE and not patch.get(CONF_FOLLOW_MAIN_RENEWAL, True):
                    self._perk_draft = patch
                    self._perk_add = True
                    return await self.async_step_perk_expiration()
                if kind == KIND_ASSET and values.get(CONF_IS_INSTALLMENT):
                    self._draft = patch
                    return await self.async_step_accessory_add_installment()
                return await self._save_changes(item_change=(CONF_ACCESSORIES_LIST, None, patch, False))
            if kind == KIND_SERVICE and not patch.get(CONF_FOLLOW_MAIN_RENEWAL, current.get(CONF_FOLLOW_MAIN_RENEWAL, True)):
                self._perk_draft = patch
                self._perk_add = False
                return await self.async_step_perk_expiration()
            return await self._save_changes(item_change=(CONF_ACCESSORIES_LIST, current["id"], patch, False))

        schema: dict[Any, Any] = {
            vol.Required("name", default=current.get("name", "")): str,
            vol.Required("price", default=safe_float(current.get("price"))): _number(previous=current.get("price")),
            vol.Required(
                "purchase_date", default=current.get("purchase_date", str(today_local()))
            ): selector.DateSelector(),
        }
        if kind == KIND_SERVICE:
            schema[vol.Optional(CONF_FOLLOW_MAIN_RENEWAL, default=current.get(CONF_FOLLOW_MAIN_RENEWAL, True))] = bool
        elif kind == KIND_MEMORIAL:
            schema[
                vol.Optional("is_wearing", default=current.get("is_wearing", False))
            ] = bool
        elif add:
            schema[vol.Required(CONF_IS_INSTALLMENT, default=False)] = selector.BooleanSelector()
        schema[vol.Required("appearance", default=_appearance_defaults(current, child=True))] = _appearance(current, child=True)
        return self.async_show_form(
            step_id=step_id, data_schema=vol.Schema(schema),
            last_step=kind == KIND_MEMORIAL or (not add and kind == KIND_ASSET),
        )

    async def async_step_perk_expiration(self, user_input=None):
        current = {} if self._perk_add else self._accessory_current()
        if current is None:
            return self.async_abort(reason="item_not_found")
        errors = {}
        if user_input is not None:
            end = safe_date(user_input[CONF_EXPIRATION_DATE])
            start = safe_date(self._perk_draft["purchase_date"])
            if end is None or (start and end < start):
                errors[CONF_EXPIRATION_DATE] = "expiration_before_start"
            else:
                patch = {**self._perk_draft, CONF_EXPIRATION_DATE:str(end)}
                return await self._save_changes(item_change=(CONF_ACCESSORIES_LIST, None if self._perk_add else self._edit_acc_id, patch, False))
        return self.async_show_form(step_id="perk_expiration", data_schema=vol.Schema({
            vol.Required(CONF_EXPIRATION_DATE, default=current.get(CONF_EXPIRATION_DATE, "")): selector.DateSelector(),
        }), errors=errors, last_step=True)

    async def async_step_accessory_add_installment(self, user_input=None):
        if user_input is not None:
            self._draft.update({CONF_IS_INSTALLMENT:True, CONF_INSTALLMENT_MONTHS:int(user_input[CONF_INSTALLMENT_MONTHS]),
                                CONF_INSTALLMENT_INTEREST:user_input[CONF_INSTALLMENT_INTEREST]})
            return await self._save_changes(item_change=(CONF_ACCESSORIES_LIST, None, self._draft, False))
        return self.async_show_form(step_id="accessory_add_installment", data_schema=vol.Schema({
            vol.Required(CONF_INSTALLMENT_MONTHS, default=1): _number(minimum=1, maximum=240, step=1),
            vol.Required(CONF_INSTALLMENT_INTEREST, default=0): _number(),
        }), last_step=True)

    async def async_step_accessory_status(self, user_input=None):
        return await self._lifecycle_form("accessory_status", user_input, child=True)

    async def async_step_delete_accessory(self, user_input=None):
        return await self._delete_item("delete_accessory", user_input, CONF_ACCESSORIES_LIST, self._edit_acc_id)

    async def async_step_delete_consumable(self, user_input=None):
        return await self._delete_item("delete_consumable", user_input, CONF_CONSUMABLES_LIST, self._edit_cons_id)

    async def _delete_item(self, step_id, user_input, collection, item_id):
        item = next((item for item in unique_children(self._latest_options().get(collection)) if item.get("id") == item_id), None)
        if item is None:
            return self.async_abort(reason="item_not_found")
        errors = {}
        if user_input is None:
            self._delete_origin = deepcopy(item)
        elif item != self._delete_origin:
            return self.async_abort(reason="delete_target_changed")
        elif user_input.get("confirm_delete"):
            return await self._save_changes(item_change=(collection, item_id, {}, True))
        else:
            errors["base"] = "confirmation_required"
        details = {"item_name": self._item_title(item, collection)}
        if collection == CONF_ACCESSORIES_LIST:
            details["group"] = _CHILD_GROUPS[self._kind][0]
            details["effect"] = ("已登记的维修费用仍会保留。" if self._kind == KIND_ASSET
                                 else "删除后不会再计入主体汇总。")
        return self.async_show_form(step_id=step_id, data_schema=vol.Schema({
            vol.Required("confirm_delete", default=False): selector.BooleanSelector(),
        }), errors=errors, description_placeholders=details, last_step=True)

    async def async_step_manage_consumables(self, user_input=None):
        return await self.async_step_edit_consumable_select(user_input)

    async def async_step_edit_consumable_select(self, user_input=None):
        return await self._select_child("edit_consumable_select", user_input, supply=True)

    async def async_step_consumable_actions(self, user_input=None):
        current = self._consumable_current()
        if current is None:
            return self.async_abort(reason="item_not_found")
        return self.async_show_menu(
            step_id="consumable_actions",
            menu_options=["edit_consumable_form", "consumable_tracking", "consumable_reminder",
                          "manage_consumables", "init", "delete_consumable"],
            description_placeholders={"item_name": self._item_title(current, CONF_CONSUMABLES_LIST)},
        )

    async def async_step_consumable_reminder(self, user_input=None):
        item = self._consumable_current()
        if item is None or self._kind != KIND_ASSET or not self._edit_cons_id:
            return self.async_abort(reason="item_not_found")
        policy = reminder_preferences(item)
        if user_input is not None:
            if not self._reminder_origin or self._reminder_origin[0] != self._edit_cons_id:
                return self.async_abort(reason="consumable_reminder_changed")
            return await self._save_changes(reminder_patch={
                "cons_id": self._edit_cons_id, "expected_revision": self._reminder_origin[1],
                "enabled": user_input["enabled"], "threshold": int(user_input["threshold"]),
            })
        self._reminder_origin = (self._edit_cons_id, policy["revision"])
        return self.async_show_form(
            step_id="consumable_reminder",
            description_placeholders={"item_name": self._item_title(item, CONF_CONSUMABLES_LIST)},
            data_schema=vol.Schema({
                vol.Required("enabled", default=policy["enabled"]): selector.BooleanSelector(),
                vol.Required("threshold", default=policy["threshold"]): _number(minimum=0, maximum=99, step=1),
            }),
            last_step=True,
        )

    async def async_step_edit_consumable_form(self, user_input=None):
        return await self._consumable_form("edit_consumable_form", user_input, add=False)

    async def async_step_manage_consumable(self, user_input=None):
        return await self._consumable_form("manage_consumable", user_input, add=True)

    async def _consumable_form(self, step_id: str, user_input, *, add: bool):
        current = {} if add else self._consumable_current()
        if current is None:
            return self.async_abort(reason="item_not_found")
        prefix = "new_" if add else "edit_"
        if user_input is not None:
            values = _with_appearance(user_input)
            patch = {"name":values[f"{prefix}name"], "price":values[f"{prefix}price"]}
            for key in ("image", "show_on_card"):
                if key in values:
                    patch[key] = values[key]
            if not add:
                return await self._save_changes(item_change=(CONF_CONSUMABLES_LIST, self._edit_cons_id, patch, False))
            self._draft = {**patch, "tracking_mode":values["tracking_mode"]}
            self._tracking_add = True
            return await self._tracking_details()

        schema: dict[Any, Any] = {
            vol.Required(
                f"{prefix}name", default=current.get("name", "")
            ): str,
            vol.Required(
                f"{prefix}price", default=safe_float(current.get("price"))
            ): _number(previous=current.get("price")),
        }
        if add:
            schema[vol.Required("tracking_mode", default=TRACKING_MODE_MANUAL)] = selector.SelectSelector(
                selector.SelectSelectorConfig(options=TRACKING_OPTIONS, mode=selector.SelectSelectorMode.LIST))
        schema[vol.Required("appearance", default=_appearance_defaults(current, child=True))] = _appearance(current, child=True)
        return self.async_show_form(step_id=step_id, data_schema=vol.Schema(schema), last_step=not add)

    async def async_step_consumable_tracking(self, user_input=None):
        current = self._consumable_current()
        if current is None:
            return self.async_abort(reason="item_not_found")
        if user_input is not None:
            self._draft = {"tracking_mode":user_input["tracking_mode"]}
            self._tracking_add = False
            return await self._tracking_details()
        return self.async_show_form(step_id="consumable_tracking", data_schema=vol.Schema({
            vol.Required("tracking_mode", default=current.get("tracking_mode") or (TRACKING_MODE_SMART if current.get(CONF_LINKED_ENTITY) else TRACKING_MODE_MANUAL)): selector.SelectSelector(
                selector.SelectSelectorConfig(options=TRACKING_OPTIONS, mode=selector.SelectSelectorMode.LIST)),
        }), last_step=False)

    async def _tracking_details(self):
        if self._draft["tracking_mode"] == TRACKING_MODE_SMART:
            return await self.async_step_consumable_smart()
        return await self.async_step_consumable_manual()

    async def async_step_consumable_manual(self, user_input=None):
        return await self._tracking_form("consumable_manual", user_input, smart=False)

    async def async_step_consumable_smart(self, user_input=None):
        return await self._tracking_form("consumable_smart", user_input, smart=True)

    async def _tracking_form(self, step_id, user_input, *, smart):
        current = {} if self._tracking_add else self._consumable_current()
        if current is None:
            return self.async_abort(reason="item_not_found")
        errors = {}
        if user_input is not None:
            patch = {**self._draft, **user_input}
            errors = _validate_consumable_input(patch)
        if user_input is not None and not errors:
            start = str(patch.pop("start_date"))
            if self._tracking_add or start != self._tracking_start:
                patch["last_replace"] = start
            if "cycle" in patch:
                patch["cycle"] = int(patch["cycle"])
            if self._tracking_add:
                patch.update(id=f"cons_{uuid.uuid4().hex[:12]}", accumulated_cost=patch["price"], last_detected_reset="")
                return await self._save_changes(item_change=(CONF_CONSUMABLES_LIST, None, patch, False))
            return await self._save_changes(item_change=(CONF_CONSUMABLES_LIST, self._edit_cons_id, patch, False))
        self._tracking_origin = (current.get("last_replace"), current.get("replacement_revision"))
        self._tracking_start = current.get("last_replace") or str(today_local())
        schema = {vol.Required("start_date", default=self._tracking_start): selector.DateSelector()}
        if smart:
            schema[vol.Required(CONF_LINKED_ENTITY, default=current.get(CONF_LINKED_ENTITY, ""))] = selector.EntitySelector()
            schema[vol.Required(CONF_AUTO_RECORD_REPLACEMENT, default=current.get(CONF_AUTO_RECORD_REPLACEMENT, False))] = selector.BooleanSelector()
        else:
            schema[vol.Required("cycle", default=max(1,int(safe_float(current.get("cycle"), 90))))] = _number(minimum=1, step=1)
        return self.async_show_form(step_id=step_id, data_schema=vol.Schema(schema), errors=errors, last_step=True)

    async def async_step_manage_lifecycle(self, user_input=None):
        return await self._lifecycle_form("manage_lifecycle", user_input, child=False)

    async def _lifecycle_form(self, step_id, user_input, *, child):
        options = self._accessory_current() if child else self._latest_options()
        if options is None:
            return self.async_abort(reason="item_not_found")
        if user_input is not None:
            self._lifecycle_child = child
            self._lifecycle_status = user_input[CONF_STATUS]
            if self._lifecycle_status == STATUS_SOLD:
                return await self.async_step_lifecycle_recovery()
            return await self._save_changes(lifecycle_change=(self._lifecycle_status, None))

        self._status_origin = (self._kind, _status_snapshot(options))
        status = legacy_status(options)
        valid = status in allowed_statuses(self._kind, child=child)
        hint = "正常使用和闲置持有继续累计天数，其他状态会冻结天数。选择售出后需填写回收金额。"
        if self._kind == KIND_SERVICE:
            hint = "到期按日期判断。尚未取消时选「正常使用」，已主动取消时选「已取消」。"
        elif self._kind == KIND_ASSET and not child:
            hint += "进入或结束闲置时会记录当日日均费用。"
        if not valid:
            hint = "原状态不适用于当前类型，未自动修改。请核实后再选择。" + hint
        return self.async_show_form(
            step_id=step_id,
            description_placeholders={
                "item_name": self._item_title(options) if child else self.config_entry.title,
                "status": _status_note(options, self._kind, child=child), "hint": hint,
            },
            data_schema=vol.Schema({
                vol.Required(CONF_STATUS, default=status if valid else vol.UNDEFINED): selector.SelectSelector({
                    "options": status_selector_options(self._kind, child=child),
                    "mode": selector.SelectSelectorMode.LIST,
                }),
            }),
            last_step=self._kind == KIND_SERVICE,
        )

    async def async_step_lifecycle_recovery(self, user_input=None):
        if user_input is not None:
            return await self._save_changes(lifecycle_change=(
                self._lifecycle_status, user_input["recovery_amount"],
            ))
        current = self._accessory_current() if self._lifecycle_child else self._latest_options()
        if current is None:
            return self.async_abort(reason="item_not_found")
        amount = current.get(CONF_RECOVERY_AMOUNT)
        return self.async_show_form(
            step_id="lifecycle_recovery",
            description_placeholders={
                "item_name": self._item_title(current) if self._lifecycle_child else self.config_entry.title,
            },
            data_schema=vol.Schema({
                vol.Required(CONF_RECOVERY_AMOUNT, default=safe_float(amount)): _number(previous=amount),
            }),
            last_step=True,
        )
