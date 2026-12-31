"""Image validation, shared binding, safe reference preview and recoverable cleanup."""
import asyncio
from copy import deepcopy
from io import BytesIO
import json
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import aiohttp
from PIL import Image, PngImagePlugin
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
from homeassistant.exceptions import ServiceValidationError

from custom_components.device_companion import _entry_lock, _handle_update_item_image
from custom_components.device_companion.const import DOMAIN, DATA_LOCKS
from custom_components.device_companion.images import (
    IMAGE_RECEIPTS, ImageManager, ImageError, ImageManageView, ImageCleanupView,
    MAX_UPLOAD_BYTES, _move_files, prepare_image, write_image,
)


def photo(size=(40, 30), *, format="PNG", **kwargs):
    result = BytesIO()
    Image.new("RGB", size, "#4477aa").save(result, format=format, **kwargs)
    return result.getvalue()


@pytest.mark.parametrize("payload,code", [(b"", "empty_file"), (b"fake", "unsupported_image"),
    (b"\x89PNG\r\n\x1a\npayload", "invalid_image"), (b"\xff\xd8\xffdata", "invalid_image"),
    (b"x" * (MAX_UPLOAD_BYTES + 1), "file_too_large")])
def test_invalid_payload_is_not_stored(payload, code):
    with pytest.raises(ImageError) as error:
        prepare_image(payload)
    assert error.value.code == code


def test_resize_thumbnails_metadata_and_exif_orientation():
    exif = Image.Exif(); exif[274] = 6; exif[270] = "private description"
    result = prepare_image(photo((1800, 900), format="JPEG", exif=exif))
    display, thumb = Image.open(BytesIO(result.display)), Image.open(BytesIO(result.thumbnail))
    assert display.size == (640, 1280)
    assert thumb.size == (128, 256)
    assert not display.getexif() and not thumb.getexif()
    assert "exif" not in display.info and "icc_profile" not in display.info


def test_png_comment_is_removed_and_alpha_is_retained():
    info = PngImagePlugin.PngInfo(); info.add_text("Comment", "private")
    result = prepare_image(photo(pnginfo=info))
    assert "Comment" not in Image.open(BytesIO(result.display)).info
    buffer = BytesIO(); Image.new("RGBA", (4, 4), (0, 0, 0, 0)).save(buffer, format="PNG")
    output = Image.open(BytesIO(prepare_image(buffer.getvalue()).display))
    assert output.mode == "RGBA" and output.getpixel((0, 0))[3] == 0


def test_pixel_cap_and_animated_images_are_rejected(monkeypatch):
    monkeypatch.setattr("custom_components.device_companion.images.MAX_IMAGE_PIXELS", 100)
    with pytest.raises(ImageError, match="image_too_large"):
        prepare_image(photo((20, 20)))
    result = BytesIO(); first = Image.new("RGB", (4, 4), "blue")
    first.save(result, format="PNG", save_all=True, append_images=[Image.new("RGB", (4, 4), "red")], duration=100)
    with pytest.raises(ImageError, match="animated_image"):
        prepare_image(result.getvalue())


def test_random_names_and_partial_write_rollback(tmp_path, monkeypatch):
    prepared = prepare_image(photo())
    first = write_image(tmp_path, prepared); second = write_image(tmp_path, prepared)
    assert first["url"] != second["url"] and len(list(tmp_path.iterdir())) == 4
    original = Path.open
    def fail_thumbnail(path, *args, **kwargs):
        if "_thumb." in path.name:
            raise OSError("disk full")
        return original(path, *args, **kwargs)
    monkeypatch.setattr(Path, "open", fail_thumbnail)
    with pytest.raises(OSError):
        write_image(tmp_path, prepared)
    assert len(list(tmp_path.iterdir())) == 4  # No incomplete fifth file; existing images untouched.


