"""Disposable HA HTTP and Chromium acceptance. Only a generated in-memory test user."""
import asyncio
from datetime import timedelta
from io import BytesIO
import json
import os
from pathlib import Path
import shutil

import aiohttp
from PIL import Image
import pytest
from homeassistant.components.http.auth import async_sign_path
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.device_companion.const import DOMAIN
from custom_components.device_companion.diagnostics import async_get_config_entry_diagnostics
from custom_components.device_companion.images import PRIVATE, LEGACY


@pytest.mark.enable_socket
async def test_private_delivery(hass, hass_client_no_auth, hass_access_token,
                                enable_custom_integrations, tmp_path, monkeypatch):
    hass.config.config_dir = str(tmp_path)
    monkeypatch.setattr("aiohttp.connector.DefaultResolver", aiohttp.ThreadedResolver)
    for component in ("websocket_api", "auth"):
        assert await async_setup_component(hass, component, {})
    entry = MockConfigEntry(domain=DOMAIN, version=2, title="Test",
        data={"kind":"asset","category":"数码产品","device_name":"Test","purchase_date":"2026-01-01","total_price":9})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    client = await hass_client_no_auth()
    auth = {"Authorization": "Bearer " + hass_access_token}
    entity = er.async_get(hass).async_get_entity_id("sensor", DOMAIN, f"companion_{entry.entry_id}")
    payload = BytesIO()
    Image.new("RGB", (23, 19), "green").save(payload, "PNG")
    form = aiohttp.FormData()
    for key, value in {"entity_id": entity, "target": "main", "request_id": "generated"}.items():
        form.add_field(key, value)
    form.add_field("file", payload.getvalue(), filename="generated.png", content_type="image/png")
    response = await client.post("/api/device_companion/images", data=form, headers=auth)
    assert response.status == 200
    result = await response.json()
    await hass.async_block_till_done()
    path = result["url"]
    assert "authSig" not in json.dumps(result)
    assert "authSig" not in json.dumps(hass.states.get(entity).as_dict(), default=str)
    attrs = dict(hass.states.get(entity).attributes)
    assert attrs["device_image"] == path and "entity_picture" not in attrs
    assert path.startswith(PRIVATE) and path == entry.data["device_image"]
    assert (await client.get(path)).status == 401
    assert (await client.get(path.replace(PRIVATE, LEGACY))).status in (401, 404)
    authorized = await client.get(path, headers=auth)
    assert authorized.status == 200 and authorized.content_type == "image/webp"
    assert "no-store" in authorized.headers["Cache-Control"]
    assert Image.open(BytesIO(await authorized.read())).size == (23, 19)
    for name in ("other.png", "dir%2Ffile.png", "dc_img_invalid.webp"):
        assert (await client.get(PRIVATE + name, headers=auth)).status == 404
    token_id = hass.auth.async_validate_access_token(hass_access_token).id
    for seconds, status in ((60, 200), (-10, 401)):
        signed = async_sign_path(hass, path, timedelta(seconds=seconds), refresh_token_id=token_id)
        assert (await client.get(signed)).status == status
    if os.getenv("GITHUB_ACTIONS") or shutil.which("google-chrome"):
        from playwright.async_api import async_playwright
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(executable_path=shutil.which("google-chrome"))
            try:
                page = await browser.new_page()
                await page.goto(str(client.make_url("/device_companion/device-companion-images.js")))
                async def slow(route):
                    await asyncio.sleep(0.65)
                    await route.continue_()
                await page.route("**/api/device_companion/image/**", slow)
                await page.evaluate("cfg => localStorage.setItem('fixture', JSON.stringify(cfg))",
                                    {"entity": entity})
                for iteration in range(2):
                    if iteration:
                        await page.reload()
                    await page.evaluate(JS, [hass_access_token, attrs])
                    await page.wait_for_function("window.loaded === 2", timeout=10000)
                    assert await page.evaluate("window.requests") == 2
                    assert "authSig" not in await page.evaluate("localStorage.fixture")
                    if iteration:
                        await page.evaluate(FAILURE)
                    if not iteration:
                        await page.wait_for_timeout(61500)
                        assert await page.evaluate("fetch(window.oldUrl).then(r => r.status)") == 401
            finally:
                await browser.close()
    report = await async_get_config_entry_diagnostics(hass, entry)
    assert "authSig" not in json.dumps([dict(entry.data), dict(entry.options), report], default=str)


JS = """async ([token, attrs]) => {
  await import('/device_companion/device-companion-compact-card.js');
  const ws = new WebSocket('ws://' + location.host + '/api/websocket');
  const pending = new Map();
  let id = 0;
  await new Promise((resolve, reject) => {
    ws.onerror = () => reject(Error('socket'));
    ws.onmessage = e => {
      const m = JSON.parse(e.data);
      if (m.type === 'auth_required') ws.send(JSON.stringify({type:'auth',access_token:token}));
      if (m.type === 'auth_ok') resolve();
      if (m.type === 'auth_invalid') reject(Error('auth'));
      if (m.type === 'result') pending.get(m.id)(m.result);
    };
  });
  window.loaded = 0;
  const cfg = JSON.parse(localStorage.fixture);
  window.requests = 0;
  const cards = [];
  const hass = {connection:ws,user:{id:'fixture'},states:{[cfg.entity]:{state:'1',attributes:attrs}},
    callWS:msg => new Promise(resolve => {
      if (msg.type !== 'auth/sign_path' || msg.expires !== 60) throw Error('sign_path');
      window.requests++;
      pending.set(++id, resolve);
      ws.send(JSON.stringify({...msg, id}));
    })};
  for (const tag of ['device-companion-compact-card','device-companion-card']) {
    const card = document.createElement(tag);
    document.body.append(card);
    card.setConfig(tag.includes('compact') ? cfg : {entity:cfg.entity});
    cards.push(card);
    card.hass = hass;
    const img = card.shadowRoot.querySelector('img');
    img.onload = () => {
      if (img.naturalWidth === 23 && img.src.includes('authSig=')) {
        window.oldUrl = img.src;
        window.loaded++;
      }
    };
  }
  for (let i=0; i<45; i++) {
    await new Promise(resolve=>setTimeout(resolve,20));
    for (const card of cards) card.hass = {...hass,states:{...hass.states,'sensor.unrelated':{state:String(i)}}};
  }
  if (window.requests !== 2) throw Error("restarted image request");
  window.cards = cards;
  window.fixtureHass = hass;
}"""


FAILURE = """async () => {
  const original = window.fixtureHass;
  let attempts = 0;
  const broken = {...original,connection:{},callWS:async () => {attempts++; throw Error('fixture');}};
  for (let i=0; i<30; i++) {
    for (const card of window.cards) card.hass = {...broken};
    await new Promise(resolve=>setTimeout(resolve,10));
  }
  if (attempts !== 2) throw Error('repeated failure');
  if (window.cards[1].shadowRoot.getElementById('device-icon').style.display === 'none')
    throw Error('lost fallback');
  for (const card of window.cards) card.hass = original;
  await new Promise(resolve=>setTimeout(resolve,1800));
  if (window.requests !== 4 || !window.cards.every(card=>card.shadowRoot.querySelector('img')?.naturalWidth === 23))
    throw Error('reconnect failed');
}"""
