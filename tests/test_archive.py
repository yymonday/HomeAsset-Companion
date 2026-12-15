"""Round trips and failure isolation for the admin-only, read-only recovery check."""

import asyncio
from copy import deepcopy
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import stat
from types import SimpleNamespace
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile, ZipInfo

import aiohttp
from homeassistant.config_entries import ConfigEntryDisabler
from homeassistant.helpers import entity_registry as er
from PIL import Image
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.device_companion import archive, archive_view
from custom_components.device_companion.archive import ArchiveError, capture, read_archive
from custom_components.device_companion.archive_view import RecordArchiveView, compare
from custom_components.device_companion.const import DOMAIN
from custom_components.device_companion.images import image_lock, prepare_image, write_image


NOW = "2026-12-13T12:00:00+08:00"
URL = "/api/device_companion/backup"
ZIP = {"Content-Type": "application/zip"}
DATA = {"kind": "asset", "device_name": "私密测试名", "category": "数码产品",
        "purchase_date": "2024-02-29", "total_price": 50}
LIVE_IMAGE = "dc_img_" + "a" * 32 + ".png"
REF = f"/local/{DOMAIN}/{LIVE_IMAGE}"


def photo(color="blue"):
    output = BytesIO()
    Image.new("RGB", (36, 28), color).save(output, "PNG")
    return output.getvalue()


def raw_record(key="record1"):
    return {"entry_id": key, "version": 2, "minor_version": 0, "domain": DOMAIN,
            "unique_id": None, "title": "私密测试名", "data": DATA.copy(), "options": {},
            "entities": [{"entity_id": "sensor." + key, "unique_id": "companion_" + key}]}


def payload(*records):
    return {"records": list(records), "image_trash": {}}


def build(tmp_path, content):
    return capture(content, tmp_path / "live", tmp_path / "trash", NOW, True)[1]


def unpack(raw):
    with ZipFile(BytesIO(raw)) as z:
        return {name: z.read(name) for name in z.namelist()}


def repack(files, compression=ZIP_STORED):
    target = BytesIO()
    with ZipFile(target, "w", compression=compression) as z:
        for name, value in files.items():
            z.writestr(name, value)
    return target.getvalue()


def modify_records(files, content):
    files["records.json"] = json.dumps(content, ensure_ascii=False).encode()
    manifest = json.loads(files["manifest.json"])
    manifest["files"]["records.json"] = {
        "size": len(files["records.json"]), "sha256": hashlib.sha256(files["records.json"]).hexdigest()}
    files["manifest.json"] = json.dumps(manifest).encode()


def check(raw, tmp_path, live=None, *, occupied=(), missing=()):
    saved, manifest = read_archive(raw)
    current = capture(live or payload(), tmp_path / "live", tmp_path / "trash", NOW, False)[0]
    return compare(saved, current, manifest, set(occupied), set(missing))


def test_long_history_unchanged_and_unfiltered(tmp_path):
    record = raw_record()
    record["data"].update(kind="service", category="虚拟服务", total_price=12.345)
    rows = [{"id": f"p{i}", "amount": 12.345 if i == 0 else 0, "paid_at": "2024-02-29",
             "period_start": "2024-02-29", "period_end": "2024-03-29", "months_covered": 1}
            for i in range(500)]
    record["options"] = {"service_payments": rows, "service_period_snapshots": [],
        "service_adjustments": [{"id": "a", "operation": "refund", "amount": -2.5, "bill_id": "p0",
                                 "paid_at": "2024-03-01"}],
        "payment_requests": [{"id": "private-id", "payload": {"token": "secret"}}],
        "image_upload_receipts": [{"id": "private-image-id", "result": {"url": REF}}],
        "legacy_setting": {"untouched": [True, None, 0, "原始"]}}
    content = payload(record)
    copy = deepcopy(content)
    raw = build(tmp_path, content)
    assert content == copy
    saved, manifest = read_archive(raw)
    assert saved.content == copy
    assert manifest["counts"]["payments"] == 500 and manifest["counts"]["adjustments"] == 1
    assert set(manifest["files"]) == {"records.json"}
    report = check(raw, tmp_path, copy)
    assert report["same"] == 1 and report["status"] == "review" and not report["errors"]
    assert report["links_only"] == report["missing_images"] == 0
    assert all(word not in json.dumps(report, ensure_ascii=False) for word in ("private", "私密", "secret", REF))


def test_report_explains_changes_conflicts_and_valid_archive_with_damaged_records(tmp_path):
    a, b, c, d = [raw_record(key) for key in ("a", "b", "c", "d")]
    a["options"] = {"accessories_list": [False, {"price": -1, "purchase_date": "bad"}],
                    "consumables_list": [{"id": "f", "price": 0, "linked_entity": "sensor.private"}]}
    a["data"]["device_image"] = REF
    b["data"]["device_image"] = "https://example.invalid/secret"
    content = payload(a, b, c)
    current = payload(deepcopy(a), deepcopy(b), d)
    current["records"][1]["options"]["status"] = "idle"
    raw = build(tmp_path, content)
    assert read_archive(raw)[0].content == content
    report = check(raw, tmp_path, current, occupied=["c"], missing=["a"])
    assert report["read_only"] and report["status"] == "blocked"
    assert [report[key] for key in ("same", "new", "changed", "current_only")] == [1, 1, 1, 1]
    assert report["identity_conflicts"] == report["links_only"] == report["missing_images"] == 1
    assert {"missing_link", "identity_conflict", "missing_image", "link_only", "invalid_row",
            "missing_id", "invalid_amount", "invalid_date"} <= {item["code"] for item in report["issues"]}
    assert "secret" not in json.dumps(report)


