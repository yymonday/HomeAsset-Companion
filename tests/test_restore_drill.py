"""Synthetic-only, on-disk HA recovery drill. No user paths, ZIP inputs or live HA."""

from __future__ import annotations

import asyncio
from copy import deepcopy
from datetime import date, datetime
from io import BytesIO
import json
import multiprocessing
import os
from pathlib import Path
from shutil import copytree
from tempfile import TemporaryDirectory
from types import MappingProxyType, SimpleNamespace
from unittest.mock import AsyncMock, Mock
from zipfile import ZipFile

from homeassistant import bootstrap, config_entries as ce, loader
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.setup import async_setup_component
from PIL import Image
import pytest

from custom_components.device_companion.archive import ArchiveError, capture, read_archive
from custom_components.device_companion.archive_view import RecordArchiveView, _snapshot
from custom_components.device_companion.const import DOMAIN
from custom_components.device_companion.helpers import add_months_to_date
from custom_components.device_companion.images import image_lock, prepare_image, write_image
from custom_components.device_companion.restore_plan import SelectionRequest, image_dependencies

ASSET = "1" * 32
SUBSCRIPTION = "2" * 32
OLD_NAME = "sensor.previous_filter_unit"
CHANGE = {"entity_id": OLD_NAME, "cons_id": "filter-original", "request_id": "change-once",
          "cost": 9.50, "expected_revision": "0"}


async def _start(folder):
    """Boot real registries, config entries, platforms and stores. Never open a port."""
    hass = HomeAssistant(str(folder))
    hass.config.skip_pip = True
    await hass.config.async_set_time_zone("Asia/Shanghai")
    loader.async_setup(hass)
    hass.config_entries = ce.ConfigEntries(hass, {})
    await loader.async_get_custom_components(hass)
    await bootstrap.async_load_base_functionality(hass)
    hass.config.components.add("http")
    hass.http = Mock(async_register_static_paths=AsyncMock())
    assert await async_setup_component(hass, "persistent_notification", {})
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_start()
    await hass.async_block_till_done()
    return hass


def _picture(color):
    buf = BytesIO()
    Image.new("RGB", (36, 28), color).save(buf, "PNG")
    return buf.getvalue()


def _upload():
    return {"entity_id": OLD_NAME, "target": "main", "request_id": "picture-once",
            "file": _picture("red")}


def _unused_pair(folder):
    pair = write_image(folder, prepare_image(_picture("blue")))
    for field in ("url", "thumbnail_url"):
        os.utime(folder / Path(pair[field]).name, (1700000000, 1700000000))
    return Path(pair["url"]).name


def _subscription():
    dates = [str(add_months_to_date(date(1980, 1, 1), i)) for i in range(501)]
    rows = [{"id": f"old-{i}", "amount": 12.345 if i == 0 else 10.0,
             "payment_type": "renewal" if i else "initial", "paid_at": start,
             "period_start": start, "period_end": dates[i + 1], "months_covered": 1}
            for i, start in enumerate(dates[:-1])]
    return {"service_payments": rows, "service_period_start": dates[-2],
            "expiration_date": dates[-1], "service_period_months": 1,
            "accumulated_cost": 4990, "sync_to_calendar": False}