@pytest.fixture
async def image_env(hass, tmp_path):
    hass.config.config_dir = str(tmp_path)
    entry = MockConfigEntry(domain=DOMAIN, title="手机", version=2,
        data={"kind":"asset", "device_name":"手机", "purchase_date":"2026-01-01", "total_price":1000},
        options={"status":"active", "accessories_list":[{"id":"case", "name":"手机壳", "price":20, "history":[1], "show_on_card":False}],
                 "consumables_list":[{"id":"filter", "name":"滤芯", "accumulated_cost":90}], "compat":"keep"})
    entry.add_to_hass(hass)
    hass.data.setdefault(DOMAIN, {}).setdefault(DATA_LOCKS, {})
    directory = tmp_path / "www" / DOMAIN; directory.mkdir(parents=True)
    async def resolve(_hass, entity_id):
        if entity_id != "sensor.phone": raise ServiceValidationError("unknown")
        return entry
    manager = ImageManager(hass, directory, resolve, _entry_lock)
    await manager.async_load()
    return SimpleNamespace(hass=hass, entry=entry, manager=manager, directory=directory)


def upload(target="main", request_id="one", **kwargs):
    return {"entity_id":"sensor.phone", "target":target, "request_id":request_id, "file":photo(), **kwargs}


@pytest.mark.asyncio
async def test_main_default_is_entry_data_and_does_not_change_finances(image_env):
    env = image_env; data, options = deepcopy(dict(env.entry.data)), deepcopy(dict(env.entry.options))
    result = await env.manager.async_update(upload())
    assert result["success"] is True
    assert env.entry.data == {**data, "device_image":result["url"]}
    assert {k:v for k,v in env.entry.options.items() if k != IMAGE_RECEIPTS} == options
    assert env.entry.unique_id is None


@pytest.mark.asyncio
async def test_child_binding_remove_and_request_replay_preserve_newer_picture(image_env):
    env = image_env
    first = await env.manager.async_update(upload("accessory:case"))
    second = await env.manager.async_update(upload("accessory:case", "two"))
    replay = await env.manager.async_update(upload("accessory:case"))
    assert replay["replayed"] and replay["url"] == first["url"]
    assert env.entry.options["accessories_list"][0]["image"] == second["url"]
    await env.manager.async_update({"entity_id":"sensor.phone", "target":"accessory:case", "request_id":"remove", "operation":"remove"})
    child = env.entry.options["accessories_list"][0]
    assert child["image"] == "" and child["price"] == 20 and child["history"] == [1] and child["show_on_card"] is False
    assert len(list(env.directory.iterdir())) == 4  # Removing a binding never deletes pictures.


@pytest.mark.asyncio
@pytest.mark.parametrize("target", ["main", "consumable:filter"])
async def test_legacy_url_can_be_adopted_and_removed_explicitly(image_env, target):
    manager = image_env.manager
    fields = {"entity_id":"sensor.phone", "target":target, "request_id":"url", "operation":"set_url", "image_url":"/local/old.jpg"}
    assert (await manager.async_update(fields))["url"] == "/local/old.jpg"
    fields.update(request_id="remove", operation="remove")
    assert (await manager.async_update(fields))["url"] == ""
    assert not list(image_env.directory.iterdir())


@pytest.mark.asyncio
async def test_conflicting_retry_unknown_and_duplicate_target_never_write(image_env):
    env = image_env
    await env.manager.async_update(upload())
    with pytest.raises(ImageError, match="request_conflict"):
        await env.manager.async_update(upload("accessory:case"))
    for target in ["missing", "accessory:missing", "consumable:case"]:
        with pytest.raises(ImageError): await env.manager.async_update(upload(target, "invalid"))
    env.hass.config_entries.async_update_entry(env.entry, options={**env.entry.options,"accessories_list":[{"id":"case"},{"id":"case"}]})
    with pytest.raises(ImageError, match="item_not_found"):
        await env.manager.async_update(upload("accessory:case", "duplicate"))
    with pytest.raises(ServiceValidationError):
        await env.manager.async_update(upload(entity_id="sensor.other"))
    assert len(list(env.directory.iterdir())) == 2


