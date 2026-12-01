"""Unit tests for the manager view, reveal lifecycle and administrator API."""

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
from homeassistant.config_entries import SOURCE_IGNORE

from custom_components.edge_wifi import websocket_api
from custom_components.edge_wifi.const import (
    DEFAULT_NETWORK,
    DOMAIN,
    LEGACY_DOMAIN,
    LEGACY_STORE_KEY,
    MAX_CLIENTS,
    MAX_NETWORKS,
    REVEAL_API_PATH,
    REVEAL_TTL_SECONDS,
    STORE_KEY,
    STORE_VERSION,
)
from custom_components.edge_wifi.diagnostics import async_get_config_entry_diagnostics
from custom_components.edge_wifi.http_api import EdgeWifiRevealView
from custom_components.edge_wifi.openwrt_client import WifiError
from custom_components.edge_wifi.wifi import EdgeWifiManager

URL = "https://router.example.invalid"
FINGERPRINT = "cd" * 32
CLIENT = "cabc1234"
OTHER_CLIENT = "cother01"
WIRE_MAC = "02:00:00:00:00:ab"


def _key():
    return secrets.token_urlsafe(15)


def test_public_constants_match_the_published_contract():
    assert DOMAIN == "edge_wifi"
    assert LEGACY_DOMAIN == "edge_rules"
    assert LEGACY_STORE_KEY == "edge_rules_wifi"
    assert STORE_KEY == "edge_wifi"
    assert STORE_VERSION == 1
    assert DEFAULT_NETWORK == "default"
    assert REVEAL_TTL_SECONDS == 30
    assert EdgeWifiRevealView.url == REVEAL_API_PATH


class StubRouter:
    def __init__(self, settings=None) -> None:
        self.settings = dict(settings or {})
        self.responses = {}
        self.errors = {}
        self.calls = []
        self.closed = False

    async def call(self, method, args=None):
        self.calls.append((method, dict(args or {})))
        error = self.errors.get(method)
        if error is not None:
            raise error
        response = self.responses.get(method, {})
        return response(args or {}) if callable(response) else dict(response)

    async def async_close(self):
        self.closed = True


class FakeUser:
    def __init__(self, user_id="user-1", admin=True) -> None:
        self.id = user_id
        self.is_admin = admin


class FakeConnection:
    def __init__(self, admin=True) -> None:
        self.user = FakeUser(admin=admin)
        self.results = []
        self.errors = []

    def send_result(self, msg_id, result):
        self.results.append((msg_id, result))

    def send_error(self, msg_id, code, message):
        self.errors.append((msg_id, code, message))


class FakeRequest:
    def __init__(self, hass, user, body=None, content_type="application/json") -> None:
        self.app = {KEY_HASS: hass}
        self.user = user
        self.body = body
        self.content_type = content_type

    def get(self, key, default=None):
        return self.user if key == "hass_user" else default

    async def json(self):
        if isinstance(self.body, BaseException):
            raise self.body
        return self.body


def _manager(hass, router=None):
    manager = EdgeWifiManager(hass)
    manager._router = router if router is not None else StubRouter()
    return manager


def _ready(hass, manager):
    hass.data[DOMAIN] = {"entry_id": "entry", "manager": manager, "ready": True}


def _keys(value):
    found = set()
    if isinstance(value, dict):
        for key, item in value.items():
            found.add(key)
            found |= _keys(item)
    elif isinstance(value, list):
        for item in value:
            found |= _keys(item)
    return found


async def test_view_filters_router_fields_and_never_returns_the_url(tmp_path):
    hass = _hass(tmp_path)
    router = StubRouter()
    router.responses["list"] = {
        "ssid": "SensorNet",
        "url": URL,
        "networks": [{"id": "default", "name": "IoT", "vid": 0, "url": URL, "extra": "drop"}],
        "clients": [
            {
                "id": CLIENT,
                "name": "Sensor 01",
                "network": "default",
                "key": _key(),
                "pinned": True,
                "mac": WIRE_MAC,
                "url": URL,
                "unexpected": "drop",
            }
        ],
        "unknown": [{"key": _key(), "mac": "02:00:00:00:00:02"}],
    }

    view = await _manager(hass, router).async_view()

    assert view["ssid"] == "SensorNet"
    assert view["clients"][0]["id"] == CLIENT
    assert view["clients"][0]["pinned"] is True
    assert _keys(view).isdisjoint({"url", "key"})
    assert "unexpected" not in _keys(view)
    assert URL not in json.dumps(view)


