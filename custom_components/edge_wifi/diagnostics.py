"""Expose the manager's allowlisted integration diagnostics."""

from . import get_ready_manager


async def async_get_config_entry_diagnostics(hass, entry) -> dict:
    manager = get_ready_manager(hass)
    if manager is None:
        return {"store_version": 1, "configured": False, "ready": False}
    return manager.diagnostics_data()
