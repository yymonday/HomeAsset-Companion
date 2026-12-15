"""Physical-device repairs and independent, inclusive warranty dates."""

from __future__ import annotations

from collections import Counter
from copy import deepcopy
from datetime import date
from decimal import Decimal
import uuid

from homeassistant.exceptions import ServiceValidationError

from .const import (
    CONF_ACCESSORIES_LIST,
    CONF_DEVICE_NAME,
    CONF_PURCHASE_DATE,
    CONF_STATUS_CHANGED_AT,
    KIND_ASSET,
)
from .helpers import (
    infer_kind,
    is_terminal_status,
    legacy_status,
    money_amount,
    safe_date,
    safe_record_list,
)

WARRANTY = "warranty"
WARRANTY_SENT = "warranty_reminders_sent"
REPAIRS = "repair_history"
REMOVED = "removed_repair_targets"
WARRANTY_DAYS = (0, 1, 7, 30)


def _warranty(record: dict) -> dict:
    value = record.get(WARRANTY)
    return value if isinstance(value, dict) else {}


def warranty_end(record: dict) -> date | None:
    end = safe_date(_warranty(record).get("expires_on"))
    return end if end and end < date.max else None


def warranty_state(record: dict, today: date) -> dict:
    """The end day is covered. Missing dates are distinct from expired coverage."""
    policy = _warranty(record)
    end = warranty_end(record)
    days = (end - today).days if end else None
    if days is None:
        phase = "invalid" if policy.get("expires_on") else "unset"
    elif days < 0:
        phase = "expired"
    elif days == 0:
        phase = "due_today"
    elif days <= WARRANTY_DAYS[-1]:
        phase = "expiring"
    else:
        phase = "covered"
    return {
        "expires_on": str(end) if end else "",
        "days_left": days,
        "status": phase,
        "reminders": bool(end and policy.get("reminders") is True),
        "revision": policy.get("revision") or "0",
    }


def warranty_targets(data: dict, options: dict):
    """Yield eligible targets for one calendar and one per-entry notification timer."""
    if infer_kind(data) != KIND_ASSET or is_terminal_status(legacy_status(options)):
        return
    name = data.get(CONF_DEVICE_NAME, "设备")
    if _warranty(options).get("expires_on"):
        yield "main", name, options
    items = safe_record_list(options.get(CONF_ACCESSORIES_LIST))
    ids = Counter(item.get("id") for item in items if isinstance(item.get("id"), str))
    for item in items:
        key = item.get("id")
        if (not isinstance(key, str) or not key or ids[key] != 1
                or is_terminal_status(legacy_status(item)) or not _warranty(item).get("expires_on")):
            continue
        yield f"acc:{key}", f"{name} · {item.get('name', '配件')}", item


def update_warranty(record: dict, purchase, *, expected_revision: str,
                    expires_on: date | None, reminders: bool, clear: bool) -> bool:
    """Apply a guarded date edit. A cleared policy keeps its revision to prevent ABA edits."""
    current = _warranty(record)
    if expected_revision != (current.get("revision") or "0"):
        raise ServiceValidationError("保修资料已变化，请重新打开保修设置")
    if clear:
        if expires_on is not None or reminders:
            raise ServiceValidationError("清除保修时不能同时设置日期或开启提醒")
    elif not expires_on or expires_on >= date.max or expires_on < safe_date(purchase, date.min):
        raise ServiceValidationError("请填写有效保修截止日，不能早于购入日期")
    day = str(expires_on) if expires_on else ""
    if day == current.get("expires_on", "") and reminders == current.get("reminders", False):
        return False
    record[WARRANTY] = {"expires_on": day, "reminders": reminders, "revision": uuid.uuid4().hex}
    return True


def _target(options: dict, accessory_id: str) -> dict:
    if not accessory_id:
        return options
    matches = [item for item in safe_record_list(options.get(CONF_ACCESSORIES_LIST))
               if item.get("id") == accessory_id]
    if len(matches) != 1:
        raise ServiceValidationError("找不到唯一的配件，请刷新设备详情")
    return matches[0]


class RepairLedger:
    """Fold revisions in append order. An edit replaces one amount, never adds a second repair."""

    def __init__(self, options: dict) -> None:
        source = options.get(REPAIRS, [])
        self.history = safe_record_list(source)
        self.invalid = not isinstance(source, list) or len(source) != len(self.history)
        self.latest: dict[str, dict] = {}
        seen = set()
        for row in self.history:
            key, revision = row.get("repair_id"), row.get("id")
            if (not isinstance(key, str) or not key or not isinstance(revision, str)
                    or not revision or revision in seen or not isinstance(row.get("accessory_id"), str)
                    or not safe_date(row.get("repaired_on")) or not safe_date(row.get("recorded_at"))
                    or not isinstance(row.get("covered"), bool)
                    or any(not isinstance(row.get(k), str) or not row[k].strip() for k in ("fault", "work"))):
                self.invalid = True
                continue
            previous = self.latest.get(key)
            if previous is None:
                valid = row.get("operation") == "record" and revision == key
            else:
                valid = (previous["operation"] != "void" and row.get("operation") in ("correct", "void")
                         and isinstance(row.get("reason"), str) and bool(row["reason"].strip())
                         and row.get("previous_id") == previous["id"]
                         and row["accessory_id"] == previous["accessory_id"])
            try:
                fee = money_amount(row.get("cost"))
            except ValueError:
                self.invalid = True
                continue
            if not valid or (row.get("covered") and fee):
                self.invalid = True
                continue
            seen.add(revision)
            self.latest[key] = row

        self.counts: Counter[str] = Counter()
        self.costs: dict[str, Decimal] = {}
        for row in self.latest.values():
            if row["operation"] != "void":
                target = row["accessory_id"]
                self.counts[target] += 1
                self.costs[target] = self.costs.get(target, Decimal(0)) + Decimal(str(row["cost"]))

    @property
    def revision(self) -> str:
        return self.history[-1].get("id", "0") if self.history else "0"

    def target_totals(self, key: str) -> dict:
        return {"repair_count": self.counts[key], "repair_cost": float(self.costs.get(key, 0))}

    def attributes(self) -> dict:
        return {
            "repair_count": sum(self.counts.values()),
            "repair_cost": float(sum(self.costs.values(), Decimal(0))),
            "repair_revision": self.revision,
            "repair_history_invalid": self.invalid,
            REPAIRS: deepcopy(self.history),
        }