@pytest.mark.asyncio
async def test_parallel_same_request_creates_one_pair_and_keeps_unrelated_options(image_env):
    env = image_env
    results = await asyncio.gather(*(env.manager.async_update(upload()) for _ in range(3)))
    assert len({result["url"] for result in results}) == 1
    assert sum(result["replayed"] for result in results) == 2
    assert len(list(env.directory.iterdir())) == 2 and env.entry.options["compat"] == "keep"


@pytest.mark.asyncio
async def test_stale_or_timed_out_upload_cannot_overwrite_a_newer_image(image_env):
    env = image_env
    revision = (await env.manager.async_targets("sensor.phone"))["targets"][0]["revision"]
    await env.manager.async_update(upload("main","new",expected_revision=revision))
    latest = env.entry.data["device_image"]
    with pytest.raises(ImageError,match="image_changed"):
        await env.manager.async_update(upload("main","older-slow-request",expected_revision=revision))
    assert env.entry.data["device_image"] == latest and len(list(env.directory.iterdir())) == 2
    replay = await env.manager.async_update(upload("main","new",expected_revision=revision))
    assert replay["replayed"]  # A retry returns its receipt before checking revisions.


@pytest.mark.asyncio
async def test_deleted_target_during_processing_is_rejected(image_env, monkeypatch):
    env = image_env; started = asyncio.Event(); finish = asyncio.Event()
    original = env.hass.async_add_executor_job
    async def executor(function, *args):
        if function is prepare_image:
            started.set(); await finish.wait()
        return await original(function, *args)
    monkeypatch.setattr(env.hass, "async_add_executor_job", executor)
    task = asyncio.create_task(env.manager.async_update(upload("accessory:case")))
    await started.wait()
    env.hass.config_entries.async_update_entry(env.entry, options={**env.entry.options,"accessories_list":[]})
    finish.set()
    with pytest.raises(ImageError, match="item_not_found"): await task
    assert not list(env.directory.iterdir())


@pytest.mark.asyncio
async def test_old_service_ignores_malformed_rows_but_rejects_duplicate_ids(image_env, monkeypatch):
    env = image_env
    monkeypatch.setattr("custom_components.device_companion._resolve_target_entry",env.manager.resolve_entry)
    env.hass.config_entries.async_update_entry(env.entry, options={**env.entry.options,"accessories_list":[None,{"id":"case"}]})
    call = SimpleNamespace(data={"entity_id":"sensor.phone","item_id":"case","image_url":"/local/old.png"})
    await _handle_update_item_image(env.hass,call)
    assert env.entry.options["accessories_list"][1]["image"] == "/local/old.png"
    env.hass.config_entries.async_update_entry(env.entry, options={**env.entry.options,"consumables_list":[{"id":"case"}]})
    with pytest.raises(ServiceValidationError): await _handle_update_item_image(env.hass,call)


def aged_pair(env):
    result = write_image(env.directory, prepare_image(photo()))
    for path in env.directory.iterdir(): os.utime(path, (1,1))
    return result


@pytest.mark.asyncio
async def test_cleanup_only_reads_own_entries(image_env):
    env = image_env; image = aged_pair(env)
    env.hass.config_entries.async_update_entry(env.entry,data={**env.entry.data,"device_image":image["url"]})
    assert not (await env.manager.async_preview())["candidates"]
    env.hass.config_entries.async_update_entry(env.entry,data={k:v for k,v in env.entry.data.items() if k != "device_image"})
    env.hass.data["lovelace"] = {"dashboards":{"test":SimpleNamespace(async_load=AsyncMock(return_value={"image":image["thumbnail_url"]}))}}
    assert (await env.manager.async_preview())["candidates"]
    env.hass.data["lovelace"]["dashboards"]["test"].async_load.assert_not_called()
    env.hass.data.pop("lovelace")
    yaml = Path(env.hass.config.path("dashboard.yaml")); yaml.write_text("image: " + image["url"])
    other = MockConfigEntry(domain="other_fixture", data={"image": image["url"]})
    other.add_to_hass(env.hass)
    from unittest.mock import patch
    with patch.object(env.hass.config_entries, "async_entries", wraps=env.hass.config_entries.async_entries) as entries:
        with patch.object(Path, "read_text", side_effect=AssertionError("unexpected config read")):
            assert (await env.manager.async_preview())["candidates"]
        entries.assert_called_once_with(DOMAIN)
    yaml.unlink()
    assert len((await env.manager.async_preview())["candidates"]) == 1


