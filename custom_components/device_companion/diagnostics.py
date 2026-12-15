"""Read-only record checks. Only constant labels, field paths and counts may leave here."""

from __future__ import annotations

from collections import Counter
from datetime import date
from decimal import Decimal, DecimalException
import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, valid_entity_id
from homeassistant.exceptions import ServiceValidationError

from .billing import checked_adjustments, signed_amount
from .const import (
    ASSET_CATEGORIES, DOMAIN, INTEGRATION_VERSION, KIND_ASSET, KIND_EVENT, KIND_MEMORIAL,
    KIND_SERVICE, STATUS_IDLE, STATUS_LABELS, TRACKING_MODE_MANUAL, TRACKING_MODE_SMART,
)
from .consumables import DEFAULT_THRESHOLD, LOW_REMINDER, UNAVAILABLE_STATES, is_smart, smart_percent
from .helpers import (
    allowed_statuses, configured_months, infer_kind, money_amount, safe_date, safe_float, safe_int, today_local,
)
from .maintenance import REMOVED, REPAIRS, WARRANTY, RepairLedger

_LOGGER = logging.getLogger(__name__)
_LOGGED = "diagnostic_warnings"
_KINDS = (KIND_ASSET, KIND_EVENT, KIND_MEMORIAL, KIND_SERVICE)
_RESTORE = "请先备份，再对照原始记录核对，避免删除或重复记账。"


def _has_id(value):
    return isinstance(value, str) and bool(value.strip())


