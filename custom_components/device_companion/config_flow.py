"""Config flow for HomeAsset Companion."""

from __future__ import annotations

import asyncio
from contextlib import AsyncExitStack
from copy import deepcopy
import math
from typing import Any
import uuid

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.config_entries import ConfigEntry, ConfigFlowResult
from homeassistant.core import callback
from homeassistant.data_entry_flow import section
from homeassistant.helpers import selector

from .const import (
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
    CONF_SCHEMA_VERSION,
    CONF_SERVICE_CHARGES,
    CONF_SERVICE_PAYMENTS,
    CONF_SERVICE_PERIOD_MONTHS,
    CONF_STATUS,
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
    STATUS_SOLD,
    SUB_PERIOD_MONTHS,
    TRACKING_MODE_MANUAL,
    TRACKING_MODE_SMART,
)
from .helpers import (
    add_months_to_date,
    infer_kind,
    legacy_status,
    normalize_status_record,
    safe_date,
    safe_float,
    safe_record_list,
    status_label,
    status_selector_options,
    today_local,
)
from .images import image_lock
from .lifecycle import record_lifecycle_change

ASSET_CATEGORIES = ["数码产品", "生活家电", "交通出行", "其他类别"]
CATEGORY_OPTIONS = [*ASSET_CATEGORIES, "虚拟服务", "纪念珍藏", "纪念事件"]
TRACKING_OPTIONS = [
    {"value": TRACKING_MODE_MANUAL, "label": "手动周期"},
    {"value": TRACKING_MODE_SMART, "label": "关联实体"},
]
SUB_PERIODS = ["1个月", "3个月", "半年", "1年", "自定义"]


class _FiniteNumberSelector(selector.NumberSelector):
    """Retain the native number widget while rejecting non-finite and fractional counts."""

    def __call__(self, value):
        if isinstance(value, bool):
            raise vol.Invalid("请填写有效数字")
        number = super().__call__(value)
        if not math.isfinite(number):
            raise vol.Invalid("数字必须是有限值")
        if self.config.get("step") == 1 and number != int(number):
            raise vol.Invalid("期数或天数必须是整数")
        return number


def _number(*, minimum=0, maximum=None, step=0.01):
    """Use a numeric box, never HA's inferred slider for a financial value."""
    config = {"min": minimum, "step": step, "mode": selector.NumberSelectorMode.BOX}
    if maximum is not None:
        config["max"] = maximum
    return _FiniteNumberSelector(config)


def _with_appearance(user_input):
    """Flatten UI-only sections; section names never enter Config Entry storage."""
    values = dict(user_input)
    appearance = values.pop("appearance", {})
    if isinstance(appearance, dict):
        values.update({key: value for key, value in appearance.items() if key in ("image", CONF_DEVICE_IMAGE, "show_on_card")})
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
                            mode=selector.SelectSelectorMode.DROPDOWN,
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