def test_live_and_quarantined_images_are_separate_and_read_only(tmp_path):
    live, key = tmp_path / "live", "d" * 32
    private = tmp_path / "trash" / key
    live.mkdir()
    private.mkdir(parents=True)
    (live / LIVE_IMAGE).write_bytes(photo())
    (live / "other.png").write_bytes(b"private")
    (tmp_path / "unrelated.yaml").write_bytes(b"private")
    pair = write_image(private, prepare_image(photo()))
    names = [Path(pair[k]).name for k in ("url", "thumbnail_url")]
    record = raw_record()
    record["data"]["device_image"] = REF + "?v=7"
    content = payload(record)
    content["image_trash"][key] = {"files": names, "created": 12.0, "stamp": [[name, 1, 1] for name in names]}
    raw = build(tmp_path, content)
    files = unpack(raw)
    assert set(files) == {"records.json", "manifest.json", "images/" + LIVE_IMAGE,
                          *(f"trash/{key}/{name}" for name in names)}
    assert all(files[f"trash/{key}/{name}"] == (private / name).read_bytes() for name in names)
    assert read_archive(raw)[0].content == content
    assert check(raw, tmp_path, content)["status"] == "ok"
    files["images/" + LIVE_IMAGE] = photo("yellow")
    with pytest.raises(ArchiveError, match="checksum_mismatch"):
        read_archive(repack(files))
    (live / LIVE_IMAGE).write_bytes(b"corrupt existing image")
    changed = check(raw, tmp_path, content)
    assert changed["image_conflicts"] == 1 and changed["same_images"] == 2
    assert (live / LIVE_IMAGE).read_bytes() == b"corrupt existing image"
    (live / LIVE_IMAGE).write_bytes(photo("red"))
    (private / names[0]).unlink()
    report = check(build(tmp_path, content), tmp_path, content)
    assert {"incomplete_trash", "incomplete_pair"} <= {item["code"] for item in report["issues"]}


@pytest.mark.parametrize("case", ["symlink", "folder_link", "hardlink", "wrong_signature"])
def test_export_does_not_follow_links_or_export_unrecognized_content(tmp_path, case):
    live = tmp_path / "live"
    secret = tmp_path / "private"
    secret.write_bytes(photo())
    if case == "folder_link":
        live.symlink_to(tmp_path, target_is_directory=True)
    else:
        live.mkdir()
        file = live / LIVE_IMAGE
        if case == "symlink":
            file.symlink_to(secret)
        if case == "hardlink":
            os.link(secret, file)
        if case == "wrong_signature":
            file.write_bytes(b"not an image")
    with pytest.raises(ArchiveError, match="unsafe_image|invalid_image"):
        build(tmp_path, payload(raw_record()))
    assert secret.read_bytes() == photo()


@pytest.mark.parametrize("case", ["empty", "broken", "truncated", "compressed", "duplicate", "extra_file",
    "traversal", "symlink", "changed_record", "wrong_counts", "wrong_domain", "new_format", "future_schema",
    "unowned_entity", "duplicate_entry", "private_path", "bad_json", "invalid_number", "bad_journal"])
def test_preflight_rejects_unsupported_or_damaged_data_without_extraction(tmp_path, case):
    content = payload(raw_record())
    raw = build(tmp_path, content)
    files = unpack(raw)
    manifest = json.loads(files["manifest.json"])
    if case in ("empty", "broken", "truncated"):
        raw = {"empty": b"", "broken": b"not a ZIP", "truncated": raw[:-2]}[case]
    elif case == "compressed":
        raw = repack(files, ZIP_DEFLATED)
    elif case == "duplicate":
        clone = ZipInfo("records.json")
        files[clone] = files["records.json"]
        with pytest.warns(UserWarning, match="Duplicate name"):
            raw = repack(files)
    elif case == "symlink":
        link = ZipInfo("records.json")
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        files[link] = files.pop("records.json")
        raw = repack(files)
    elif case in ("wrong_counts", "wrong_domain", "new_format", "extra_file", "traversal", "private_path"):
        if case == "wrong_counts":
            manifest["counts"]["records"] = 99
        elif case == "wrong_domain":
            manifest["domain"] = "other"
        elif case == "new_format":
            manifest["format_version"] = 99
        else:
            path = {"extra_file":"images/personal.jpg", "traversal":"../outside", "private_path":"/private"}[case]
            files[path] = photo()
            manifest["files"][path] = {"size": len(files[path]), "sha256": hashlib.sha256(files[path]).hexdigest()}
        files["manifest.json"] = json.dumps(manifest).encode()
        raw = repack(files)
    elif case in ("bad_json", "invalid_number", "changed_record"):
        files["records.json"] = {"bad_json":b'{"records":[],"records":[]}', "invalid_number":b'{"n":NaN}',
                                 "changed_record":b'{}'}[case]
        if case != "changed_record":
            body = files["records.json"]
            manifest["files"]["records.json"] = {"size":len(body), "sha256":hashlib.sha256(body).hexdigest()}
            files["manifest.json"] = json.dumps(manifest).encode()
        raw = repack(files)
    else:
        if case == "future_schema":
            content["records"][0]["version"] = 99
        elif case == "duplicate_entry":
            content["records"] *= 2
        elif case == "bad_journal":
            content["image_trash"][".."] = {"files":[LIVE_IMAGE], "created":1}
        else:
            content["records"][0]["entities"][0]["unique_id"] = "companion_other"
        modify_records(files, content)
        raw = repack(files)
    with pytest.raises(ArchiveError):
        read_archive(raw)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("method", ["get", "post"])
