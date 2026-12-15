"""Authenticated, admin-only backup download and read-only recovery comparison."""

from __future__ import annotations

import asyncio
from collections import Counter
from copy import deepcopy
import logging
from pathlib import Path

from aiohttp import web
from homeassistant.components.http import HomeAssistantView
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.util import dt as dt_util

from .archive import ArchiveError, MAX_ARCHIVE, Snapshot, capture, changed_sections, read_archive
from .const import DOMAIN
from .consumables import UNAVAILABLE_STATES, linked_source
from .diagnostics import inspect_record
from .helpers import infer_kind, safe_record_list
from .images import image_lock
from .restore_plan import SelectionRequest, image_links, managed_name, selection_report

_LOGGER = logging.getLogger(__name__)
_HEADERS = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}
_FIELDS = ("title", "version", "minor_version", "unique_id", "disabled_by",
           "pref_disable_new_entities", "pref_disable_polling", "data", "options")


def _snapshot(hass, manager) -> dict:
    """No await between entries. Include disabled/hidden records independently of the UI."""
    registry = er.async_get(hass)
    records = []
    for entry in hass.config_entries.async_entries(DOMAIN):
        entities = [
            {"entity_id": item.entity_id, "unique_id": item.unique_id, "device_id": item.device_id,
             "name": item.name, "disabled_by": item.disabled_by, "area_id": item.area_id}
            for item in er.async_entries_for_config_entry(registry, entry.entry_id)
            if item.platform == DOMAIN
        ]
        records.append({
            "entry_id": entry.entry_id, "domain": DOMAIN, "source": entry.source,
            "created_at": entry.created_at.isoformat(), "modified_at": entry.modified_at.isoformat(),
            **{key: getattr(entry, key) for key in _FIELDS if key not in ("data", "options")},
            "data": deepcopy(dict(entry.data)), "options": deepcopy(dict(entry.options)),
            "entities": sorted(entities, key=lambda item: item["entity_id"]),
        })
    return {"records": sorted(records, key=lambda item: item["entry_id"]),
            "image_trash": deepcopy(manager.trash)}


def _linked_entities(record):
    if infer_kind(record["data"]) == "memorial":
        yield record["options"].get("linked_price_entity")
    for item in safe_record_list(record["options"].get("consumables_list")):
        yield linked_source(item)


def _environment(hass, saved):
    """Only compare registry identity and presence. Never include unrelated HA records."""
    registry = er.async_get(hass)
    devices = dr.async_get(hass)
    occupied, missing = set(), set()
    for record in saved.content["records"]:
        key = record["entry_id"]
        actual = hass.config_entries.async_get_entry(key)
        if actual and actual.domain != DOMAIN:
            occupied.add(key)
        if actual is None and (devices.async_get_device(identifiers={(DOMAIN, key)})
                               or er.async_entries_for_config_entry(registry, key)):
            occupied.add(key)
        for item in record["entities"]:
            entity, uid = item["entity_id"], item["unique_id"]
            current = registry.async_get(entity)
            alias = registry.async_get_entity_id(entity.split(".")[0], DOMAIN, uid)
            if ((actual is None and (current or hass.states.get(entity) is not None))
                    or (current and (current.platform != DOMAIN or current.config_entry_id != key or current.unique_id != uid))
                    or (alias and alias != entity)):
                occupied.add(key)
            if current and current.platform == DOMAIN and current.device_id:
                device = devices.async_get(current.device_id)
                if not device or (DOMAIN, key) not in device.identifiers or key not in device.config_entries:
                    occupied.add(key)
        for source in _linked_entities(record):
            if isinstance(source, str) and source:
                state = hass.states.get(source)
                if state is None or str(state.state).strip().lower() in UNAVAILABLE_STATES:
                    missing.add(key)
    return occupied, missing


def _device_conflicts(saved, live):
    """One local device per entry. A new HA can allocate a different local ID."""
    owners, conflicts = {}, set()
    for snapshot in (saved, live):
        for row in snapshot.content["records"]:
            key = row["entry_id"]
            ids = {item["device_id"] for item in row["entities"] if item.get("device_id")}
            if len(ids) > 1:
                conflicts.add(key)
            for device in ids:
                owner = owners.setdefault(device, key)
                if owner != key:
                    conflicts.update((owner, key))
    return conflicts


def _only_device_id_changed(saved, current):
    """Compare everything else exactly, including the presence of a device link."""
    before, after = saved["entities"], current["entities"]
    if not before or len(before) != len(after) or not all(
        old.get("device_id") and new.get("device_id") for old, new in zip(before, after)
    ):
        return False
    mapped = [{**old, "device_id": new["device_id"]} for old, new in zip(before, after)]
    return not changed_sections({**saved, "entities": mapped}, current)


