"""Shared consumable readings and per-item reminder preferences."""

from __future__ import annotations

from datetime import date
import math
from typing import Any
import uuid

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError

from .const import (
    CONF_AUTO_RECORD_REPLACEMENT,
    CONF_CONSUMABLES_LIST,
    CONF_LINKED_ENTITY,
    KIND_ASSET,
    TRACKING_MODE_SMART,
)
from .helpers import infer_kind, safe_date, safe_float, safe_int, safe_record_list

LOW_REMINDER = "low_reminder"
DEFAULT_THRESHOLD = 10
RESET_LOW_LIMIT = 20
PENDING_SOURCE = "replacement_pending_source"
UNAVAILABLE_STATES = {"unknown", "unavailable", "none", ""}


def is_smart(item: dict) -> bool:
    """Explicit manual mode wins; infer linked tracking only for legacy records."""
    mode = item.get("tracking_mode")
    return mode == TRACKING_MODE_SMART or (not mode and bool(item.get(CONF_LINKED_ENTITY)))


def linked_source(item: dict) -> str:
    linked = item.get(CONF_LINKED_ENTITY)
    return linked if is_smart(item) and isinstance(linked, str) else ""


def _policy(item: dict) -> dict:
    policy = item.get(LOW_REMINDER)
    return policy if isinstance(policy, dict) else {}


def reminder_preferences(item: dict) -> dict:
    """Read preferences without creating defaults in old config entries."""
    policy = _policy(item)
    threshold = policy.get("threshold", DEFAULT_THRESHOLD)
    valid = type(threshold) is int and 0 <= threshold < 100
    return {
        "enabled": policy.get("enabled") is True and valid,
        "threshold": threshold if valid else DEFAULT_THRESHOLD,
        "revision": policy.get("revision") or "0",
    }


def set_reminder(data, options, *, cons_id: str, enabled: bool, threshold: int, expected_revision: str) -> bool:
    """Compare only preference revisions so replacement and unrelated edits can merge."""
    if infer_kind(data) != KIND_ASSET:
        raise ServiceValidationError("只有实体设备的耗材支持低余量提醒")
    matches = [it for it in safe_record_list(options.get(CONF_CONSUMABLES_LIST))
               if it.get("id") == cons_id]
    if not cons_id or len(matches) != 1:
        raise ServiceValidationError("找不到唯一的耗材，请刷新设备详情")
    item = matches[0]
    current = reminder_preferences(item)
    if type(threshold) is not int or not 0 <= threshold < 100 or type(enabled) is not bool:
        raise ServiceValidationError("提醒阈值必须是 0 至 99 的整数")
    if (enabled, threshold) == (current["enabled"], current["threshold"]):
        return False
    if expected_revision != current["revision"]:
        raise ServiceValidationError("这项耗材的提醒已改变，请重新打开设置核对")
    item[LOW_REMINDER] = {
        **_policy(item), "enabled": enabled, "threshold": threshold, "revision": uuid.uuid4().hex,
    }
    return True


def waiting_for_reset(item: dict) -> bool:
    """A manually confirmed replacement may precede the device's actual reset."""
    source = linked_source(item)
    return bool(source and item.get(PENDING_SOURCE) == source)


def mark_manual_replacement(item: dict) -> None:
    """Persist confirmation atomically. Recheck the live source after the entry reloads."""
    source = linked_source(item)
    if source and (reminder_preferences(item)["enabled"] or item.get(CONF_AUTO_RECORD_REPLACEMENT)):
        item[PENDING_SOURCE] = source


def smart_percent(value: Any) -> float | None:
    """An out-of-range value cannot prove depletion or a reset."""
    if isinstance(value, bool):
        return None
    try:
        reading = float(value)
    except (ValueError, TypeError, OverflowError):
        return None
    return reading if math.isfinite(reading) and 0 <= reading <= 100 else None


def consumable_metrics(hass: HomeAssistant, item: dict, today: date) -> dict[str, Any]:
    smart = is_smart(item)
    price = max(0.0, safe_float(item.get("price")))
    last_replace = safe_date(item.get("last_replace"))
    elapsed = (today - last_replace).days if last_replace else 0
    raw_cycle = item.get("cycle")
    cycle = max(0, safe_int(raw_cycle))
    if isinstance(raw_cycle, bool) or safe_float(raw_cycle) != cycle:
        cycle = 0
    policy = reminder_preferences(item)
    threshold = policy["threshold"] if policy["enabled"] else DEFAULT_THRESHOLD

    percent = None
    current_daily = 0.0
    source_state = ""
    level = "unavailable"
    if smart:
        linked_id = linked_source(item)
        state = hass.states.get(linked_id) if linked_id else None
        normalized = str(state.state).strip().lower() if state is not None else ""
        if normalized in UNAVAILABLE_STATES:
            remain = "实体不可用"
        else:
            source_state = state.state
            if normalized in ("on", "off"):
                percent = 0.0 if normalized == "on" else 100.0
                remain = "已耗尽" if normalized == "on" else "状态正常"
                current_daily = price / cycle if cycle > 0 else 0.0
            else:
                percent = smart_percent(source_state)
                if percent is None:
                    remain = "读数异常"
                else:
                    remain = "实体同步"
                    current_daily = price * ((100.0 - percent) / 100.0) / max(1, elapsed)
        if percent is not None:
            # While the source is still in the reset detector's low range, a later
            # jump to full may be the replacement that was already recorded.
            if waiting_for_reset(item) and percent <= max(threshold, RESET_LOW_LIMIT):
                level = "waiting"
            else:
                level = "empty" if percent == 0 else "low" if percent <= threshold else "normal"
    elif not last_replace or elapsed < 0 or not cycle:
        remain = "请核对启用日和周期"
    else:
        # A day-one replacement starts full. Compare actual days before rounding for display.
        remaining_days = max(0, cycle - elapsed)
        percent = round(remaining_days / cycle * 100)
        if remaining_days and not percent:
            percent = max(0.01, round(remaining_days / cycle * 100, 2))
        remain = f"{remaining_days} 天"
        current_daily = price / cycle
        if not remaining_days:
            level = "empty"
        else:
            level = "low" if remaining_days * 100 <= cycle * threshold else "normal"

    return {
        "id": item.get("id", ""),
        "name": item.get("name", "耗材"),
        "price": price,
        "image": item.get("image", ""),
        "show_on_card": item.get("show_on_card", True),
        "remain": remain,
        "percent": percent,
        "daily_cost": round(current_daily, 2),
        "current_daily_cost": round(current_daily, 4),
        "is_smart": smart,
        "tracking_available": percent is not None,
        "source_state": source_state,
        "replacement_due": level in ("low", "empty"),
        LOW_REMINDER: {**policy, "status": level},
        "auto_record_replacement": item.get(CONF_AUTO_RECORD_REPLACEMENT, False),
        "last_replace": str(last_replace or today),
        "replacement_revision": item.get("replacement_revision", "0"),
        "last_replacement_request_id": item.get("last_replacement_request_id", ""),
        "accumulated_cost": max(0.0, safe_float(item.get("accumulated_cost", price))),
    }