async def test_non_admin_and_anonymous_are_rejected_before_reading_body(tmp_path, method):
    manager = SimpleNamespace(hass=SimpleNamespace(config=SimpleNamespace(path=lambda *paths: str(tmp_path))))
    view = RecordArchiveView(manager)
    assert view.requires_auth
    for user in (None, SimpleNamespace(is_admin=False)):
        response = await getattr(view, method)({"hass_user": user})
        assert response.status == 403 and response.headers["Cache-Control"] == "private, no-store"


@pytest.mark.parametrize("limit", ["MAX_MEMBERS", "MAX_RECORDS", "MAX_ARCHIVE", "MAX_MANIFEST"])
def test_export_and_read_limits(tmp_path, monkeypatch, limit):
    raw = build(tmp_path, payload(raw_record()))
    monkeypatch.setattr(archive, limit, 1)
    for run in (lambda: build(tmp_path, payload(raw_record())), lambda: read_archive(raw)):
        with pytest.raises(ArchiveError, match="archive_too_large") as info:
            run()
        assert info.value.status == 413


@pytest.mark.enable_socket
async def test_admin_export_and_preflight_with_real_entries_no_reload_and_no_writes(
        hass, hass_client, enable_custom_integrations, tmp_path, monkeypatch, hass_read_only_user):
    hass.config.config_dir = str(tmp_path)
    monkeypatch.setattr("aiohttp.connector.DefaultResolver", aiohttp.ThreadedResolver)
    other = MockConfigEntry(domain="unrelated", title="unrelated name", data={"private": "foreign secret"})
    other.add_to_hass(hass)
    disabled = MockConfigEntry(domain=DOMAIN, version=2, title="隐藏纪念日", disabled_by=ConfigEntryDisabler.USER,
        data={"kind":"event", "category":"纪念事件", "device_name":"隐藏纪念日", "purchase_date":"2020-02-29"})
    disabled.add_to_hass(hass)
    entry = MockConfigEntry(domain=DOMAIN, version=2, title="测试设备", data=DATA.copy(),
        options={"consumables_list":[{"id":"filter", "price":0, "cycle":90, "last_replace":"2024-03-01",
                                      "show_on_card":False, "historical_key":42}],
                 "accessories_list":[{"id":"a", "price":1, "purchase_date":"2024-03-01", "name":"配件"}]})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    manager = hass.data[DOMAIN]["image_manager"]
    pair = await hass.async_add_executor_job(lambda: write_image(manager.directory, prepare_image(photo())))
    hass.config_entries.async_update_entry(entry, data={**entry.data, "device_image": pair["url"]})
    await hass.async_block_till_done()
    registry = er.async_get(hass)
    entities = {(e.entity_id, e.unique_id, e.device_id) for e in er.async_entries_for_config_entry(registry, entry.entry_id)}
    assert len(entities) == 4
    client = await hass_client()
    # Exercise the actual HA auth middleware using two other credentials on the same server.
    assert (await client.get(URL, headers={"Authorization":"Bearer invalid"})).status == 401
    refresh = await hass.auth.async_create_refresh_token(hass_read_only_user, client_id="http://localhost/")
    token = hass.auth.async_create_access_token(refresh)
    auth = {"Authorization": f"Bearer {token}"}
    assert (await client.get(URL, headers=auth)).status == 403
    assert (await client.post(URL, data=b"bad", headers={**auth, **ZIP})).status == 403
    original = deepcopy((dict(entry.data), dict(entry.options)))
    before = entry.modified_at
    output = await client.get(URL)
    assert output.status == 200, await output.text()
    assert output.content_type == "application/zip" and output.headers["X-HomeAsset-Records"] == "2"
    assert output.headers["X-HomeAsset-Images"] == "2"
    assert "attachment" in output.headers["Content-Disposition"] and "no-store" in output.headers["Cache-Control"]
    raw = await output.read()
    assert b"foreign secret" not in raw
    content = read_archive(raw)[0].content
    records = {r["entry_id"]: r for r in content["records"]}
    assert set(records) == {entry.entry_id, disabled.entry_id}
    assert records[disabled.entry_id]["disabled_by"] == "user"
    main = records[entry.entry_id]
    assert (main["data"], main["options"]) == original
    assert {(e["entity_id"], e["unique_id"], e["device_id"]) for e in main["entities"]} == entities
    result = await client.post(URL, data=raw, headers=ZIP)
    assert result.status == 200, await result.text()
    report = await result.json()
    assert report["read_only"] and report["same"] == 2 and report["same_images"] == 2 and report["status"] == "ok"
    assert not report["issues"] and report["counts"]["consumables"] == 1
    assert entry.modified_at == before and (entry.data, entry.options) == original
    assert (await client.post(URL, data=raw)).status == 415
    bad = await client.post(URL, data=b"broken-secret", headers=ZIP)
    assert bad.status == 400 and "secret" not in await bad.text()
    assert (await client.put(URL, data=raw, headers=ZIP)).status == 405
    renamed = {**entry.data, "device_name": "更改后的名称"}
    hass.config_entries.async_update_entry(entry, data=renamed)
    await hass.async_block_till_done()
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert len([r for r in hass.http.app.router.resources() if r.canonical == URL]) == 1
    latest = entry.modified_at
    result = await client.post(URL, data=raw, headers=ZIP)
    assert (await result.json())["changed"] == 1
    assert entry.modified_at == latest and entry.data == renamed and entry.options == original[1]
    assert {(e.entity_id, e.unique_id, e.device_id)
            for e in er.async_entries_for_config_entry(registry, entry.entry_id)} == entities
    assert not list(tmp_path.rglob("*.zip"))
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_download_waits_for_image_binding_and_second_request_is_bounded(
        hass, enable_custom_integrations, tmp_path):
    hass.config.config_dir = str(tmp_path)
    entry = MockConfigEntry(domain=DOMAIN, version=2, title="并发测试", data=DATA.copy())
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    manager = hass.data[DOMAIN]["image_manager"]
    view = RecordArchiveView(manager)
    request = {"hass_user": SimpleNamespace(is_admin=True)}
    async with image_lock(hass):
        pending = hass.async_create_task(view.get(request))
        await asyncio.sleep(0)
        assert not pending.done() and (await view.get(request)).status == 409
        pair = await hass.async_add_executor_job(lambda: write_image(manager.directory, prepare_image(photo())))
        hass.config_entries.async_update_entry(entry, data={**entry.data, "device_image": pair["url"]})
    response = await pending
    saved = read_archive(response.body)[0]
    assert saved.content["records"][0]["data"]["device_image"] == pair["url"] and saved.counts["images"] == 2
    await hass.async_block_till_done()
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


