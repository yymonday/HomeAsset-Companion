"""Read-only selection of missing V2 entries. No HA writes, uploads or file I/O."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
import json
import re

from .archive import ArchiveError, Snapshot
from .const import DOMAIN
from .helpers import infer_kind, safe_record_list, unique_children
from .images import is_managed_image, private_name

_PREFIX = f"/local/{DOMAIN}/"
_KINDS = {"asset": "设备", "service": "订阅", "memorial": "纪念珍藏", "event": "纪念事件"}
MAX_SELECTION = 100


@dataclass(frozen=True)
class SelectionRequest:
    positions: tuple[int, ...] = ()
    revision: str | None = None

    @classmethod
    def parse(cls, headers):
        """An ordinary b9/b10 preflight must still return only the original report."""
        choice = headers.get("X-HomeAsset-Select")
        revision = headers.get("X-HomeAsset-Revision")
        if hasattr(headers, "getall") and any(
            len(headers.getall(key, [])) > 1 for key in ("X-HomeAsset-Select", "X-HomeAsset-Revision")
        ):
            raise ArchiveError("invalid_selection")
        if choice is None and revision is None:
            return None
        if choice == "list" and revision is None:
            return cls()
        parts = (choice or "").split(",")
        if (not re.fullmatch("[0-9a-f]{64}", revision or "") or len(parts) > MAX_SELECTION
                or len(set(parts)) != len(parts)
                or not all(re.fullmatch("[1-9][0-9]{0,6}", value) for value in parts)):
            raise ArchiveError("invalid_selection")
        return cls(tuple(sorted(map(int, parts))), revision)


def image_links(record):
    """Image receipts are history, not active references."""
    yield "主体", record["data"].get("device_image")
    for field, label in (("accessories_list", "附属项目"), ("consumables_list", "耗材")):
        for index, item in enumerate(safe_record_list(record["options"].get(field)), 1):
            yield f"{label} {index}", item.get("image")


def managed_name(link):
    value = link.strip().split("?", 1)[0].split("#", 1)[0] if isinstance(link, str) else ""
    if name := private_name(value):
        return name
    name = value.removeprefix(_PREFIX)
    return name if value.startswith(_PREFIX) and is_managed_image(name) else None


def image_dependencies(record):
    """Only current bindings and their WebP companion files can accompany an entry."""
    paths, sources = set(), []
    external = False
    for source, link in image_links(record):
        if link in (None, ""):
            continue
        name = managed_name(link)
        if not name:
            external = True
            continue
        sources.append(source)
        path = f"images/{name}"
        paths.add(path)
        if name.endswith(("_display.webp", "_thumb.webp")):
            stem = path.rsplit("_", 1)[0]
            paths.update((stem + "_display.webp", stem + "_thumb.webp"))
    label = "、".join(sources[:5])
    if len(sources) > 5:
        label += f"等 {len(sources)} 处"
    return paths, external, label


def _registration_issue(record):
    """Require an exact set of entries the current platforms can re-create."""
    options = record["options"]
    if (record["version"], record["minor_version"], options.get("schema_version", 2)) != (2, 0, 2):
        return "需先核对版本与迁移"
    if (record.get("source") != "user" or record.get("disabled_by", "") not in (None, "user")
            or type(record.get("pref_disable_new_entities")) is not bool
            or type(record.get("pref_disable_polling")) is not bool):
        return "配置来源或启用设置需核对"
    for field in ("created_at", "modified_at"):
        try:
            if not datetime.fromisoformat(record.get(field)).tzinfo:
                return "配置时间缺少时区"
        except (ValueError, TypeError):
            return "配置时间无效"
    key = record["entry_id"]
    expected = set()
    if not record.get("disabled_by"):
        expected.add(f"companion_{key}")
        if options.get("sync_to_calendar", True):
            expected.add(f"calendar_{key}")
        for prefix, field in (("cons", "consumables_list"), ("acc", "accessories_list")):
            expected.update(f"{prefix}_{key}_{item['id']}" for item in unique_children(options.get(field)))
    entities = record["entities"]
    if expected != {item["unique_id"] for item in entities}:
        return "实体登记与记录或子项目不一致"
    if any(not item.get("device_id") or item.get("area_id") is not None
           or "name" not in item or (item["name"] is not None and not isinstance(item["name"], str))
           or item.get("disabled_by") is not None for item in entities):
        return "设备、区域或停用实体需单独核对"
    return None


def selection_report(saved: Snapshot, live: Snapshot, manifest: dict, request: SelectionRequest, candidates: dict):
    """Build a fresh catalog. A stale or mixed invalid selection fails as a whole."""
    reserved = {f"images/{name}" for snapshot in (saved, live)
                for batch in snapshot.content["image_trash"].values() for name in batch["files"]}
    referenced = set()
    for row in live.content["records"]:
        referenced.update(image_dependencies(row)[0])
    rows, eligible = [], {}
    for position, (conflict, missing, errors, warnings) in candidates.items():
        row = saved.content["records"][position - 1]
        paths, external, sources = image_dependencies(row)
        reasons = []
        if conflict:
            reasons.append("记录、实体或设备编号被占用")
        if reason := _registration_issue(row):
            reasons.append(reason)
        if errors:
            reasons.append("原始数据有异常")
        if missing:
            reasons.append("关联实体不可用")
        if external:
            reasons.append("外部图片或自定义路径需单独核对")
        if not paths.issubset(saved.files):
            reasons.append("备份缺少原图或缩略图")
        if paths & reserved:
            reasons.append("图片涉及暂存批次")
        if any(p in live.files and live.files[p] != saved.files.get(p) for p in paths):
            reasons.append("同名图片内容不同")
        if (paths - live.files.keys()) & referenced:
            reasons.append("当前记录正在引用同名缺图")
        if not reasons:
            eligible[position] = paths
        # Return only labels from the submitted ZIP, never the current HA's names or paths.
        title = re.sub(r"[\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069]", "", row["title"]).strip()
        rows.append({"record": position, "title": title[:80] or "未命名",
                     "kind": _KINDS.get(infer_kind(row["data"]), "未知"), "disabled": bool(row.get("disabled_by")),
                     "images": len(paths), "sources": sources, "warnings": warnings, "reasons": reasons})

    # The validated manifest includes hashes of records.json and every archived image.
    # The live snapshot includes raw settings, registration, current file hashes and the journal.
    revision = sha256(json.dumps([manifest, live.content, live.files, rows], ensure_ascii=False,
                                 sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    if request.revision is not None and request.revision != revision:
        raise ArchiveError("selection_changed", 409)
    if not set(request.positions).issubset(eligible):
        raise ArchiveError("selection_blocked", 409)
    dependencies = set()
    for position in request.positions:
        dependencies.update(eligible[position])
    return {"revision": revision, "rows": rows, "selected": list(request.positions),
            "new_images": len(dependencies - live.files.keys()),
            "same_images": len(dependencies & live.files.keys()), "limit": MAX_SELECTION}
