"""Tests for store inspection, verified saves and the config entry lifecycle."""

# ruff: noqa: E402

import asyncio
import functools
import json
import re
import sys
import types
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path

import voluptuous as vol

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

CONNECTION_NETWORK_MAC = "mac"
FRONTEND_PANELS = "frontend_panels"
KEY_HASS = "hass"
WEBSOCKET_COMMANDS = "stub_websocket_commands"


def _format_mac(value: str) -> str:
    compact = re.sub(r"[^0-9A-Fa-f]", "", value).upper()
    return ":".join(compact[index : index + 2] for index in range(0, len(compact), 2))


@dataclass
class Device:
    name: str | None = None
    name_by_user: str | None = None


class DeviceRegistry:
    def __init__(self, devices: dict[str, Device] | None = None):
        self.devices = {_format_mac(mac): device for mac, device in (devices or {}).items()}

    def async_get_device(self, connections):
        for kind, value in connections:
            if kind == CONNECTION_NETWORK_MAC:
                device = self.devices.get(_format_mac(value))
                if device is not None:
                    return device
        return None


@dataclass
class ConfigEntry:
    entry_id: str = "entry"
    domain: str = "edge_wifi"
    data: dict = field(default_factory=dict)
    unique_id: str | None = None
    state: str = "loaded"
    disabled_by: str | None = None
    source: str | None = "user"


class ConfigEntries:
    def __init__(self) -> None:
        self.entries: list[ConfigEntry] = []
        self.reloaded: list[str] = []

    def async_entries(self, domain: str) -> list[ConfigEntry]:
        return [entry for entry in self.entries if entry.domain == domain]

    def async_entry_for_domain_unique_id(self, domain, unique_id):
        return next(
            (
                entry
                for entry in self.entries
                if entry.domain == domain and entry.unique_id == unique_id
            ),
            None,
        )

    def async_get_entry(self, entry_id: str):
        return next(
            (entry for entry in self.entries if entry.entry_id == entry_id),
            None,
        )

    async def async_reload(self, entry_id: str) -> None:
        self.reloaded.append(entry_id)


class FakeBus:
    def __init__(self) -> None:
        self.listeners: dict[str, object] = {}

    def async_listen_once(self, event_type, callback):
        self.listeners[event_type] = callback

        def unsubscribe() -> None:
            self.listeners.pop(event_type, None)

        return unsubscribe

    async def async_fire(self, event_type) -> None:
        callback = self.listeners.pop(event_type, None)
        if callback is not None:
            await callback(None)


class FakeConfig:
    def __init__(self, root) -> None:
        self.root = Path(root)

    def path(self, *parts: str) -> str:
        return str(self.root.joinpath(*parts))


class FakeHTTP:
    def __init__(self) -> None:
        self.views: list = []
        self.static_paths: list = []

    async def async_register_static_paths(self, configs) -> None:
        self.static_paths.extend(configs)

    def register_view(self, view) -> None:
        self.views.append(view)


class FakeHass:
    def __init__(self, root) -> None:
        self.data: dict = {}
        self.config = FakeConfig(root)
        self.config_entries = ConfigEntries()
        self.http = FakeHTTP()
        self.bus = FakeBus()
        self.is_stopping = False
        self.loop = asyncio.get_running_loop()

    async def async_add_executor_job(self, target, *args):
        return target(*args)


class TextSelectorType(Enum):
    TEXT = "text"
    PASSWORD = "password"


@dataclass
class TextSelectorConfig:
    type: TextSelectorType = TextSelectorType.TEXT


class TextSelector:
    def __init__(self, config: TextSelectorConfig | None = None) -> None:
        self.config = config or TextSelectorConfig()

    def __call__(self, value):
        if not isinstance(value, str):
            raise vol.Invalid("expected a text value")
        return value


class Store:
    def __init__(self, hass, version, key, private=False, atomic_writes=False) -> None:
        self.version = version
        self.key = key
        self.path = Path(hass.config.path(".storage", key))

    async def async_save(self, data) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        envelope = {
            "version": self.version,
            "minor_version": 1,
            "key": self.key,
            "data": data,
        }
        temporary = self.path.with_name(f"{self.path.name}.tmp")
        temporary.write_text(json.dumps(envelope), encoding="utf-8")
        temporary.replace(self.path)

    async def async_remove(self) -> None:
        self.path.unlink(missing_ok=True)


