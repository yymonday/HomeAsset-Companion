"""Portable record snapshots. Only this integration's stored ZIP format is accepted."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import hashlib
from io import BytesIO
import json
import math
import os
from pathlib import Path
import re
import stat
import struct
from zipfile import BadZipFile, ZIP_STORED, ZipFile

from homeassistant.core import valid_entity_id

from .const import DOMAIN, INTEGRATION_VERSION
from .images import MAX_UPLOAD_BYTES, is_managed_image

ARCHIVE_VERSION = 1
MAX_ARCHIVE = 64 * 1024 * 1024
MAX_RECORDS = 12 * 1024 * 1024
MAX_MANIFEST = 1024 * 1024
MAX_MEMBERS = 4096
_BATCH = re.compile("[0-9a-f]{32}")
_MANIFEST = "manifest.json"
_RECORDS = "records.json"
_COLLECTIONS = {
    "accessories": "accessories_list", "consumables": "consumables_list",
    "payments": "service_payments", "charges": "service_charges", "adjustments": "service_adjustments",
    "repairs": "repair_history", "lifecycle": "lifecycle_cost_history",
    "receipts": "payment_requests", "image_receipts": "image_upload_receipts",
}


class ArchiveError(Exception):
    """Only the fixed code goes to the browser, never a path or a user-supplied value."""

    def __init__(self, code="invalid_archive", status=400):
        super().__init__(code)
        self.code, self.status = code, status


@dataclass
class Snapshot:
    content: dict
    files: dict
    counts: dict


def _require(condition, code="invalid_archive"):
    if not condition:
        raise ArchiveError(code)


def _limit(size: int, maximum: int) -> None:
    if size > maximum:
        raise ArchiveError("archive_too_large", 413)


def _json_bytes(value) -> bytes:
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True,
                      separators=(",", ":")).encode("utf-8")


def changed_sections(saved: dict, current: dict) -> list[str]:
    """Compare types as well as values (False is not a zero amount)."""
    groups = {"基础资料": ("title", "data"), "使用设置或历史": ("options",),
              "实体登记": ("entities", "unique_id"), "版本或启用设置": (
                  "version", "minor_version", "disabled_by", "pref_disable_new_entities", "pref_disable_polling")}
    return [label for label, fields in groups.items()
            if any(_json_bytes(saved.get(key)) != _json_bytes(current.get(key)) for key in fields)]


def _object(pairs):
    obj = dict(pairs)
    _require(len(obj) == len(pairs))
    return obj


def _number(raw):
    value = float(raw)
    _require(math.isfinite(value))
    return value


def _read_json(raw):
    result = json.loads(raw.decode("utf-8"), object_pairs_hook=_object, parse_float=_number,
                        parse_constant=_number)
    _require(isinstance(result, dict))
    return result


def _info(payload: bytes) -> dict:
    return {"size": len(payload), "sha256": hashlib.sha256(payload).hexdigest()}


def _identifier(value):
    return isinstance(value, str) and bool(value.strip()) and len(value) <= 255


def _validate_records(content: dict) -> None:
    """Reject impossible ownership/identity. Leave damaged business fields for diagnostics."""
    records, trash = content.get("records"), content.get("image_trash")
    _require(isinstance(records, list) and isinstance(trash, dict))
    entry_ids, entity_ids, unique_ids, config_ids = set(), set(), set(), set()
    for record in records:
        _require(isinstance(record, dict) and record.get("domain") == DOMAIN)
        key = record.get("entry_id")
        _require(_identifier(key) and key not in entry_ids, "invalid_identity")
        entry_ids.add(key)
        version, minor = record.get("version"), record.get("minor_version")
        _require(type(version) is int and version in (1, 2) and type(minor) is int and minor >= 0,
                 "unsupported_version")
        _require(isinstance(record.get("data"), dict) and isinstance(record.get("options"), dict)
                 and isinstance(record.get("title"), str) and isinstance(record.get("entities"), list))
        schema = record["options"].get("schema_version", version)
        _require(type(schema) is int and schema in (1, 2), "unsupported_version")
        identity = record.get("unique_id")
        if identity is not None:
            _require(isinstance(identity, str) and identity not in config_ids, "invalid_identity")
            config_ids.add(identity)
        for item in record["entities"]:
            _require(isinstance(item, dict))
            entity, uid = item.get("entity_id"), item.get("unique_id")
            if item.get("device_id") is not None:
                _require(_identifier(item["device_id"]), "invalid_identity")
            _require(_identifier(entity) and valid_entity_id(entity) and _identifier(uid), "invalid_identity")
            if entity.startswith("sensor."):
                valid = uid == f"companion_{key}" or uid.startswith((f"acc_{key}_", f"cons_{key}_"))
            else:
                valid = entity.startswith("calendar.") and uid == f"calendar_{key}"
            _require(valid and entity not in entity_ids and uid not in unique_ids, "invalid_identity")
            entity_ids.add(entity)
            unique_ids.add(uid)
    journaled = set()
    for batch, row in trash.items():
        _require(_BATCH.fullmatch(batch) and isinstance(row, dict)
                 and type(row.get("created")) in (int, float) and isinstance(row.get("files"), list)
                 and row["files"], "invalid_journal")
        for name in row["files"]:
            _require(is_managed_image(name) and name not in journaled, "invalid_journal")
            journaled.add(name)


def _counts(content: dict, files: dict) -> dict:
    counts = {"records": len(content["records"]), "entities": 0, "images": 0, "trash_images": 0,
              **dict.fromkeys(_COLLECTIONS, 0)}
    for record in content["records"]:
        counts["entities"] += len(record["entities"])
        for key, field in _COLLECTIONS.items():
            items = record["options"].get(field)
            if isinstance(items, list):
                counts[key] += len(items)
    for path in files:
        if path.startswith("images/"):
            counts["images"] += 1
        elif path.startswith("trash/"):
            counts["trash_images"] += 1
    return counts


def _image_path(path: str, journal: dict) -> bool:
    parts = path.split("/")
    if len(parts) == 2:
        return parts[0] == "images" and is_managed_image(parts[1])
    return (len(parts) == 3 and parts[0] == "trash" and parts[1] in journal
            and parts[2] in journal[parts[1]]["files"])


def _check_image(name: str, data: bytes) -> None:
    # No decoding, re-encoding or extraction of uploaded images during a dry run.
    matches = ((name.endswith(".webp") and data.startswith(b"RIFF") and data[8:12] == b"WEBP")
               or (name.endswith(".png") and data.startswith(b"\x89PNG\r\n\x1a\n"))
               or (name.endswith(".jpg") and data.startswith(b"\xff\xd8\xff")))
    _require(matches, "invalid_image")


def _read_images(directory: Path, names=None):
    """Read regular files only from the configured live folder or a known trash batch."""
    if directory.is_symlink():
        raise ArchiveError("unsafe_image", 409)
    if not directory.exists():
        return
    with os.scandir(directory) as items:
        for item in items:
            if not is_managed_image(item.name) or (names is not None and item.name not in names):
                continue
            if not item.is_file(follow_symlinks=False):
                raise ArchiveError("unsafe_image", 409)
            fd = os.open(item.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as stream:
                before = os.fstat(fd)
                if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
                    raise ArchiveError("unsafe_image", 409)
                _limit(before.st_size, MAX_UPLOAD_BYTES)
                raw = stream.read(MAX_UPLOAD_BYTES + 1)
                after = os.fstat(fd)
                if len(raw) != before.st_size or before.st_mtime_ns != after.st_mtime_ns:
                    raise ArchiveError("image_changed", 409)
            yield item.name, raw


def _managed_files(live: Path, trash: Path, journal: dict, check_trash: bool):
    if live.parent.is_symlink() or trash.parent.is_symlink() or trash.is_symlink():
        raise ArchiveError("unsafe_image", 409)
    if check_trash and trash.is_dir():
        # A filtered or lost Store row must not turn a partial backup into a clean one.
        for folder in trash.iterdir():
            if not _BATCH.fullmatch(folder.name):
                continue
            if folder.is_symlink() or not folder.is_dir():
                raise ArchiveError("unsafe_image", 409)
            expected = set(journal.get(folder.name, {}).get("files", ()))
            if any(is_managed_image(item.name) and item.name not in expected for item in folder.iterdir()):
                raise ArchiveError("invalid_journal", 409)
    for name, data in _read_images(live):
        yield f"images/{name}", data
    for key, batch in journal.items():
        _require(_BATCH.fullmatch(key), "invalid_journal")
        for name, data in _read_images(trash / key, set(batch["files"])):
            yield f"trash/{key}/{name}", data


def capture(content: dict, live: Path, trash: Path, created: str, export: bool,
            check_trash: bool = False) -> tuple[Snapshot, bytes | None]:
    """Hash the current files under the image lock. Comparison needs no second ZIP."""
    if export:
        _validate_records(content)
    _limit(2, MAX_MEMBERS)  # Records and manifest are present even without images.
    output = BytesIO()
    files = {}
    with ZipFile(output, "w", compression=ZIP_STORED) as archive:
        if export:
            payload = _json_bytes(content)
            _limit(len(payload), MAX_RECORDS)
            archive.writestr(_RECORDS, payload)
            files[_RECORDS] = _info(payload)
        for name, raw in _managed_files(live, trash, content["image_trash"], export or check_trash):
            _limit(len(files) + 2, MAX_MEMBERS)
            if export:
                _check_image(name, raw)
                _limit(output.tell() + len(raw), MAX_ARCHIVE)
                archive.writestr(name, raw)
            files[name] = _info(raw)
        counts = _counts(content, files)
        if export:
            manifest = _json_bytes({"domain": DOMAIN, "format_version": ARCHIVE_VERSION,
                                    "integration_version": INTEGRATION_VERSION, "created_at": created,
                                    "files": files, "counts": counts})
            _limit(len(manifest), MAX_MANIFEST)
            archive.writestr(_MANIFEST, manifest)
    _limit(output.tell(), MAX_ARCHIVE)
    return Snapshot(content, files, counts), output.getvalue() if export else None


def _read_archive(raw) -> tuple[Snapshot, dict]:
    _limit(len(raw), MAX_ARCHIVE)
    # This writer emits a single disk, no ZIP64, no comments and no compressed members.
    # Bound the central directory before zipfile materializes its list of members.
    _require(raw[:4] == b"PK\x03\x04" and len(raw) >= 22 and raw[-22:-18] == b"PK\x05\x06")
    disk, start, n, total, size, offset, comment = struct.unpack("<4H2IH", raw[-18:])
    _require(not (disk or start or comment) and n == total and n >= 2 and offset + size == len(raw) - 22)
    _limit(total, MAX_MEMBERS)
    _limit(size, MAX_MANIFEST)
    with ZipFile(BytesIO(raw)) as archive:
        items = archive.infolist()
        names = {item.filename for item in items}
        _require(len(names) == len(items) == total and {_MANIFEST, _RECORDS} <= names)
        for item in items:
            _require(item.orig_filename == item.filename and not item.flag_bits & 1
                     and item.compress_type == ZIP_STORED and item.compress_size == item.file_size
                     and stat.S_IFMT(item.external_attr >> 16) in (0, stat.S_IFREG))
            _limit(item.file_size, {_RECORDS: MAX_RECORDS, _MANIFEST: MAX_MANIFEST}.get(item.filename, MAX_UPLOAD_BYTES))
        manifest = _read_json(archive.read(_MANIFEST))
        _require(manifest.get("domain") == DOMAIN)
        version = manifest.get("format_version")
        _require(type(version) is int and version == ARCHIVE_VERSION, "unsupported_version")
        _require(isinstance(manifest.get("integration_version"), str) and isinstance(manifest.get("created_at"), str))
        _require(datetime.fromisoformat(manifest["created_at"]).tzinfo is not None)
        files = manifest.get("files")
        _require(isinstance(files, dict) and set(files) == names - {_MANIFEST}, "checksum_mismatch")
        records = archive.read(_RECORDS)
        _require(files[_RECORDS] == _info(records), "checksum_mismatch")
        content = _read_json(records)
        _validate_records(content)
        for path in names - {_MANIFEST, _RECORDS}:
            _require(_image_path(path, content["image_trash"]))
            data = archive.read(path)
            _require(files[path] == _info(data), "checksum_mismatch")
            _check_image(path, data)
        counts = _counts(content, files)
        _require(_json_bytes(counts) == _json_bytes(manifest.get("counts")), "checksum_mismatch")
        return Snapshot(content, files, counts), manifest


def read_archive(raw: bytes) -> tuple[Snapshot, dict]:
    """Handle a broken upload without reflecting archive names or its contents."""
    try:
        return _read_archive(raw)
    except (BadZipFile, ValueError, TypeError, OverflowError, RecursionError, NotImplementedError,
            RuntimeError, EOFError, OSError, struct.error):
        raise ArchiveError() from None
