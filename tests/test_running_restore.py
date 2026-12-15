"""Running-HA test target. No paths or backup files accepted from outside the synthetic fixtures."""

from __future__ import annotations

import asyncio
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
from shutil import copytree
import stat
from unittest.mock import AsyncMock, patch
from zipfile import ZipFile

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import CoreState
from homeassistant.helpers import device_registry as dr, entity_registry as er
import pytest

from custom_components.device_companion.archive import ArchiveError, MAX_UPLOAD_BYTES, read_archive
from custom_components.device_companion.archive_view import RecordArchiveView, _environment, _snapshot
from custom_components.device_companion.const import DOMAIN
from custom_components.device_companion.images import image_lock, is_managed_image
from custom_components.device_companion.restore_journal import RestoreJournal
from custom_components.device_companion.restore_plan import SelectionRequest, image_dependencies

from test_restore_drill import (
    ASSET, OLD_NAME, SUBSCRIPTION, _insert, _run, populated, synthetic,
)

OP = "a" * 32
OTHER = "b" * 32
LOCAL = "6" * 32
DISABLED = "5" * 32


def _digest(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _file_identity(info):
    # A read can update atime. Compare identity and writes, never access times.
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_mode, info.st_nlink)


def _image_proof(directory, name, *, release=None, expected=None):
    """Verify file identity as well as content immediately before unlink in this fixture."""
    if not is_managed_image(name) or directory.is_symlink() or directory.parent.is_symlink():
        return "unsafe"
    path = directory / name
    try:
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > MAX_UPLOAD_BYTES:
            return "unsafe"
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
            data = stream.read(MAX_UPLOAD_BYTES + 1)
            final = os.fstat(stream.fileno())
        digest = sha256(data).hexdigest()
        if expected is not None and expected != digest:
            return "changed"
        identity = _file_identity(final)
        proof = _digest([identity, digest])
        if (_file_identity(info) != identity or _file_identity(path.lstat()) != identity
                or len(data) != final.st_size):
            return "changed"
        if release is not None and release == proof:
            path.unlink()
            return None
        return proof
    except FileNotFoundError:
        return None if release is None else "missing"


def _create_file(directory, name, raw, expected):
    if _image_proof(directory, name) is not None:
        raise ArchiveError("image_changed", 409)
    with ZipFile(BytesIO(raw)) as archive:
        data = archive.read(f"images/{name}")
    assert sha256(data).hexdigest() == expected["sha256"]
    with (directory / name).open("xb") as output:
        output.write(data)
        output.flush()
        info = os.fstat(output.fileno())
    return _digest([_file_identity(info), expected["sha256"]])


def _record_proof(hass, manager, key, expected=None):
    """Include local registry generations and edits which the portable archive omits."""
    registry = er.async_get(hass)
    entries = er.async_entries_for_config_entry(registry, key)
    device = dr.async_get(hass).async_get_device(identifiers={(DOMAIN, key)})
    entry = hass.config_entries.async_get_entry(key)
    if entry is None:
        return "orphan" if device or entries else None
    if entry.domain != DOMAIN or entry.setup_lock.locked():
        return "busy"
    if entry.state != (ConfigEntryState.NOT_LOADED if entry.disabled_by else ConfigEntryState.LOADED):
        return "busy"
    if device and (device.config_entries != {key} or device.identifiers != {(DOMAIN, key)}):
        return "shared"
    if any(item.platform != DOMAIN for item in entries):
        return "shared"
    row = next(r for r in _snapshot(hass, manager)["records"] if r["entry_id"] == key)
    if expected is not None:
        original = deepcopy(expected)
        for item in original["entities"]:
            item["device_id"] = device.id
        if _digest(row) != _digest(original):
            raise ArchiveError("restore_changed", 409)
    devices = None if device is None else [device.id, device.modified_at.isoformat(), device.name_by_user,
                                          device.area_id, device.disabled_by, sorted(device.labels)]
    bindings = sorted((e.id, e.modified_at.isoformat(), e.hidden_by, e.icon) for e in entries)
    return _digest([row, devices, bindings])


