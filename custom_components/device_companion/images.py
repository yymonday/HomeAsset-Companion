"""Managed images: bounded decoding, record-level binding and reversible cleanup."""

from __future__ import annotations

import asyncio
from copy import deepcopy
from dataclasses import dataclass
import hashlib
from io import BytesIO
import json
import logging
import os
import stat
from pathlib import Path
import re
import time
import uuid
import warnings

from aiohttp import web
from PIL import Image, ImageOps, UnidentifiedImageError

from homeassistant.components.http import HomeAssistantView
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.storage import Store

from .const import CONF_ACCESSORIES_LIST, CONF_CONSUMABLES_LIST, CONF_DEVICE_IMAGE, DOMAIN
from .helpers import safe_record_list

MAX_UPLOAD_BYTES = 5 * 1024 * 1024
MAX_IMAGE_PIXELS = 32_000_000
IMAGE_RECEIPTS = "image_upload_receipts"
_MANAGED = re.compile(r"dc_img_[0-9a-f]{32}(?:_display|_thumb)?\.(?:png|jpg|webp)\Z")
_REFERENCE = re.compile(r"(?:/local/device_companion|/api/device_companion/image)/(dc_img_[0-9a-f]{32}(?:_display|_thumb)?\.(?:png|jpg|webp))")
_LOGGER = logging.getLogger(__name__)


def is_managed_image(name: object) -> bool:
    """Use the same filename policy for exports and reversible cleanup."""
    return isinstance(name, str) and _MANAGED.fullmatch(name) is not None


class ImageError(Exception):
    def __init__(self, code: str, status: int = 400):
        super().__init__(code)
        self.code = code
        self.status = status


def image_lock(hass):
    return hass.data.setdefault(DOMAIN, {}).setdefault("image_write_lock", asyncio.Lock())


def image_processing(hass):
    return hass.data.setdefault(DOMAIN, {}).setdefault("image_processing", asyncio.Semaphore(2))


@dataclass(frozen=True)
class PreparedImage:
    display: bytes
    thumbnail: bytes
    width: int
    height: int


def prepare_image(payload: bytes) -> PreparedImage:
    """Decode fully before storing, orient, bound pixels and strip all metadata."""
    if not payload:
        raise ImageError("empty_file")
    if len(payload) > MAX_UPLOAD_BYTES:
        raise ImageError("file_too_large", 413)
    signature = payload.startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff")) or (
        len(payload) >= 12 and payload[:4] == b"RIFF" and payload[8:12] == b"WEBP"
    )
    if not signature:
        raise ImageError("unsupported_image", 415)
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(BytesIO(payload)) as original:
                if original.format not in ("PNG", "JPEG", "WEBP"):
                    raise ImageError("unsupported_image", 415)
                if original.width * original.height > MAX_IMAGE_PIXELS:
                    raise ImageError("image_too_large", 413)
                if getattr(original, "is_animated", False):
                    raise ImageError("animated_image", 415)
                original.verify()
            with Image.open(BytesIO(payload)) as original:
                original.load()
                oriented = ImageOps.exif_transpose(original)
                mode = "RGBA" if "A" in oriented.getbands() or "transparency" in oriented.info else "RGB"
                # A fresh pixel-only image prevents EXIF/XMP/ICC/comment retention.
                converted = oriented.convert(mode)
                clean = Image.new(mode, converted.size)
                clean.paste(converted)
                clean.thumbnail((1280, 1280), Image.Resampling.LANCZOS)
                display = BytesIO()
                clean.save(display, format="WEBP", quality=85, method=4)
                width, height = clean.size
                clean.thumbnail((256, 256), Image.Resampling.LANCZOS)
                thumbnail = BytesIO()
                clean.save(thumbnail, format="WEBP", quality=82, method=4)
                return PreparedImage(display.getvalue(), thumbnail.getvalue(), width, height)
    except ImageError:
        raise
    except (Image.DecompressionBombError, Image.DecompressionBombWarning):
        raise ImageError("image_too_large", 413) from None
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError):
        raise ImageError("invalid_image", 415) from None


