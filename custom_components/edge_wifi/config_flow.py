"""Configure pinned router access outside the WebSocket interface."""

import probatio as vol
from homeassistant.config_entries import ConfigFlow
from homeassistant.helpers import selector

from .const import DOMAIN, PANEL_TITLE
from .migration import (
    DestStatus,
    LegacyStatus,
    async_inspect_destination_store,
    async_inspect_legacy_store,
    async_save_settings_verified,
    get_lifecycle_lock,
    validate_settings_dict,
)
from .openwrt_client import Router, WifiError

_ADOPTABLE = (DestStatus.ABSENT, DestStatus.UNCONFIGURED)


def _error_key(exc):
    if exc.code in (
        "invalid_url",
        "invalid_fingerprint",
        "invalid_credentials",
        "tls_fingerprint_mismatch",
        "auth_failed",
        "save_failed",
        "store_error",
    ):
        return exc.code
    if exc.code in ("timeout", "unreachable", "router_error", "malformed_response"):
        return "cannot_connect"
    if exc.code == "permission_denied":
        return "auth_failed"
    return "unknown"


async def _probe(settings):
    router = Router(settings)
    try:
        await router.call("list")
    finally:
        await router.async_close()


def _schema():
    return vol.Schema(
        {
            vol.Required("url"): str,
            vol.Required("username"): str,
            vol.Required("password"): selector.TextSelector(
                selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
            ),
            vol.Required("fingerprint"): str,
        }
    )


class EdgeWifiConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(self, user_input=None):
        if self._async_current_entries(include_ignore=False):
            return self.async_abort(reason="already_configured")
        await self.async_set_unique_id("edge-wifi")
        self._abort_if_unique_id_configured()
        dest, _ = await async_inspect_destination_store(self.hass)
        if dest not in (*_ADOPTABLE, DestStatus.CONFIGURED):
            return self.async_show_form(
                step_id="adopt", data_schema=vol.Schema({}), errors={"base": "store_error"}
            )
        legacy, _ = await async_inspect_legacy_store(self.hass)
        if dest == DestStatus.CONFIGURED or legacy == LegacyStatus.VALID:
            return self.async_show_menu(step_id="user", menu_options=["adopt", "manual"])
        return await self.async_step_manual(user_input)

    async def async_step_adopt(self, user_input=None):
        errors = {}
        if user_input is not None:
            dest, settings = await async_inspect_destination_store(self.hass)
            source = "existing"
            if dest in _ADOPTABLE:
                _, settings = await async_inspect_legacy_store(self.hass)
                source = "legacy"
            try:
                if dest not in (*_ADOPTABLE, DestStatus.CONFIGURED):
                    raise WifiError("store_error", "Check the saved router settings.")
                if not settings:
                    raise WifiError(
                        "invalid_credentials", "The saved router settings are unavailable."
                    )
                await _probe(settings)
                if source == "legacy":
                    async with get_lifecycle_lock(self.hass):
                        current, _ = await async_inspect_destination_store(self.hass)
                        if current not in _ADOPTABLE:
                            raise WifiError("store_error", "Check the saved router settings.")
                        await async_save_settings_verified(
                            self.hass, settings, migration_source=source
                        )
            except WifiError as exc:
                errors["base"] = _error_key(exc)
            else:
                return self.async_create_entry(title=PANEL_TITLE, data={})
        return self.async_show_form(step_id="adopt", data_schema=vol.Schema({}), errors=errors)

    async def _credentials_step(self, step_id, user_input):
        errors = {}
        entries = self.hass.config_entries
        target = None
        if step_id == "reconfigure":
            entry_id = self.context.get("entry_id")
            if entry_id is not None and entries.async_get_entry(entry_id) is None:
                return self.async_abort(reason="entry_removed")
            target = self._get_reconfigure_entry()
            if entries.async_get_entry(target.entry_id) is None:
                return self.async_abort(reason="entry_removed")
        if user_input is not None:
            try:
                settings = validate_settings_dict(user_input)
                await _probe(settings)
                reload_entry = False
                async with get_lifecycle_lock(self.hass):
                    if target is not None:
                        target = entries.async_get_entry(target.entry_id)
                        if target is None:
                            return self.async_abort(reason="entry_removed")
                    owner = self.hass.data.get(DOMAIN)
                    if (
                        target
                        and owner
                        and owner["ready"]
                        and owner["entry"].entry_id == target.entry_id
                    ):
                        await owner["manager"].async_apply_settings(
                            settings, migration_source=step_id, probed=True
                        )
                    else:
                        if target is None:
                            dest, _ = await async_inspect_destination_store(self.hass)
                            if dest not in (*_ADOPTABLE, DestStatus.CONFIGURED):
                                raise WifiError("store_error", "Check the saved router settings.")
                        await async_save_settings_verified(
                            self.hass, settings, migration_source=step_id
                        )
                        reload_entry = target is not None and target.disabled_by is None
                if reload_entry:
                    await entries.async_reload(target.entry_id)
            except WifiError as exc:
                errors["base"] = _error_key(exc)
            else:
                if step_id == "reconfigure":
                    return self.async_abort(reason="reconfigure_successful")
                return self.async_create_entry(title=PANEL_TITLE, data={})
        return self.async_show_form(step_id=step_id, data_schema=_schema(), errors=errors)

    async def async_step_manual(self, user_input=None):
        return await self._credentials_step("manual", user_input)

    async def async_step_reconfigure(self, user_input=None):
        return await self._credentials_step("reconfigure", user_input)
