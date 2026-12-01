"""Inspect private stores and verify committed settings on disk."""

import asyncio
import json
from enum import StrEnum
from pathlib import Path
from uuid import uuid4

from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.storage import Store

from .const import DOMAIN, LEGACY_STORE_KEY, PASSWORD_MAX, STORE_KEY, STORE_VERSION, USERNAME_MAX
from .openwrt_client import WifiError, normalize_fingerprint, validate_router_url


class LegacyStatus(StrEnum):
    ABSENT = "absent"
    VALID = "valid"
    MALFORMED = "malformed"
    UNREADABLE = "unreadable"


class DestStatus(StrEnum):
    ABSENT = "absent"
    CONFIGURED = "configured"
    UNCONFIGURED = "unconfigured"
    MALFORMED = "malformed"
    UNREADABLE = "unreadable"
    UNSUPPORTED_VERSION = "unsupported_version"


def validate_settings_dict(raw: object) -> dict[str, str]:
    if not isinstance(raw, dict):
        raise WifiError("invalid_credentials", "Enter the router settings.")
    settings = {
        "url": validate_router_url(raw.get("url")),
        "fingerprint": normalize_fingerprint(raw.get("fingerprint")),
    }
    for key, limit in (("username", USERNAME_MAX), ("password", PASSWORD_MAX)):
        value = raw.get(key)
        if (
            not isinstance(value, str)
            or not 1 <= len(value) <= limit
            or any(not c.isprintable() for c in value)
        ):
            raise WifiError("invalid_credentials", "Enter valid router credentials.")
        settings[key] = value
    return settings


def _inspect(path, key):
    try:
        envelope = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return DestStatus.ABSENT, None
    except OSError:
        return DestStatus.UNREADABLE, None
    except ValueError, RecursionError:
        return DestStatus.MALFORMED, None
    if not isinstance(envelope, dict) or envelope.get("key") != key:
        return DestStatus.MALFORMED, None
    version = envelope.get("version")
    if type(version) is not int:
        return DestStatus.MALFORMED, None
    if version != STORE_VERSION:
        return DestStatus.UNSUPPORTED_VERSION, None
    raw = envelope.get("data")
    if isinstance(raw, dict) and raw.get("configured") is False:
        return DestStatus.UNCONFIGURED, None
    try:
        settings = validate_settings_dict(raw)
    except WifiError:
        return DestStatus.MALFORMED, None
    if key == STORE_KEY:
        for field in ("generation", "migration_source"):
            if isinstance(raw.get(field), str):
                settings[field] = raw[field]
    return DestStatus.CONFIGURED, settings


async def async_inspect_legacy_store(hass) -> tuple[LegacyStatus, dict[str, str] | None]:
    status, data = await hass.async_add_executor_job(
        _inspect, hass.config.path(".storage", LEGACY_STORE_KEY), LEGACY_STORE_KEY
    )
    return {
        DestStatus.ABSENT: LegacyStatus.ABSENT,
        DestStatus.CONFIGURED: LegacyStatus.VALID,
        DestStatus.UNREADABLE: LegacyStatus.UNREADABLE,
    }.get(status, LegacyStatus.MALFORMED), data


async def async_inspect_destination_store(hass) -> tuple[DestStatus, dict | None]:
    return await hass.async_add_executor_job(
        _inspect, hass.config.path(".storage", STORE_KEY), STORE_KEY
    )


def get_lifecycle_lock(hass) -> asyncio.Lock:
    return hass.data.setdefault(f"{DOMAIN}_lifecycle_lock", asyncio.Lock())


def _store(hass):
    return Store(hass, STORE_VERSION, STORE_KEY, private=True, atomic_writes=True)


async def async_save_settings_verified(
    hass, settings: dict[str, str], *, migration_source: str
) -> dict:
    if getattr(hass, "is_stopping", False):
        raise WifiError("save_failed", "Home Assistant is shutting down.")
    data = validate_settings_dict(settings)
    data.update(migration_source=migration_source, generation=uuid4().hex)
    try:
        await _store(hass).async_save(data)
        status, saved = await async_inspect_destination_store(hass)
    except OSError, HomeAssistantError, ValueError:
        raise WifiError("save_failed", "Could not save the router settings.") from None
    if status != DestStatus.CONFIGURED or saved != data:
        raise WifiError("save_failed", "Could not verify the saved router settings.")
    return data


async def async_remove_destination_store(hass) -> None:
    await _store(hass).async_remove()