@pytest.mark.asyncio
async def test_cleanup_recent_unmanaged_and_symlink_files_are_never_candidates(image_env):
    env = image_env; image = write_image(env.directory,prepare_image(photo()))
    (env.directory / "user.jpg").write_bytes(b"do not touch")
    (env.directory / ("dc_img_" + "a"*32 + ".jpg")).symlink_to(env.directory / "user.jpg")
    assert not (await env.manager.async_preview())["candidates"]
    assert len(list(env.directory.iterdir())) == 4


@pytest.mark.asyncio
async def test_confirmed_quarantine_and_restart_restore_are_recoverable(image_env):
    env = image_env; image = aged_pair(env)
    preview = await env.manager.async_preview()
    payload = {"preview_id":preview["preview_id"],"filenames":[preview["candidates"][0]["name"]],"confirm_external_references":True}
    moved = await env.manager.async_quarantine(payload)
    assert moved["count"] == 1 and not list(env.directory.iterdir())
    restarted = ImageManager(env.hass,env.directory,env.manager.resolve_entry,_entry_lock)
    await restarted.async_load()
    assert moved["quarantine_id"] in restarted.trash
    await restarted.async_restore({"quarantine_id":moved["quarantine_id"]})
    assert (env.directory / image["url"].rsplit("/",1)[-1]).is_file()
    assert not restarted.trash and len(list(env.directory.iterdir())) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["reference", "file", "expiry", "incomplete", "confirmation"])
async def test_cleanup_rechecks_before_moving(image_env, change):
    env = image_env; image = aged_pair(env); preview = await env.manager.async_preview()
    payload = {"preview_id":preview["preview_id"],"filenames":[preview["candidates"][0]["name"]],"confirm_external_references":True}
    if change == "reference": env.hass.config_entries.async_update_entry(env.entry,data={**env.entry.data,"device_image":image["url"]})
    if change == "file": (env.directory / payload["filenames"][0]).write_bytes(b"changed")
    if change == "expiry": env.manager.previews[payload["preview_id"]]["created"] = 1
    if change == "incomplete": env.manager.trash_incomplete = True
    if change == "confirmation": payload["confirm_external_references"] = False
    with pytest.raises(ImageError): await env.manager.async_quarantine(payload)
    assert len(list(env.directory.iterdir())) == 2 and not env.manager.trash


@pytest.mark.asyncio
async def test_trash_manifest_failure_rolls_files_back(image_env, monkeypatch):
    env = image_env; aged_pair(env); preview = await env.manager.async_preview()
    monkeypatch.setattr(env.manager.store,"async_save",AsyncMock(side_effect=OSError("full")))
    with pytest.raises(OSError):
        await env.manager.async_quarantine({"preview_id":preview["preview_id"],"filenames":[preview["candidates"][0]["name"]],"confirm_external_references":True})
    assert len(list(env.directory.iterdir())) == 2 and not env.manager.trash


@pytest.mark.asyncio
@pytest.mark.parametrize("moved_count", [0,1,2])
async def test_journal_restores_after_crash_at_any_file_boundary(image_env,moved_count):
    env = image_env; aged_pair(env); preview = await env.manager.async_preview(); group = preview["candidates"][0]
    record_id = "b"*32
    record = {"files":group["files"],"stamp":group["stamp"],"created":1}
    await env.manager.store.async_save({record_id:record})
    private = Path(env.hass.config.path(".storage",f"{DOMAIN}_image_trash",record_id)); private.mkdir(parents=True)
    for name in record["files"][:moved_count]: (env.directory/name).rename(private/name)
    restarted = ImageManager(env.hass,env.directory,env.manager.resolve_entry,_entry_lock); await restarted.async_load()
    assert not (await restarted.async_preview())["candidates"]
    await restarted.async_restore({"quarantine_id":record_id})
    assert len(list(env.directory.iterdir())) == 2 and not restarted.trash