class _Checks:
    """Inspect original rows before any display fallbacks or list filtering."""

    def __init__(self, options, hass):
        self.options = options
        self.hass = hass
        self.today = today_local()
        self.issues = []

    def flag(self, code, path, label, message, level="error"):
        self.issues.append({"code": code, "path": path, "label": label, "message": message, "level": level})

    def day(self, row, key, path, label, *, required=False):
        value = row.get(key)
        if not required and value in (None, ""):
            return None
        result = safe_date(value)
        if not result:
            self.flag("invalid_date", f"{path}.{key}", label, "日期缺失或无效，请核对年月日。")
        return result

    def amount(self, row, key, path, label, *, required=False, precision=False):
        if not required and key not in row:
            return None
        value = row.get(key)
        try:
            amount = money_amount(value, historical=True)
        except ValueError:
            self.flag("invalid_amount", f"{path}.{key}", label, "金额缺失或无效，请核对原始金额。零元有效。")
            return None
        if precision:
            try:
                money_amount(value)
            except ValueError:
                self.flag("legacy_precision", f"{path}.{key}", label,
                          "原值超过两位小数，已保留原精度。更正前请核对原账。", "warning")
        return amount

    def rows(self, field, title, *, ids=True, parent=None, prefix="options"):
        path = f"{prefix}.{field}"
        rows = (self.options if parent is None else parent).get(field, [])
        if not isinstance(rows, list):
            self.flag("invalid_list", path, title, "列表格式异常。" + _RESTORE)
            return
        seen = set()
        for index, row in enumerate(rows):
            location, label = f"{path}[{index}]", f"{title} {index + 1}"
            if not isinstance(row, dict):
                self.flag("invalid_row", location, label, "无法读取这一项。" + _RESTORE)
                continue
            if ids:
                key = row.get("id")
                if not _has_id(key):
                    self.flag("missing_id", location + ".id", label, "编号缺失或无效。" + _RESTORE)
                elif key in seen:
                    self.flag("duplicate_id", location + ".id", label, "编号与前面的记录重复。" + _RESTORE)
                else:
                    seen.add(key)
            yield row, location, label

    def link(self, source, path, label, *, percent=False):
        if not isinstance(source, str) or not valid_entity_id(source):
            self.flag("invalid_link", path, label, "未选择有效实体，请重新设置关联。")
            return
        if self.hass is None:  # Other integrations may not have finished starting.
            return
        state = self.hass.states.get(source)
        if state is None:
            self.flag("missing_entity", path, label, "未找到实体状态，请检查是否改名、被禁用或尚未加载。", "warning")
            return
        value = state.state
        normalized = str(value).strip().lower()
        if normalized in UNAVAILABLE_STATES:
            self.flag("unavailable_entity", path, label, "实体暂时不可用，恢复后请重新检查。", "warning")
        elif percent and normalized not in ("on", "off") and smart_percent(value) is None:
            self.flag("invalid_reading", path, label, "请选择余量为 0 至 100 的实体，或以开启表示耗尽的开关量。")
        elif not percent and (isinstance(value, bool) or safe_float(value, -1) < 0):
            self.flag("invalid_valuation", path, label, "请检查估值实体是否提供有效的非负数值。")

    def lifecycle(self, row, path, label, purchase, kind):
        if "status" in row and row["status"] not in allowed_statuses(kind):
            message = "状态与业务类型不符，请核对生命周期设置。"
            if kind == KIND_SERVICE and row["status"] == STATUS_IDLE:
                target = "记录设置 → 生命周期" if path == "options" else "附加权益 → 选择权益 → 生命周期"
                message = f"订阅不支持闲置，不能据此判断是否已取消。请在「{target}」核实后选择状态。"
            self.flag("invalid_status", path + ".status", label, message)
        self.day(row, "status_changed_at", path, label + " · 状态变更日")
        self.day(row, "retirement_date", path, label + " · 停用日")
        self.amount(row, "recovery_amount", path, label + " · 回收款")
        self.amount(row, "early_payoff_fee", path, label + " · 提前结清费用")
        if WARRANTY in row:
            policy = row[WARRANTY]
            if not isinstance(policy, dict):
                self.flag("invalid_warranty", path + ".warranty", label, "保修信息无法读取，请核对保修设置。")
                return
            end = self.day(policy, "expires_on", path + ".warranty", label + " · 保修截止日")
            if end == date.max or (end and purchase and end < purchase):
                self.flag("invalid_warranty", path + ".warranty.expires_on", label, "请核对购买日和保修截止日。")

    def consumables(self):
        for item, path, label in self.rows("consumables_list", "耗材"):
            self.amount(item, "price", path, label + " · 单价", required=True, precision=True)
            self.amount(item, "accumulated_cost", path, label + " · 累计费用")
            self.day(item, "last_detected_reset", path, label + " · 上次复位日")
            smart = is_smart(item)
            start = self.day(item, "last_replace", path, label + " · 启用或换新日", required=not smart)
            if item.get("tracking_mode") not in (None, "", TRACKING_MODE_MANUAL, TRACKING_MODE_SMART):
                self.flag("invalid_mode", path + ".tracking_mode", label, "请核对耗材跟踪方式。")
            if smart:
                self.link(item.get("linked_entity"), path + ".linked_entity", label + " · 余量", percent=True)
            else:
                cycle = item.get("cycle")
                if isinstance(cycle, bool) or safe_int(cycle) < 1 or safe_int(cycle) != safe_float(cycle):
                    self.flag("invalid_cycle", path + ".cycle", label, "更换周期应为正整数天，请修改周期。")
                if start and start > self.today:
                    self.flag("future_start", path + ".last_replace", label, "启用日尚未到，暂时无法估算余量。", "warning")
            policy = item.get(LOW_REMINDER, {})
            threshold = policy.get("threshold", DEFAULT_THRESHOLD) if isinstance(policy, dict) else None
            if (type(threshold) is not int or not 0 <= threshold < 100
                    or type(policy.get("enabled", False)) is not bool):
                self.flag("invalid_reminder", path + ".low_reminder", label, "请检查提醒开关和阈值，阈值应为 0 至 99 的整数。")

    def period(self, row, path, label, *, paid=True):
        if paid:
            self.day(row, "paid_at", path, label + " · 付款日", required=True)
        start = self.day(row, "period_start", path, label + " · 账期开始", required=True)
        end = self.day(row, "period_end", path, label + " · 账期结束", required=True)
        if start and end and start > end:
            self.flag("reversed_period", path + ".period_end", label, "账期结束早于开始，请核对原账日期。")

    def bills(self, base):
        for row, path, label in self.rows("service_period_snapshots", "历史账期", ids=False):
            self.period(row, path, label, paid=False)
            self.amount(row, "amount", path, label, required=True)
        for row, path, label in self.rows("payment_requests", "操作回执"):
            if "payload" in row and not isinstance(row["payload"], dict):
                self.flag("invalid_receipt", path, label, "请求参数格式异常。" + _RESTORE)
        payments = set()
        amounts = {}
        ids = Counter()
        initial = False
        for field, title, key in (("service_payments", "订阅付款", "amount"), ("service_charges", "附加支出", "cost")):
            for row, path, label in self.rows(field, title):
                self.period(row, path, label)
                amount = self.amount(row, key, path, label, required=True, precision=True)
                identifier = row.get("id")
                if _has_id(identifier):
                    ids[identifier] += 1
                    if amount is not None:
                        amounts[identifier] = (amount, path, label)
                    if field == "service_payments":
                        payments.add(identifier)
                    elif identifier in payments:
                        self.flag("duplicate_id", path + ".id", label, "与订阅付款编号重复。" + _RESTORE)
                if row.get("payment_type") == "initial":
                    if initial or (base is not None and amount is not None and amount != base):
                        self.flag("initial_mismatch", path, label, "首笔付款重复或与基础金额不符，请在账单明细中核对。")
                    initial = True
        for row, path, label in self.rows("service_adjustments", "账单调整"):
            key = row.get("bill_id")
            if not _has_id(key) or ids[key] != 1:
                self.flag("orphan_adjustment", path + ".bill_id", label, "找不到唯一的原账单。" + _RESTORE)
            self.day(row, "paid_at", path, label + " · 调整日", required=True)
            if "date_correction" in row:
                dates = row["date_correction"]
                for side in ("before", "after"):
                    if not isinstance(dates, dict) or not isinstance(dates.get(side), dict):
                        self.flag("invalid_revision", path + ".date_correction", label, "日期更正历史不完整。" + _RESTORE)
                        break
                    self.period(dates[side], path + ".date_correction." + side, label)
        try:
            _, active = checked_adjustments(self.options)
            changes = {}
            for row in active:
                key = row["bill_id"]
                if ids[key] == 1 and key in amounts:
                    changes[key] = changes.get(key, Decimal(0)) + signed_amount(row)
            for key, delta in changes.items():
                amount, path, label = amounts[key]
                if amount + delta < 0:
                    self.flag("negative_bill", path, label, "退款和更正后的净付款为负，请核对账单明细。")
        except (ServiceValidationError, DecimalException):
            self.flag("invalid_adjustments", "options.service_adjustments", "账单调整", "请核对更正、退款的金额及撤销顺序。")

    def history(self, accessories):
        removed = self.options.get(REMOVED, {})
        if not isinstance(removed, dict):
            self.flag("invalid_archive", "options." + REMOVED, "配件维修归档", _RESTORE)
            removed = {}
        if REPAIRS in self.options:
            ledger = RepairLedger(self.options)
            if ledger.invalid:
                self.flag("invalid_repairs", "options." + REPAIRS, "维修历史", "维修内容或更正、撤销顺序异常。" + _RESTORE)
            for row, path, label in self.rows(REPAIRS, "维修"):
                self.day(row, "repaired_on", path, label + " · 维修日", required=True)
                self.amount(row, "cost", path, label + " · 实付", required=True)
                target = row.get("accessory_id")
                if (_has_id(target) and target not in accessories and not isinstance(removed.get(target), dict)):
                    self.flag("orphan_repair", path + ".accessory_id", label, "无法定位原配件或删除归档。" + _RESTORE)
        for row, path, label in self.rows("lifecycle_cost_history", "生命周期"):
            legacy = row.get("legacy") is True
            self.day(row, "changed_at", path, label + " · 变更日", required=not legacy)
            value = row.get("historical_daily_cost")
            if not (legacy and value is None) and (isinstance(value, bool) or safe_float(value, None) is None):
                self.flag("invalid_daily_cost", path + ".historical_daily_cost", label, "历史日均无法读取。" + _RESTORE)
            if str(row.get("to_status")) not in STATUS_LABELS:
                self.flag("invalid_status", path + ".to_status", label, "变更状态无法识别。" + _RESTORE)

    def inspect(self, data):
        options = self.options
        kind = infer_kind(data)
        category = data.get("category")
        if kind not in _KINDS:
            self.flag("invalid_kind", "data.kind", "业务类型", "无法识别原业务类型。" + _RESTORE)
            kind = "unknown"
        elif "category" in data and (not isinstance(category, str) or not category.strip()):
            self.flag("invalid_category", "data.category", "展示分类", "原分类无法识别，请核对记录的业务类型和展示分类。")
        elif ((category in (*ASSET_CATEGORIES, "虚拟服务", "纪念珍藏", "纪念事件")
               and infer_kind({"category": category}) != kind) or (data.get("is_event") and kind != KIND_EVENT)):
            self.flag("category_conflict", "data.category", "展示分类", "分类与业务类型不一致，请核对原记录。不会自动转换。")
        start = self.day(data, "purchase_date", "data", "主体 · 起始日", required=True)
        base = self.amount(data, "total_price", "data", "主体 · 基础金额", required=kind != KIND_EVENT, precision=True)
        self.amount(data, "installment_interest", "data", "主体 · 分期利息")
        self.lifecycle(options, "options", "主体", start, kind)
        for key, title in (("accumulated_cost", "累计费用"), ("current_period_cost", "本期费用"),
                           ("plan_monthly_price", "套餐月费")):
            self.amount(options, key, "options", title)
        if "sub_period" in options and options["sub_period"] != "自定义" and not configured_months(options):
            self.flag("invalid_period", "options.sub_period", "续订周期", "周期无法识别，默认按一个月估算，请核对订阅设置。")
        period = self.day(options, "service_period_start", "options", "本期开始日")
        end = self.day(options, "expiration_date", "options", "到期日")
        if end and any(day and day > end for day in (start, period)):
            self.flag("reversed_period", "options.expiration_date", "到期日", "到期日早于起始日，请核对服务期限。")
        if kind == KIND_MEMORIAL and options.get("linked_price_entity") not in (None, ""):
            self.link(options["linked_price_entity"], "options.linked_price_entity", "参考价格")
        self.consumables()
        accessories = set()
        title = {KIND_MEMORIAL: "纪念单品", KIND_SERVICE: "附加权益"}.get(kind, "配件")
        for item, path, label in self.rows("accessories_list", title):
            if _has_id(item.get("id")):
                accessories.add(item["id"])
            purchase = self.day(item, "purchase_date", path, label + " · 起始日", required=True)
            end = self.day(item, "expiration_date", path, label + " · 到期日")
            period = self.day(item, "service_period_start", path, label + " · 本期开始日")
            if end and any(day and day > end for day in (purchase, period)):
                self.flag("reversed_period", path + ".expiration_date", label, "到期日早于起始日，请核对有效期。")
            for row, loc, title_history in self.rows("renewal_history", label + " · 续订", ids=False,
                                                      parent=item, prefix=path):
                self.day(row, "recorded_at", loc, title_history + " · 登记日", required=True)
                if isinstance(row.get("after"), dict):
                    self.period(row["after"], loc + ".after", title_history, paid=False)
                else:
                    self.flag("invalid_revision", loc, title_history, "续订后的账期缺失。" + _RESTORE)
            self.amount(item, "price", path, label + " · 金额", required=True, precision=True)
            self.amount(item, "installment_interest", path, label + " · 分期利息")
            self.lifecycle(item, path, label, purchase, kind)
        self.history(accessories)
        self.bills(base)
        errors = sum(issue["level"] == "error" for issue in self.issues)
        return {"version": INTEGRATION_VERSION, "kind": kind, "errors": errors,
                "warnings": len(self.issues) - errors, "issues": self.issues}


