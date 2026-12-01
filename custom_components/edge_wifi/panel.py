"""Register Edge Wi-Fi frontend assets and its administrator panel."""

import asyncio
from pathlib import Path

from homeassistant.components import frontend
from homeassistant.components.http import StaticPathConfig
from homeassistant.exceptions import ConfigEntryNotReady

from .const import (
    ASSET_VERSION,
    DOMAIN,
    PANEL_ELEMENT,
    PANEL_ICON,
    PANEL_TITLE,
    PANEL_URL_PATH,
    STATIC_URL_PATH,
)

_STATIC_LOCK = f"{DOMAIN}_static_lock"
_STATIC_READY = f"{DOMAIN}_static_ready"


async def async_register_static_assets(hass) -> None:
    async with hass.data.setdefault(_STATIC_LOCK, asyncio.Lock()):
        if not hass.data.get(_STATIC_READY):
            await hass.http.async_register_static_paths(
                [StaticPathConfig(STATIC_URL_PATH, str(Path(__file__).parent / "frontend"), False)]
            )
            hass.data[_STATIC_READY] = True


def async_register_panel(hass, owner: dict) -> None:
    if PANEL_URL_PATH in hass.data.get(frontend.DATA_PANELS, {}):
        raise ConfigEntryNotReady("The Edge Wi-Fi sidebar path is already in use")
    config = {
        "_panel_custom": {
            "name": PANEL_ELEMENT,
            "module_url": f"{STATIC_URL_PATH}/edge-wifi-panel.js?v={ASSET_VERSION}",
            "embed_iframe": False,
            "trust_external": False,
        }
    }
    frontend.async_register_built_in_panel(
        hass,
        component_name="custom",
        sidebar_title=PANEL_TITLE,
        sidebar_icon=PANEL_ICON,
        frontend_url_path=PANEL_URL_PATH,
        require_admin=True,
        config=config,
    )
    panel = hass.data.get(frontend.DATA_PANELS, {}).get(PANEL_URL_PATH)
    if panel is not None and panel.config is config:
        owner["panel"] = panel


def async_unregister_panel(hass, owner: dict) -> None:
    panel = owner.pop("panel", None)
    if panel is not None and hass.data.get(frontend.DATA_PANELS, {}).get(PANEL_URL_PATH) is panel:
        frontend.async_remove_panel(hass, PANEL_URL_PATH)
