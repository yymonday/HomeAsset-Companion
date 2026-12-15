"""Append-only service bill adjustments and guarded reversal of a recorded edit."""

from __future__ import annotations

from copy import deepcopy
from datetime import date
from decimal import Decimal, InvalidOperation
import hashlib
import json

from homeassistant.exceptions import ServiceValidationError

from .const import (
    CONF_ACCESSORIES_LIST,
    CONF_CURRENT_PERIOD_COST,
    CONF_EXPIRATION_DATE,
    CONF_FOLLOW_MAIN_RENEWAL,
    CONF_SERVICE_CHARGES,
    CONF_SERVICE_PAYMENTS,
    CONF_SERVICE_PERIOD_MONTHS,
    CONF_TOTAL_PRICE,
)
from .helpers import (
    active_adjustments,
    effective_service_records,
    is_terminal_status,
    legacy_status,
    money_amount,
    safe_date,
    safe_record_list,
)


def bill_money(value, *, historical=False) -> Decimal:
    """Return a currency amount, with an actionable service error."""
    try:
        return money_amount(value, historical=historical)
    except ValueError as err:
        raise ServiceValidationError(str(err)) from err


def resolve_bill(options: dict, bill_id: str) -> tuple[dict, str]:
    matches = [
        (bill, key)
        for field, key in ((CONF_SERVICE_PAYMENTS, "amount"), (CONF_SERVICE_CHARGES, "cost"))
        for bill in effective_service_records(options, field) if bill.get("id") == bill_id
    ]
    if len(matches) != 1:
        raise ServiceValidationError("找不到唯一原账单，旧未追踪费用不能直接调整")
    return matches[0]


def signed_amount(row: dict) -> Decimal:
    """Only a verified legacy balancing correction may carry sub-cent precision."""
    try:
        amount = Decimal(str(row.get("amount")))
        if "legacy_original" in row:
            source = bill_money(row["legacy_original"], historical=True)
            target = bill_money(row.get("corrected_amount"))
            if row.get("operation") != "correction" or source + amount != target:
                raise ServiceValidationError("历史金额更正流水不一致，请先核对")
        else:
            bill_money(abs(amount))
        return amount
    except InvalidOperation as err:
        raise ServiceValidationError("调整流水金额损坏，请先核对") from err


def checked_adjustments(options: dict) -> tuple[list[dict], list[dict]]:
    """Validate before writing. Never filter corrupt rows out of persisted history."""
    rows = options.get("service_adjustments", [])
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise ServiceValidationError("调整流水损坏，请先核对")
    seen = set()
    for row in rows:
        key = row.get("id")
        if not isinstance(key, str) or not key or key in seen or not isinstance(row.get("bill_id"), str):
            raise ServiceValidationError("调整编号缺失或重复，请先核对")
        seen.add(key)
        op = row.get("operation")
        if op == "reversal":
            # The active ledger checks the exact opposite amount, including legacy cents.
            continue
        if op not in ("correction", "refund") or (op == "refund" and signed_amount(row) >= 0):
            raise ServiceValidationError("调整流水类型或退款金额有误，请先核对")
        if op == "correction":
            signed_amount(row)
    try:
        return rows, active_adjustments(rows, strict=True)
    except ValueError as err:
        raise ServiceValidationError(str(err)) from err


def check_total(data: dict, options: dict, active: list[dict], delta: Decimal) -> None:
    gross = bill_money(data.get(CONF_TOTAL_PRICE, 0), historical=True) + bill_money(
        options.get("accumulated_cost", 0), historical=True
    )
    if gross + sum((signed_amount(row) for row in active), Decimal(0)) + delta < 0:
        raise ServiceValidationError("调整将使累计净投入为负，请先核对原始账单")


# Only fields changed by a date correction. Notes, images, prices of other bills,
# independent or canceled benefits and notification receipts are never rewound.
_MAIN_FIELDS = ("service_period_start", CONF_EXPIRATION_DATE, "service_period_days",
                CONF_SERVICE_PERIOD_MONTHS, CONF_CURRENT_PERIOD_COST)
_PERK_FIELDS = ("service_period_start", CONF_EXPIRATION_DATE, CONF_FOLLOW_MAIN_RENEWAL,
                "status", "status_changed_at", "is_retired", "retirement_reason",
                "retirement_date", "recovery_amount")