def test_compare_differentiates_zero_and_bool_and_prioritizes_blockers(tmp_path):
    records = [raw_record("entry" + str(i)) for i in range(24)]
    for record in records:
        record["data"]["device_image"] = "/local/manual.jpg"
    records[0]["options"]["legacy_value"] = 0
    records[-1]["options"]["service_adjustments"] = [{"id":"a", "bill_id":"missing",
        "operation":"refund", "amount":-1, "paid_at":"2024-03-01"}]
    before = payload(*records)
    current = deepcopy(before)
    current["records"][0]["options"]["legacy_value"] = False
    result = check(build(tmp_path, before), tmp_path, current)
    assert result["changed"] == 1 and result["same"] == 23
    assert result["warnings"] == 25 and len(result["issues"]) == 20
    assert result["issues"][0]["code"] == "orphan_adjustment" and result["status"] == "blocked"


def test_unjournaled_private_image_blocks_incomplete_backup(tmp_path):
    folder = tmp_path / "trash" / ("9" * 32)
    folder.mkdir(parents=True)
    (folder / LIVE_IMAGE).write_bytes(photo())
    with pytest.raises(ArchiveError, match="invalid_journal"):
        build(tmp_path, payload(raw_record()))
    assert (folder / LIVE_IMAGE).read_bytes() == photo()


def test_v1_legacy_metadata_is_preserved_and_unknown_versions_stop_preflight(tmp_path):
    old = raw_record()
    old["version"] = 1
    del old["data"]["kind"]
    raw = build(tmp_path, payload(old))
    assert read_archive(raw)[0].content == payload(old)
    result = check(raw, tmp_path)
    assert result["new"] == 1 and result["status"] == "review"
    assert result["issues"][0]["code"] == "legacy_version"
    files = unpack(raw)
    old["options"]["schema_version"] = 3
    modify_records(files, payload(old))
    with pytest.raises(ArchiveError, match="unsupported_version"):
        read_archive(repack(files))


async def test_streaming_size_guard_stops_before_reading_or_parsing_large_body(tmp_path, monkeypatch):
    manager = SimpleNamespace(hass=SimpleNamespace(config=SimpleNamespace(path=lambda *paths: str(tmp_path))))
    view = RecordArchiveView(manager)
    monkeypatch.setattr(archive_view, "MAX_ARCHIVE", 5)
    reads = []

    class Upload(dict):
        content_type = "application/zip"
        headers = {}

        async def iter_chunked(self, size):
            reads.append(size)
            yield b"PK\x03\x04"
            yield b"12"
            raise AssertionError("must stop reading after the limit")

    upload = Upload(hass_user=SimpleNamespace(is_admin=True))
    upload.content = upload
    upload.content_length = 6
    assert (await view.post(upload)).status == 413 and not reads
    upload.content_length = None
    assert (await view.post(upload)).status == 413 and len(reads) == 1


def with_device(key, local):
    row = raw_record(key)
    row["entities"].append({"entity_id": f"calendar.{key}", "unique_id": f"calendar_{key}"})
    for entity in row["entities"]:
        entity["device_id"] = local
    return row