@pytest.mark.asyncio
async def test_restore_manifest_failure_is_retryable_without_rehiding_files(image_env,monkeypatch):
    env = image_env; aged_pair(env); preview = await env.manager.async_preview()
    result = await env.manager.async_quarantine({"preview_id":preview["preview_id"],"filenames":[preview["candidates"][0]["name"]],"confirm_external_references":True})
    save = env.manager.store.async_save
    monkeypatch.setattr(env.manager.store,"async_save",AsyncMock(side_effect=OSError("full")))
    with pytest.raises(OSError): await env.manager.async_restore({"quarantine_id":result["quarantine_id"]})
    assert len(list(env.directory.iterdir())) == 2 and env.manager.trash
    monkeypatch.setattr(env.manager.store,"async_save",save)
    await env.manager.async_restore({"quarantine_id":result["quarantine_id"]})
    assert len(list(env.directory.iterdir())) == 2 and not env.manager.trash


@pytest.mark.asyncio
async def test_cleanup_requires_admin_and_invalid_storage_ids_are_rejected(image_env):
    view = ImageCleanupView(image_env.manager)
    for request in [{},{"hass_user":SimpleNamespace(is_admin=False)}]:
        assert (await view.get(request)).status == 403
        assert (await view.post(request)).status == 403
    with pytest.raises(ImageError):
        await image_env.manager.async_restore({"quarantine_id":"../../unsafe"})


def test_reference_scan_prunes_uploads_and_moves_refuse_symlink_or_overwrite(tmp_path):
    (tmp_path / "www").mkdir(); (tmp_path / "www" / "ignore.yaml").write_text("irrelevant")
    source = tmp_path / "source"; source.mkdir(); destination = tmp_path / "destination"; destination.mkdir()
    name = "dc_img_" + "1"*32 + ".png"
    (source / name).write_bytes(b"old"); (destination / name).write_bytes(b"existing")
    with pytest.raises(ImageError): _move_files(source,destination,[name])
    assert (destination / name).read_bytes() == b"existing"
    link = tmp_path / "linked"; link.symlink_to(destination,target_is_directory=True)
    with pytest.raises(ImageError): _move_files(source,link / "nested",[name])


def test_both_new_routes_require_authentication():
    assert ImageManageView.requires_auth and ImageCleanupView.requires_auth


@pytest.mark.asyncio
@pytest.mark.enable_socket
async def test_http_upload_binding_errors_limits_and_admin_cleanup(hass,hass_client,enable_custom_integrations,monkeypatch,tmp_path):
    hass.config.config_dir = str(tmp_path)
    monkeypatch.setattr("aiohttp.connector.DefaultResolver",aiohttp.ThreadedResolver)
    entry = MockConfigEntry(domain=DOMAIN,title="图片测试",version=2,data={"kind":"asset","device_name":"图片测试","category":"数码产品","purchase_date":"2026-01-01","total_price":100})
    entry.add_to_hass(hass); assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    client = await hass_client()
    from homeassistant.helpers import entity_registry as er
    entity_id = er.async_get(hass).async_get_entity_id("sensor",DOMAIN,f"companion_{entry.entry_id}")
    form = aiohttp.FormData()
    for key,value in {"entity_id":entity_id,"target":"main","request_id":"http"}.items(): form.add_field(key,value)
    form.add_field("file",photo(),filename="../../bad.png",content_type="image/png")
    response = await client.post("/api/device_companion/images",data=form)
    assert response.status == 200
    result = await response.json(); assert result["success"] and entry.data["device_image"] == result["url"]
    targets = await client.get("/api/device_companion/images",params={"entity_id":entity_id})
    assert (await targets.json())["targets"][0]["image"] == result["url"]
    bad = await client.post("/api/device_companion/images",json={"entity_id":entity_id,"target":"accessory:missing","operation":"remove","request_id":"bad"})
    assert bad.status == 409
    huge = await client.post("/api/device_companion/images",data=b"x"*5000,headers={"Content-Type":"application/json"})
    assert huge.status == 413
    cleanup = await client.get("/api/device_companion/images/cleanup")
    assert cleanup.status == 200
    assert not (await cleanup.json())["candidates"]
    assert len([resource for resource in hass.http.app.router.resources() if resource.canonical == "/api/device_companion/images"]) == 1
    await hass.config_entries.async_reload(entry.entry_id); await hass.async_block_till_done()
    assert entry.data["device_image"] == result["url"]
    assert len([resource for resource in hass.http.app.router.resources() if resource.canonical == "/api/device_companion/images"]) == 1