class _SyntheticTarget:
    """The only write implementation lives here, outside the installed integration."""

    def __init__(self, manager):
        self.manager = manager
        self.hass = manager.hass
        self.directory = manager.directory

    async def async_observe(self, step):
        if step["kind"] == "record":
            return _record_proof(self.hass, self.manager, step["key"])
        return await self.hass.async_add_executor_job(_image_proof, self.directory, step["key"])

    async def async_create(self, step, raw, saved):
        key = step["key"]
        if step["kind"] == "image":
            async with image_lock(self.hass):
                return await self.hass.async_add_executor_job(
                    _create_file, self.directory, key, raw, saved.files[f"images/{key}"]
                )
        row = next(r for r in saved.content["records"] if r["entry_id"] == key)
        paths = image_dependencies(row)[0]
        if paths:
            async with image_lock(self.hass):
                for path in paths:
                    name = path.removeprefix("images/")
                    checked = await self.hass.async_add_executor_job(
                        lambda: _image_proof(self.directory, name, expected=saved.files[path]["sha256"])
                    )
                    if not checked or len(checked) != 64 or any(
                        name in row["files"] for row in self.manager.trash.values()
                    ):
                        raise ArchiveError("image_changed", 409)
        # Check actual occupancy and availability again, after the progress write.
        occupied, missing = _environment(self.hass, saved)
        if (key in occupied or key in missing or self.hass.config_entries.async_get_entry(key)
                or (row["unique_id"] and self.hass.config_entries.async_entry_for_domain_unique_id(
                    DOMAIN, row["unique_id"]))):
            raise ArchiveError("selection_changed", 409)
        await _insert(self.hass, row)
        return _record_proof(self.hass, self.manager, key, row)

    async def async_release(self, step):
        key, proof = step["key"], step["proof"]
        async with image_lock(self.hass):
            if step["kind"] == "record":
                async with self.manager.entry_lock(self.hass, key):
                    if _record_proof(self.hass, self.manager, key) != proof:
                        return "record_changed"
                    result = await self.hass.config_entries.async_remove(key)
                return not result["require_restart"] and _record_proof(self.hass, self.manager, key) is None

            before = _snapshot(self.hass, self.manager)
            refs, issues = await self.manager._async_references()
            if before != _snapshot(self.hass, self.manager):
                return "references_unclear"
            family = {key}
            if key.endswith(("_display.webp", "_thumb.webp")):
                root = key.rsplit("_", 1)[0]
                family.update((root + "_display.webp", root + "_thumb.webp"))
            if self.manager.trash_incomplete or issues:
                return "references_unclear"
            if refs & family:
                return "shared_image"
            return await self.hass.async_add_executor_job(
                lambda: _image_proof(self.directory, key, release=proof) is None
            )


async def _revision(manager, raw):
    saved, manifest = await manager.hass.async_add_executor_job(read_archive, raw)
    _, report = await RecordArchiveView(manager).async_preflight(saved, manifest, SelectionRequest())
    return report["selection"]["revision"]


async def _assert_panel(journal, scenario, number=None):
    report = await asyncio.wait_for(journal.async_task_panel(number), timeout=3)
    assert set(report) == {"jobs", "task"}
    assert set(report["task"]) == {"number", "phase", "direction", "total", "steps"}
    assert all(set(row) == {"kind", "state", "reason"} for row in report["task"]["steps"])
    assert not any(value in json.dumps(report) for value in (OP, ASSET, OLD_NAME, "dc_img_", "proof", "request"))
    fixture = Path(__file__).parent / "fixtures" / "restore-scenarios.json"
    saved = await journal.hass.async_add_executor_job(fixture.read_text)
    assert {"read_only": True, **report} == json.loads(saved)[scenario]


def _assert_running(hass):
    assert hass.state is CoreState.running and hass.services.has_service(DOMAIN, "replace_consumable")
    assert hass.config_entries.async_get_entry(LOCAL).state == ConfigEntryState.LOADED