async def test_view_never_serializes_router_credentials_or_the_fingerprint(tmp_path):
    hass = _hass(tmp_path)
    password = secrets.token_urlsafe(18)
    username = "router-admin-" + secrets.token_hex(6)
    fingerprint = "9f" * 32
    router = StubRouter(
        {
            "url": URL,
            "username": username,
            "password": password,
            "fingerprint": fingerprint,
        }
    )
    router.responses["list"] = {
        "ssid": "SensorNet",
        "networks": [{"id": "default", "name": "IoT", "vid": 0}],
        "clients": [{"id": CLIENT, "name": "Sensor 01", "network": "default", "key": _key()}],
    }

    view = await _manager(hass, router).async_view()
    rendered = json.dumps(view)

    for canary in (password, username, fingerprint):
        assert canary not in rendered
    assert _keys(view).isdisjoint({"password", "username", "fingerprint", "key"})


async def test_view_defaults_the_iot_network_for_an_older_companion(tmp_path):
    hass = _hass(tmp_path)
    router = StubRouter()
    router.responses["list"] = {"ssid": "SensorNet", "clients": []}

    view = await _manager(hass, router).async_view()

    assert view["networks"] == [{"id": "default", "name": "IoT", "vid": 0}]


async def test_view_truncates_oversized_companion_lists(tmp_path):
    hass = _hass(tmp_path)
    router = StubRouter()
    router.responses["list"] = {
        "networks": [{"id": "default", "name": "IoT", "vid": 0} for _ in range(MAX_NETWORKS + 3)],
        "clients": [{"id": CLIENT, "name": "Sensor 01"} for _ in range(MAX_CLIENTS + 3)],
    }

    view = await _manager(hass, router).async_view()

    assert len(view["networks"]) == MAX_NETWORKS
    assert len(view["clients"]) == MAX_CLIENTS


async def test_view_reports_an_unconfigured_instance(tmp_path):
    hass = _hass(tmp_path)
    hass.data[LEGACY_DOMAIN] = {"wifi": object()}

    view = await EdgeWifiManager(hass).async_view()

    assert view["configured"] is False
    assert view["reachable"] is False
    assert view["legacy_conflict"] is True


@pytest.mark.parametrize(
    ("row_mac", "registry_mac"),
    [
        (WIRE_MAC, WIRE_MAC.upper()),
        (WIRE_MAC.upper(), WIRE_MAC),
    ],
)
async def test_device_lookup_formats_macs_case_insensitively(tmp_path, row_mac, registry_mac):
    hass = _hass(tmp_path)
    hass.data["stub_device_registry"] = DeviceRegistry({registry_mac: Device(name="Pinned Sensor")})
    router = StubRouter()
    router.responses["list"] = {
        "networks": [],
        "clients": [{"id": CLIENT, "name": "Sensor 01", "mac": row_mac}],
    }

    station = (await _manager(hass, router).async_view())["clients"][0]

    assert station["mac"] == WIRE_MAC.upper()
    assert station["device"] == "Pinned Sensor"


async def test_add_returns_a_reveal_without_the_passphrase(tmp_path):
    hass = _hass(tmp_path)
    key = _key()
    router = StubRouter()
    router.responses["add"] = {
        "id": CLIENT,
        "name": "Sensor 01",
        "network": "default",
        "key": key,
    }
    manager = _manager(hass, router)

    result = await manager.async_add("user-1", "Sensor 01")

    assert set(result) == {"client", "id", "name", "network", "reveal_id"}
    assert result["client"] == CLIENT
    assert result["id"] == CLIENT
    assert result["network"] == "default"
    assert key not in json.dumps(result)