async def _source(hass, manager):
    """Use integration actions so that retry receipts, reloads and images are real."""
    options = {
        "consumables_list": [{"id": "filter-original", "name": "滤芯", "price": 0,
                              "last_replace": "2024-02-29", "cycle": 90, "show_on_card": False}],
        "accessories_list": [{"id": "part-original", "name": "配件", "price": 4,
                              "purchase_date": "2024-02-29"}],
        "legacy_field": [0, False, None, "保留"],
    }
    for i, (kind, category, settings) in enumerate([
        ("asset", "生活家电", options),
        ("service", "虚拟服务", _subscription()),
        ("memorial", "纪念珍藏", {"story": "合成样本"}),
        ("event", "纪念事件", {}),
        ("asset", "数码产品", {}),
    ], 1):
        title = f"演练{i}"
        entry = ce.ConfigEntry(
            domain=DOMAIN, source="user", entry_id=str(i) * 32, version=2, minor_version=0,
            title=title, unique_id="old-unit" if i == 1 else None,
            disabled_by=ce.ConfigEntryDisabler.USER if i == 5 else None,
            pref_disable_polling=i == 3, discovery_keys=MappingProxyType({}),
            data={"kind": kind, "category": category, "device_name": title,
                  "purchase_date": "1980-01-01" if i == 2 else "2024-02-29",
                  "total_price": 12.345 if i == 2 else 0},
            options={"schema_version": 2, **settings},
        )
        await hass.config_entries.async_add(entry)
    await hass.async_block_till_done()
    registry = er.async_get(hass)
    original = registry.async_get_entity_id("sensor", DOMAIN, f"companion_{ASSET}")
    registry.async_update_entity(original, new_entity_id=OLD_NAME, name="保留这个别名")
    await hass.async_block_till_done()
    await hass.services.async_call(DOMAIN, "replace_consumable", dict(CHANGE), blocking=True)
    await hass.async_block_till_done()
    await hass.services.async_call(DOMAIN, "record_repair", {
        "entity_id": OLD_NAME, "request_id": "repair-once", "accessory_id": "part-original",
        "cost": 0, "covered": True, "repaired_on": "2024-03-02", "fault": "测试", "work": "保内更换",
    }, blocking=True)
    await hass.async_block_till_done()
    assert not (await manager.async_update(_upload()))["replayed"]
    await hass.async_block_till_done()
    name = await hass.async_add_executor_job(_unused_pair, manager.directory)
    preview = await manager.async_preview()
    assert preview["can_clean"]
    await manager.async_quarantine({"preview_id": preview["preview_id"], "filenames": [name],
                                    "confirm_external_references": True})
    response = await RecordArchiveView(manager).get({"hass_user": SimpleNamespace(is_admin=True)})
    assert response.status == 200
    return response.body


def _write_files(raw, saved, live, trash, selected=None):
    """Consume the validated bytes only in a fresh fixture directory."""
    with ZipFile(BytesIO(raw)) as package:
        for path in saved.files if selected is None else selected:
            if path == "records.json":
                continue
            kind, *parents, name = path.split("/")
            folder = live if kind == "images" else trash / parents[0]
            folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            file = folder / name
            with file.open("xb") as output:
                output.write(package.read(path))
            # The image journal uses size and ns mtime to resume an interrupted move.
            if kind == "trash":
                row = saved.content["image_trash"][parents[0]]
                stamp = next(s for s in row["stamp"] if s[0] == name)
                assert stamp[1] == file.stat().st_size
                os.utime(file, ns=(stamp[2], stamp[2]))


async def _insert(hass, record):
    fields = deepcopy(record)
    entities = fields.pop("entities")
    assert fields["version"] == 2 and fields["domain"] == DOMAIN
    for key in ("created_at", "modified_at"):
        fields[key] = datetime.fromisoformat(fields[key])
    if fields["disabled_by"]:
        fields["disabled_by"] = ce.ConfigEntryDisabler(fields["disabled_by"])
    entry = ce.ConfigEntry(**fields, discovery_keys=MappingProxyType({}))
    registry = er.async_get(hass)
    assert not hass.config_entries.async_get_entry(entry.entry_id)
    for item in entities:
        # Reserve even user-renamed IDs before sensor/calendar setup. Let HA bind devices.
        domain, name = item["entity_id"].split(".")
        assert not registry.async_get(item["entity_id"]) and not hass.states.get(item["entity_id"])
        assert not registry.async_get_entity_id(domain, DOMAIN, item["unique_id"])
        reserved = registry.async_get_or_create(
            domain, DOMAIN, item["unique_id"], suggested_object_id=name, config_entry=entry,
        )
        assert reserved.entity_id == item["entity_id"]
        if item["name"]:
            registry.async_update_entity(reserved.entity_id, name=item["name"])
    await hass.config_entries.async_add(entry)
    await hass.async_block_till_done()
    assert entry.state == (ce.ConfigEntryState.NOT_LOADED if entry.disabled_by else ce.ConfigEntryState.LOADED)