async def _apply(hass, manager, raw, pipe):
    _assert_running(hass)
    before = _snapshot(hass, manager)
    journal = RestoreJournal(manager, _SyntheticTarget(manager))
    revision = await _revision(manager, raw)
    result = await journal.async_apply(OP, raw, "1,2,5", revision)
    assert result["phase"] == "applied" and result["verified"] == result["total"] == 5, result
    after = _snapshot(hass, manager)
    assert len(after["records"]) == 5 and after["image_trash"] == before["image_trash"]
    assert all(row in after["records"] for row in before["records"])
    assert len(hass.config_entries.async_get_entry(SUBSCRIPTION).options["service_payments"]) == 500
    assert hass.config_entries.async_get_entry(DISABLED).disabled_by
    assert await journal.async_apply(OP, raw, "5,2,1", revision) == result
    with pytest.raises(ArchiveError, match="restore_request_conflict"):
        await journal.async_apply(OP, raw, "1", revision)
    assert await hass.config_entries.async_reload(ASSET)
    await hass.async_block_till_done()
    assert (await journal.async_status())[OP] == result
    _assert_running(hass)
    return before


async def _undo(hass, manager, raw, pipe):
    journal = RestoreJournal(manager, _SyntheticTarget(manager))
    report = (await journal.async_status())[OP]
    assert report["phase"] == "applied" and report["verified"] == 5, report
    await _assert_panel(journal, "applied")
    result = await journal.async_rollback(OP)
    assert result["phase"] == "reverted" and result["released"] == 5, result
    await _assert_panel(journal, "reverted")
    assert await journal.async_rollback(OP) == result
    await hass.async_block_till_done()
    _assert_running(hass)
    return _snapshot(hass, manager)


async def _check_empty(hass, manager, raw, pipe):
    journal = RestoreJournal(manager, _SyntheticTarget(manager))
    assert (await journal.async_status())[OP]["phase"] == "reverted"
    assert not hass.states.get(OLD_NAME)
    assert not dr.async_get(hass).async_get_device(identifiers={(DOMAIN, ASSET)})
    assert not er.async_entries_for_config_entry(er.async_get(hass), ASSET)
    _assert_running(hass)
    return _snapshot(hass, manager)


def _files(folder):
    return {f.relative_to(folder): f.read_bytes() for f in folder.rglob("*.webp")}


def test_apply_and_undo_across_running_processes(tmp_path, populated):
    source, raw, _ = populated
    folder = copytree(source, tmp_path.resolve() / "active")
    original = _files(folder)
    before = _run(folder, _apply, raw)
    assert len(_files(folder)) == len(original) + 2
    assert _run(folder, _undo) == before
    assert _run(folder, _check_empty) == before
    assert _files(folder) == original


async def _interrupt_after_record(hass, manager, raw, pipe):
    class StopBeforeSecond(_SyntheticTarget):
        async def async_create(self, step, source, saved):
            if step["key"] == SUBSCRIPTION:
                # Wait for HA's own delayed storage, without editing or flushing its stores.
                def persisted():
                    storage = Path(hass.config.path(".storage"))
                    return all(ASSET in (storage / key).read_text() for key in (
                        "core.config_entries", "core.entity_registry", "core.device_registry"
                    ))

                async with asyncio.timeout(30):
                    while not await hass.async_add_executor_job(persisted):
                        await asyncio.sleep(0.2)
                pipe.send("record-durable")
                await asyncio.Event().wait()
            return await super().async_create(step, source, saved)

    journal = RestoreJournal(manager, StopBeforeSecond(manager))
    await journal.async_apply(OP, raw, "1,2", await _revision(manager, raw))


async def _after_interruption(hass, manager, raw, pipe):
    journal = RestoreJournal(manager, _SyntheticTarget(manager))
    result = (await journal.async_status())[OP]
    assert result["phase"] == "interrupted" and result["verified"] == 3 and result["absent"] == 1, result
    await _assert_panel(journal, "interrupted")
    assert hass.states.get(OLD_NAME) and not hass.config_entries.async_get_entry(SUBSCRIPTION)
    with pytest.raises(ArchiveError, match="restore_interrupted"):
        await journal.async_apply(OTHER, raw, "2", await _revision(manager, raw))
    state = await journal.async_rollback(OP)
    assert state["phase"] == "reverted" and state["released"] == 3 and state["absent"] == 1, state
    await _assert_panel(journal, "absent")
    await hass.async_block_till_done()
    assert not hass.config_entries.async_get_entry(ASSET)
    _assert_running(hass)
    return _snapshot(hass, manager)


