"""Exercise Home Assistant's loader, including a locale without a translation."""
import json
from pathlib import Path

import pytest
from homeassistant.helpers.translation import async_get_translations

from custom_components.device_companion.const import DOMAIN


@pytest.mark.parametrize("lang", ["fr", "en", "zh-Hans"])
async def test_fallback(hass, enable_custom_integrations, lang):
    folder = Path(__file__).resolve().parents[1]
    hass.config.config_dir = str(folder)
    locale = "zh-Hans" if lang == "zh-Hans" else "en"
    expected = json.loads((folder / "custom_components" / DOMAIN / "translations" / f"{locale}.json").read_text())

    def check(data, key, got):
        if isinstance(data, dict):
            for name, value in data.items():
                check(value, key + "." + name, got)
        else:
            assert got.get(key) == data, key

    for category in ("config", "options"):
        got = await async_get_translations(hass, lang, category, {DOMAIN})
        check(expected[category], f"component.{DOMAIN}.{category}", got)
