import custom_components.device_companion
import pytest,json
from pathlib import Path
from homeassistant.helpers.translation import async_get_translations

@pytest.mark.parametrize("lang",["fr","en","zh-Hans"])
async def test_fallback(hass,enable_custom_integrations,lang):
    hass.config.config_dir = str(Path.cwd())
    expected=json.loads(Path("custom_components/device_companion/translations/"+("zh-Hans" if lang=="zh-Hans" else "en")+".json").read_text())
    def check(d,key,got):
        if isinstance(d,dict):
            for k,v in d.items():check(v,key+"."+k,got)
        else:assert got.get(key)==d,key
    for category in ["config","options"]:
        got=await async_get_translations(hass,lang,category,{"device_companion"})
        check(expected[category],"component.device_companion."+category,got)