def test_terminate_after_durable_entry_then_inspect_and_undo(tmp_path, populated):
    source, raw, _ = populated
    folder = copytree(source, tmp_path.resolve() / "interrupted")
    files = _files(folder)
    _run(folder, _interrupt_after_record, raw, stop_at="record-durable")
    assert len(_files(folder)) == len(files) + 2
    # No ZIP or sidecar metadata is needed to inspect and undo an interrupted operation.
    restored = _run(folder, _after_interruption, raw)
    assert len(restored["records"]) == 2 and _files(folder) == files
    assert _run(folder, _check_empty) == restored


async def _interrupt_before_receipt(hass, manager, raw, pipe):
    class StopAfterCreate(_SyntheticTarget):
        async def async_create(self, step, source, saved):
            await super().async_create(step, source, saved)
            pipe.send("file-without-proof")
            await asyncio.Event().wait()

    journal = RestoreJournal(manager, StopAfterCreate(manager))
    await journal.async_apply(OP, raw, "1,2", await _revision(manager, raw))


async def _check_uncertain(hass, manager, raw, pipe):
    journal = RestoreJournal(manager, _SyntheticTarget(manager))
    state = (await journal.async_status())[OP]
    assert state["phase"] == "interrupted" and state["protected"] == 1 and state["waiting"] == 3
    await _assert_panel(journal, "unconfirmed")
    result = await journal.async_rollback(OP)
    assert result["phase"] == "review" and result["protected"] == 1 and not result["released"]
    assert not hass.config_entries.async_get_entry(ASSET)
    _assert_running(hass)


def test_crash_before_ownership_receipt_keeps_ambiguous_file(tmp_path, populated):
    source, raw, _ = populated
    folder = copytree(source, tmp_path.resolve() / "uncertain")
    _run(folder, _interrupt_before_receipt, raw, stop_at="file-without-proof")
    files = _files(folder)
    assert len(files) == len(_files(source)) + 1
    _run(folder, _check_uncertain)
    assert _files(folder) == files


async def _race_and_fail(hass, manager, raw, pipe):
    paused, resume = asyncio.Event(), asyncio.Event()

    class FaultAfterFirst(_SyntheticTarget):
        async def async_create(self, step, source, saved):
            if step["key"] == SUBSCRIPTION:
                paused.set()
                await resume.wait()
                raise OSError("simulated failure")
            return await super().async_create(step, source, saved)

    journal = RestoreJournal(manager, FaultAfterFirst(manager))
    revision = await _revision(manager, raw)
    task = asyncio.create_task(journal.async_apply(OP, raw, "1,2", revision))
    task.add_done_callback(lambda _: paused.set())
    try:
        await asyncio.wait_for(paused.wait(), timeout=10)
        if task.done():
            await task  # Surface an early failure instead of a misleading pause timeout.
            pytest.fail("The batch finished without reaching the concurrent write")
        _assert_running(hass)
        assert hass.states.get(OLD_NAME)
        competitor = RestoreJournal(manager, _SyntheticTarget(manager))
        progress = (await asyncio.wait_for(competitor.async_progress(), timeout=2))[OP]
        assert progress["phase"] == "applying" and progress["created"] == 3 and progress["writing"] == 1
        await _assert_panel(competitor, "applying")
        with pytest.raises(ArchiveError, match="restore_busy"):
            await competitor.async_apply(OTHER, raw, "1,2", revision)
        with pytest.raises(ArchiveError, match="restore_busy"):
            await competitor.async_rollback(OP)
        # A normal user can still update an existing device while the batch is in progress.
        entry = hass.config_entries.async_get_entry(LOCAL)
        hass.config_entries.async_update_entry(entry, data={**entry.data, "total_price": 125.50})
        await hass.async_block_till_done()
    finally:
        resume.set()
    with pytest.raises(OSError, match="simulated failure"):
        await task
    assert (await journal.async_status())[OP]["phase"] == "reverted"
    assert hass.config_entries.async_get_entry(LOCAL).data["total_price"] == 125.5
    assert not hass.config_entries.async_get_entry(ASSET)
    _assert_running(hass)