def compare(saved: Snapshot, live: Snapshot, manifest: dict, occupied: set, missing: set,
            selection: SelectionRequest | None = None) -> dict:
    """Compute a recovery plan only. All issue text comes from the integration."""
    existing = {item["entry_id"]: item for item in live.content["records"]}
    unique = {item["unique_id"]: key for key, item in existing.items() if item.get("unique_id")}
    image_index = {path.split("/")[-1] for path in live.files}
    device_conflicts = _device_conflicts(saved, live)
    candidates = {}
    counts = Counter()
    issues = {"error": [], "warning": []}

    def issue(level, code, message, position=None):
        counts["errors" if level == "error" else "warnings"] += 1
        if len(issues[level]) < 20:
            issues[level].append({"level": level, "code": code, "record": position, "message": message})

    for index, record in enumerate(saved.content["records"], 1):
        key = record["entry_id"]
        current = existing.pop(key, None)
        conflict = (key in occupied or key in device_conflicts or unique.get(record.get("unique_id"), key) != key
                    or (current is not None and (infer_kind(record["data"]) != infer_kind(current["data"])
                                                 or record.get("unique_id") != current.get("unique_id"))))
        if current is None:
            counts["new"] += 1
        elif sections := changed_sections(record, current):
            counts["changed"] += 1
            if not conflict and sections == ["实体登记"] and _only_device_id_changed(record, current):
                counts["device_id_only"] += 1
                issue("warning", "device_id_only", "仅 HA 内部设备编号不同。请核对按设备触发的自动化。", index)
            else:
                issue("warning", "changed", f"{'、'.join(sections)}与当前记录不同，请先保留当前版本。", index)
        else:
            counts["same"] += 1
        if conflict:
            counts["identity_conflicts"] += 1
            issue("error", "identity_conflict", "业务类型、记录、实体或设备归属冲突，请核对原始登记。", index)
        if key in missing:
            issue("warning", "missing_link", "关联实体缺失或暂时不可用，请核对耗材或估值来源。", index)
        if record["version"] == 1 or record["options"].get("schema_version") == 1:
            issue("warning", "legacy_version", "旧版记录需要按 V1 到 V2 迁移规则处理。", index)
        diagnostics = inspect_record(record["data"], record["options"])
        if selection is not None and current is None:
            candidates[index] = (conflict, key in missing, diagnostics["errors"], diagnostics["warnings"])
        for item in diagnostics["issues"]:
            issue(item["level"], item["code"], f"{item['label']} · {item['message']}", index)
        for _, link in image_links(record):
            if link in (None, ""):
                continue
            if name := managed_name(link):
                if f"images/{name}" not in saved.files:
                    counts["missing_images"] += 1
                    issue("error", "missing_image", "记录引用的托管图片不在备份的使用目录中，请检查原图与暂存区。", index)
            else:
                counts["links_only"] += 1
                issue("warning", "link_only", "外部图片或自定义路径仅保留地址，需单独确认图片可用。", index)

    for batch, row in saved.content["image_trash"].items():
        for name in row["files"]:
            if f"trash/{batch}/{name}" not in saved.files or f"images/{name}" in saved.files:
                issue("error", "incomplete_trash", "图片暂存清单与文件位置不符，请核对是否有未完成的移动。")
        previous = live.content["image_trash"].get(batch)
        if previous is not None and previous != row:
            issue("error", "trash_conflict", "同一批次的暂存清单内容不同，请核对移动和恢复记录。")
    for path, info in saved.files.items():
        if path == "records.json":
            continue
        name = path.split("/")[-1]
        if name.endswith(("_display.webp", "_thumb.webp")):
            other = (path.removesuffix("_display.webp") + "_thumb.webp" if name.endswith("_display.webp")
                     else path.removesuffix("_thumb.webp") + "_display.webp")
            if other not in saved.files:
                issue("warning", "incomplete_pair", "展示图与缩略图未成对保存，请核对原始图片。")
        if path in live.files and live.files[path] == info:
            counts["same_images"] += 1
        elif name in image_index:
            counts["image_conflicts"] += 1
            issue("error", "image_conflict", "同名图片的内容或暂存位置不同，不能直接覆盖。")
        else:
            counts["new_images"] += 1

    plan = None
    if selection is not None:
        plan = selection_report(saved, live, manifest, selection, candidates)
        if any(row["reasons"] for row in plan["rows"]):
            issue("warning", "selection_review", "部分缺失记录暂不可选，请查看每条记录的原因。")
    status = "ok"
    if counts["errors"]:
        status = "blocked"
    elif counts["warnings"] or existing:
        status = "review"
    report = {
        "read_only": True, "status": status, "created_at": manifest["created_at"],
        "counts": saved.counts, "current_only": len(existing),
        **{field: counts[field] for field in ("same", "new", "changed", "device_id_only", "identity_conflicts",
            "same_images", "new_images", "image_conflicts", "missing_images", "links_only", "errors", "warnings")},
        "issues": (issues["error"] + issues["warning"])[:20],
    }
    if plan is not None:
        report["selection"] = plan
    return report