def test_only_device_id_changed_is_a_warning_not_a_silent_match(tmp_path):
    original = with_device("a", "old-local")
    current = with_device("a", "new-local")
    raw = build(tmp_path, payload(original))
    before = deepcopy(current)
    report = check(raw, tmp_path, payload(current))
    assert report["read_only"] and report["status"] == "review"
    assert report["device_id_only"] == report["changed"] == report["warnings"] == 1
    assert report["identity_conflicts"] == report["same"] == 0
    assert report["issues"][0]["code"] == "device_id_only"
    assert "local" not in json.dumps(report)
    assert before == current
    assert check(raw, tmp_path, payload(original))["device_id_only"] == 0


@pytest.mark.parametrize("case", ["area", "name", "disabled", "amount", "missing", "entity", "occupied"])
def test_device_change_does_not_hide_other_differences(tmp_path, case):
    original, current = with_device("a", "old"), with_device("a", "new")
    item = current["entities"][0]
    if case == "amount":
        current["options"]["recovery_amount"] = 0
    elif case == "missing":
        item["device_id"] = None
    elif case != "occupied":
        item.update({"name": {"name": "原名"}, "area": {"area_id": "room"},
                     "disabled": {"disabled_by": "user"}, "entity": {"entity_id": "sensor.reassigned"}}[case])
    report = check(build(tmp_path, payload(original)), tmp_path, payload(current),
                   occupied={"a"} if case == "occupied" else set())
    assert report["changed"] == 1 and report["device_id_only"] == 0
    assert report["status"] == ("blocked" if case == "occupied" else "review")


@pytest.mark.parametrize("case", ["split_saved", "split_live", "aliased_saved", "aliased_live", "swapped"])
def test_device_split_or_ownership_conflict_cannot_be_a_local_remap(tmp_path, case):
    saved = payload(with_device("a", "one"), with_device("b", "two"))
    live = payload(with_device("a", "three"), with_device("b", "four"))
    rows = (saved if case.endswith("saved") else live)["records"]
    if case.startswith("split"):
        rows[0]["entities"][1]["device_id"] = "unexpected"
    elif case == "swapped":
        live = payload(with_device("a", "two"), with_device("b", "one"))
    else:
        for item in rows[1]["entities"]:
            item["device_id"] = rows[0]["entities"][0]["device_id"]
    report = check(build(tmp_path, saved), tmp_path, live)
    assert report["status"] == "blocked"
    assert report["identity_conflicts"] == (1 if case.startswith("split") else 2)
    assert report["device_id_only"] == (1 if case.startswith("split") else 0)
    assert report["issues"][0]["code"] == "identity_conflict"


@pytest.mark.parametrize("value", [[], {}, 3, False, " "])
def test_device_number_must_be_a_string_or_null(tmp_path, value):
    files = unpack(build(tmp_path, payload(with_device("a", "valid"))))
    modify_records(files, payload(with_device("a", value)))
    with pytest.raises(ArchiveError, match="invalid_identity"):
        read_archive(repack(files))


async def test_wrong_device_registry_owner_blocks_preflight_even_if_entity_matches(hass, tmp_path):
    entry = MockConfigEntry(domain=DOMAIN, title="演练", data=DATA.copy(), version=2)
    entry.add_to_hass(hass)
    row = raw_record(entry.entry_id)
    item = row["entities"][0]
    device = archive_view.dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={(DOMAIN, "other-entry")}, name="其他设备"
    )
    entity = er.async_get(hass).async_get_or_create(
        "sensor", DOMAIN, item["unique_id"], suggested_object_id="test_unit",
        config_entry=entry, device_id=device.id,
    )
    item.update(entity_id=entity.entity_id, device_id=device.id)
    raw = build(tmp_path, payload(row))
    saved, _ = read_archive(raw)
    occupied, missing = archive_view._environment(hass, saved)
    assert occupied == {entry.entry_id} and not missing
    report = check(raw, tmp_path, payload(row), occupied=occupied)
    assert report["status"] == "blocked" and report["identity_conflicts"] == 1
    assert er.async_get(hass).async_get(entity.entity_id).device_id == device.id


SELECT = "X-HomeAsset-Select"
REVISION = "X-HomeAsset-Revision"


def candidate(key):
    row = with_device(key, "unit-" + key)
    row.update(source="user", title="演练" + key, created_at=NOW, modified_at=NOW,
               pref_disable_polling=False, pref_disable_new_entities=False, disabled_by=None)
    for entity in row["entities"]:
        entity.update(name=None, area_id=None, disabled_by=None)
    return row


def review(raw, folder, live=None, headers=None, occupied=(), missing=()):
    saved, manifest = read_archive(raw)
    current = capture(live or payload(), folder / "live", folder / "trash", NOW, False, True)[0]
    request = archive_view.SelectionRequest.parse(headers or {SELECT: "list"})
    return compare(saved, current, manifest, set(occupied), set(missing), request)["selection"]


@pytest.mark.parametrize("value", [
    "", "1,1", "0", "01", "-1", "1.0", "1,,2", "1, 2", "٣", "12345678", "list",
    ",".join(map(str, range(1, 102))),
])
def test_malformed_or_oversized_selection(value):
    with pytest.raises(ArchiveError, match="invalid_selection"):
        archive_view.SelectionRequest.parse({SELECT: value, REVISION: "0" * 64})