async def _verify(hass, manager, saved, manifest):
    live, report = await RecordArchiveView(manager).async_preflight(saved, manifest)
    assert report["read_only"] and report["errors"] == 0, report
    assert report["same"] == 1 and report["changed"] == report["device_id_only"] == 4, report
    assert {i["code"] for i in report["issues"]} == {"device_id_only", "legacy_precision"}
    assert report["same_images"] == 4 and live.counts == saved.counts
    assert live.files == {k: v for k, v in saved.files.items() if k != "records.json"}
    expected = deepcopy(saved.content)
    mapping = {}
    registry, devices = er.async_get(hass), dr.async_get(hass)
    for row in expected["records"]:
        key = row["entry_id"]
        entry = hass.config_entries.async_get_entry(key)
        device = devices.async_get_device(identifiers={(DOMAIN, key)})
        if row["disabled_by"]:
            assert entry.disabled_by == ce.ConfigEntryDisabler.USER and not row["entities"]
            assert entry.state == ce.ConfigEntryState.NOT_LOADED and device is None
            continue
        assert entry.state == ce.ConfigEntryState.LOADED
        assert device.config_entries == {key} and device.identifiers == {(DOMAIN, key)}
        mapping[key] = device.id
        for item in row["entities"]:
            entity = registry.async_get(item["entity_id"])
            assert entity.config_entry_id == key and entity.unique_id == item["unique_id"]
            assert entity.device_id == device.id != item["device_id"]
            assert hass.states.get(entity.entity_id) is not None
            item["device_id"] = device.id
    assert len(set(mapping.values())) == 4
    # Including creation/modification timestamps, unknown fields, null/false/zero, journal and receipts.
    assert json.dumps(expected, sort_keys=True) == json.dumps(live.content, sort_keys=True)
    assert hass.states.get(OLD_NAME).attributes["total_consumable_cost"] == 9.5
    sub = registry.async_get_entity_id("sensor", DOMAIN, f"companion_{SUBSCRIPTION}")
    bills = hass.states.get(sub).attributes["service_payments"]
    assert len(bills) == 500 and bills[0]["amount"] == 12.345
    return mapping


class _Conflict(Exception):
    """A populated or damaged test target cannot be overwritten."""


async def _restore(hass, manager, raw, fault, pipe):
    saved, manifest = await hass.async_add_executor_job(read_archive, raw)
    live, report = await RecordArchiveView(manager).async_preflight(saved, manifest)
    if (report["errors"] or report["current_only"] or report["changed"] != report["device_id_only"]
            or any(item["code"] not in {"legacy_precision", "device_id_only"} for item in report["issues"])):
        raise _Conflict
    if live.content["records"] or live.files or live.content["image_trash"]:
        if report["new"] or report["new_images"]:
            raise _Conflict
        return "unchanged", await _verify(hass, manager, saved, manifest)

    assert report["new"] == 5 and report["new_images"] == 4
    trash = RecordArchiveView(manager).trash
    if fault == "collision":
        # A new file after preflight must not be replaced even inside staging.
        last = next(name for name in saved.files if name.startswith("trash/"))
        file = trash / last.removeprefix("trash/")
        await hass.async_add_executor_job(lambda: file.parent.mkdir(parents=True))
        await hass.async_add_executor_job(file.write_bytes, b"keep")
    async with image_lock(hass):
        await hass.async_add_executor_job(_write_files, raw, saved, manager.directory, trash)
        await manager.store.async_save(saved.content["image_trash"])
        await manager.async_load()
    for record in saved.content["records"]:
        await _insert(hass, record)
        if fault == "interrupt":
            pipe.send("first-entry")
            await asyncio.Event().wait()  # parent terminates this disposable process
    return "created", await _verify(hass, manager, saved, manifest)