def preserve_removed_repairs(options: dict, item: dict, today: date) -> None:
    """Freeze the former accessory's holding days without deleting its repair audit."""
    key = item.get("id")
    if not isinstance(key, str) or not key:
        return
    if not any(row.get("accessory_id") == key for row in safe_record_list(options.get(REPAIRS))):
        return
    end = today
    if is_terminal_status(legacy_status(item)):
        end = safe_date(item.get(CONF_STATUS_CHANGED_AT) or item.get("retirement_date"), today)
    if not isinstance(options.get(REMOVED, {}), dict):
        raise ServiceValidationError("配件维修归档不完整，未删除配件")
    options.setdefault(REMOVED, {})[key] = {
        "name": item.get("name", "配件"), "purchase_date": item.get(CONF_PURCHASE_DATE),
        "closed_on": str(end),
    }


def apply_maintenance(data: dict, options: dict, service: str, fields: dict, today: date) -> None:
    """Mutate a private locked snapshot after the idempotency check."""
    if infer_kind(data) != KIND_ASSET:
        raise ServiceValidationError("只有实体设备和配件支持维修与保修管理")
    target_id = fields.get("accessory_id", "")
    if service == "set_warranty":
        record = _target(options, target_id)
        purchase = (record if target_id else data).get(CONF_PURCHASE_DATE)
        current = _warranty(record)
        update_warranty(
            record, purchase, expected_revision=fields["expected_revision"],
            expires_on=fields.get("expires_on"), clear=fields.get("clear", False),
            reminders=fields.get("reminders", False if fields.get("clear") else current.get("reminders", False)),
        )
        return

    ledger = RepairLedger(options)
    if ledger.invalid:
        raise ServiceValidationError("维修历史不完整，请先核对原始记录")
    event_id = f"repair_{uuid.uuid4().hex}"
    if service == "record_repair":
        if fields.get("expected_revision", ledger.revision) != ledger.revision:
            raise ServiceValidationError("维修记录已更新，请检查是否已经登记")
        record = _target(options, target_id)
        target_name = record.get("name", "配件") if target_id else data.get(CONF_DEVICE_NAME, "主体")
        row = {"operation": "record", "repair_id": event_id, "accessory_id": target_id,
               "target_name": target_name}
    else:
        prior = ledger.latest.get(fields["repair_id"])
        if prior is None or prior["operation"] == "void":
            raise ServiceValidationError("维修记录不存在或已撤销")
        if fields["expected_revision"] != prior["id"]:
            raise ServiceValidationError("维修记录已更改，请重新打开后核对")
        target_id = prior["accessory_id"]
        row = {**prior, "previous_id": prior["id"], "reason": fields["reason"],
               "operation": "void" if service == "void_repair" else "correct"}
        if service == "correct_repair":
            removed = options.get(REMOVED)
            if target_id and isinstance(removed, dict) and target_id in removed:
                record = removed[target_id]
                if not isinstance(record, dict) or not safe_date(record.get("closed_on")):
                    raise ServiceValidationError("原配件的停用日期无法核对，请检查维修归档")
            else:
                record = _target(options, target_id)

    if service != "void_repair":
        purchase = safe_date((record if target_id else data).get(CONF_PURCHASE_DATE))
        day = fields["repaired_on"]
        if purchase is None or not purchase <= day <= today:
            raise ServiceValidationError("维修日期须在购入日至今天之间，请核对购入日期")
        for source in (options, record):
            end = safe_date(source.get("closed_on"))
            if is_terminal_status(legacy_status(source)):
                end = safe_date(source.get(CONF_STATUS_CHANGED_AT) or source.get("retirement_date"))
            if end and day > end:
                raise ServiceValidationError("维修日期不能晚于设备或配件的停用日期")
        details = {"repaired_on": str(day), "fault": fields["fault"], "work": fields["work"],
                   "cost": fields["cost"], "covered": fields["covered"]}
        if details["covered"] and details["cost"] != 0:
            raise ServiceValidationError("保内免费维修的实付金额应为零")
        if service == "correct_repair" and all(row.get(k) == v for k, v in details.items()):
            raise ServiceValidationError("维修记录没有变化")
        row.update(details)

    row.update(id=event_id, recorded_at=str(today))
    options[REPAIRS] = [*ledger.history, row]