def write_image(directory: Path, image: PreparedImage) -> dict:
    """Only new random files; remove our own partial output on a failed write."""
    _guard(directory)
    stem = f"dc_img_{uuid.uuid4().hex}"
    outputs = [(directory / f"{stem}_display.webp", image.display),
               (directory / f"{stem}_thumb.webp", image.thumbnail)]
    created = []
    try:
        for path, content in outputs:
            with path.open("xb") as stream:
                created.append(path)
                stream.write(content)
    except BaseException:
        for path in created:
            path.unlink(missing_ok=True)
        raise
    return {"url": f"/api/{DOMAIN}/image/{outputs[0][0].name}",
            "thumbnail_url": f"/api/{DOMAIN}/image/{outputs[1][0].name}",
            "width": image.width, "height": image.height, "bytes": len(image.display)}


async def read_upload(request: web.Request, *, legacy=False) -> dict:
    """Stream multipart parts with limits before buffering a whole request."""
    if request.content_type != "multipart/form-data":
        raise ImageError("invalid_request")
    if request.content_length and request.content_length > MAX_UPLOAD_BYTES + 65536:
        raise ImageError("file_too_large", 413)
    fields = {}
    reader = await request.multipart()
    for _ in range(8):
        part = await reader.next()
        if part is None:
            break
        name = part.name
        allowed = {"file", "device_name"} if legacy else {"file", "entity_id", "target", "request_id", "expected_revision"}
        if name not in allowed or name in fields:
            raise ImageError("invalid_request")
        limit = MAX_UPLOAD_BYTES if name == "file" else 1024
        chunks = bytearray()
        while chunk := await part.read_chunk(size=65536):
            chunks.extend(chunk)
            if len(chunks) > limit:
                raise ImageError("file_too_large" if name == "file" else "invalid_request", 413)
        try:
            fields[name] = bytes(chunks) if name == "file" else chunks.decode("utf-8")
        except UnicodeDecodeError:
            raise ImageError("invalid_request") from None
    else:
        raise ImageError("invalid_request")
    if "file" not in fields:
        raise ImageError("missing_file")
    return fields


def _target(entry, target: str):
    if target == "main":
        return None, None
    kind, separator, item_id = str(target).partition(":")
    collection = {"accessory": CONF_ACCESSORIES_LIST, "consumable": CONF_CONSUMABLES_LIST}.get(kind)
    if not separator or not item_id or collection is None:
        raise ImageError("invalid_target")
    matches = [item for item in safe_record_list(entry.options.get(collection)) if item.get("id") == item_id]
    if len(matches) != 1:
        raise ImageError("item_not_found", 409)
    return collection, matches[0]


def _safe_url(value):
    if not isinstance(value, str) or len(value) > 1024:
        raise ImageError("invalid_image_url")
    value = private_url(value.strip())
    if not (value.startswith(("/local/", "https://", "http://")) or private_name(value)):
        raise ImageError("invalid_image_url")
    return value


