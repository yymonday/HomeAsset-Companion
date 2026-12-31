"""Only a disposable HA, a fixture user, and locally generated pixels."""
import os
import shutil
from urllib.parse import urlsplit

import aiohttp
from PIL import Image
import pytest
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.device_companion.const import DOMAIN
from custom_components.device_companion.images import LEGACY, PRIVATE

NAME = "dc_img_" + "7" * 32 + ".png"


@pytest.mark.parametrize("value, native", [
    (PRIVATE + NAME, None), (LEGACY + NAME, None), (None, None),
    ("/local/manual.jpg", "/local/manual.jpg"),
    ("https://example.invalid/item.jpg", "https://example.invalid/item.jpg"),
])
async def test_picture_attribute(hass, enable_custom_integrations, tmp_path, value, native):
    hass.config.config_dir = str(tmp_path)
    entry, entity = await setup_record(hass, value)
    attrs = hass.states.get(entity).attributes
    assert attrs.get("entity_picture") == native
    assert attrs.get("device_image") == (PRIVATE + NAME if value and not native else None)
    assert entry.data["device_image"] == value
    await hass.config_entries.async_unload(entry.entry_id)


async def setup_record(hass, image):
    entry = MockConfigEntry(domain=DOMAIN, version=2, title="Demo", data={
        "kind": "asset", "category": "数码产品", "device_name": "Demo",
        "purchase_date": "2026-01-01", "total_price": 10, "device_image": image})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry, er.async_get(hass).async_get_entity_id("sensor", DOMAIN, f"companion_{entry.entry_id}")


@pytest.mark.enable_socket
@pytest.mark.skipif(not os.getenv("GITHUB_ACTIONS") and not shutil.which("google-chrome"),
                    reason="Chromium acceptance runs on the Linux CI runner")
async def test_native_dashboard(hass, hass_client_no_auth, hass_access_token,
                                enable_custom_integrations, tmp_path, monkeypatch):
    from playwright.async_api import async_playwright
    hass.config.config_dir = str(tmp_path)
    monkeypatch.setattr("aiohttp.connector.DefaultResolver", aiohttp.ThreadedResolver)
    monkeypatch.setattr("homeassistant.components.onboarding.async_is_onboarded", lambda _: True)
    for component in ("websocket_api", "auth", "frontend"):
        assert await async_setup_component(hass, component, {})
    old = tmp_path / "www" / DOMAIN
    old.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (37, 29), "blue").save(old / NAME)
    entry, entity = await setup_record(hass, LEGACY + NAME)
    assert entry.data["device_image"] == PRIVATE + NAME
    assert "entity_picture" not in hass.states.get(entity).attributes
    await hass.data["lovelace"]["dashboards"][None].async_save({"views": [
        {"title": "Photos", "cards": [{"type": "entities", "entities": [entity]}]}]})
    client = await hass_client_no_auth()
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(executable_path=shutil.which("google-chrome"))
        try:
            page = await browser.new_page(service_workers="block")
            images, denied = [], []
            page.on("request", lambda r: images.append(1) if urlsplit(r.url).path.startswith((PRIVATE, LEGACY)) else None)
            page.on("response", lambda r: denied.append(r.status) if r.status in (401, 403) else None)
            await page.goto(str(client.make_url("/device_companion/device-companion-images.js")))
            await page.evaluate("""t => localStorage.setItem('hassTokens', JSON.stringify({
              access_token:t,token_type:'Bearer',expires_in:1800,expires:Date.now()+1800000,
              hassUrl:location.origin,clientId:location.origin+'/'
            }))""", hass_access_token)
            await page.goto(str(client.make_url("/lovelace/0")))
            row = page.locator("hui-entities-card").get_by_text("Demo", exact=False).first
            await row.wait_for(timeout=20000)
            await row.click()
            # The custom element host has no layout box. Check the rendered
            # dialog inside its shadow DOM and the selected entity title.
            dialog = page.locator("ha-more-info-dialog")
            await dialog.locator('[role="dialog"]:visible, dialog[open]:visible, .mdc-dialog__surface:visible').first.wait_for(timeout=12000)
            await dialog.get_by_text("Demo", exact=False).first.wait_for(timeout=12000)
            await page.wait_for_timeout(500)
            assert not images and not denied
            assert await page.evaluate("document.querySelector('home-assistant').hass.connected")
            assert not any("login" in s.entity_id for s in hass.states.async_all("persistent_notification"))
        finally:
            await browser.close()