async def test_consume_reveal_returns_the_key_exactly_once(tmp_path):
    hass = _hass(tmp_path)
    key = _key()
    router = StubRouter()
    router.responses["add"] = {"id": CLIENT, "name": "Sensor 01", "key": key}
    manager = _manager(hass, router)
    added = await manager.async_add("user-1", "Sensor 01")

    consumed = await manager.async_consume_reveal("user-1", CLIENT, added["reveal_id"])
    assert consumed == {"client": CLIENT, "id": CLIENT, "key": key}

    with pytest.raises(WifiError) as raised:
        await manager.async_consume_reveal("user-1", CLIENT, added["reveal_id"])
    assert raised.value.code == "invalid_reveal"


async def test_consume_reveal_is_bound_to_the_user_and_client(tmp_path):
    hass = _hass(tmp_path)
    router = StubRouter()
    router.responses["add"] = {"id": CLIENT, "name": "Sensor 01", "key": _key()}
    manager = _manager(hass, router)
    added = await manager.async_add("user-1", "Sensor 01")
    token = added["reveal_id"]

    with pytest.raises(WifiError) as wrong_user:
        await manager.async_consume_reveal("user-2", CLIENT, token)
    assert wrong_user.value.code == "invalid_reveal"

    with pytest.raises(WifiError) as wrong_client:
        await manager.async_consume_reveal("user-1", OTHER_CLIENT, token)
    assert wrong_client.value.code == "invalid_reveal"

    consumed = await manager.async_consume_reveal("user-1", CLIENT, token)
    assert consumed["key"] == router.responses["add"]["key"]


async def test_expired_reveal_is_rejected(tmp_path):
    hass = _hass(tmp_path)
    router = StubRouter()
    router.responses["add"] = {"id": CLIENT, "name": "Sensor 01", "key": _key()}
    manager = _manager(hass, router)
    added = await manager.async_add("user-1", "Sensor 01")
    slot = ("user-1", CLIENT, manager._generation)
    manager._reveals[slot].expiry = 0.0

    with pytest.raises(WifiError) as raised:
        await manager.async_consume_reveal("user-1", CLIENT, added["reveal_id"])
    assert raised.value.code == "expired_reveal"


async def test_expired_reveal_maps_to_http_403_with_no_store(tmp_path):
    hass = _hass(tmp_path)
    router = StubRouter()
    router.responses["add"] = {"id": CLIENT, "name": "Sensor 01", "key": _key()}
    manager = _manager(hass, router)
    _ready(hass, manager)
    added = await manager.async_add("user-1", "Sensor 01")
    manager._reveals[("user-1", CLIENT, manager._generation)].expiry = 0.0
    body = {"client": CLIENT, "reveal_id": added["reveal_id"]}

    response = await EdgeWifiRevealView().post(FakeRequest(hass, FakeUser(), body))

    assert response.status == 403
    assert response.headers["Cache-Control"] == "no-store"
    assert json.loads(response.body) == {
        "error": "expired_reveal",
        "message": "Passphrase request expired.",
    }


async def test_invalid_replayed_and_cross_user_reveals_map_to_http_403(tmp_path):
    hass = _hass(tmp_path)
    router = StubRouter()
    router.responses["add"] = {"id": CLIENT, "name": "Sensor 01", "key": _key()}
    manager = _manager(hass, router)
    _ready(hass, manager)
    added = await manager.async_add("user-1", "Sensor 01")
    body = {"client": CLIENT, "reveal_id": added["reveal_id"]}

    cross_user = await EdgeWifiRevealView().post(FakeRequest(hass, FakeUser("user-2"), body))
    assert cross_user.status == 403
    assert cross_user.headers["Cache-Control"] == "no-store"
    assert json.loads(cross_user.body)["error"] == "invalid_reveal"

    delivered = await EdgeWifiRevealView().post(FakeRequest(hass, FakeUser(), body))
    assert delivered.status == 200
    replayed = await EdgeWifiRevealView().post(FakeRequest(hass, FakeUser(), body))
    assert replayed.status == 403
    assert replayed.headers["Cache-Control"] == "no-store"
    assert json.loads(replayed.body)["error"] == "invalid_reveal"