def _revision(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def _image_value(entry, target):
    collection, item = _target(entry, target)
    return entry.data.get(CONF_DEVICE_IMAGE, "") if collection is None else item.get("image", "")


class ImageManager:
    def __init__(self, hass, directory, resolve_entry, entry_lock):
        self.hass = hass
        self.directory = directory
        self.resolve_entry = resolve_entry
        self.entry_lock = entry_lock
        self.processing = image_processing(hass)
        self.store = Store(hass, 1, f"{DOMAIN}.image_trash")
        self.trash = {}
        self.trash_incomplete = False
        self.previews = {}

    async def async_load(self):
        records = await self.store.async_load()
        if records is None:
            records = {}
        self.trash = {key: value for key, value in records.items()
                      if isinstance(key, str) and re.fullmatch(r"[0-9a-f]{32}", key)
                      and isinstance(value, dict) and isinstance(value.get("created"), (int, float))
                      and isinstance(value.get("files"), list) and value["files"]
                      and all(is_managed_image(name) for name in value["files"])} if isinstance(records, dict) else {}
        self.trash_incomplete = self.trash != records

    async def async_targets(self, entity_id):
        entry = await self.resolve_entry(self.hass, entity_id)
        items = [{"key": "main", "name": "物品默认图", "image": entry.data.get(CONF_DEVICE_IMAGE, "")}]
        for kind, collection, label in (("accessory", CONF_ACCESSORIES_LIST, "附属项目"),
                                         ("consumable", CONF_CONSUMABLES_LIST, "耗材")):
            for item in safe_record_list(entry.options.get(collection)):
                if isinstance(item.get("id"), str):
                    items.append({"key": f"{kind}:{item['id']}", "name": f"{label}：{item.get('name', '未命名')}", "image": item.get("image", "")})
        for item in items:
            item["revision"] = _revision(item["image"])
            if not isinstance(item["image"], str):
                item["image"] = ""
        return {"name": entry.data.get("device_name", entry.title), "targets": items}

    async def async_update(self, fields):
        entity_id, target, request_id = (fields.get(key) for key in ("entity_id", "target", "request_id"))
        if not all(isinstance(value, str) and 0 < len(value) <= 256 for value in (entity_id, target, request_id)):
            raise ImageError("invalid_request")
        operation = "upload" if "file" in fields else fields.get("operation")
        if operation not in ("upload", "remove", "set_url"):
            raise ImageError("invalid_request")
        payload = fields.get("file", b"")
        if operation == "upload" and (not isinstance(payload, bytes) or not payload or len(payload) > MAX_UPLOAD_BYTES):
            raise ImageError("empty_file" if not payload else "file_too_large", 413 if payload else 400)
        url = _safe_url(fields.get("image_url")) if operation == "set_url" else ""
        expected = fields.get("expected_revision")
        if expected is not None and (not isinstance(expected, str) or not re.fullmatch(r"[0-9a-f]{64}", expected)):
            raise ImageError("invalid_request")
        fingerprint = hashlib.sha256(json.dumps([entity_id, target, operation, url, expected], ensure_ascii=False).encode() + payload).hexdigest()
        entry = await self.resolve_entry(self.hass, entity_id)
        _target(entry, target)  # Validate before expensive decoding or file writes.
        async with self.processing:
            # Pixel processing never blocks the HA loop or unrelated entry writes.
            prepared = await self.hass.async_add_executor_job(prepare_image, payload) if operation == "upload" else None
            async with image_lock(self.hass):
                async with self.entry_lock(self.hass, entry.entry_id):
                    latest = self.hass.config_entries.async_get_entry(entry.entry_id)
                    if latest is None:
                        raise ImageError("item_not_found", 409)
                    collection, item = _target(latest, target)
                    receipts = deepcopy(safe_record_list(latest.options.get(IMAGE_RECEIPTS)))
                    previous = next((record for record in receipts if record.get("id") == request_id), None)
                    if previous:
                        if previous.get("fingerprint") != fingerprint:
                            raise ImageError("request_conflict", 409)
                        return {"success": True, **previous["result"], "replayed": True}
                    if expected is not None and _revision(_image_value(latest, target)) != expected:
                        raise ImageError("image_changed", 409)
                    if operation == "upload":
                        result = await self.hass.async_add_executor_job(write_image, self.directory, prepared)
                        url = result["url"]
                    else:
                        result = {"url": url}
                    result["revision"] = _revision(url)
                    # Read again after executor I/O, retaining concurrent unrelated edits.
                    latest = self.hass.config_entries.async_get_entry(entry.entry_id)
                    if latest is None:
                        raise ImageError("item_not_found", 409)
                    collection, item = _target(latest, target)
                    data, options = deepcopy(dict(latest.data)), deepcopy(dict(latest.options))
                    if collection is None:
                        data[CONF_DEVICE_IMAGE] = url
                    else:
                        for candidate in options[collection]:
                            if isinstance(candidate, dict) and candidate.get("id") == item["id"]:
                                candidate["image"] = url
                    receipts.append({"id": request_id, "fingerprint": fingerprint, "target": target, "result": result})
                    options[IMAGE_RECEIPTS] = receipts
                    self.hass.config_entries.async_update_entry(latest, data=data, options=options)
                    return {"success": True, **result, "replayed": False}

    async def _async_references(self):
        references, issues = set(), []
        # A durable move journal may contain files not yet moved after a crash.
        references.update(name for record in self.trash.values() for name in record["files"])
        for entry in self.hass.config_entries.async_entries(DOMAIN):
            options = dict(entry.options)
            options.pop(IMAGE_RECEIPTS, None)
            references.update(_REFERENCE.findall(json.dumps([dict(entry.data), options], ensure_ascii=False, default=str)))
        if self.trash_incomplete:
            issues.append("暂存清单不完整")
        return references, issues

    async def async_preview(self):
        async with image_lock(self.hass):
            refs, issues = await self._async_references()
            groups = await self.hass.async_add_executor_job(_inventory, self.directory)
            candidates = [group for group in groups if not any(name in refs for name in group["files"]) and group["mtime"] < time.time() - 86400]
            token = uuid.uuid4().hex
            self.previews = {key: value for key, value in self.previews.items() if value["created"] > time.time() - 600}
            if len(self.previews) >= 20:
                self.previews.pop(next(iter(self.previews)))
            self.previews[token] = {"created": time.time(), "candidates": candidates}
            return {"preview_id": token, "candidates": candidates, "issues": issues, "can_clean": not issues,
                    "trash": [{"id": key, "files": value["files"], "created": value["created"]} for key, value in self.trash.items()],
                    "notice": "仅为疑似无引用图片。只检查本集成记录，不检查仪表盘、其他集成、模板及外部链接；请人工核对。移至暂存可撤销，不会永久删除。"}

    async def async_quarantine(self, payload):
        if payload.get("confirm_external_references") is not True:
            raise ImageError("confirmation_required")
        preview = self.previews.get(payload.get("preview_id"))
        selected = payload.get("filenames")
        if not preview or preview["created"] < time.time() - 600:
            raise ImageError("preview_expired", 409)
        if not isinstance(selected, list) or not 0 < len(selected) <= 100 or any(not isinstance(name, str) for name in selected):
            raise ImageError("invalid_request")
        if len(set(selected)) != len(selected):
            raise ImageError("invalid_request")
        async with image_lock(self.hass):
            refs, issues = await self._async_references()
            if issues:
                raise ImageError("scan_incomplete", 409)
            current = {group["name"]: group for group in await self.hass.async_add_executor_job(_inventory, self.directory)}
            expected = {group["name"]: group for group in preview["candidates"]}
            groups = []
            for name in selected:
                group = current.get(name)
                if not group or group != expected.get(name) or any(part in refs for part in group["files"]):
                    raise ImageError("image_in_use_or_changed", 409)
                groups.append(group)
            quarantine_id = uuid.uuid4().hex
            target = Path(self.hass.config.path(".storage", f"{DOMAIN}_image_trash", quarantine_id))
            filenames = [name for group in groups for name in group["files"]]
            record = {"files": filenames, "created": time.time(), "stamp": [stamp for group in groups for stamp in group["stamp"]]}
            original = self.trash
            updated = {**original, quarantine_id: record}
            # Persist intent BEFORE a move. A crash at any file boundary stays recoverable.
            await self.store.async_save(updated)
            self.trash = updated
            try:
                await self.hass.async_add_executor_job(_move_files, self.directory, target, filenames)
            except BaseException:
                # _move_files rolled back ordinary I/O failure. Retain the journal
                # if even saving that rollback fails, so recovery stays discoverable.
                try:
                    await self.store.async_save(original)
                    self.trash = original
                except Exception:
                    _LOGGER.exception("Image move journal retained for recovery")
                raise
            self.previews.pop(payload.get("preview_id"), None)
            return {"success": True, "quarantine_id": quarantine_id, "count": len(groups)}

    async def async_restore(self, payload):
        record_id = payload.get("quarantine_id")
        if not isinstance(record_id, str) or not re.fullmatch(r"[0-9a-f]{32}", record_id):
            raise ImageError("invalid_request")
        async with image_lock(self.hass):
            record = self.trash.get(record_id)
            if not record:
                raise ImageError("item_not_found", 404)
            source = Path(self.hass.config.path(".storage", f"{DOMAIN}_image_trash", record_id))
            await self.hass.async_add_executor_job(_restore_files, source, self.directory, record)
            updated = {key: value for key, value in self.trash.items() if key != record_id}
            # If this save fails, the retained journal also supports an already-
            # restored batch. Do not move restored user-visible images away again.
            await self.store.async_save(updated)
            self.trash = updated
            return {"success": True}


def _inventory(directory):
    _guard(directory)
    groups = {}
    for path in directory.iterdir():
        if not is_managed_image(path.name) or path.is_symlink() or not path.is_file() or path.stat().st_nlink != 1:
            continue
        stem = path.name.split("_display.")[0].split("_thumb.")[0] if "_display." in path.name or "_thumb." in path.name else path.name
        stat = path.stat()
        group = groups.setdefault(stem, {"name": path.name, "files": [], "bytes": 0, "mtime": 0, "stamp": []})
        group["files"].append(path.name)
        group["bytes"] += stat.st_size
        group["mtime"] = max(group["mtime"], stat.st_mtime)
        group["stamp"].append([path.name, stat.st_size, stat.st_mtime_ns])
    for group in groups.values():
        group["files"].sort()
        group["stamp"].sort()
        group["name"] = next((name for name in group["files"] if "_thumb." not in name), group["files"][0])
        group["url"] = f"/api/{DOMAIN}/image/{group['name']}"
    return sorted(groups.values(), key=lambda group: group["name"])


def _move_files(source, destination, filenames):
    """Move only exact managed files, refusing symlinks/overwrites; roll back a partial move."""
    if any(path.is_symlink() for path in (source, *source.parents, destination, *destination.parents)):
        raise ImageError("unsafe_path", 409)
    for name in filenames:
        if not _MANAGED.fullmatch(name) or (source / name).is_symlink() or not (source / name).is_file() or (source / name).stat().st_nlink != 1 or (destination / name).is_symlink() or (destination / name).exists():
            raise ImageError("image_in_use_or_changed", 409)
    destination.mkdir(mode=0o700, parents=True, exist_ok=True)
    moved = []
    try:
        for name in filenames:
            (source / name).rename(destination / name)
            moved.append(name)
    except BaseException:
        for name in reversed(moved):
            (destination / name).rename(source / name)
        raise


def _restore_files(source, destination, record):
    """Resume a journaled move/restore, never overwrite a public file."""
    if any(path.is_symlink() for path in (source, *source.parents, destination, *destination.parents)):
        raise ImageError("unsafe_path", 409)
    stamps = {item[0]: item[1:] for item in record.get("stamp", []) if isinstance(item, list) and len(item) == 3 and isinstance(item[0], str)}
    pending = []
    for name in record["files"]:
        private, public = source / name, destination / name
        if private.is_symlink() or public.is_symlink():
            raise ImageError("unsafe_path", 409)
        if private.is_file() and not public.exists():
            pending.append(name)
        elif not private.exists() and public.is_file() and name in stamps:
            stat = public.stat()
            if [stat.st_size, stat.st_mtime_ns] != stamps[name]:
                raise ImageError("image_in_use_or_changed", 409)
        else:
            raise ImageError("image_in_use_or_changed", 409)
    if pending:
        _move_files(source, destination, pending)


class ImageManageView(HomeAssistantView):
    url = "/api/device_companion/images"
    name = "api:device_companion:images"
    requires_auth = True

    def __init__(self, manager):
        self.manager = manager

    async def get(self, request):
        try:
            return web.json_response(await self.manager.async_targets(request.query.get("entity_id", "")))
        except (ServiceValidationError, ImageError):
            return web.json_response({"error": "invalid_target"}, status=400)

    async def post(self, request):
        try:
            if request.content_type == "multipart/form-data":
                fields = await read_upload(request)
            else:
                fields = await read_json(request, 4096)
            # Disconnects do not interrupt a confirmed write halfway through.
            task = self.manager.hass.async_create_task(self.manager.async_update(fields))
            return web.json_response(await asyncio.shield(task))
        except ImageError as err:
            return web.json_response({"error": err.code}, status=err.status)
        except (ServiceValidationError, ValueError, AssertionError):
            return web.json_response({"error": "invalid_target"}, status=400)
        except Exception:
            _LOGGER.exception("Image save failed")
            return web.json_response({"error": "save_failed"}, status=500)


class ImageCleanupView(HomeAssistantView):
    url = "/api/device_companion/images/cleanup"
    name = "api:device_companion:images_cleanup"
    requires_auth = True

    def __init__(self, manager):
        self.manager = manager

    async def get(self, request):
        if not request.get("hass_user") or not request["hass_user"].is_admin:
            return web.json_response({"error": "admin_required"}, status=403)
        try:
            return web.json_response(await self.manager.async_preview())
        except Exception:
            _LOGGER.exception("Image cleanup preview failed")
            return web.json_response({"error": "scan_failed"}, status=500)

    async def post(self, request):
        if not request.get("hass_user") or not request["hass_user"].is_admin:
            return web.json_response({"error": "admin_required"}, status=403)
        try:
            payload = await read_json(request, 16384)
            if payload.get("operation") == "restore":
                operation = self.manager.async_restore(payload)
            elif payload.get("operation") == "quarantine":
                operation = self.manager.async_quarantine(payload)
            else:
                raise ImageError("invalid_request")
            task = self.manager.hass.async_create_task(operation)
            result = await asyncio.shield(task)
            return web.json_response(result)
        except ImageError as err:
            return web.json_response({"error": err.code}, status=err.status)
        except (ValueError, TypeError):
            return web.json_response({"error": "invalid_request"}, status=400)
        except Exception:
            _LOGGER.exception("Image cleanup failed")
            return web.json_response({"error": "cleanup_failed"}, status=500)


async def read_json(request, limit):
    """Read the whole JSON body, bounding even chunked requests."""
    raw = bytearray()
    async for chunk in request.content.iter_chunked(4096):
        raw.extend(chunk)
        if len(raw) > limit:
            raise ImageError("invalid_request", 413)
    try:
        payload = json.loads(raw)
    except (ValueError, UnicodeError):
        raise ImageError("invalid_request") from None
    if not isinstance(payload, dict):
        raise ImageError("invalid_request")
    return payload


PRIVATE = f"/api/{DOMAIN}/image/"
LEGACY = f"/local/{DOMAIN}/"
_TYPES = {".webp": "image/webp", ".jpg": "image/jpeg", ".png": "image/png"}


def private_name(value):
    if isinstance(value, str) and value.startswith(PRIVATE):
        name = value[len(PRIVATE):]
        if is_managed_image(name):
            return name
    return None


def private_url(value):
    if isinstance(value, str):
        path = value.strip().split("?", 1)[0].split("#", 1)[0]
        if private_name(path):
            return path
        if path.startswith(LEGACY) and is_managed_image(path[len(LEGACY):]):
            return PRIVATE + path[len(LEGACY):]
    return value


def _guard(directory):
    if directory.is_symlink() or directory.parent.is_symlink():
        raise ImageError("unsafe_path", 409)


def _read_private(directory, name, links=1):
    if not is_managed_image(name):
        raise ImageError("not_found", 404)
    _guard(directory)
    folder = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.stat(name, dir_fd=folder, follow_symlinks=False)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != links:
            raise ImageError("unsafe_path", 409)
        with os.fdopen(os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder), "rb") as stream:
            if not os.path.samestat(info, os.fstat(stream.fileno())):
                raise ImageError("image_changed", 409)
            raw = stream.read(MAX_UPLOAD_BYTES + 1)
    finally:
        os.close(folder)
    if len(raw) > MAX_UPLOAD_BYTES:
        raise ImageError("file_too_large", 413)
    suffix = Path(name).suffix
    if not ((suffix == ".webp" and raw.startswith(b"RIFF") and raw[8:12] == b"WEBP")
            or (suffix == ".png" and raw.startswith(b"\x89PNG\r\n\x1a\n"))
            or (suffix == ".jpg" and raw.startswith(b"\xff\xd8\xff"))):
        raise ImageError("invalid_image", 415)
    return raw, info