async def test_private_migration_restart_and_interruption(image_env, monkeypatch):
    from custom_components.device_companion.images import async_prepare_images, PRIVATE, LEGACY, _read_private
    env = image_env
    img = aged_pair(env)
    name = Path(img["url"]).name
    old = env.directory / name
    raw = old.read_bytes()
    foreign = env.directory / "custom.png"
    foreign.write_bytes(b"fixture")
    data = {**env.entry.data, "device_image": LEGACY + name + "?v=1"}
    options = deepcopy(dict(env.entry.options))
    options["accessories_list"][0]["image"] = LEGACY + name
    options["consumables_list"][0]["image"] = LEGACY + name
    env.hass.config_entries.async_update_entry(env.entry, data=data, options=options)
    unlink = Path.unlink
    def interrupt(path, *args, **kwargs):
        if path == old:
            raise OSError("interrupted")
        return unlink(path, *args, **kwargs)
    with monkeypatch.context() as m:
        m.setattr(Path, "unlink", interrupt)
        with pytest.raises(ImageError, match="public_image_migration_incomplete"):
            await async_prepare_images(env.hass)
        live = env.directory.parents[1] / "device_companion_images"
        assert old.samefile(live / name)
        assert env.entry.data == data
    for _ in range(2):
        await async_prepare_images(env.hass)
        assert not old.exists() and foreign.read_bytes() == b"fixture"
        assert _read_private(live, name)[0] == raw
        assert env.entry.data["device_image"] == PRIVATE + name
        for key in ("accessories_list", "consumables_list"):
            assert env.entry.options[key][0]["image"] == PRIVATE + name
        # Simulate an interrupted Config Entry persistence after the file move.
        env.hass.config_entries.async_update_entry(env.entry, data=data, options=options)


async def test_private_collision_and_links(image_env):
    from custom_components.device_companion.images import async_prepare_images, _read_private
    env = image_env
    live = await async_prepare_images(env.hass)
    name = Path(aged_pair(env)["url"]).name
    (live / name).write_bytes(b"unrelated")
    with pytest.raises(ImageError, match="public_image_migration_incomplete"):
        await async_prepare_images(env.hass)
    assert (env.directory / name).exists() and (live / name).read_bytes() == b"unrelated"
    link = "dc_img_" + "c"*32 + ".webp"
    (live / link).symlink_to(env.directory / name)
    for invalid in (link, name, "../" + name, "user.jpg", "x/" + name):
        with pytest.raises(ImageError):
            _read_private(live, invalid)