def inspect_record(data: dict, options: dict, hass: HomeAssistant | None = None) -> dict:
    """Run stored-value checks without querying live HA states unless supplied."""
    return _Checks(options, hass).inspect(data)


async def async_get_config_entry_diagnostics(hass: HomeAssistant, entry: ConfigEntry) -> dict:
    """Return the same allowlisted, read-only snapshot to HA and the detail card."""
    return inspect_record(entry.data, entry.options, hass)


def log_record_issues(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Report stored errors once across reloads. Do not log names, values or entity IDs."""
    logged = hass.data.setdefault(DOMAIN, {}).setdefault(_LOGGED, {})
    report = inspect_record(entry.data, entry.options)
    if not report["errors"]:
        logged.pop(entry.entry_id, None)
        return
    sample = tuple((issue["code"], issue["path"]) for issue in report["issues"] if issue["level"] == "error")[:5]
    fingerprint = (report["errors"], sample)
    if logged.get(entry.entry_id) != fingerprint:
        logged[entry.entry_id] = fingerprint
        _LOGGER.warning("陪伴记录有 %d 项数据异常，详情卡可展开「数据检查」。前五项 %s", *fingerprint)


def forget_record_issues(hass: HomeAssistant, entry: ConfigEntry) -> None:
    hass.data.get(DOMAIN, {}).get(_LOGGED, {}).pop(entry.entry_id, None)