class PrivateImageView(HomeAssistantView):
    url = PRIVATE + "{filename}"
    name = "api:device_companion:private_image"
    requires_auth = True

    def __init__(self, hass, directory):
        self.hass = hass
        self.directory = directory

    async def get(self, request, filename):
        try:
            raw, _ = await self.hass.async_add_executor_job(_read_private, self.directory, filename)
        except (OSError, ImageError):
            return web.Response(status=404)
        return web.Response(body=raw, content_type=_TYPES[Path(filename).suffix],
                            headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
                                     "Referrer-Policy": "no-referrer"})


def _migrate_files(old, live):
    """Publish private name without replacement. The shared inode is the recovery marker."""
    _guard(live)
    live.mkdir(mode=0o700, exist_ok=True)
    _guard(old)
    incomplete = False
    if old.exists():
        for path in old.iterdir():
            if not is_managed_image(path.name):
                continue
            target = live / path.name
            try:
                if target.is_symlink():
                    raise ImageError("unsafe_path")
                resume = target.exists()
                raw, before = _read_private(old, path.name, 2 if resume else 1)
                # A matching name and a short header alone do not establish an image.
                with Image.open(BytesIO(raw), formats=("PNG", "JPEG", "WEBP")) as check:
                    check.verify()
                if not resume:
                    os.link(path, target, follow_symlinks=False)
                if not all(os.path.samestat(before, item.lstat()) for item in (target, path)):
                    raise ImageError("image_changed")
                path.unlink()
            except (ImageError, OSError, ValueError, SyntaxError, Image.DecompressionBombError):
                incomplete = True
                _LOGGER.error("Managed photo migration incomplete. A public copy may remain in www/device_companion. Check permissions, file type and collisions, then restart")
    if incomplete:
        raise ImageError("public_image_migration_incomplete", 409)
    return {p.name for p in live.iterdir() if is_managed_image(p.name)
            and p.is_file() and not p.is_symlink() and p.stat().st_nlink == 1
            and not (old / p.name).exists()}


def _rewrite_images(entry, available):
    data, options = deepcopy(dict(entry.data)), deepcopy(dict(entry.options))

    def change(row, field):
        value = private_url(row.get(field))
        if private_name(value) in available:
            row[field] = value

    change(data, CONF_DEVICE_IMAGE)
    for key in (CONF_CONSUMABLES_LIST, CONF_ACCESSORIES_LIST):
        for item in safe_record_list(options.get(key)):
            change(item, "image")
    for receipt in safe_record_list(options.get(IMAGE_RECEIPTS)):
        if isinstance(result := receipt.get("result"), dict):
            change(result, "url")
            change(result, "thumbnail_url")
    return data, options


async def async_prepare_images(hass):
    live = Path(hass.config.path(f"{DOMAIN}_images"))
    old = Path(hass.config.path("www", DOMAIN))
    async with image_lock(hass):
        available = await hass.async_add_executor_job(_migrate_files, old, live)
        for entry in hass.config_entries.async_entries(DOMAIN):
            data, options = _rewrite_images(entry, available)
            if data != entry.data or options != entry.options:
                hass.config_entries.async_update_entry(entry, data=data, options=options)
    return live
