"""Per-consumable local notices. Only transitions change the persisted delivery state."""

from __future__ import annotations

from collections import Counter
from copy import deepcopy
from uuid import NAMESPACE_URL, uuid5

from homeassistant.components import persistent_notification
from homeassistant.core import callback
from homeassistant.helpers.event import async_track_state_change_event, async_track_time_change
from homeassistant.util import dt as dt_util

from .const import CONF_CONSUMABLES_LIST, CONF_DEVICE_NAME, DOMAIN, KIND_ASSET, STATUS_ACTIVE
from .consumables import (
    LOW_REMINDER,
    PENDING_SOURCE,
    consumable_metrics,
    is_smart,
    linked_source,
    reminder_preferences,
    waiting_for_reset,
)
from .helpers import infer_kind, legacy_status, safe_record_list, today_local

SENT = "consumable_reminders_sent"
RECOVERY_MARGIN = 5


def _notification_id(entry_id, key):
    return f"{DOMAIN}_low_{entry_id}_{uuid5(NAMESPACE_URL, key).hex}"


def _sent(options):
    value = options.get(SENT)
    return value if isinstance(value, dict) else {}


def dismiss_consumables(hass, entry):
    """Only remove this entry's low-level notices, never possible-replacement notices."""
    for key in _sent(entry.options):
        if isinstance(key, str):
            persistent_notification.async_dismiss(hass, _notification_id(entry.entry_id, key))


def _targets(data, options):
    if infer_kind(data) != KIND_ASSET or legacy_status(options) != STATUS_ACTIVE:
        return
    items = safe_record_list(options.get(CONF_CONSUMABLES_LIST))
    ids = Counter(item["id"] for item in items if isinstance(item.get("id"), str))
    for item in items:
        key = item.get("id")
        if (isinstance(key, str) and key and ids[key] == 1
                and (reminder_preferences(item)["enabled"] or waiting_for_reset(item))):
            yield item


def _next_marker(item, metrics, prior, deliver_manual):
    """A brief disconnect or a small rebound must not start another low-level cycle."""
    policy = metrics[LOW_REMINDER]
    level, threshold = policy["status"], policy["threshold"]
    source = linked_source(item) if metrics["is_smart"] else "manual"
    cycle = {"source": source, "revision": metrics["replacement_revision"]}
    if (not isinstance(prior, dict) or prior.get("stage") not in ("low", "empty")
            or any(prior.get(k) != v for k, v in cycle.items())):
        prior = None
    if level == "waiting":
        return None, False
    if level == "unavailable":
        return prior, False
    if level == "normal":
        if (prior and metrics["is_smart"] and prior.get("threshold") == threshold
                and metrics["percent"] < min(100, threshold + RECOVERY_MARGIN)):
            return {**prior, "quiet": True}, False
        return None, False
    if not metrics["is_smart"] and not deliver_manual:
        return prior, False
    if prior and (prior["stage"] == "empty" or prior["stage"] == level):
        return prior, False
    return {**cycle, "stage": level, "threshold": threshold}, True


async def async_check_consumables(hass, entry):
    """Fold all targets under the shared lock using the latest readings and revisions."""
    from . import _entry_lock

    async with _entry_lock(hass, entry.entry_id):
        latest = hass.config_entries.async_get_entry(entry.entry_id)
        if latest is None:
            return
        today, deliver_manual = today_local(), dt_util.now().hour >= 9
        previous = _sent(latest.options)
        updated = {}
        recovered = set()
        for item in _targets(latest.data, latest.options):
            key = item["id"]
            metrics = consumable_metrics(hass, item, today)
            if waiting_for_reset(item) and metrics[LOW_REMINDER]["status"] == "normal":
                recovered.add(key)
            if not metrics[LOW_REMINDER]["enabled"]:
                continue
            marker, send = _next_marker(item, metrics, previous.get(key), deliver_manual)
            if marker is None:
                continue
            if send:
                name = f"{latest.data.get(CONF_DEVICE_NAME, '设备')} · {metrics['name']}"
                if metrics["is_smart"]:
                    detail = f"设备上报剩余 {metrics['percent']:g}%"
                else:
                    detail = f"按周期估算剩余 {metrics['remain']}"
                if marker["stage"] == "empty":
                    title = "耗材已耗尽" if metrics["is_smart"] else "耗材更换周期已到"
                else:
                    title = "耗材余量偏低"
                guidance = ("已开启自动记账，换新后请先核对费用。"
                            if metrics["is_smart"] and metrics["auto_record_replacement"]
                            else "请核对实际使用情况，更换后在详情卡登记。")
                persistent_notification.async_create(
                    hass, f"{name}，{detail}。{guidance}",
                    title=f"HomeAsset Companion · {title}",
                    notification_id=_notification_id(entry.entry_id, key),
                )
            updated[key] = marker
        for key, old in previous.items():
            if not isinstance(key, str) or (isinstance(old, dict) and old.get("quiet")):
                continue
            if key not in updated or updated[key].get("quiet"):
                persistent_notification.async_dismiss(hass, _notification_id(entry.entry_id, key))
        if previous == updated and not recovered:
            return
        options = dict(latest.options)
        if recovered:
            items = deepcopy(options[CONF_CONSUMABLES_LIST])
            for item in safe_record_list(items):
                if isinstance(item.get("id"), str) and item["id"] in recovered:
                    item.pop(PENDING_SOURCE, None)
            options[CONF_CONSUMABLES_LIST] = items
        if updated:
            options[SENT] = updated
        else:
            options.pop(SENT, None)
        hass.config_entries.async_update_entry(latest, options=options)


def async_setup_consumable_reminders(hass, entry):
    """Share one source subscription and one manual timer across enabled targets."""
    targets = list(_targets(entry.data, entry.options))
    if not targets and not _sent(entry.options):
        return
    pending = None

    @callback
    def check(_event=None):
        nonlocal pending
        if pending is None or pending.done():
            pending = hass.async_create_task(async_check_consumables(hass, entry))

    @callback
    def cancel():
        if pending is not None and not pending.done():
            pending.cancel()

    sources = {source for item in targets if (source := linked_source(item))}
    if sources:
        entry.async_on_unload(async_track_state_change_event(hass, list(sources), check))
    if any(not is_smart(item) for item in targets):
        entry.async_on_unload(async_track_time_change(hass, check, hour=9, minute=0, second=0))
    entry.async_on_unload(cancel)
    check()