async def _phase(folder, mode, raw, pipe):
    hass = await _start(folder)
    manager = hass.data[DOMAIN]["image_manager"]
    try:
        if callable(mode):
            return await mode(hass, manager, raw, pipe)
        if isinstance(mode, tuple):
            return await _partial_phase(hass, manager, raw, *mode)
        if mode == "source":
            return await _source(hass, manager)
        if mode == "collision":
            with pytest.raises(FileExistsError):
                await _restore(hass, manager, raw, mode, pipe)
            return "collision"
        if mode == "damaged":
            with pytest.raises(_Conflict):
                await _restore(hass, manager, raw, mode, pipe)
            return "rejected"
        if mode == "resume":
            batch, = manager.trash
            assert (await manager.async_restore({"quarantine_id": batch}))["success"]
            assert manager.trash == {}
            return "resumed"
        result = await _restore(hass, manager, raw, mode, pipe)
        if mode == "repeat":
            # A previously successful action must not be applied twice after a cold boot.
            await hass.services.async_call(DOMAIN, "replace_consumable", dict(CHANGE), blocking=True)
            assert (await manager.async_update(_upload()))["replayed"]
            await hass.async_block_till_done()
            assert await _restore(hass, manager, raw, mode, pipe) == result
        return result
    finally:
        await hass.async_stop(force=True)


def _worker(folder, mode, raw, pipe):
    with pipe:
        pipe.send(asyncio.run(_phase(folder, mode, raw, pipe)))


def _run(folder, mode, raw=None, *, stop_at=None):
    """Every boot gets its own process, event loop, HA and registry caches."""
    ctx = multiprocessing.get_context("spawn")
    receive, send = ctx.Pipe(duplex=False)
    child = ctx.Process(target=_worker, args=(folder, mode, raw, send))
    child.start()
    send.close()
    try:
        assert receive.poll(60), f"Timed out during {mode}"
        try:
            result = receive.recv()
        except EOFError:
            child.join(5)  # allow the worker traceback to flush
            pytest.fail(f"HA worker exited during {mode} ({child.exitcode})")
        if mode == "interrupt":
            stop_at = "first-entry"
        if stop_at is not None:
            assert result == stop_at and child.is_alive()
            child.kill()
        child.join(15)
        assert child.exitcode is not None
        assert (child.exitcode != 0) == (stop_at is not None)
        return result
    finally:
        receive.close()
        if child.is_alive():
            child.kill()
            child.join()
        child.close()


@pytest.fixture(scope="module")
def synthetic(tmp_path_factory):
    source = tmp_path_factory.mktemp("synthetic-ha").resolve()
    raw = _run(source, "source")
    saved, _ = read_archive(raw)
    assert saved.counts == {
        "records": 5, "entities": 9, "payments": 500, "images": 2, "trash_images": 2,
        "accessories": 1, "consumables": 1, "repairs": 1, "receipts": 2, "image_receipts": 1,
        "charges": 0, "adjustments": 0, "lifecycle": 0,
    }
    before = _contents(source)
    yield raw
    assert _contents(source) == before


def _contents(folder):
    return {f.relative_to(folder): f.read_bytes() for f in folder.rglob("*") if f.is_file()}


def _attempt(target, raw, fault=None):
    """Promote only a completely verified, cold-booted instance into an empty slot."""
    if target.exists():
        return _run(target, "repeat", raw)
    with TemporaryDirectory(dir=target.parent) as temp:
        stage = Path(temp)
        result = _run(stage, "create" if fault in (None, "damaged") else fault, raw)
        if fault == "collision":
            assert result == "collision" and list((stage / "device_companion_images").glob("*.webp"))
            assert [p.read_bytes() for p in (stage / ".storage").rglob("*.webp")] == [b"keep"]
            return result
        if fault == "interrupt":
            assert len(list(stage.rglob("*.webp"))) == 4
            return result
        action, ids = result
        assert action == "created"
        if fault == "damaged":
            next((stage / "device_companion_images").glob("*_display.webp")).unlink()
            return _run(stage, "damaged", raw)
        assert _run(stage, "check", raw) == ("unchanged", ids)
        assert not target.exists()
        stage.rename(target)
        return result


