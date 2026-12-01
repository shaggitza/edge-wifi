"""Manage the single Edge Wi-Fi config entry."""

from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv

from .const import DOMAIN
from .migration import async_remove_destination_store, get_lifecycle_lock
from .wifi import EdgeWifiManager

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


def get_ready_manager(hass) -> EdgeWifiManager | None:
    owner = hass.data.get(DOMAIN)
    return owner["manager"] if owner and owner.get("ready") else None


async def async_setup_entry(hass, entry):
    async with get_lifecycle_lock(hass):
        return await _setup_entry(hass, entry)


async def _setup_entry(hass, entry):
    from .http_api import async_register_views
    from .panel import async_register_panel, async_register_static_assets
    from .websocket_api import async_register_commands

    if DOMAIN in hass.data:
        raise ConfigEntryNotReady("Another entry owns Edge Wi-Fi.")
    manager = EdgeWifiManager(hass)
    owner = {"entry": entry, "manager": manager, "ready": False}
    hass.data[DOMAIN] = owner
    try:
        await manager.async_load()
        await async_register_static_assets(hass)
        registered = hass.data.setdefault(f"{DOMAIN}_registered", set())
        if "commands" not in registered:
            async_register_commands(hass)
            registered.add("commands")
        if "views" not in registered:
            async_register_views(hass)
            registered.add("views")
        async_register_panel(hass, owner)

        async def on_stop(event):
            async with get_lifecycle_lock(hass):
                if hass.data.get(DOMAIN) is owner and owner["ready"]:
                    owner.pop("unsubscribe_stop", None)
                    owner["ready"] = False
                    await manager.async_stop()
                    owner["stopped"] = True

        owner["unsubscribe_stop"] = hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, on_stop)
        owner["ready"] = True
    except BaseException:
        await _cleanup_owner(hass, owner)
        raise
    return True


async def _cleanup_owner(hass, owner):
    from .panel import async_unregister_panel

    owner["ready"] = False
    try:
        if unsubscribe := owner.pop("unsubscribe_stop", None):
            unsubscribe()
        if not owner.get("stopped"):
            await owner["manager"].async_stop()
    finally:
        try:
            async_unregister_panel(hass, owner)
        finally:
            del hass.data[DOMAIN]


async def async_unload_entry(hass, entry):
    async with get_lifecycle_lock(hass):
        owner = hass.data.get(DOMAIN)
        if owner and owner["entry"].entry_id == entry.entry_id:
            await _cleanup_owner(hass, owner)
    return True


async def async_remove_entry(hass, entry):
    async with get_lifecycle_lock(hass):
        if not hass.config_entries.async_entries(DOMAIN) and DOMAIN not in hass.data:
            await async_remove_destination_store(hass)