@dataclass
class Panel:
    url_path: str
    config: dict | None = None


def async_register_built_in_panel(hass, **kwargs) -> None:
    panels = hass.data.setdefault(FRONTEND_PANELS, {})
    url_path = kwargs["frontend_url_path"]
    panels[url_path] = Panel(url_path=url_path, config=kwargs.get("config"))


def async_remove_panel(hass, frontend_url_path: str) -> None:
    hass.data.get(FRONTEND_PANELS, {}).pop(frontend_url_path, None)


class HomeAssistantView:
    url = ""
    name = ""
    requires_auth = True


@dataclass
class StaticPathConfig:
    url_path: str
    path: str
    cache_headers: bool = True


class AbortFlow(Exception):
    """The stub's equivalent of the Home Assistant flow abort signal."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class _FlowMeta(type):
    def __new__(mcls, name, bases, namespace, domain=None, **kwargs):
        created = super().__new__(mcls, name, bases, namespace)
        if domain is not None:
            created.domain = domain
        return created


class ConfigFlow(metaclass=_FlowMeta):
    VERSION = 1
    domain = ""

    def __init__(self) -> None:
        self.hass = None
        self.unique_id = None
        self.context: dict = {}

    def _async_current_entries(self, include_ignore=False):
        return self.hass.config_entries.async_entries(self.domain)

    async def async_set_unique_id(self, unique_id, *, raise_on_progress=True) -> None:
        self.unique_id = unique_id

    def _abort_if_unique_id_configured(self, updates=None, reload_on_update=False):
        if self.unique_id is None:
            return None
        existing = self.hass.config_entries.async_entry_for_domain_unique_id(
            self.domain, self.unique_id
        )
        if existing is not None:
            if updates:
                existing.data.update(updates)
            raise AbortFlow("already_configured")
        return None

    def _get_reconfigure_entry(self):
        return self.hass.config_entries.async_get_entry(self.context.get("entry_id"))

    def async_show_menu(self, *, step_id, menu_options):
        return {
            "type": "menu",
            "step_id": step_id,
            "menu_options": list(menu_options),
        }

    def async_show_form(self, *, step_id, data_schema=None, errors=None, **kwargs):
        return {
            "type": "form",
            "step_id": step_id,
            "data_schema": data_schema,
            "errors": errors or {},
        }

    def async_create_entry(self, *, title, data, **kwargs):
        return {"type": "create_entry", "title": title, "data": data}

    def async_abort(self, *, reason, **kwargs):
        return {"type": "abort", "reason": reason}


def _message_schema(schema):
    """Extend a command schema with the transport's own identifier field."""
    if isinstance(schema, vol.All):
        base = schema.validators[0]
        extended = base.extend({vol.Required("id"): int})
        return vol.All(extended, *schema.validators[1:])
    return schema


def websocket_command(schema):
    message_schema = _message_schema(schema)

    def decorator(func):
        @functools.wraps(func)
        async def wrapper(hass, connection, msg):
            try:
                message_schema(msg)
            except vol.Invalid as error:
                connection.send_error(msg.get("id"), "invalid_format", str(error))
                return
            return await func(hass, connection, msg)

        wrapper.ws_schema = message_schema
        return wrapper

    return decorator


def require_admin(func):
    @functools.wraps(func)
    async def wrapper(hass, connection, msg):
        if connection.user is None or not connection.user.is_admin:
            raise Unauthorized
        return await func(hass, connection, msg)

    return wrapper


def async_response(func):
    return func


def async_register_command(hass, command) -> None:
    hass.data.setdefault(WEBSOCKET_COMMANDS, []).append(command)


def config_entry_only_config_schema(domain):
    return vol.Schema({})