def test_ordinary_failure_reverts_only_the_batch_and_preserves_concurrent_work(tmp_path, populated):
    source, raw, _ = populated
    folder = copytree(source, tmp_path.resolve() / "busy")
    _run(folder, _race_and_fail, raw)
    after = _run(folder, _check_empty)
    assert len(after["records"]) == 2 and after["records"][-1]["data"]["total_price"] == 125.5
    assert _files(folder) == _files(source)


async def _concurrent_payment(hass, manager, raw, pipe):
    class LaterEdit(_SyntheticTarget):
        async def async_create(self, step, source, saved):
            if step["key"] == SUBSCRIPTION:
                await hass.services.async_call(DOMAIN, "replace_consumable", {
                    "entity_id": OLD_NAME, "cons_id": "filter-original", "cost": 8,
                    "request_id": "another-person",
                }, blocking=True)
                await hass.async_block_till_done()
                raise OSError("simulated failure")
            return await super().async_create(step, source, saved)

    journal = RestoreJournal(manager, LaterEdit(manager))
    with pytest.raises(OSError, match="simulated failure"):
        await journal.async_apply(OP, raw, "1,2", await _revision(manager, raw))
    assert hass.states.get(OLD_NAME).attributes["total_consumable_cost"] == 17.5
    return await journal.async_rollback(OP)


async def _check_payment(hass, manager, raw, pipe):
    journal = RestoreJournal(manager, _SyntheticTarget(manager))
    result = await journal.async_rollback(OP)
    await _assert_panel(journal, "review")
    assert hass.states.get(OLD_NAME).attributes["total_consumable_cost"] == 17.5
    assert not hass.config_entries.async_get_entry(SUBSCRIPTION)
    return result


def test_new_payment_and_its_image_pair_survive_failure_and_retry(tmp_path, populated):
    source, raw, _ = populated
    folder = copytree(source, tmp_path.resolve() / "paid")
    result = _run(folder, _concurrent_payment, raw)
    assert result["phase"] == "review" and result["protected"] == 3 and result["absent"] == 1
    assert _run(folder, _check_payment) == result
    assert len(_files(folder)) == len(_files(source)) + 2


async def _shared_images(hass, manager, raw, pipe):
    journal = RestoreJournal(manager, _SyntheticTarget(manager))
    first = await journal.async_apply(OP, raw, "1", await _revision(manager, raw))
    second = await journal.async_apply(OTHER, raw, "5", await _revision(manager, raw))
    assert first["verified"] == 3 and second["verified"] == second["total"] == 1
    await _assert_panel(journal, "second")
    result = await journal.async_rollback(OP)
    assert result["phase"] == "review" and result["released"] == 1 and result["protected"] == 2, result
    assert not hass.config_entries.async_get_entry(ASSET)
    assert hass.config_entries.async_get_entry(DISABLED).disabled_by
    await _assert_panel(journal, "shared", 1)
    # The second operation did not create either file. It cannot claim them on rollback.
    assert (await journal.async_rollback(OTHER))["released"] == 1
    assert await journal.async_rollback(OP) == result
    _assert_running(hass)


def test_disabled_record_uses_both_files_without_transferring_ownership(tmp_path, populated):
    source, raw, _ = populated
    folder = copytree(source, tmp_path.resolve() / "shared")
    _run(folder, _shared_images, raw)
    assert len(_files(folder)) == len(_files(source)) + 2


async def _cancel_undo(hass, manager, raw, pipe):
    class CancelBeforeImages(_SyntheticTarget):
        async def async_release(self, step):
            if step["kind"] == "image":
                await _assert_panel(RestoreJournal(manager, _SyntheticTarget(manager)), "reverting")
                raise asyncio.CancelledError
            return await super().async_release(step)

    journal = RestoreJournal(manager, CancelBeforeImages(manager))
    await journal.async_apply(OP, raw, "1", await _revision(manager, raw))
    with pytest.raises(asyncio.CancelledError):
        await journal.async_rollback(OP)
    assert not hass.config_entries.async_get_entry(ASSET)
    assert (await journal.async_progress())[OP]["phase"] == "interrupted"