def test_restore_cold_restart_repeat_and_image_journal(tmp_path, synthetic):
    target = tmp_path.resolve() / "restored"
    action, ids = _attempt(target, synthetic)
    assert action == "created"
    files = _contents(target)
    assert _attempt(target, synthetic) == ("unchanged", ids)
    # HA refreshes restore_state timestamps at shutdown. Compare the actual stores separately.
    for key, value in files.items():
        if key.name != "core.restore_state":
            assert (target / key).read_bytes() == value
    saved, _ = read_archive(synthetic)
    batch, = saved.content["image_trash"]
    names = saved.content["image_trash"][batch]["files"]
    # Simulate a stop between the two file moves, before the journal could be cleared.
    live = target / "device_companion_images"
    private = target / ".storage" / f"{DOMAIN}_image_trash" / batch
    (private / names[0]).rename(live / names[0])
    assert _run(target, "resume") == "resumed"
    with ZipFile(BytesIO(synthetic)) as package:
        for name in names:
            assert (live / name).read_bytes() == package.read(f"trash/{batch}/{name}")
            assert not (private / name).exists()


@pytest.mark.parametrize(("fault", "outcome"), [
    ("collision", "collision"), ("interrupt", "first-entry"), ("damaged", "rejected"),
])
def test_failed_attempt_never_publishes_partial_state(tmp_path, synthetic, fault, outcome):
    root = tmp_path.resolve()
    target = root / "restored"
    (root / "previous").write_bytes(b"keep this version")
    before = _contents(root)
    assert _attempt(target, synthetic, fault) == outcome
    assert not target.exists() and _contents(root) == before
    if fault == "interrupt":
        assert _attempt(target, synthetic)[0] == "created"


# Selection runs only on disposable copies of a stopped, populated synthetic instance.
async def _seed_existing(hass, manager, saved):
    edited = deepcopy(saved.content["records"][3])
    edited["title"] = "接收端已经改名"
    edited["options"]["story"] = "后续录入的内容"
    await _insert(hass, edited)
    extra = ce.ConfigEntry(
        domain=DOMAIN, source="user", entry_id="6" * 32, version=2, minor_version=0,
        title="接收端独有设备", unique_id=None, discovery_keys=MappingProxyType({}),
        data={"kind": "asset", "device_name": "接收端独有设备", "purchase_date": "2024-03-01",
              "category": "数码产品", "total_price": 100},
        options={"schema_version": 2, "sync_to_calendar": False},
    )
    await hass.config_entries.async_add(extra)
    await hass.async_block_till_done()
    entity_id = er.async_get(hass).async_get_entity_id("sensor", DOMAIN, f"companion_{extra.entry_id}")
    await manager.async_update({"entity_id": entity_id, "file": _picture("green"),
                                "request_id": "local-only", "target": "main"})
    await hass.async_block_till_done()
    unused = await hass.async_add_executor_job(_unused_pair, manager.directory)
    preview = await manager.async_preview()
    await manager.async_quarantine({"preview_id": preview["preview_id"], "filenames": [unused],
                                    "confirm_external_references": True})


async def _partial_phase(hass, manager, raw, action, revision=None, numbers=None):
    saved, manifest = await hass.async_add_executor_job(read_archive, raw)
    if action == "seed":
        await _seed_existing(hass, manager, saved)
    if action == "edited":
        entry = hass.config_entries.async_get_entry("6" * 32)
        hass.config_entries.async_update_entry(entry, data={**entry.data, "total_price": 120})
        await hass.async_block_till_done()
    headers = {"X-HomeAsset-Select": numbers or "list"}
    if revision:
        headers["X-HomeAsset-Revision"] = revision
    request = SelectionRequest.parse(headers)
    before = _snapshot(hass, manager)
    try:
        live, report = await RecordArchiveView(manager).async_preflight(saved, manifest, request)
    except ArchiveError as err:
        assert err.status == 409 and before == _snapshot(hass, manager)
        return err.code
    plan = report["selection"]
    if action in ("seed", "catalog"):
        return plan

    # Only the server-validated positions in this exact snapshot can reach the writer.
    rows = [saved.content["records"][i - 1] for i in plan["selected"]]
    assert rows and before == _snapshot(hass, manager)
    required = set().union(*(image_dependencies(record)[0] for record in rows))
    new = required - live.files.keys()
    assert len(new) == plan["new_images"] and len(required) - len(new) == plan["same_images"]
    assert all(path.startswith("images/") for path in new)
    async with image_lock(hass):
        await hass.async_add_executor_job(_write_files, raw, saved, manager.directory, None, new)
    for row in rows:
        await _insert(hass, row)
        if action == "abort":
            return "interrupted"

    current, report = await RecordArchiveView(manager).async_preflight(saved, manifest, SelectionRequest())
    assert current.files == {**live.files, **{path: saved.files[path] for path in new}}
    expected = deepcopy(before)
    for row in deepcopy(rows):
        key = row["entry_id"]
        device = dr.async_get(hass).async_get_device(identifiers={(DOMAIN, key)})
        if row["disabled_by"]:
            assert not row["entities"] and device is None
        else:
            assert device.config_entries == {key}
            for item in row["entities"]:
                item["device_id"] = device.id
                assert hass.states.get(item["entity_id"]) is not None
        expected["records"].append(row)
    expected["records"].sort(key=lambda item: item["entry_id"])
    assert json.dumps(expected, sort_keys=True) == json.dumps(current.content, sort_keys=True)
    assert report["current_only"] == 1 and not report["errors"]
    return report["selection"]