def _install_ha_stubs() -> None:
    """Register only the Home Assistant modules the integration imports."""
    if "probatio" not in sys.modules:
        sys.modules["probatio"] = vol
    if "homeassistant" in sys.modules:
        return

    def module(name: str) -> types.ModuleType:
        created = types.ModuleType(name)
        created.__path__ = []
        sys.modules[name] = created
        parent, _, child = name.rpartition(".")
        if parent:
            setattr(sys.modules[parent], child, created)
        return created

    class HomeAssistantError(Exception):
        """Base class for the stubbed Home Assistant errors."""

    class ConfigEntryNotReady(HomeAssistantError):
        """The config entry cannot start yet."""

    class ConfigEntryAuthFailed(HomeAssistantError):
        """The config entry needs reauthentication."""

    class Unauthorized(HomeAssistantError):
        """The caller is not an administrator."""

    module("homeassistant")
    constants = module("homeassistant.const")
    exceptions = module("homeassistant.exceptions")
    module("homeassistant.helpers")
    storage = module("homeassistant.helpers.storage")
    config_validation = module("homeassistant.helpers.config_validation")
    device_registry = module("homeassistant.helpers.device_registry")
    selectors = module("homeassistant.helpers.selector")
    config_entries = module("homeassistant.config_entries")
    module("homeassistant.components")
    frontend = module("homeassistant.components.frontend")
    http = module("homeassistant.components.http")
    websocket_api = module("homeassistant.components.websocket_api")

    constants.EVENT_HOMEASSISTANT_STOP = "homeassistant_stop"
    exceptions.HomeAssistantError = HomeAssistantError
    exceptions.ConfigEntryNotReady = ConfigEntryNotReady
    exceptions.ConfigEntryAuthFailed = ConfigEntryAuthFailed
    exceptions.Unauthorized = Unauthorized
    storage.Store = Store
    config_validation.config_entry_only_config_schema = config_entry_only_config_schema
    device_registry.CONNECTION_NETWORK_MAC = CONNECTION_NETWORK_MAC
    device_registry.format_mac = _format_mac

    def async_get(hass):
        return hass.data.setdefault("stub_device_registry", DeviceRegistry())

    device_registry.async_get = async_get
    selectors.TextSelector = TextSelector
    selectors.TextSelectorConfig = TextSelectorConfig
    selectors.TextSelectorType = TextSelectorType
    config_entries.AbortFlow = AbortFlow
    config_entries.ConfigFlow = ConfigFlow
    config_entries.SOURCE_IGNORE = "ignore"
    frontend.DATA_PANELS = FRONTEND_PANELS
    frontend.async_register_built_in_panel = async_register_built_in_panel
    frontend.async_remove_panel = async_remove_panel
    http.KEY_HASS = KEY_HASS
    http.HomeAssistantView = HomeAssistantView
    http.StaticPathConfig = StaticPathConfig
    websocket_api.require_admin = require_admin
    websocket_api.websocket_command = websocket_command
    websocket_api.async_response = async_response
    websocket_api.async_register_command = async_register_command


_install_ha_stubs()

ConfigEntryNotReady = sys.modules["homeassistant.exceptions"].ConfigEntryNotReady
Unauthorized = sys.modules["homeassistant.exceptions"].Unauthorized


def _hass(root) -> FakeHass:
    return FakeHass(root)


import secrets

import pytest
from homeassistant.config_entries import AbortFlow as FlowAbort
from homeassistant.const import EVENT_HOMEASSISTANT_STOP

from custom_components.edge_wifi import (
    async_remove_entry,
    async_setup_entry,
    async_unload_entry,
)
from custom_components.edge_wifi import wifi as wifi_module
from custom_components.edge_wifi.config_flow import EdgeWifiConfigFlow
from custom_components.edge_wifi.const import (
    ASSET_VERSION,
    DOMAIN,
    LEGACY_STORE_KEY,
    PANEL_URL_PATH,
    STATIC_URL_PATH,
    STORE_KEY,
    STORE_VERSION,
)
from custom_components.edge_wifi.migration import (
    DestStatus,
    LegacyStatus,
    async_inspect_destination_store,
    async_inspect_legacy_store,
    async_save_settings_verified,
    validate_settings_dict,
)
from custom_components.edge_wifi.openwrt_client import WifiError
from custom_components.edge_wifi.panel import (
    async_register_panel,
    async_register_static_assets,
    async_unregister_panel,
)
from custom_components.edge_wifi.wifi import EdgeWifiManager

URL = "https://router.example.invalid"
FINGERPRINT = "ef" * 32