_DATES = ("paid_at", "period_start", "period_end")


def _fingerprint(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def period_snapshot(options: dict) -> dict:
    """Minimal, private before image for edits which also moved the main period."""
    perks = []
    for item in safe_record_list(options.get(CONF_ACCESSORIES_LIST)):
        if (item.get("id") and item.get(CONF_FOLLOW_MAIN_RENEWAL, True)
                and not is_terminal_status(legacy_status(item))):
            perks.append({key: item[key] for key in ("id", "purchase_date", *_PERK_FIELDS) if key in item})
    return {"main": {key: options[key] for key in _MAIN_FIELDS if key in options}, "perks": perks}


def save_period_change(options: dict, adjustment_id: str, before: dict | None) -> None:
    """Keep undo data with the existing request receipt, off live entities and CSV."""
    result = {"adjustment_id": adjustment_id, "changed_main": before is not None}
    if before is not None:
        payments = safe_record_list(options.get(CONF_SERVICE_PAYMENTS))
        result.update(
            last_payment=payments[-1].get("id"), payment_count=len(payments),
            before=before, before_hash=_fingerprint(before), after_hash=_fingerprint(period_snapshot(options)),
        )
    options["payment_requests"][-1]["result"] = result


def _replace_fields(target: dict, before: dict, fields: tuple) -> None:
    for key in fields:
        if key in before:
            target[key] = before[key]
        else:
            target.pop(key, None)


def _perk_dates(source: dict) -> dict:
    return {"period_start": source.get("service_period_start", source.get("purchase_date", "")),
            "period_end": source.get(CONF_EXPIRATION_DATE, "")}


def _restore_period(options: dict, row: dict, today: date) -> int:
    """Restore only a verified period owned by this adjustment, on a private copy."""
    results = [receipt["result"] for receipt in safe_record_list(options.get("payment_requests"))
               if isinstance(receipt.get("result"), dict)
               and receipt["result"].get("adjustment_id") == row["id"]]
    payments = safe_record_list(options.get(CONF_SERVICE_PAYMENTS))
    if not results:
        # Older versions did not store the original main expiration or gift periods.
        if payments and payments[-1].get("id") != row["bill_id"] and (
            options.get("service_period_start") != row["date_correction"]["after"]["period_start"]
        ):
            return 0
        raise ServiceValidationError("旧更正缺少原账期快照，请在原账单重新更正付款日期")
    if len(results) != 1:
        raise ServiceValidationError("原账期快照重复，请先核对")
    result = results[0]
    if result.get("changed_main") is False and "before" not in result and "after_hash" not in result:
        return 0  # Only an older bill changed, never the main period.
    count = result.get("payment_count")
    if (result.get("changed_main") is not True or not isinstance(result.get("before"), dict)
            or type(count) is not int or count < 1 or not result.get("last_payment")
            or _fingerprint(result.get("before")) != result.get("before_hash")):
        raise ServiceValidationError("原账期快照损坏，请先核对")
    if len(payments) > count and (
        payments[count - 1].get("id") == result["last_payment"]
    ):
        return 0  # A later renewal owns the current expiration and benefits.
    before = result["before"]
    current = period_snapshot(options)
    if (len(payments) != count or not payments
            or payments[-1].get("id") != result.get("last_payment")
            or _fingerprint(current) != result.get("after_hash")):
        raise ServiceValidationError("主账期或赠送权益已变化，无法安全恢复，请核对后重新更正")
    if not isinstance(before.get("main"), dict):
        raise ServiceValidationError("原账期快照损坏，请先核对")
    items = safe_record_list(options.get(CONF_ACCESSORIES_LIST))
    saved = before.get("perks")
    if not isinstance(saved, list) or len(saved) != len(current["perks"]):
        raise ServiceValidationError("赠送权益快照损坏，请先核对")
    changed = 0
    for previous, active in zip(saved, current["perks"], strict=True):
        if not isinstance(previous, dict) or previous.get("id") != active["id"]:
            raise ServiceValidationError("赠送权益标识不一致，请先核对")
        if previous == active:
            continue
        matches = [item for item in items if item.get("id") == previous["id"]]
        if len(matches) != 1:
            raise ServiceValidationError("赠送权益标识重复，请先核对")
        item = matches[0]
        history = item.get("renewal_history", [])
        if not isinstance(history, list):
            raise ServiceValidationError("赠送权益历史损坏，请先核对")
        if _perk_dates(active) != _perk_dates(previous):
            item["renewal_history"] = [*history, {
                "before": _perk_dates(active), "after": _perk_dates(previous),
                "recorded_at": str(today), "source": "main_date_reversal",
            }]
            changed += 1
        _replace_fields(item, previous, _PERK_FIELDS)
    _replace_fields(options, before["main"], _MAIN_FIELDS)
    if current["main"].get(CONF_EXPIRATION_DATE) != options.get(CONF_EXPIRATION_DATE):
        options.pop("expiry_reminder_sent", None)
    return changed

def prepare_reversal(entry, options: dict, bill_id: str, adjustment_id: str, today: date) -> tuple[dict, dict]:
    """Plan an inverse on a private options copy shared by preview and commit."""
    bill, amount_key = resolve_bill(options, bill_id)
    rows, active = checked_adjustments(options)
    related = [item for item in active if item["bill_id"] == bill_id]
    history = [item for item in rows if item["bill_id"] == bill_id]
    if not related or related[-1]["id"] != adjustment_id:
        raise ServiceValidationError("只能撤销这笔账单最近一条仍生效的退款或更正，请刷新明细")
    if any((day := safe_date(item.get("paid_at"))) is None or day > today for item in history):
        raise ServiceValidationError("调整日期无效或晚于今天，请先核对")
    target = related[-1]
    delta = -signed_amount(target)
    original = bill_money(bill.get(amount_key), historical=True)
    if any("legacy_original" in item and bill_money(item["legacy_original"], historical=True) != original
           for item in related):
        raise ServiceValidationError("原账单与历史核对金额不一致，请先核对")
    amount = original + sum((signed_amount(item) for item in related), Decimal(0))
    if amount < 0 or amount + delta < 0:
        raise ServiceValidationError("原账单或撤销后的净额为负，请先核对")
    check_total(entry.data, options, active, delta)
    previous_expiration = options.get(CONF_EXPIRATION_DATE) or ""
    reversal = {"bill_id": bill_id, "reverses_id": adjustment_id, "operation": "reversal",
                "amount": float(delta), "paid_at": str(today)}
    changed_perks = 0
    if "date_correction" in target:
        dates = target["date_correction"]
        if target["operation"] != "correction" or not isinstance(dates, dict):
            raise ServiceValidationError("原日期更正损坏，请先核对")
        old, new = dates.get("before"), dates.get("after")
        prior_options = {**options, "service_adjustments": [r for r in active if r["id"] != adjustment_id]}
        prior, _ = resolve_bill(prior_options, bill_id)
        for version, source in ((old, prior), (new, bill)):
            if (not isinstance(version, dict)
                    or any(not safe_date(version.get(k)) or version.get(k) != source.get(k) for k in _DATES)
                    or safe_date(version["period_end"]) < safe_date(version["period_start"])):
                raise ServiceValidationError("付款日期与原账期记录不一致，请先核对")
        if safe_date(old["paid_at"]) < safe_date(entry.data.get("purchase_date"), date.min):
            raise ServiceValidationError("原付款日期早于当前服务起始日，请先核对")
        reversal["date_correction"] = {"before": deepcopy(new), "after": deepcopy(old)}
        if amount_key == "amount":
            changed_perks = _restore_period(options, target, today)

    preview = {
        "bill_id": bill_id, "adjustment_id": adjustment_id, "operation": target["operation"],
        "previous_amount": str(amount), "restored_amount": str(amount + delta), "delta": str(delta),
        "previous_paid_at": bill.get("paid_at", ""),
        "restored_paid_at": reversal.get("date_correction", {}).get("after", {}).get("paid_at", bill.get("paid_at", "")),
        "previous_expiration": previous_expiration, "expiration_date": options.get(CONF_EXPIRATION_DATE) or "",
        "changed_perks": changed_perks,
    }
    preview["expected_revision"] = _fingerprint([
        entry.entry_id, today, legacy_status(options), bill, history, preview,
        len(safe_record_list(options.get(CONF_SERVICE_PAYMENTS))),
    ])
    return preview, reversal
