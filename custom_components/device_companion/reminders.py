"""Opt-in local expiry reminders, deduplicated across reload and restart."""

from datetime import datetime
from uuid import NAMESPACE_URL, uuid5

from homeassistant.components import persistent_notification
from homeassistant.core import callback
from homeassistant.helpers.event import async_track_time_change
from homeassistant.util import dt as dt_util

from .const import DOMAIN, KIND_ASSET, KIND_SERVICE, STATUS_CANCELED
from .helpers import infer_kind, legacy_status, safe_date, today_local
from .maintenance import WARRANTY_DAYS, WARRANTY_SENT, warranty_state, warranty_targets


async def async_check_expiry(hass, entry):
    """Send the nearest due threshold once; persist only after local delivery."""
    from . import _entry_lock

    async with _entry_lock(hass, entry.entry_id):
        latest = hass.config_entries.async_get_entry(entry.entry_id)
        if latest is None or not latest.options.get("expiry_reminders", False):
            return
        if infer_kind(dict(latest.data)) != KIND_SERVICE or legacy_status(dict(latest.options)) == STATUS_CANCELED:
            return
        expiration = safe_date(latest.options.get("expiration_date"))
        if expiration is None:
            return
        remaining = (expiration - today_local()).days
        if remaining < 0 or remaining > 7:
            return
        threshold = 0 if remaining == 0 else 3 if remaining <= 3 else 7
        options = dict(latest.options)
        sent = options.get("expiry_reminder_sent", {})
        if not isinstance(sent, dict) or sent.get("expiration") != str(expiration):
            sent = {"expiration": str(expiration), "thresholds": []}
        thresholds = sent.get("thresholds", [])
        if not isinstance(thresholds, list):
            thresholds = []
        if threshold in thresholds:
            return
        name = latest.data.get("device_name", "订阅服务")
        message = f"{name} 今天到期，请确认是否续订。" if remaining == 0 else f"{name} 将于 {expiration} 到期，剩余 {remaining} 天。请确认是否续订。"
        persistent_notification.async_create(hass, message, title="HomeAsset Companion · 到期提醒", notification_id=f"{DOMAIN}_expiry_{entry.entry_id}")
        options["expiry_reminder_sent"] = {"expiration": str(expiration), "thresholds": thresholds + [threshold]}
        hass.config_entries.async_update_entry(latest, options=options)


def _notification_id(entry_id: str, target: str) -> str:
    return f"{DOMAIN}_warranty_{entry_id}_{uuid5(NAMESPACE_URL, target).hex}"


def dismiss_warranties(hass, entry):
    """Remove outstanding warranty notices when a record is permanently deleted."""
    sent = entry.options.get(WARRANTY_SENT)
    if isinstance(sent, dict):
        for key in sent:
            persistent_notification.async_dismiss(hass, _notification_id(entry.entry_id, key))


async def async_check_warranty(hass, entry, *, deliver=True):
    """Reconcile active targets, sending at most the closest pending milestone per policy."""
    from . import _entry_lock

    async with _entry_lock(hass, entry.entry_id):
        latest = hass.config_entries.async_get_entry(entry.entry_id)
        if latest is None or infer_kind(latest.data) != KIND_ASSET:
            return
        today = today_local()
        sent = latest.options.get(WARRANTY_SENT, {})
        if not isinstance(sent, dict):
            sent = {}
        updated = {}
        for key, name, record in warranty_targets(latest.data, latest.options):
            policy = warranty_state(record, today)
            remaining = policy["days_left"]
            if not policy["reminders"] or remaining < 0:
                continue
            previous = sent.get(key)
            if (isinstance(previous, dict) and previous.get("revision") == policy["revision"]
                    and previous.get("threshold") in WARRANTY_DAYS):
                updated[key] = previous
            if not deliver or remaining > WARRANTY_DAYS[-1]:
                continue
            threshold = next(day for day in WARRANTY_DAYS if remaining <= day)
            if key in updated and updated[key]["threshold"] <= threshold:
                continue
            message = (f"{name} 的保修今天截止，今天仍在保修期内。" if remaining == 0
                       else f"{name} 的保修将于 {policy['expires_on']} 截止，剩余 {remaining} 天。")
            persistent_notification.async_create(
                hass, message, title="HomeAsset Companion · 保修提醒",
                notification_id=_notification_id(entry.entry_id, key),
            )
            updated[key] = {"revision": policy["revision"], "threshold": threshold}
        for key in sent.keys() - updated.keys():
            persistent_notification.async_dismiss(hass, _notification_id(entry.entry_id, key))
        if sent != updated:
            options = dict(latest.options)
            if updated:
                options[WARRANTY_SENT] = updated
            else:
                options.pop(WARRANTY_SENT, None)
            hass.config_entries.async_update_entry(latest, options=options)


def async_setup_reminders(hass, entry):
    """Register a local 09:00 check with cancellable catch-up on startup."""
    kind = infer_kind(entry.data)
    if kind == KIND_ASSET:
        if not entry.options.get(WARRANTY_SENT) and not any(
            warranty_state(record, today_local())["reminders"]
            for _, _, record in warranty_targets(entry.data, entry.options)
        ):
            return
    elif kind != KIND_SERVICE or not entry.options.get("expiry_reminders", False):
        return
    tasks = set()

    @callback
    def check(_now: datetime | None = None):
        if kind == KIND_ASSET:
            work = async_check_warranty(hass, entry, deliver=_now is not None or dt_util.now().hour >= 9)
        else:
            work = async_check_expiry(hass, entry)
        task = hass.async_create_task(work)
        tasks.add(task)
        task.add_done_callback(tasks.discard)

    @callback
    def cancel():
        for task in tasks:
            task.cancel()
        tasks.clear()

    entry.async_on_unload(async_track_time_change(hass, check, hour=9, minute=0, second=0))
    entry.async_on_unload(cancel)
    if dt_util.now().hour >= 9 or (kind == KIND_ASSET and entry.options.get(WARRANTY_SENT)):
        check()