def _settings(**overrides):
    settings = {
        "url": URL,
        "fingerprint": FINGERPRINT,
        "username": "admin",
        "password": secrets.token_urlsafe(18),
    }
    settings.update(overrides)
    return settings


def _write_envelope(hass, filename, key, data, version=STORE_VERSION):
    path = Path(hass.config.path(".storage", filename))
    path.parent.mkdir(parents=True, exist_ok=True)
    envelope = {"version": version, "minor_version": 1, "key": key, "data": data}
    path.write_text(json.dumps(envelope), encoding="utf-8")
    return path


def _write_store(hass, key, data, version=STORE_VERSION):
    return _write_envelope(hass, key, key, data, version=version)


def _destination_path(hass):
    return Path(hass.config.path(".storage", STORE_KEY))


def _legacy_path(hass):
    return Path(hass.config.path(".storage", LEGACY_STORE_KEY))


async def test_absent_legacy_store_is_reported_as_absent(tmp_path):
    hass = _hass(tmp_path)

    status, data = await async_inspect_legacy_store(hass)

    assert status is LegacyStatus.ABSENT
    assert data is None


async def test_valid_legacy_store_is_inspected_without_modification(tmp_path):
    hass = _hass(tmp_path)
    settings = _settings()
    path = _write_store(hass, LEGACY_STORE_KEY, settings)
    before = path.read_bytes()
    mtime = path.stat().st_mtime_ns

    status, data = await async_inspect_legacy_store(hass)

    assert status is LegacyStatus.VALID
    assert data == settings
    assert path.read_bytes() == before
    assert path.stat().st_mtime_ns == mtime


@pytest.mark.parametrize(
    "raw",
    [
        "{not json",
        "[]",
        json.dumps({"version": STORE_VERSION, "key": STORE_KEY, "data": {}}),
        json.dumps({"version": 99, "key": LEGACY_STORE_KEY, "data": {}}),
        json.dumps({"version": STORE_VERSION, "key": LEGACY_STORE_KEY, "data": {}}),
    ],
)
async def test_malformed_legacy_store_is_rejected(tmp_path, raw):
    hass = _hass(tmp_path)
    path = _legacy_path(hass)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(raw, encoding="utf-8")

    status, data = await async_inspect_legacy_store(hass)

    assert status is LegacyStatus.MALFORMED
    assert data is None


async def test_absent_destination_store_is_reported_as_absent(tmp_path):
    hass = _hass(tmp_path)

    status, data = await async_inspect_destination_store(hass)

    assert status is DestStatus.ABSENT
    assert data is None


async def test_configured_destination_store_preserves_commit_metadata(tmp_path):
    hass = _hass(tmp_path)
    settings = _settings()
    _write_store(
        hass,
        STORE_KEY,
        {**settings, "generation": "a" * 32, "migration_source": "legacy"},
    )

    status, data = await async_inspect_destination_store(hass)

    assert status is DestStatus.CONFIGURED
    assert data == {**settings, "generation": "a" * 32, "migration_source": "legacy"}


async def test_unconfigured_destination_store_is_reported_as_unconfigured(tmp_path):
    hass = _hass(tmp_path)
    _write_store(hass, STORE_KEY, {"configured": False})

    status, data = await async_inspect_destination_store(hass)

    assert status is DestStatus.UNCONFIGURED
    assert data is None


@pytest.mark.parametrize(
    ("envelope", "expected"),
    [
        ({"version": 99, "key": STORE_KEY, "data": {}}, DestStatus.UNSUPPORTED_VERSION),
        ({"version": STORE_VERSION, "key": LEGACY_STORE_KEY, "data": {}}, DestStatus.MALFORMED),
        ({"version": STORE_VERSION, "key": STORE_KEY, "data": {"url": URL}}, DestStatus.MALFORMED),
        ({"version": STORE_VERSION, "key": STORE_KEY, "data": []}, DestStatus.MALFORMED),
        ({"version": "1", "key": STORE_KEY, "data": {}}, DestStatus.MALFORMED),
    ],
)
async def test_broken_destination_store_is_rejected(tmp_path, envelope, expected):
    hass = _hass(tmp_path)
    path = _destination_path(hass)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(envelope), encoding="utf-8")

    status, data = await async_inspect_destination_store(hass)

    assert status is expected
    assert data is None


