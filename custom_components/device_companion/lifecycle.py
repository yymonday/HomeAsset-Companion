"""Append-only daily-cost observations at explicit idle boundaries.

Call only while holding the entry write lock. Setup, migration and reads never
create observations: current prices cannot reconstruct a past daily cost.
"""

from __future__ import annotations

from copy import deepcopy
from datetime import date
from types import SimpleNamespace
import uuid

from .const import (
    CONF_LIFECYCLE_COST_HISTORY,
    CONF_STATUS_CHANGED_AT,
    KIND_ASSET,
    STATUS_IDLE,
)
from .helpers import infer_kind, legacy_status, normalize_status_record, safe_date, safe_record_list


def record_lifecycle_change(hass, entry, options: dict, status: str, *,
                            changed_at: date, recovery_amount=None) -> dict:
    """Normalize status and atomically append an immutable main-asset snapshot."""
    previous = legacy_status(options)
    result = normalize_status_record(
        options, status, changed_at=changed_at, recovery_amount=recovery_amount
    )
    if (infer_kind(dict(entry.data)) != KIND_ASSET or previous == status
            or STATUS_IDLE not in (previous, status)):
        return result

    history = deepcopy(safe_record_list(options.get(CONF_LIFECYCLE_COST_HISTORY)))
    # Preserve only a provable old idle boundary, never a guessed past price.
    if previous == STATUS_IDLE:
        old_date = safe_date(options.get(CONF_STATUS_CHANGED_AT))
        old_date_text = str(old_date) if old_date else ""
        if not any(node.get("to_status") == STATUS_IDLE
                   and node.get("changed_at", "") == old_date_text for node in history):
            history.append({
                "id": uuid.uuid4().hex,
                "changed_at": old_date_text,
                "from_status": None,
                "to_status": STATUS_IDLE,
                "historical_daily_cost": None,
                "legacy": True,
            })

    # Reuse the exact entity calculation (including each accessory's own days),
    # not a stale HA state and not total net investment / main holding days.
    # This detached calculator is never registered and creates no listeners.
    from .sensor import DeviceCompanionSensor

    calculator = DeviceCompanionSensor(SimpleNamespace(
        entry_id=entry.entry_id, data=entry.data, options=result
    ))
    calculator.hass = hass
    _, attributes = calculator._compute(today=changed_at)
    history.append({
        "id": uuid.uuid4().hex,
        "changed_at": str(changed_at),
        "from_status": previous,
        "to_status": status,
        "historical_daily_cost": attributes["historical_daily_cost"],
    })
    result[CONF_LIFECYCLE_COST_HISTORY] = history
    return result