@pytest.fixture(scope="module")
def populated(tmp_path_factory, synthetic):
    root = tmp_path_factory.mktemp("partial-ha").resolve()
    saved, manifest = read_archive(synthetic)
    live, trash = root / "live", root / "trash"
    _write_files(synthetic, saved, live, trash)
    rows = saved.content["records"]
    rows[2]["data"]["device_image"] = write_image(live, prepare_image(_picture("yellow")))["url"]
    rows[4]["data"]["device_image"] = rows[0]["data"]["device_image"]
    write_image(live, prepare_image(_picture("black")))  # unrelated, unbound
    _, raw = capture(saved.content, live, trash, manifest["created_at"], True)
    target = root / "existing"
    target.mkdir()
    plan = _run(target, ("seed",), raw)
    assert [item["record"] for item in plan["rows"]] == [1, 2, 3, 5]
    assert all(not item["reasons"] for item in plan["rows"])
    before = _contents(target)
    yield target, raw, plan
    assert _contents(target) == before


def _select_into_copy(source, destination, raw, revision, numbers, action="apply"):
    original = _contents(source)
    with TemporaryDirectory(dir=destination.parent) as temp:
        stage = copytree(source, Path(temp) / "staging")
        result = _run(stage, (action, revision, numbers), raw)
        if isinstance(result, str):
            return result
        assert _run(stage, ("catalog",), raw) == result  # cold boot, including full live revision
        assert _contents(source) == original and not destination.exists()
        stage.rename(destination)
        return result


def test_select_only_missing_records_and_their_images(tmp_path, populated):
    source, raw, plan = populated
    root = tmp_path.resolve()
    first = root / "first"
    updated = _select_into_copy(source, first, raw, plan["revision"], "1,2")
    assert [row["record"] for row in updated["rows"]] == [3, 5]
    # Only the first device's WebP pair is new. Leave the original files and journal untouched.
    assert len(list(first.rglob("*.webp"))) == 6
    repeat = root / "repeat"
    assert _select_into_copy(first, repeat, raw, plan["revision"], "1,2") == "selection_changed"
    assert not repeat.exists()
    second = root / "second"
    # A disabled record shares the restored device's image. No second file pair is needed.
    final = _select_into_copy(first, second, raw, updated["revision"], "5")
    assert [row["record"] for row in final["rows"]] == [3]
    assert len(list(second.rglob("*.webp"))) == 6


@pytest.mark.parametrize(("action", "positions", "outcome"), [
    ("apply", "1,4", "selection_blocked"),  # changed local record mixed with an eligible record
    ("edited", "1,2", "selection_changed"),  # local edit after preview
    ("abort", "1,2", "interrupted"),  # after image writes and first entry
])
def test_select_failure_discards_the_whole_copy(tmp_path, populated, action, positions, outcome):
    source, raw, plan = populated
    root = tmp_path.resolve()
    assert _select_into_copy(source, root / "result", raw, plan["revision"], positions, action) == outcome
    assert not list(root.iterdir())