def test_validate_settings_dict_normalises_and_limits_values():
    settings = validate_settings_dict(_settings(url=URL + "/", fingerprint="AB" * 32))
    assert settings["url"] == URL
    assert settings["fingerprint"] == "ab" * 32

    with pytest.raises(WifiError) as too_long:
        validate_settings_dict(_settings(username="u" * 65))
    assert too_long.value.code == "invalid_credentials"

    with pytest.raises(WifiError) as control:
        validate_settings_dict(_settings(username="admin\noperator"))
    assert control.value.code == "invalid_credentials"

    with pytest.raises(WifiError) as not_a_dict:
        validate_settings_dict("not a mapping")
    assert not_a_dict.value.code == "invalid_credentials"


async def test_verified_save_matches_the_envelope_on_disk(tmp_path):
    hass = _hass(tmp_path)
    settings = _settings()

    saved = await async_save_settings_verified(hass, settings, migration_source="manual")

    assert saved["migration_source"] == "manual"
    assert len(saved["generation"]) == 32
    assert all(character in "0123456789abcdef" for character in saved["generation"])
    status, loaded = await async_inspect_destination_store(hass)
    assert status is DestStatus.CONFIGURED
    assert loaded == saved


async def test_invalid_settings_are_never_written(tmp_path):
    hass = _hass(tmp_path)
    invalid = _settings(url="http://" + "router.example.invalid")

    with pytest.raises(WifiError) as raised:
        await async_save_settings_verified(hass, invalid, migration_source="manual")

    assert raised.value.code == "invalid_url"
    assert not _destination_path(hass).exists()


async def test_swallowed_store_failure_is_detected(tmp_path, monkeypatch):
    hass = _hass(tmp_path)

    class SilentStore:
        def __init__(self, *args, **kwargs):
            pass

        async def async_save(self, data):
            return None

    monkeypatch.setattr("custom_components.edge_wifi.migration.Store", SilentStore)

    with pytest.raises(WifiError) as raised:
        await async_save_settings_verified(hass, _settings(), migration_source="manual")

    assert raised.value.code == "save_failed"
    assert not _destination_path(hass).exists()


async def test_save_refuses_before_store_write_while_home_assistant_stops(tmp_path, monkeypatch):
    hass = _hass(tmp_path)
    hass.is_stopping = True
    writes = []

    class RecordingStore:
        def __init__(self, *args, **kwargs):
            pass

        async def async_save(self, data):
            writes.append(data)

    monkeypatch.setattr("custom_components.edge_wifi.migration.Store", RecordingStore)

    with pytest.raises(WifiError) as raised:
        await async_save_settings_verified(hass, _settings(), migration_source="manual")

    assert raised.value.code == "save_failed"
    assert writes == []
    assert not _destination_path(hass).exists()


async def test_single_instance_flow_aborts_for_an_existing_entry(tmp_path):
    hass = _hass(tmp_path)
    hass.config_entries.entries.append(ConfigEntry(domain=DOMAIN))
    flow = EdgeWifiConfigFlow()
    flow.hass = hass

    result = await flow.async_step_user(_settings())

    assert result["type"] == "abort"
    assert result["reason"] == "already_configured"


async def test_abort_if_unique_id_configured_enforces_unique_id_uniqueness(tmp_path):
    hass = _hass(tmp_path)
    hass.config_entries.entries.append(ConfigEntry(domain=DOMAIN, unique_id="edge-wifi"))
    flow = EdgeWifiConfigFlow()
    flow.hass = hass
    flow.unique_id = "edge-wifi"

    with pytest.raises(FlowAbort) as raised:
        flow._abort_if_unique_id_configured()

    assert raised.value.reason == "already_configured"


async def test_manual_setup_rejects_invalid_credentials_without_a_probe(tmp_path):
    hass = _hass(tmp_path)
    flow = EdgeWifiConfigFlow()
    flow.hass = hass

    result = await flow.async_step_user(_settings(url="http://" + "router.example.invalid"))

    assert result["type"] == "form"
    assert result["errors"]["base"] == "invalid_url"
    assert not _destination_path(hass).exists()