class DeviceCompanionOptionsFlowHandler(config_entries.OptionsFlow):
    """Manage an existing HomeAsset Companion record."""

    def __init__(self) -> None:
        self._edit_cons_id: str | None = None
        self._edit_acc_id: str | None = None
        self._draft: dict[str, Any] = {}
        self._payment_acc_id: str | None = None

    async def _save_changes(self, *, data_patch=None, options_patch=None, title=None, item_change=None, lifecycle_change=None):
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
            if data_patch:
                data.update(data_patch)
            if options_patch:
                options.update(options_patch)
            if lifecycle_change:
                status, recovery = lifecycle_change
                options = record_lifecycle_change(
                    self.hass, latest, options, status,
                    changed_at=today_local(), recovery_amount=recovery,
                )
            if item_change:
                collection, item_id, patch, delete = item_change
                items = deepcopy(options.get(collection)) if isinstance(options.get(collection), list) else []
                if item_id is None:
                    items.append(deepcopy(patch))
                else:
                    matches = [index for index, item in enumerate(items) if isinstance(item, dict) and item.get("id") == item_id]
                    if len(matches) != 1:
                        return self.async_abort(reason="item_not_found")
                    if delete:
                        items.pop(matches[0])
                    else:
                        items[matches[0]].update(deepcopy(patch))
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
        """Show the context-aware management menu."""
        if self._kind == KIND_EVENT:
            return await self.async_step_edit_basic()

        menu = ["edit_basic"]
        if self._kind == KIND_SERVICE:
            menu.append("manage_perk_select")
        elif self._kind == KIND_MEMORIAL:
            menu.append("manage_mem_select")
        else:
            menu.append("manage_acc_select")
        if self._kind in (KIND_ASSET, KIND_MEMORIAL):
            menu.append("edit_payment")
        if self._kind == KIND_ASSET:
            menu.append("manage_consumables")
        menu.append("manage_lifecycle")
        return self.async_show_menu(step_id="init", menu_options=menu)

    async def async_step_edit_basic(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Edit stable record fields without changing its business kind."""
        data = deepcopy(dict(self.config_entry.data))
        options = self._latest_options()
        kind = self._kind
        errors: dict[str, str] = {}

        if user_input is not None:
            user_input = _with_appearance(user_input)
            data[CONF_DEVICE_NAME] = user_input[CONF_DEVICE_NAME]
            data[CONF_PURCHASE_DATE] = user_input[CONF_PURCHASE_DATE]
            if CONF_DEVICE_IMAGE in user_input:
                data[CONF_DEVICE_IMAGE] = user_input[CONF_DEVICE_IMAGE]
            if kind == KIND_ASSET:
                data[CONF_CATEGORY] = user_input[CONF_CATEGORY]
            data[CONF_TOTAL_PRICE] = max(
                0.0, safe_float(user_input.get(CONF_TOTAL_PRICE, 0.0))
            )

            if kind not in (KIND_EVENT, KIND_SERVICE):
                for key in (CONF_IS_INSTALLMENT, CONF_INSTALLMENT_MONTHS, CONF_INSTALLMENT_INTEREST):
                    if key in user_input:
                        data[key] = user_input[key]

            options[CONF_SYNC_TO_CALENDAR] = user_input.get(
                CONF_SYNC_TO_CALENDAR, options.get(CONF_SYNC_TO_CALENDAR, True)
            )
            if kind == KIND_SERVICE:
                options[CONF_PLAN_MONTHLY_PRICE] = max(
                    0.0, safe_float(user_input.get(CONF_PLAN_MONTHLY_PRICE))
                )
                options[CONF_SERVICE_PERIOD_MONTHS] = max(
                    1,
                    int(
                        safe_float(
                            user_input.get(
                                CONF_SERVICE_PERIOD_MONTHS,
                                SUB_PERIOD_MONTHS.get(
                                    user_input.get(CONF_SUB_PERIOD), 1
                                ),
                            )
                        )
                    ),
                )
            for key in (
                "expiry_reminders",
                CONF_SUB_PERIOD,
                CONF_EXPIRATION_DATE,
                "anniversary_name",
                CONF_STORY,
                CONF_LOCATION,
                "is_wearing",
                CONF_LINKED_PRICE_ENTITY,
                CONF_EARLY_PAYOFF,
                CONF_EARLY_PAYOFF_FEE,
            ):
                if key in user_input:
                    options[key] = user_input[key]

            if kind == KIND_SERVICE:
                period_start = safe_date(data.get(CONF_PURCHASE_DATE), today_local())
                new_expiration = safe_date(options.get(CONF_EXPIRATION_DATE))
                old_expiration = safe_date(self.config_entry.options.get(CONF_EXPIRATION_DATE))
                period_changed = options.get(CONF_SUB_PERIOD) != self.config_entry.options.get(CONF_SUB_PERIOD)
                if options.get(CONF_SUB_PERIOD) == "自定义" and new_expiration is None:
                    errors[CONF_EXPIRATION_DATE] = "expiration_required"
                elif new_expiration and new_expiration < period_start:
                    errors[CONF_EXPIRATION_DATE] = "expiration_before_start"
                elif new_expiration and (new_expiration != old_expiration or period_changed):
                    options["service_period_start"] = str(period_start)
                    options["service_period_days"] = max(1, (new_expiration - period_start).days)

            if not errors:
                title_prefix = "💝 " if kind == KIND_EVENT else ""
                return await self._save_changes(
                    data_patch={key: value for key, value in data.items() if self.config_entry.data.get(key) != value},
                    options_patch={key: value for key, value in options.items() if self.config_entry.options.get(key) != value},
                    title=f"{title_prefix}{user_input[CONF_DEVICE_NAME]}",
                )

        schema: dict[Any, Any] = {
            vol.Required(
                CONF_DEVICE_NAME, default=data.get(CONF_DEVICE_NAME, "")
            ): str,
            vol.Required(
                CONF_PURCHASE_DATE, default=data.get(CONF_PURCHASE_DATE)
            ): selector.DateSelector(),
            vol.Optional(
                CONF_SYNC_TO_CALENDAR,
                default=options.get(CONF_SYNC_TO_CALENDAR, True),
            ): bool,
        }
        if kind == KIND_ASSET:
            schema[
                vol.Required(
                    CONF_CATEGORY, default=data.get(CONF_CATEGORY, "其他类别")
                )
            ] = selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=ASSET_CATEGORIES,
                    mode=selector.SelectSelectorMode.DROPDOWN,
                )
            )

        if kind != KIND_EVENT:
            schema[
                vol.Required(
                    CONF_TOTAL_PRICE,
                    default=safe_float(data.get(CONF_TOTAL_PRICE)),
                )
            ] = _number()
            schema[vol.Required("appearance", default=_appearance_defaults(data, image_key=CONF_DEVICE_IMAGE))] = _appearance(data, image_key=CONF_DEVICE_IMAGE)

        if kind == KIND_SERVICE:
            schema[vol.Optional("expiry_reminders", default=options.get("expiry_reminders", False))] = bool
            schema[
                vol.Required(
                    CONF_SUB_PERIOD,
                    default=options.get(CONF_SUB_PERIOD, "1个月"),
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
            ] = _number()
            schema[
                vol.Required(
                    CONF_SERVICE_PERIOD_MONTHS,
                    default=max(
                        1,
                        int(
                            safe_float(
                                options.get(
                                    CONF_SERVICE_PERIOD_MONTHS,
                                    SUB_PERIOD_MONTHS.get(
                                        options.get(CONF_SUB_PERIOD, "1个月"),
                                        1,
                                    ),
                                )
                            )
                        ),
                    ),
                )
            ] = _number(minimum=1, maximum=120, step=1)
            schema[
                vol.Optional(
                    CONF_EXPIRATION_DATE,
                    default=options.get(CONF_EXPIRATION_DATE, ""),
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
                    default=options.get(CONF_LINKED_PRICE_ENTITY, ""),
                )
            ] = selector.EntitySelector(
                selector.EntitySelectorConfig(domain="sensor")
            )

        return self.async_show_form(
            step_id="edit_basic", data_schema=vol.Schema(schema), errors=errors
        )

    def _accessory_current(self):
        return next((item for item in safe_record_list(self._latest_options().get(CONF_ACCESSORIES_LIST)) if item.get("id") == self._edit_acc_id), None)

    def _consumable_current(self):
        return next((item for item in safe_record_list(self._latest_options().get(CONF_CONSUMABLES_LIST)) if item.get("id") == self._edit_cons_id), None)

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
            vol.Required(CONF_INSTALLMENT_INTEREST, default=safe_float(current.get(CONF_INSTALLMENT_INTEREST))): _number(),
            vol.Required(CONF_EARLY_PAYOFF, default=current.get(CONF_EARLY_PAYOFF, False)): selector.BooleanSelector(),
        }), last_step=False)

    async def async_step_payment_payoff(self, user_input=None):
        if user_input is not None:
            self._draft[CONF_EARLY_PAYOFF_FEE] = user_input[CONF_EARLY_PAYOFF_FEE]
            return await self._save_payment()
        return self.async_show_form(step_id="payment_payoff", data_schema=vol.Schema({
            vol.Required(CONF_EARLY_PAYOFF_FEE, default=safe_float(self._payment_current().get(CONF_EARLY_PAYOFF_FEE))): _number(),
        }), last_step=True)

    async def _save_payment(self):
        if self._payment_acc_id:
            return await self._save_changes(item_change=(CONF_ACCESSORIES_LIST, self._payment_acc_id, self._draft, False))
        data_keys = (CONF_IS_INSTALLMENT, CONF_INSTALLMENT_MONTHS, CONF_INSTALLMENT_INTEREST)
        return await self._save_changes(
            data_patch={key: value for key, value in self._draft.items() if key in data_keys},
            options_patch={key: value for key, value in self._draft.items() if key not in data_keys},
        )

    async def async_step_manage_acc_select(self, user_input=None):
        return await self._select_accessory(
            user_input, add_step="manage_acc_add", edit_step="manage_acc_edit", add_label="录入新配件"
        )

    async def async_step_manage_perk_select(self, user_input=None):
        return await self._select_accessory(
            user_input, add_step="manage_perk_add", edit_step="manage_perk_edit", add_label="录入新权益"
        )

    async def async_step_manage_mem_select(self, user_input=None):
        return await self._select_accessory(
            user_input, add_step="manage_mem_add", edit_step="manage_mem_edit", add_label="录入新纪念单品"
        )

    async def _select_accessory(self, user_input, *, add_step, edit_step, add_label):
        accessories = safe_record_list(self._latest_options().get(CONF_ACCESSORIES_LIST))
        if user_input is not None:
            if user_input["selected_item"] == "ADD_NEW":
                return await getattr(self, f"async_step_{add_step}")()
            self._edit_acc_id = user_input["selected_item"]
            return await self.async_step_accessory_actions()
        select_options = [{"value": "ADD_NEW", "label": f"➕ {add_label}"}]
        select_options.extend(
            {
                "value": item["id"],
                "label": f"{item.get('name', '未命名')} · {status_label(legacy_status(item))}",
            }
            for item in accessories
        )
        return self.async_show_form(
            step_id=add_step.replace("_add", "_select"),
            data_schema=vol.Schema(
                {
                    vol.Required("selected_item", default="ADD_NEW"): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=select_options,
                            mode=selector.SelectSelectorMode.DROPDOWN,
                        )
                    )
                }
            ),
        )

    async def async_step_accessory_actions(self, user_input=None):
        item = self._accessory_current()
        if item is None:
            return self.async_abort(reason="item_not_found")
        step = "manage_perk_edit" if self._kind == KIND_SERVICE else "manage_mem_edit" if self._kind == KIND_MEMORIAL else "manage_acc_edit"
        menu = [step]
        if self._kind == KIND_ASSET:
            menu.append("accessory_payment")
        menu.extend(["accessory_status", "delete_accessory"])
        return self.async_show_menu(step_id="accessory_actions", menu_options=menu, description_placeholders={"item_name": str(item.get("name", "附属项目"))})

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
        accessories = safe_record_list(options.get(CONF_ACCESSORIES_LIST))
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
            vol.Required("price", default=safe_float(current.get("price"))): _number(),
            vol.Required(
                "purchase_date", default=current.get("purchase_date", str(today_local()))
            ): selector.DateSelector(),
            vol.Required("appearance", default=_appearance_defaults(current, child=True)): _appearance(current, child=True),
        }
        if kind == KIND_SERVICE:
            schema[vol.Optional(CONF_FOLLOW_MAIN_RENEWAL, default=current.get(CONF_FOLLOW_MAIN_RENEWAL, True))] = bool
        elif kind == KIND_MEMORIAL:
            schema[
                vol.Optional("is_wearing", default=current.get("is_wearing", False))
            ] = bool
        elif add:
            schema[vol.Required(CONF_IS_INSTALLMENT, default=False)] = selector.BooleanSelector()
        return self.async_show_form(step_id=step_id, data_schema=vol.Schema(schema), last_step=not add and kind != KIND_SERVICE)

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
        item = next((item for item in safe_record_list(self._latest_options().get(collection)) if item.get("id") == item_id), None)
        if item is None:
            return self.async_abort(reason="item_not_found")
        errors = {}
        if user_input is not None:
            if user_input.get("confirm_delete"):
                return await self._save_changes(item_change=(collection, item_id, {}, True))
            errors["base"] = "confirmation_required"
        return self.async_show_form(step_id=step_id, data_schema=vol.Schema({
            vol.Required("confirm_delete", default=False): selector.BooleanSelector(),
        }), errors=errors, description_placeholders={"item_name":str(item.get("name", "此项目"))}, last_step=True)

    async def async_step_edit_consumable_select(self, user_input=None):
        consumables = safe_record_list(self._latest_options().get(CONF_CONSUMABLES_LIST))
        if not consumables:
            return await self.async_step_manage_consumables()
        if user_input is not None:
            self._edit_cons_id = user_input["selected_consumable"]
            return await self.async_step_consumable_actions()
        return self.async_show_form(
            step_id="edit_consumable_select",
            data_schema=vol.Schema(
                {
                    vol.Required("selected_consumable"): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=[
                                {
                                    "value": item["id"],
                                    "label": f"{item.get('name', '耗材')} · ￥{safe_float(item.get('price')):.2f}",
                                }
                                for item in consumables
                            ],
                            mode=selector.SelectSelectorMode.DROPDOWN,
                        )
                    )
                }
            ),
        )

    async def async_step_manage_consumables(self, user_input=None):
        menu = ["manage_consumable"]
        if safe_record_list(self._latest_options().get(CONF_CONSUMABLES_LIST)):
            menu.append("edit_consumable_select")
        return self.async_show_menu(step_id="manage_consumables", menu_options=menu)

    async def async_step_consumable_actions(self, user_input=None):
        current = self._consumable_current()
        if current is None:
            return self.async_abort(reason="item_not_found")
        return self.async_show_menu(step_id="consumable_actions",
            menu_options=["edit_consumable_form", "consumable_tracking", "delete_consumable"],
            description_placeholders={"item_name":str(current.get("name", "耗材"))})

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
            ): _number(),
            vol.Required("appearance", default=_appearance_defaults(current, child=True)): _appearance(current, child=True),
        }
        if add:
            schema[vol.Required("tracking_mode", default=TRACKING_MODE_MANUAL)] = selector.SelectSelector(
                selector.SelectSelectorConfig(options=TRACKING_OPTIONS, mode=selector.SelectSelectorMode.LIST))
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
            patch["last_replace"] = str(patch.pop("start_date"))
            if "cycle" in patch:
                patch["cycle"] = int(patch["cycle"])
            if self._tracking_add:
                patch.update(id=f"cons_{uuid.uuid4().hex[:12]}", accumulated_cost=patch["price"], last_detected_reset="")
                return await self._save_changes(item_change=(CONF_CONSUMABLES_LIST, None, patch, False))
            return await self._save_changes(item_change=(CONF_CONSUMABLES_LIST, self._edit_cons_id, patch, False))
        schema = {vol.Required("start_date", default=current.get("last_replace", str(today_local()))): selector.DateSelector()}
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
            return await self._save_lifecycle()

        return self.async_show_form(
            step_id=step_id,
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_STATUS, default=legacy_status(options)
                    ): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=status_selector_options(self._kind, child=child),
                            mode=selector.SelectSelectorMode.DROPDOWN,
                        )
                    ),
                }
            ),
            last_step=False,
        )

    async def async_step_lifecycle_recovery(self, user_input=None):
        if user_input is not None:
            return await self._save_lifecycle(user_input["recovery_amount"])
        current = self._accessory_current() if self._lifecycle_child else self._latest_options()
        return self.async_show_form(step_id="lifecycle_recovery", data_schema=vol.Schema({
            vol.Required("recovery_amount", default=safe_float((current or {}).get("recovery_amount"))): _number(),
        }), last_step=True)

    async def _save_lifecycle(self, recovery=None):
        if not self._lifecycle_child:
            return await self._save_changes(lifecycle_change=(
                self._lifecycle_status, recovery
            ))
        current = self._accessory_current() if self._lifecycle_child else self._latest_options()
        if current is None:
            return self.async_abort(reason="item_not_found")
        normalized = normalize_status_record(current, self._lifecycle_status, changed_at=today_local(), recovery_amount=recovery)
        patch = {key: value for key, value in normalized.items() if current.get(key) != value}
        # Reactivation must remove the former freeze date, not merely stop showing it.
        if not normalized.get("is_retired") and current.get("retirement_date"):
            patch["retirement_date"] = ""
        if self._lifecycle_child:
            return await self._save_changes(item_change=(CONF_ACCESSORIES_LIST, self._edit_acc_id, patch, False))
        return await self._save_changes(options_patch=patch)