def test_recheck_needs_one_revision_and_one_selection_header():
    from multidict import CIMultiDict

    for headers in [{SELECT: "1"}, {REVISION: "a" * 64}, {SELECT: "1", REVISION: "invalid"},
                    CIMultiDict([(SELECT, "1"), (SELECT.lower(), "2"), (REVISION, "a" * 64)])]:
        with pytest.raises(ArchiveError, match="invalid_selection"):
            archive_view.SelectionRequest.parse(headers)
    assert archive_view.SelectionRequest.parse({}) is None


def test_selected_files_follow_live_bindings_and_deduplicate_pairs(tmp_path):
    source = tmp_path / "source"
    folder = source / "live"
    folder.mkdir(parents=True)
    pair = write_image(folder, prepare_image(photo()))
    (folder / LIVE_IMAGE).write_bytes(photo("red"))
    unused = write_image(folder, prepare_image(photo("yellow")))
    a, b, c = map(candidate, "abc")
    a["data"]["device_image"] = pair["url"] + "?v=1"
    a["options"].update(
        consumables_list=[{"id": "f", "price": 0, "last_replace": "2024-02-29", "cycle": 90,
                           "show_on_card": False, "image": REF + "#test"}],
        image_upload_receipts=[{"id": "history", "result": {"url": unused["url"]}}],
    )
    b["options"]["accessories_list"] = [{"id": "part", "name": "附属", "price": 0,
                                         "purchase_date": "2024-02-29", "image": pair["thumbnail_url"]}]
    for row, uid in ((a, "cons_a_f"), (b, "acc_b_part")):
        row["entities"].append({**row["entities"][0], "entity_id": "sensor." + uid, "unique_id": uid})
    c["data"]["device_image"] = "https://example.invalid/secret"
    raw = build(source, payload(a, b, c))
    live = tmp_path / "live"
    live.mkdir()
    (live / LIVE_IMAGE).write_bytes(photo("red"))
    plan = review(raw, tmp_path)
    assert [row["images"] for row in plan["rows"]] == [3, 2, 0]
    assert [row["sources"] for row in plan["rows"]] == ["主体、耗材 1", "附属项目 1", ""]
    assert plan["rows"][2]["reasons"] and "secret" not in json.dumps(plan)
    revision = plan["revision"]
    checked = review(raw, tmp_path, headers={SELECT: "2,1", REVISION: revision})
    assert checked["selected"] == [1, 2] and checked["same_images"] == 1 and checked["new_images"] == 2
    assert not any(name in json.dumps(checked) for name in ("dc_img_", "sensor.", "history", "unit-a"))
    for choice in ("1,3", "4"):
        with pytest.raises(ArchiveError, match="selection_blocked"):
            review(raw, tmp_path, headers={SELECT: choice, REVISION: revision})
    (live / LIVE_IMAGE).write_bytes(photo("blue"))
    with pytest.raises(ArchiveError, match="selection_changed"):
        review(raw, tmp_path, headers={SELECT: "1", REVISION: revision})
    latest = review(raw, tmp_path)
    assert latest["rows"][0]["reasons"] and not latest["rows"][1]["reasons"]
    assert review(raw, tmp_path, headers={SELECT: "2", REVISION: latest["revision"]})["new_images"] == 2


@pytest.mark.parametrize("case", ["occupied", "missing_source", "bad_amount", "legacy", "child",
                                  "area", "disabled_entity", "missing_owner", "timestamp", "no_source"])
def test_unreconstructible_entry_cannot_be_selected(tmp_path, case):
    record = candidate("a")
    kwargs = {}
    if case == "occupied":
        kwargs["occupied"] = {"a"}
    elif case == "missing_source":
        kwargs["missing"] = {"a"}
    elif case == "bad_amount":
        record["data"]["total_price"] = False
    elif case == "legacy":
        record["version"] = 1
    elif case == "child":
        record["options"]["consumables_list"] = [
            {"id": "f", "price": 0, "last_replace": "2024-02-29", "cycle": 90}]
    elif case == "area":
        record["entities"][0]["area_id"] = "no-room-here"
    elif case == "disabled_entity":
        record["entities"][0]["disabled_by"] = "user"
    elif case == "missing_owner":
        record["entities"][0]["device_id"] = None
    elif case == "timestamp":
        record["created_at"] = "2024-02-29"
    else:
        del record["source"]
    raw = build(tmp_path, payload(record))
    plan = review(raw, tmp_path, **kwargs)
    assert plan["rows"][0]["reasons"]
    with pytest.raises(ArchiveError, match="selection_blocked"):
        review(raw, tmp_path, headers={SELECT: "1", REVISION: plan["revision"]}, **kwargs)