async def test_manual_setup_reports_a_rejected_router_login(tmp_path, monkeypatch):
    hass = _hass(tmp_path)

    class RejectingRouter:
        def __init__(self, settings):
            self.settings = settings

        async def call(self, method, args=None):
            raise WifiError("auth_failed", "Router authentication failed.")

        async def async_close(self):
            return None

    monkeypatch.setattr("custom_components.edge_wifi.config_flow.Router", RejectingRouter)
    flow = EdgeWifiConfigFlow()
    flow.hass = hass

    result = await flow.async_step_user(_settings())

    assert result["type"] == "form"
    assert result["errors"]["base"] == "auth_failed"
    assert not _destination_path(hass).exists()


async def test_manual_setup_probes_and_saves_with_empty_entry_data(tmp_path, monkeypatch):
    hass = _hass(tmp_path)

    class ProbeRouter:
        def __init__(self, settings):
            self.settings = dict(settings)

        async def call(self, method, args=None):
            return {"clients": [], "networks": []}

        async def async_close(self):
            return None

    monkeypatch.setattr("custom_components.edge_wifi.config_flow.Router", ProbeRouter)
    flow = EdgeWifiConfigFlow()
    flow.hass = hass
    settings = _settings()

    result = await flow.async_step_user(settings)

    assert result["type"] == "create_entry"
    assert result["data"] == {}
    status, saved = await async_inspect_destination_store(hass)
    assert status is DestStatus.CONFIGURED
    assert saved["password"] == settings["password"]
    assert saved["migration_source"] == "manual"


async def test_legacy_adoption_preserves_the_legacy_store(tmp_path, monkeypatch):
    hass = _hass(tmp_path)

    class ProbeRouter:
        def __init__(self, settings):
            self.settings = dict(settings)

        async def call(self, method, args=None):
            return {"clients": [], "networks": []}

        async def async_close(self):
            return None

    monkeypatch.setattr("custom_components.edge_wifi.config_flow.Router", ProbeRouter)
    settings = _settings()
    legacy = _write_store(hass, LEGACY_STORE_KEY, settings)
    before = legacy.read_bytes()
    flow = EdgeWifiConfigFlow()
    flow.hass = hass

    menu = await flow.async_step_user(None)
    assert menu["type"] == "menu"
    assert set(menu["menu_options"]) == {"adopt", "manual"}

    result = await flow.async_step_adopt({})

    assert result["type"] == "create_entry"
    assert result["data"] == {}
    assert legacy.read_bytes() == before
    status, saved = await async_inspect_destination_store(hass)
    assert status is DestStatus.CONFIGURED
    assert saved["migration_source"] == "legacy"
    assert saved["url"] == settings["url"]


@pytest.mark.parametrize(
    ("version", "data", "status"),
    [
        (99, {}, DestStatus.UNSUPPORTED_VERSION),
        (STORE_VERSION, {}, DestStatus.MALFORMED),
    ],
)
async def test_legacy_adoption_refuses_to_overwrite_a_broken_destination_store(
    tmp_path, version, data, status
):
    hass = _hass(tmp_path)
    _write_store(hass, LEGACY_STORE_KEY, _settings())
    _write_envelope(hass, STORE_KEY, STORE_KEY, data, version=version)
    before = _destination_path(hass).read_bytes()
    assert (await async_inspect_destination_store(hass))[0] is status
    flow = EdgeWifiConfigFlow()
    flow.hass = hass

    result = await flow.async_step_adopt({})

    assert result["type"] == "form"
    assert result["errors"]["base"] == "store_error"
    assert _destination_path(hass).read_bytes() == before