async def test_router_generation_swap_and_stop_invalidate_reveals(tmp_path):
    hass = _hass(tmp_path)
    router = StubRouter()
    router.responses["add"] = {"id": CLIENT, "name": "Sensor 01", "key": _key()}
    manager = _manager(hass, router)
    added = await manager.async_add("user-1", "Sensor 01")

    manager._fence()
    manager._accepting = True
    with pytest.raises(WifiError) as swapped:
        await manager.async_consume_reveal("user-1", CLIENT, added["reveal_id"])
    assert swapped.value.code == "invalid_reveal"

    added = await manager.async_add("user-1", "Sensor 01")
    await manager.async_stop()
    with pytest.raises(WifiError) as stopped:
        await manager.async_consume_reveal("user-1", CLIENT, added["reveal_id"])
    assert stopped.value.code == "not_ready"
    assert router.closed is True


async def test_authorize_then_consume_reveals_once_without_leaking_the_key(tmp_path):
    hass = _hass(tmp_path)
    key = _key()
    router = StubRouter()
    router.responses["reveal"] = {"id": CLIENT, "key": key}
    manager = _manager(hass, router)
    _ready(hass, manager)

    authorization = await manager.async_authorize_reveal("user-1", CLIENT)
    assert set(authorization) == {"client", "reveal_id"}
    assert key not in json.dumps(authorization)

    consumed = await manager.async_consume_reveal("user-1", CLIENT, authorization["reveal_id"])
    assert consumed == {"client": CLIENT, "id": CLIENT, "key": key}
    assert [method for method, _args in router.calls] == ["reveal"]

    connection = FakeConnection()
    message = {"id": 9, "type": "edge_wifi/reveal", "client": CLIENT}
    await websocket_api.ws_reveal(hass, connection, message)
    assert connection.errors == []
    result = connection.results[0][1]
    assert set(result) == {"client", "reveal_id"}
    assert key not in json.dumps(result)


async def test_live_reveal_with_a_mismatched_id_is_malformed_and_consumes_the_token(
    tmp_path,
):
    hass = _hass(tmp_path)
    router = StubRouter()
    router.responses["reveal"] = {"id": OTHER_CLIENT, "key": _key()}
    manager = _manager(hass, router)
    _ready(hass, manager)
    authorization = await manager.async_authorize_reveal("user-1", CLIENT)

    with pytest.raises(WifiError) as raised:
        await manager.async_consume_reveal("user-1", CLIENT, authorization["reveal_id"])
    assert raised.value.code == "malformed_response"

    with pytest.raises(WifiError) as replayed:
        await manager.async_consume_reveal("user-1", CLIENT, authorization["reveal_id"])
    assert replayed.value.code == "invalid_reveal"


@pytest.mark.parametrize("action", ["add", "rename", "move", "unpin", "remove"])
async def test_legacy_writer_blocks_every_mutation(tmp_path, action):
    hass = _hass(tmp_path)
    router = StubRouter()
    manager = _manager(hass, router)
    hass.data[LEGACY_DOMAIN] = {"wifi": object()}
    arguments = {
        "add": ("user-1", "Sensor 01"),
        "rename": (CLIENT, "Sensor 01"),
        "move": (CLIENT, "default"),
        "unpin": (CLIENT,),
        "remove": (CLIENT,),
    }

    method = getattr(manager, f"async_{action}")
    with pytest.raises(WifiError) as raised:
        await method(*arguments[action])

    assert raised.value.code == "legacy_writer_active"
    assert router.calls == []


@pytest.mark.parametrize("data", [{"backend": "native"}, {}])
async def test_enabled_native_entry_reports_a_legacy_conflict(tmp_path, data):
    hass = _hass(tmp_path)
    hass.config_entries.entries.append(ConfigEntry(domain=LEGACY_DOMAIN, data=data))
    router = StubRouter()
    router.responses["list"] = {"clients": [], "networks": []}
    manager = _manager(hass, router)

    view = await manager.async_view()
    assert view["legacy_conflict"] is True

    router.responses["add"] = {"id": CLIENT, "name": "Sensor 01", "key": _key()}
    with pytest.raises(WifiError) as raised:
        await manager.async_add("user-1", "Sensor 01")
    assert raised.value.code == "legacy_writer_active"