@pytest.mark.parametrize("case", ["pair", "saved_journal", "live_journal", "local_reference", "missing_file"])
def test_incomplete_or_reserved_image_is_not_selectable(tmp_path, case):
    source = tmp_path / "source"
    folder = source / "live"
    folder.mkdir(parents=True)
    record, other = candidate("a"), candidate("other")
    pair = write_image(folder, prepare_image(photo()))
    record["data"]["device_image"] = pair["url"]
    saved, live = payload(record), payload(other)
    name = Path(pair["thumbnail_url"]).name
    if case == "pair":
        (folder / name).unlink()
    elif case == "missing_file":
        (folder / Path(pair["url"]).name).unlink()
    elif case == "local_reference":
        other["data"]["device_image"] = pair["url"]
    else:
        target = saved if case == "saved_journal" else live
        target["image_trash"]["f" * 32] = {"created": 10.0, "files": [name]}
    raw = build(source, saved)
    result = review(raw, tmp_path, live)
    assert result["rows"][0]["reasons"]
    with pytest.raises(ArchiveError, match="selection_blocked"):
        review(raw, tmp_path, live, {SELECT: "1", REVISION: result["revision"]})


def test_selection_bound_to_exact_archive_and_current_records(tmp_path):
    a, b, c = map(candidate, "abc")
    raw = build(tmp_path, payload(a, b))
    live = payload(c)
    plan = review(raw, tmp_path, live)
    headers = {SELECT: "1", REVISION: plan["revision"]}
    for other in (build(tmp_path, payload(b, a)), build(tmp_path, payload(a))):
        with pytest.raises(ArchiveError, match="selection_changed"):
            review(other, tmp_path, live, headers)
    for updated in (payload(a, c), payload(), payload({**c, "options": {"change": 0}})):
        with pytest.raises(ArchiveError, match="selection_changed"):
            review(raw, tmp_path, updated, headers)
    with pytest.raises(ArchiveError, match="selection_changed"):
        review(raw, tmp_path, live, headers, occupied={"a"})
    live["records"][0]["unique_id"] = a["unique_id"] = "already-taken"
    assert review(build(tmp_path, payload(a)), tmp_path, live)["rows"][0]["reasons"]


@pytest.mark.enable_socket
async def test_admin_selection_http_is_opt_in_and_read_only(
        hass, hass_client, enable_custom_integrations, tmp_path, monkeypatch, hass_read_only_user):
    hass.config.config_dir = str(tmp_path)
    monkeypatch.setattr("aiohttp.connector.DefaultResolver", aiohttp.ThreadedResolver)
    entry = MockConfigEntry(domain=DOMAIN, version=2, title="本地旧资料", data=DATA.copy())
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    manager = hass.data[DOMAIN]["image_manager"]
    original = archive_view._snapshot(hass, manager)
    a, b = candidate("a"), candidate("b")
    b["title"] = "备份\u202e标题\n<img>"
    b["options"]["story"] = "private-note"
    hass.states.async_set("sensor.a", "occupied")
    raw = build(tmp_path, payload(a, b, *original["records"]))
    client = await hass_client()
    headers = {**ZIP, SELECT: "list"}
    refresh = await hass.auth.async_create_refresh_token(hass_read_only_user, client_id="http://localhost/")
    denied = {**headers, "Authorization": "Bearer " + hass.auth.async_create_access_token(refresh)}
    assert (await client.post(URL, headers=denied, data=raw)).status == 403
    old = await (await client.post(URL, headers=ZIP, data=raw)).json()
    assert "selection" not in old and "标题" not in str(old)
    response = await client.post(URL, headers=headers, data=raw)
    assert response.status == 200 and "no-store" in response.headers["Cache-Control"]
    result = await response.json()
    assert result["status"] == "blocked" and result["read_only"] and result["new"] == 2
    plan = result["selection"]
    assert plan["rows"][0]["reasons"] and not plan["rows"][1]["reasons"]
    assert plan["rows"][1]["title"] == "备份标题<img>"
    assert all(value not in str(result) for value in ("private-note", "本地旧资料", "sensor.a", "unit-b"))
    check_headers = {**ZIP, SELECT: "2", REVISION: plan["revision"]}
    chosen = await (await client.post(URL, headers=check_headers, data=raw)).json()
    assert chosen["read_only"] and chosen["selection"]["selected"] == [2]
    for value, status, code in [
        ("1,2", 409, "selection_blocked"), ("3", 409, "selection_blocked"), ("2,2", 400, "invalid_selection")
    ]:
        rejected = await client.post(URL, headers={**check_headers, SELECT: value}, data=raw)
        assert rejected.status == status and await rejected.json() == {"error": code}
    hass.states.async_remove("sensor.a")
    stale = await client.post(URL, headers=check_headers, data=raw)
    assert stale.status == 409 and await stale.json() == {"error": "selection_changed"}
    assert archive_view._snapshot(hass, manager) == original
    assert not hass.config_entries.async_get_entry("b") and not list(manager.directory.iterdir())
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_selection_rejects_a_registry_change_during_comparison(
        hass, enable_custom_integrations, tmp_path, monkeypatch):
    from threading import Event

    hass.config.config_dir = str(tmp_path)
    entry = MockConfigEntry(domain=DOMAIN, version=2, title="其他记录", data=DATA.copy())
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    view = RecordArchiveView(hass.data[DOMAIN]["image_manager"])
    saved, manifest = read_archive(build(tmp_path, payload(candidate("a"))))
    _, report = await view.async_preflight(saved, manifest, archive_view.SelectionRequest())
    choice = archive_view.SelectionRequest.parse({SELECT: "1", REVISION: report["selection"]["revision"]})
    started, release = asyncio.Event(), Event()

    def paused(*args):
        result = compare(*args)
        hass.loop.call_soon_threadsafe(started.set)
        assert release.wait(5)
        return result

    monkeypatch.setattr(archive_view, "compare", paused)
    pending = hass.async_create_task(view.async_preflight(saved, manifest, choice))
    try:
        await asyncio.wait_for(started.wait(), timeout=5)
        er.async_get(hass).async_get_or_create("sensor", "foreign", "taken", suggested_object_id="a")
    finally:
        release.set()
    with pytest.raises(ArchiveError, match="selection_changed"):
        await pending
    assert not hass.config_entries.async_get_entry("a")
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_missing_and_offline_entity_sources_prevent_a_clean_selection(hass, tmp_path):
    record = candidate("a")
    record["data"].update(kind="memorial", category="纪念珍藏")
    record["options"]["linked_price_entity"] = "sensor.test_quote"
    saved, manifest = read_archive(build(tmp_path, payload(record)))
    current = capture(payload(), tmp_path / "live", tmp_path / "trash", NOW, False)[0]
    for state in (None, "unknown", "unavailable", "0"):
        if state:
            hass.states.async_set("sensor.test_quote", state)
        occupied, missing = archive_view._environment(hass, saved)
        report = compare(saved, current, manifest, occupied, missing, archive_view.SelectionRequest())
        reasons = report["selection"]["rows"][0]["reasons"]
        if state == "0":
            assert not reasons and report["status"] == "ok"
        else:
            assert reasons == ["关联实体不可用"] and report["status"] == "review"