async def test_reconfigure_keeps_the_working_settings_when_the_probe_fails(tmp_path, monkeypatch):
    hass = _hass(tmp_path)
    old = _settings()

    class GoodRouter:
        def __init__(self, settings):
            self.settings = dict(settings)
            self.closed = False

        async def call(self, method, args=None):
            return {"clients": [], "networks": []}

        async def async_close(self):
            self.closed = True

    monkeypatch.setattr(wifi_module, "Router", GoodRouter)
    await async_save_settings_verified(hass, old, migration_source="manual")
    before = _destination_path(hass).read_bytes()
    manager = EdgeWifiManager(hass)
    await manager.async_load()
    entry = ConfigEntry(entry_id="entry")
    hass.config_entries.entries.append(entry)
    hass.data[DOMAIN] = {"entry": entry, "manager": manager, "ready": True}

    class FailingRouter:
        def __init__(self, settings):
            self.settings = settings

        async def call(self, method, args=None):
            raise WifiError("timeout", "The router request timed out.")

        async def async_close(self):
            return None

    monkeypatch.setattr(wifi_module, "Router", FailingRouter)
    monkeypatch.setattr("custom_components.edge_wifi.config_flow.Router", FailingRouter)
    flow = EdgeWifiConfigFlow()
    flow.hass = hass
    flow.context = {"entry_id": "entry"}
    new = _settings(url="https://router.example.invalid:8443")

    result = await flow.async_step_reconfigure(new)

    assert result["type"] == "form"
    assert result["errors"]["base"] == "cannot_connect"
    assert _destination_path(hass).read_bytes() == before
    assert manager._router.settings["url"] == old["url"]


async def test_reconfigure_swaps_the_router_after_a_verified_save(tmp_path, monkeypatch):
    hass = _hass(tmp_path)
    old = _settings()

    class GoodRouter:
        def __init__(self, settings):
            self.settings = dict(settings)
            self.closed = False

        async def call(self, method, args=None):
            return {"clients": [], "networks": []}

        async def async_close(self):
            self.closed = True

    monkeypatch.setattr(wifi_module, "Router", GoodRouter)
    await async_save_settings_verified(hass, old, migration_source="manual")
    manager = EdgeWifiManager(hass)
    await manager.async_load()
    previous = manager._router
    entry = ConfigEntry(entry_id="entry")
    hass.config_entries.entries.append(entry)
    hass.data[DOMAIN] = {"entry": entry, "manager": manager, "ready": True}
    monkeypatch.setattr("custom_components.edge_wifi.config_flow.Router", GoodRouter)
    flow = EdgeWifiConfigFlow()
    flow.hass = hass
    flow.context = {"entry_id": "entry"}
    new = _settings(url="https://router.example.invalid:8443")

    result = await flow.async_step_reconfigure(new)

    assert result["type"] == "abort"
    assert result["reason"] == "reconfigure_successful"
    status, saved = await async_inspect_destination_store(hass)
    assert status is DestStatus.CONFIGURED
    assert saved["url"] == new["url"]
    assert manager._router.settings["url"] == new["url"]
    assert previous.closed is True


async def test_stale_reconfigure_after_entry_removal_aborts_without_writing(tmp_path):
    hass = _hass(tmp_path)
    flow = EdgeWifiConfigFlow()
    flow.hass = hass
    flow.context = {"entry_id": "removed-entry"}

    result = await flow.async_step_reconfigure(_settings())

    assert result["type"] == "abort"
    assert result["reason"] == "entry_removed"
    assert not _destination_path(hass).exists()
    assert hass.config_entries.reloaded == []


async def test_setup_unload_reload_and_remove_preserve_the_legacy_store(tmp_path):
    hass = _hass(tmp_path)
    await async_save_settings_verified(hass, _settings(), migration_source="manual")
    legacy = _write_store(hass, LEGACY_STORE_KEY, _settings())
    legacy_before = legacy.read_bytes()
    entry = ConfigEntry(entry_id="entry-1")
    hass.config_entries.entries.append(entry)

    assert await async_setup_entry(hass, entry) is True
    owner = hass.data[DOMAIN]
    manager = owner["manager"]
    assert owner["ready"] is True
    assert PANEL_URL_PATH in hass.data.get(FRONTEND_PANELS, {})
    assert any(config.url_path == STATIC_URL_PATH for config in hass.http.static_paths)
    assert hass.http.views
    assert len(hass.data[WEBSOCKET_COMMANDS]) == 7

    assert await async_unload_entry(hass, entry) is True
    assert DOMAIN not in hass.data
    assert PANEL_URL_PATH not in hass.data.get(FRONTEND_PANELS, {})
    assert manager._stopped is True

    assert await async_setup_entry(hass, entry) is True
    assert hass.data[DOMAIN]["ready"] is True
    assert PANEL_URL_PATH in hass.data.get(FRONTEND_PANELS, {})
    assert len(hass.data[WEBSOCKET_COMMANDS]) == 7
    assert len(hass.http.views) == 1
    assert await async_unload_entry(hass, entry) is True

    hass.config_entries.entries.remove(entry)
    await async_remove_entry(hass, entry)

    assert not _destination_path(hass).exists()
    assert legacy.read_bytes() == legacy_before