async def test_api_key_entry_does_not_trigger_the_legacy_fence(tmp_path):
    hass = _hass(tmp_path)
    hass.config_entries.entries.append(
        ConfigEntry(
            domain=LEGACY_DOMAIN,
            data={"backend": "rest", "api_key": secrets.token_urlsafe(12)},
        )
    )
    router = StubRouter()
    router.responses["list"] = {"clients": [], "networks": []}

    view = await _manager(hass, router).async_view()

    assert view["legacy_conflict"] is False


async def test_ignored_legacy_entry_does_not_trigger_the_legacy_fence(tmp_path):
    hass = _hass(tmp_path)
    hass.config_entries.entries.append(
        ConfigEntry(
            domain=LEGACY_DOMAIN,
            data={"backend": "native"},
            source=SOURCE_IGNORE,
        )
    )
    router = StubRouter()
    router.responses["list"] = {"clients": [], "networks": []}
    router.responses["add"] = {"id": CLIENT, "name": "Sensor 01", "key": _key()}
    manager = _manager(hass, router)

    view = await manager.async_view()
    assert view["legacy_conflict"] is False

    added = await manager.async_add("user-1", "Sensor 01")
    assert added["client"] == CLIENT
    assert [method for method, _args in router.calls] == ["list", "add"]


ACTIONS = ("list", "add", "rename", "move", "reveal", "unpin", "remove")
BY_ACTION = dict(zip(ACTIONS, websocket_api.COMMANDS, strict=True))
MESSAGES = {
    "list": {"id": 1, "type": "edge_wifi/list"},
    "add": {"id": 2, "type": "edge_wifi/add", "name": "Sensor 01"},
    "rename": {
        "id": 3,
        "type": "edge_wifi/rename",
        "client": CLIENT,
        "name": "Sensor 01",
    },
    "move": {
        "id": 4,
        "type": "edge_wifi/move",
        "client": CLIENT,
        "network": "default",
    },
    "reveal": {"id": 5, "type": "edge_wifi/reveal", "client": CLIENT},
    "unpin": {"id": 6, "type": "edge_wifi/unpin", "client": CLIENT},
    "remove": {"id": 7, "type": "edge_wifi/remove", "client": CLIENT},
}


def test_websocket_schemas_use_real_voluptuous():
    assert websocket_api.vol is vol
    schema = BY_ACTION["list"].ws_schema
    assert isinstance(schema, vol.All)
    with pytest.raises(vol.Invalid):
        schema({"id": 1, "type": "edge_wifi/list", "unexpected": True})


@pytest.mark.parametrize("action", ACTIONS)
async def test_websocket_commands_require_an_administrator(tmp_path, action):
    hass = _hass(tmp_path)
    _ready(hass, _manager(hass))
    connection = FakeConnection(admin=False)

    with pytest.raises(Unauthorized):
        await BY_ACTION[action](hass, connection, dict(MESSAGES[action]))


@pytest.mark.parametrize("action", ACTIONS)
async def test_websocket_commands_reject_extra_fields(tmp_path, action):
    hass = _hass(tmp_path)
    _ready(hass, _manager(hass))
    connection = FakeConnection()
    message = dict(MESSAGES[action], unexpected=True)

    await BY_ACTION[action](hass, connection, message)

    assert connection.results == []
    assert len(connection.errors) == 1
    assert connection.errors[0][1] == "invalid_format"


@pytest.mark.parametrize("action", ACTIONS)
async def test_websocket_commands_report_not_ready(tmp_path, action):
    hass = _hass(tmp_path)
    connection = FakeConnection()

    await BY_ACTION[action](hass, connection, dict(MESSAGES[action]))

    assert connection.results == []
    assert connection.errors[0][1] == "not_ready"