async def _resume_undo(hass, manager, raw, pipe):
    journal = RestoreJournal(manager, _SyntheticTarget(manager))
    state = (await journal.async_status())[OP]
    assert state["phase"] == "interrupted" and state["released"] == 1 and state["verified"] == 2
    await _assert_panel(journal, "rollback_interrupted")
    result = await journal.async_rollback(OP)
    assert result["phase"] == "reverted" and result["released"] == 3
    _assert_running(hass)


def test_undo_can_be_checked_and_finished_later_without_zip(tmp_path, populated):
    source, raw, _ = populated
    folder = copytree(source, tmp_path.resolve() / "resume")
    _run(folder, _cancel_undo, raw)
    assert len(_files(folder)) == len(_files(source)) + 2
    _run(folder, _resume_undo)
    assert _files(folder) == _files(source)


async def _storage_fails(hass, manager, raw, pipe):
    journal = RestoreJournal(manager, _SyntheticTarget(manager))
    before = _snapshot(hass, manager)
    revision = await _revision(manager, raw)
    with pytest.raises(ArchiveError, match="invalid_restore_id"):
        await journal.async_apply("invalid", raw, "1", revision)
    with pytest.raises(ArchiveError, match="unknown_restore_id"):
        await journal.async_rollback(OTHER)
    # A swallowed write error must not start the batch.
    with patch.object(journal.store, "async_save", AsyncMock()):
        with pytest.raises(ArchiveError, match="restore_progress_unconfirmed"):
            await journal.async_apply(OP, raw, "1", revision)
    assert await journal.async_status() == {}
    assert _snapshot(hass, manager) == before
    _assert_running(hass)


def test_unconfirmed_initial_checkpoint_cannot_start_creating_data(tmp_path, populated):
    source, raw, _ = populated
    folder = copytree(source, tmp_path.resolve() / "unsaved")
    _run(folder, _storage_fails, raw)
    assert _files(folder) == _files(source)


async def _renamed(hass, manager, raw, pipe):
    journal = RestoreJournal(manager, _SyntheticTarget(manager))
    await journal.async_apply(OP, raw, "1", await _revision(manager, raw))
    registry = er.async_get(hass)
    registry.async_update_entity(OLD_NAME, name="新名称")
    await hass.async_block_till_done()
    result = await journal.async_rollback(OP)
    assert result["phase"] == "review" and result["protected"] == 3 and not result["released"]
    assert registry.async_get(OLD_NAME).name == "新名称"
    _assert_running(hass)


def test_user_renamed_entity_protects_record_and_its_images(tmp_path, populated):
    source, raw, _ = populated
    folder = copytree(source, tmp_path.resolve() / "renamed")
    _run(folder, _renamed, raw)
    assert len(_files(folder)) == len(_files(source)) + 2


def test_file_read_can_update_access_time_without_changing_ownership(tmp_path):
    name = f"dc_img_{OP}_display.webp"
    path = tmp_path / name
    path.write_bytes(b"original")
    before = path.lstat()
    os.utime(path, ns=(before.st_atime_ns - 60_000_000_000, before.st_mtime_ns))
    earlier = path.lstat()
    assert before.st_atime != earlier.st_atime
    assert _file_identity(before) == _file_identity(earlier)
    # Reproduce an atime change between the first stat and the descriptor read
    # even on a filesystem mounted with noatime.
    with patch.object(os, "fstat", return_value=before):
        result = _image_proof(tmp_path, name)
    assert result == _image_proof(tmp_path, name) and len(result) == 64