class RestoreTasksView(HomeAssistantView):
    """Admin-only progress for a supplied journal. Never start recovery or load an archive."""

    url = f"/api/{DOMAIN}/restore_tasks"
    name = f"api:{DOMAIN}:restore_tasks"
    requires_auth = True

    def __init__(self, hass):
        self.hass = hass

    async def get(self, request):
        user = request.get("hass_user")
        if not user or not user.is_admin:
            return web.json_response({"error": "admin_required"}, status=403, headers=_HEADERS)
        query = request.query
        raw = query.get("number")
        if query and (len(query) != 1 or not raw or not raw.isascii() or not raw.isdecimal()
                      or raw[0] == "0" or len(raw) > 9):
            return web.json_response({"error": "invalid_task_number"}, status=400, headers=_HEADERS)
        # Only the isolated harness attaches a journal. Ordinary HA has no writer or store.
        journal = self.hass.data[DOMAIN].get("restore_journal")
        try:
            if journal is not None:
                report = await journal.async_task_panel(int(raw) if raw else None)
            elif raw is not None:
                raise ArchiveError("unknown_restore_task", 409)
            else:
                report = {"jobs": 0, "task": None}
        except ArchiveError as err:
            error = err.code if err.code in ("restore_busy", "unknown_restore_task") else "invalid_restore_journal"
            return web.json_response({"error": error}, status=409, headers=_HEADERS)
        except Exception:
            _LOGGER.warning("Unable to read recovery progress")
            return web.json_response({"error": "restore_status_unavailable"}, status=503, headers=_HEADERS)
        return web.json_response({"read_only": True, **report}, headers=_HEADERS)


class RecordArchiveView(HomeAssistantView):
    """GET downloads one snapshot. POST never imports, extracts or writes anything."""

    url = f"/api/{DOMAIN}/backup"
    name = f"api:{DOMAIN}:backup"
    requires_auth = True

    def __init__(self, manager):
        self.manager = manager
        self.hass = manager.hass
        self.trash = Path(self.hass.config.path(".storage", f"{DOMAIN}_image_trash"))
        self._slot = asyncio.Lock()

    async def get(self, request):
        return await self._handle(request, export=True)

    async def post(self, request):
        return await self._handle(request, export=False)

    async def async_preflight(self, saved, manifest, selection=None):
        """Check a fresh snapshot and reject selections that race a config or registry edit."""
        async with image_lock(self.hass):
            if self.manager.trash_incomplete:
                raise ArchiveError("invalid_journal", 409)
            content = _snapshot(self.hass, self.manager)
            occupied, missing = _environment(self.hass, saved)
            current, _ = await self.hass.async_add_executor_job(
                capture, content, self.manager.directory, self.trash, dt_util.now().isoformat(),
                False, selection is not None
            )
            report = await self.hass.async_add_executor_job(
                compare, saved, current, manifest, occupied, missing, selection
            )
            if selection is not None and (content != _snapshot(self.hass, self.manager)
                                          or (occupied, missing) != _environment(self.hass, saved)):
                raise ArchiveError("selection_changed", 409)
            return current, report

    async def _handle(self, request, *, export):
        user = request.get("hass_user")
        if not user or not user.is_admin:
            return web.json_response({"error": "admin_required"}, status=403, headers=_HEADERS)
        if self._slot.locked():
            return web.json_response({"error": "archive_busy"}, status=409, headers=_HEADERS)
        async with self._slot:
            try:
                if not export:
                    if request.content_type != "application/zip" or request.headers.get("Content-Encoding"):
                        raise ArchiveError("expected_zip", 415)
                    if (request.content_length or 0) > MAX_ARCHIVE:
                        raise ArchiveError("archive_too_large", 413)
                    selection = SelectionRequest.parse(request.headers)
                    raw = bytearray()
                    async for chunk in request.content.iter_chunked(65536):
                        if len(raw) + len(chunk) > MAX_ARCHIVE:
                            raise ArchiveError("archive_too_large", 413)
                        raw.extend(chunk)
                    saved, manifest = await self.hass.async_add_executor_job(read_archive, raw)
                    del raw
                    _, report = await self.async_preflight(saved, manifest, selection)
                    return web.json_response(report, headers=_HEADERS)
                async with image_lock(self.hass):
                    if self.manager.trash_incomplete:
                        raise ArchiveError("invalid_journal", 409)
                    now = dt_util.now()
                    content = _snapshot(self.hass, self.manager)
                    current, blob = await self.hass.async_add_executor_job(
                        capture, content, self.manager.directory, self.trash, now.isoformat(), True
                    )
                return web.Response(body=blob, content_type="application/zip", headers={
                    **_HEADERS, "Content-Disposition": f'attachment; filename="HomeAsset-{now:%Y%m%d-%H%M%S}.zip"',
                    "X-HomeAsset-Records": str(current.counts["records"]),
                    "X-HomeAsset-Images": str(current.counts["images"] + current.counts["trash_images"]),
                })
            except ArchiveError as err:
                return web.json_response({"error": err.code}, status=err.status, headers=_HEADERS)
            except (OSError, TypeError, ValueError, OverflowError, RecursionError):
                _LOGGER.warning("HomeAsset 备份检查失败，请核对配置数据格式和托管图片目录")
                return web.json_response({"error": "snapshot_failed"}, status=500, headers=_HEADERS)