async def test_reveal_view_rejects_non_administrators(tmp_path):
    hass = _hass(tmp_path)
    request = FakeRequest(hass, FakeUser(admin=False), {"client": CLIENT})

    response = await EdgeWifiRevealView().post(request)

    assert response.status == 403
    assert response.headers["Cache-Control"] == "no-store"


@pytest.mark.parametrize(
    ("body", "content_type"),
    [
        (ValueError("bad json"), "application/json"),
        ({"client": CLIENT, "reveal_id": "token", "extra": True}, "application/json"),
        ({"client": CLIENT}, "application/json"),
        ({"client": "UPPER", "reveal_id": "token"}, "application/json"),
        ({"client": CLIENT, "reveal_id": "token"}, "text/plain"),
    ],
)
async def test_reveal_view_rejects_invalid_requests(tmp_path, body, content_type):
    hass = _hass(tmp_path)
    request = FakeRequest(hass, FakeUser(), body, content_type=content_type)

    response = await EdgeWifiRevealView().post(request)

    assert response.status == 400


async def test_reveal_view_delivers_once_and_forbids_replay(tmp_path):
    hass = _hass(tmp_path)
    key = _key()
    router = StubRouter()
    router.responses["add"] = {"id": CLIENT, "name": "Sensor 01", "key": key}
    manager = _manager(hass, router)
    _ready(hass, manager)
    added = await manager.async_add("user-1", "Sensor 01")
    body = {"client": CLIENT, "reveal_id": added["reveal_id"]}

    response = await EdgeWifiRevealView().post(FakeRequest(hass, FakeUser(), body))

    assert response.status == 200
    assert "no-store" in response.headers["Cache-Control"]
    assert json.loads(response.body)["key"] == key

    replay = await EdgeWifiRevealView().post(FakeRequest(hass, FakeUser(), body))
    assert replay.status == 403


async def test_reveal_view_rejects_a_cross_user_token(tmp_path):
    hass = _hass(tmp_path)
    router = StubRouter()
    router.responses["add"] = {"id": CLIENT, "name": "Sensor 01", "key": _key()}
    manager = _manager(hass, router)
    _ready(hass, manager)
    added = await manager.async_add("user-1", "Sensor 01")
    body = {"client": CLIENT, "reveal_id": added["reveal_id"]}

    response = await EdgeWifiRevealView().post(FakeRequest(hass, FakeUser("user-2"), body))

    assert response.status == 403


async def test_reveal_view_reports_not_ready(tmp_path):
    hass = _hass(tmp_path)
    request = FakeRequest(hass, FakeUser(), {"client": CLIENT, "reveal_id": "token"})

    response = await EdgeWifiRevealView().post(request)

    assert response.status == 503


async def test_diagnostics_is_an_allowlisted_projection(tmp_path):
    hass = _hass(tmp_path)
    password = secrets.token_urlsafe(18)
    client_key = _key()
    router = StubRouter(
        {
            "url": URL,
            "username": "admin",
            "password": password,
            "fingerprint": FINGERPRINT,
        }
    )
    manager = _manager(hass, router)
    manager._cached_counts = (3, 5)
    manager._last_error_code = "router_error"
    manager._migration_source = "legacy"
    _ready(hass, manager)

    data = await async_get_config_entry_diagnostics(hass, ConfigEntry())

    assert set(data) == {
        "store_version",
        "configured",
        "migration_source",
        "legacy_conflict",
        "last_error_code",
        "network_count",
        "client_count",
    }
    assert all(isinstance(value, (str, int, bool)) or value is None for value in data.values())
    rendered = json.dumps(data)
    for canary in (
        password,
        client_key,
        URL,
        "SensorNet",
        WIRE_MAC,
        "192.0.2.10",
    ):
        assert canary not in rendered


async def test_diagnostics_without_a_manager_is_still_allowlisted(tmp_path):
    hass = _hass(tmp_path)

    data = await async_get_config_entry_diagnostics(hass, ConfigEntry())

    assert data == {"store_version": 1, "configured": False, "ready": False}
    assert "key" not in json.dumps(data)