def test_same_bytes_in_a_different_file_or_link_do_not_authorize_removal(tmp_path):
    name = f"dc_img_{OP}_display.webp"
    path = tmp_path / name
    path.write_bytes(b"original")
    proof = _image_proof(tmp_path, name)
    other = tmp_path / "replacement"
    other.write_bytes(path.read_bytes())
    other.replace(path)
    assert _image_proof(tmp_path, name, release=proof) != proof and path.exists()
    second = _image_proof(tmp_path, name)
    other.hardlink_to(path)
    assert _image_proof(tmp_path, name, release=second) == "unsafe" and path.exists()
    path.unlink()
    path.symlink_to(other)
    assert _image_proof(tmp_path, name, release=second) == "unsafe" and path.is_symlink()
    assert other.read_bytes() == b"original"


async def _receipt_fails(hass, manager, raw, pipe):
    journal = RestoreJournal(manager, _SyntheticTarget(manager))
    persist = journal.store.async_save

    async def skip_receipt(data):
        if data[OP]["steps"][0]["state"] != "created":
            await persist(data)

    with patch.object(journal.store, "async_save", side_effect=skip_receipt):
        with pytest.raises(ArchiveError, match="restore_progress_unconfirmed"):
            await journal.async_apply(OP, raw, "1", await _revision(manager, raw))
    state = (await journal.async_status())[OP]
    assert state["phase"] == "review" and state["protected"] == 1 and state["waiting"] == 2
    assert not hass.config_entries.async_get_entry(ASSET)
    _assert_running(hass)


def test_failed_ownership_save_does_not_use_in_memory_proof_to_unlink(tmp_path, populated):
    source, raw, _ = populated
    folder = copytree(source, tmp_path.resolve() / "unconfirmed")
    _run(folder, _receipt_fails, raw)
    assert len(_files(folder)) == len(_files(source)) + 1


@pytest.mark.parametrize("defect", [
    "phase", "missing_proof", "extra_proof", "duplicate", "path", "order", "incomplete", "overlap",
])
def test_inconsistent_progress_cannot_authorize_rollback(defect):
    from custom_components.device_companion.restore_journal import _validate

    image = {"kind": "image", "key": f"dc_img_{OP}_display.webp", "state": "created", "proof": "c" * 64}
    record = {"kind": "record", "key": ASSET, "state": "writing"}
    job = {"phase": "applying", "request": "d" * 64, "steps": [image, record]}
    jobs = {OP: job}
    _validate(jobs)
    if defect == "phase":
        job["phase"] = "invalid"
    elif defect == "missing_proof":
        image.pop("proof")
    elif defect == "extra_proof":
        record["proof"] = image["proof"]
    elif defect == "duplicate":
        job["steps"].insert(0, dict(image))
    elif defect == "path":
        image["key"] = "../" + image["key"]
    elif defect == "order":
        job["steps"].reverse()
    elif defect == "incomplete":
        job["phase"] = "applied"
    elif defect == "overlap":
        jobs[OTHER] = deepcopy(job)
    with pytest.raises(ArchiveError, match="invalid_restore_journal"):
        _validate(jobs)


async def _new_owner(hass, manager, raw, pipe):
    journal = RestoreJournal(manager, _SyntheticTarget(manager))
    first_revision = await _revision(manager, raw)
    await journal.async_apply(OP, raw, "1", first_revision)
    original = await journal.async_rollback(OP)
    assert original["released"] == 3 and original["phase"] == "reverted"
    assert await journal.async_apply(OP, raw, "1", first_revision) == original
    assert not hass.config_entries.async_get_entry(ASSET)
    current = await journal.async_apply(OTHER, raw, "1", await _revision(manager, raw))
    stale = await journal.async_rollback(OP)
    assert stale["phase"] == "review" and stale["protected"] == 3 and not stale["released"]
    await _assert_panel(journal, "reappeared", 1)
    assert (await journal.async_status())[OTHER] == current
    assert hass.states.get(OLD_NAME)
    assert (await journal.async_rollback(OTHER))["released"] == 3
    _assert_running(hass)


def test_old_request_cannot_remove_reintroduced_ids_and_file_names(tmp_path, populated):
    source, raw, _ = populated
    folder = copytree(source, tmp_path.resolve() / "new-owner")
    _run(folder, _new_owner, raw)
    assert _files(folder) == _files(source)