def test_unsupported_mapping_is_not_shown_as_passed_and_orphan_trash_is_not_ignored(tmp_path):
    row = candidate("a")
    row["entities"][1]["area_id"] = "other-area"
    raw = build(tmp_path, payload(row))
    saved, manifest = read_archive(raw)
    live = capture(payload(), tmp_path / "live", tmp_path / "trash", NOW, False)[0]
    report = compare(saved, live, manifest, set(), set(), archive_view.SelectionRequest())
    assert report["status"] == "review" and report["selection"]["rows"][0]["reasons"]
    folder = tmp_path / "trash" / ("a" * 32)
    folder.mkdir(parents=True)
    (folder / LIVE_IMAGE).write_bytes(photo())
    with pytest.raises(ArchiveError, match="invalid_journal"):
        review(raw, tmp_path)


@pytest.mark.enable_socket
async def test_restore_tasks_http_is_admin_only_redacted_and_cannot_start_work(
        hass, hass_client, enable_custom_integrations, tmp_path, monkeypatch, hass_read_only_user):
    from unittest.mock import AsyncMock
    from custom_components.device_companion.restore_journal import RestoreJournal

    hass.config.config_dir = str(tmp_path)
    monkeypatch.setattr("aiohttp.connector.DefaultResolver", aiohttp.ThreadedResolver)
    entry = MockConfigEntry(domain=DOMAIN, version=2, title="私密测试名", data=DATA.copy())
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    client = await hass_client()
    endpoint = "/api/device_companion/restore_tasks"
    original = entry.modified_at
    data = hass.data[DOMAIN]
    assert "restore_journal" not in data
    response = await client.get(endpoint)
    assert response.status == 200 and "no-store" in response.headers["Cache-Control"]
    assert await response.json() == {"read_only": True, "jobs": 0, "task": None}
    assert "restore_journal" not in data

    target = AsyncMock()
    journal = data["restore_journal"] = RestoreJournal(data["image_manager"], target)
    steps = [{"kind": "record", "key": entry.entry_id, "state": "created", "proof": "b" * 64}]
    jobs = {"c" * 32: {"phase": "applied", "request": "d" * 64, "steps": steps}}
    journal.store = AsyncMock()
    journal.store.async_load.return_value = jobs
    target.async_observe.return_value = "e" * 64
    refresh = await hass.auth.async_create_refresh_token(hass_read_only_user, client_id="http://localhost/")
    auth = {"Authorization": f"Bearer {hass.auth.async_create_access_token(refresh)}"}
    assert (await client.get(endpoint, headers={"Authorization": "Bearer invalid"})).status == 401
    assert (await client.get(endpoint, headers=auth)).status == 403
    for query in ("?number=1&number=2", "?number=0", "?number=-1", "?number=1.0", "?id=1", "?number=01"):
        assert (await client.get(endpoint + query)).status == 400
    assert (await client.post(endpoint, data=b"apply")).status == 405
    journal.store.async_load.assert_not_awaited()
    assert (await client.get(endpoint + "?number=2")).status == 409
    result = await client.get(endpoint + "?number=1")
    assert await result.json() == {
        "read_only": True, "jobs": 1,
        "task": {"number": 1, "direction": "apply", "phase": "review", "total": 1,
                 "steps": [{"kind": "record", "state": "protected", "reason": "record_changed"}]},
    }
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert (await client.get(endpoint)).status == 200
    steps[0]["reason"] = "private test path"
    assert (await client.get(endpoint)).status == 409
    journal.store.async_load.side_effect = OSError("private test path")
    failed = await client.get(endpoint)
    assert failed.status == 503 and await failed.json() == {"error": "restore_status_unavailable"}
    journal.store.async_save.assert_not_awaited()
    target.async_create.assert_not_awaited()
    target.async_release.assert_not_awaited()
    assert entry.modified_at == original