async def test_archive_before_after_migration_and_private_restore(image_env, monkeypatch):
    from zipfile import ZipFile
    from custom_components.device_companion.archive_view import RecordArchiveView
    from custom_components.device_companion.archive import read_archive
    from custom_components.device_companion.images import async_prepare_images, LEGACY, PRIVATE
    from homeassistant.config_entries import ConfigEntryDisabler

    env = image_env
    pair = aged_pair(env)
    main, thumb = [Path(pair[k]).name for k in ("url", "thumbnail_url")]
    unused = Path(aged_pair(env)["url"]).name
    isolated = "dc_img_" + "e" * 32 + ".png"
    (env.directory / isolated).write_bytes(photo())
    os.utime(env.directory / isolated, (1, 1))
    preview = await env.manager.async_preview()
    batch = (await env.manager.async_quarantine({"preview_id": preview["preview_id"],
        "filenames": [isolated], "confirm_external_references": True}))["quarantine_id"]
    link = "https://example.invalid/synthetic.png"
    options = deepcopy(dict(env.entry.options))
    options["accessories_list"][0]["image"] = LEGACY + thumb
    options["consumables_list"][0]["image"] = link
    env.hass.config_entries.async_update_entry(env.entry,
        data={**env.entry.data, "device_image": LEGACY + main}, options=options)
    second = MockConfigEntry(domain=DOMAIN, version=2, title="Shared", data=dict(env.entry.data),
                             disabled_by=ConfigEntryDisabler.USER)
    second.add_to_hass(env.hass)
    view = RecordArchiveView(env.manager)
    async def export():
        response = await view.get({"hass_user": SimpleNamespace(is_admin=True)})
        assert response.status == 200
        saved, manifest = read_archive(response.body)
        with ZipFile(BytesIO(response.body)) as z:
            assert len(z.namelist()) == len(set(z.namelist())) == 7
            assert "images/" + unused in z.namelist()
            assert f"trash/{batch}/{isolated}" in z.namelist()
            assert b"authSig" not in z.read("records.json")
        _, report = await view.async_preflight(saved, manifest)
        assert report["read_only"] and not report["missing_images"] and report["links_only"] == 1
        assert saved.counts["images"] == 4 and saved.counts["trash_images"] == 1
        assert len(saved.content["records"]) == 2
        assert saved.content["image_trash"][batch]["files"] == [isolated]
        return saved, manifest
    # The native ZIP codec and format are unchanged from 1.5.2.
    from custom_components.device_companion import archive
    with monkeypatch.context() as legacy:
        legacy.setattr(archive, "INTEGRATION_VERSION", "1.5.2")
        before, manifest = await export()
        assert manifest["integration_version"] == "1.5.2"
    env.manager.directory = await async_prepare_images(env.hass)
    after, _ = await export()
    assert {k:v for k,v in before.files.items() if k != "records.json"} == {k:v for k,v in after.files.items() if k != "records.json"}
    for old, new in zip(before.content["records"], after.content["records"], strict=True):
        expected = json.loads(json.dumps(old).replace(LEGACY, PRIVATE))
        expected["modified_at"] = new["modified_at"]
        assert expected == new
    assert second.data["device_image"] == env.entry.data["device_image"] == PRIVATE + main
    assert env.entry.options["accessories_list"][0]["show_on_card"] is False
    assert env.entry.options["consumables_list"][0]["image"] == link
    _, report = await view.async_preflight(before, manifest)
    assert not report["missing_images"] and report["read_only"] and not report["image_conflicts"]
    assert report["same_images"] == 5 and report["links_only"] == 1
    await env.manager.async_restore({"quarantine_id": batch})
    assert (env.manager.directory / isolated).is_file() and not (env.directory / isolated).exists()


async def test_block_unverified_public_file_and_strip_managed_signature(image_env):
    from custom_components.device_companion.images import _safe_url, async_prepare_images, PRIVATE
    name = "dc_img_" + "f" * 32 + ".png"
    assert _safe_url(PRIVATE + name + "?authSig=synthetic") == PRIVATE + name
    file = image_env.directory / name
    file.write_bytes(b"\x89PNG\r\n\x1a\nnot an image")
    with pytest.raises(ImageError, match="public_image_migration_incomplete"):
        await async_prepare_images(image_env.hass)
    assert file.read_bytes().endswith(b"not an image")