async def test_home_assistant_stop_listener_closes_the_manager_cleanly(tmp_path):
    hass = _hass(tmp_path)
    await async_save_settings_verified(hass, _settings(), migration_source="manual")
    entry = ConfigEntry(entry_id="stop-entry")
    hass.config_entries.entries.append(entry)
    assert await async_setup_entry(hass, entry) is True
    owner = hass.data[DOMAIN]
    manager = owner["manager"]
    assert EVENT_HOMEASSISTANT_STOP in hass.bus.listeners

    await hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)

    assert manager._stopped is True
    assert manager._router is None
    assert owner["ready"] is False
    assert EVENT_HOMEASSISTANT_STOP not in hass.bus.listeners

    assert await async_unload_entry(hass, entry) is True
    assert DOMAIN not in hass.data
    assert PANEL_URL_PATH not in hass.data.get(FRONTEND_PANELS, {})


async def test_unload_unsubscribes_the_home_assistant_stop_listener(tmp_path):
    hass = _hass(tmp_path)
    await async_save_settings_verified(hass, _settings(), migration_source="manual")
    entry = ConfigEntry(entry_id="unload-entry")
    hass.config_entries.entries.append(entry)
    assert await async_setup_entry(hass, entry) is True
    assert EVENT_HOMEASSISTANT_STOP in hass.bus.listeners

    assert await async_unload_entry(hass, entry) is True

    assert EVENT_HOMEASSISTANT_STOP not in hass.bus.listeners
    assert DOMAIN not in hass.data


async def test_unload_still_cleans_up_when_manager_stop_raises(tmp_path, monkeypatch):
    hass = _hass(tmp_path)
    await async_save_settings_verified(hass, _settings(), migration_source="manual")
    entry = ConfigEntry(entry_id="failing-entry")
    hass.config_entries.entries.append(entry)
    assert await async_setup_entry(hass, entry) is True
    manager = hass.data[DOMAIN]["manager"]

    async def explode():
        raise RuntimeError("stop failed")

    monkeypatch.setattr(manager, "async_stop", explode)

    with pytest.raises(RuntimeError):
        await async_unload_entry(hass, entry)

    assert DOMAIN not in hass.data
    assert PANEL_URL_PATH not in hass.data.get(FRONTEND_PANELS, {})
    assert EVENT_HOMEASSISTANT_STOP not in hass.bus.listeners


async def test_failed_setup_clears_the_owner_slot(tmp_path, monkeypatch):
    hass = _hass(tmp_path)
    stopped = []

    async def explode(self):
        stopped.append(self)
        raise RuntimeError("setup failed")

    monkeypatch.setattr(EdgeWifiManager, "async_load", explode)

    with pytest.raises(RuntimeError):
        await async_setup_entry(hass, ConfigEntry())

    assert DOMAIN not in hass.data
    assert stopped and stopped[0]._stopped is True
    assert PANEL_URL_PATH not in hass.data.get(FRONTEND_PANELS, {})


async def test_panel_registration_versions_assets_and_unregisters_cleanly(tmp_path):
    hass = _hass(tmp_path)
    owner = {}

    async_register_panel(hass, owner)

    panel = hass.data[FRONTEND_PANELS][PANEL_URL_PATH]
    assert owner["panel"] is panel
    custom = panel.config["_panel_custom"]
    assert custom["module_url"] == (f"{STATIC_URL_PATH}/edge-wifi-panel.js?v={ASSET_VERSION}")
    assert custom["trust_external"] is False

    with pytest.raises(ConfigEntryNotReady):
        async_register_panel(hass, {})

    async_unregister_panel(hass, owner)
    assert PANEL_URL_PATH not in hass.data[FRONTEND_PANELS]
    assert "panel" not in owner


async def test_static_assets_are_registered_only_once(tmp_path):
    hass = _hass(tmp_path)

    await async_register_static_assets(hass)
    await async_register_static_assets(hass)

    assert len(hass.http.static_paths) == 1
    assert hass.http.static_paths[0].url_path == STATIC_URL_PATH
