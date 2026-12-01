"""Unit tests for router URL validation and the pinned ubus transport."""

# ruff: noqa: E402

import asyncio
import functools
import json
import re
import socket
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

import aiohttp
import pytest

from custom_components.edge_wifi.const import (
    ID_RE,
    MAX_RESPONSE_BYTES,
    NAME_MAX_BYTES,
    NETWORK_RE,
)
from custom_components.edge_wifi.openwrt_client import (
    Router,
    WifiError,
    _ValidatedResolver,
    normalize_fingerprint,
    valid_name,
    validate_client_id,
    validate_ip_address,
    validate_network_id,
    validate_router_url,
)

ROUTER_URL = "https://router.example.invalid"
PRIVATE_LAN_URL = "https://" + ".".join(("192", "168", "1", "1"))
FINGERPRINT = "ab" * 32
PRIVATE_LAN_ADDRESS = ".".join(("192", "168", "1", "1"))


def _settings(**overrides):
    settings = {
        "url": ROUTER_URL,
        "fingerprint": FINGERPRINT,
        "username": "admin",
        "password": secrets.token_urlsafe(18),
    }
    settings.update(overrides)
    return settings


def test_router_url_accepts_https_origins():
    assert validate_router_url(ROUTER_URL) == ROUTER_URL
    assert validate_router_url(ROUTER_URL + "/") == ROUTER_URL
    assert validate_router_url("https://192.0.2.10:8443/") == "https://192.0.2.10:8443"


def test_router_url_accepts_a_private_lan_address():
    assert validate_router_url(PRIVATE_LAN_URL) == PRIVATE_LAN_URL
    validate_ip_address(PRIVATE_LAN_ADDRESS)
    validate_ip_address("192.0.2.10")
    validate_ip_address("2001:db8::1")


@pytest.mark.parametrize(
    "value",
    [
        "http://router.example.invalid",
        "https://user:password@router.example.invalid",
        "https://router.example.invalid/ubus",
        "https://router.example.invalid?a=1",
        "https://router.example.invalid#x",
        "https://router.example.invalid\\ubus",
        "https://127.0.0.1",
        "https://[::1]/",
        "https://0.0.0.0",
        "https://[::]",
        "https://169.254.169.254",
        "https://[fe80::1]",
        "https://224.0.0.1",
        "https://[::ffff:127.0.0.1]",
        "https://router.example.invalid:0",
    ],
)
def test_router_url_rejects_unsafe_origins(value):
    with pytest.raises(WifiError) as raised:
        validate_router_url(value)
    assert raised.value.code == "invalid_url"


@pytest.mark.parametrize("value", [None, 123, b"https://router.example.invalid", ""])
def test_router_url_rejects_non_strings_and_empty_values(value):
    with pytest.raises(WifiError) as raised:
        validate_router_url(value)
    assert raised.value.code == "invalid_url"


@pytest.mark.parametrize(
    "value",
    [
        "127.0.0.1",
        "::1",
        "0.0.0.0",
        "::",
        "169.254.169.254",
        "fe80::1",
        "224.0.0.1",
        "::ffff:127.0.0.1",
    ],
)
def test_validate_ip_address_rejects_restricted_addresses(value):
    with pytest.raises(WifiError) as raised:
        validate_ip_address(value)
    assert raised.value.code == "invalid_url"


@pytest.mark.parametrize(
    "address",
    [PRIVATE_LAN_ADDRESS, "192.0.2.10", "2001:db8::1", "8.8.8.8"],
)
async def test_validated_resolver_allows_lan_documentation_and_global_answers(monkeypatch, address):
    resolver = _ValidatedResolver()

    async def resolve(host, port=0, family=socket.AF_INET):
        return [{"host": address, "hostname": host, "port": port, "family": family}]

    monkeypatch.setattr(resolver._resolver, "resolve", resolve)

    records = await resolver.resolve("router.example.invalid", 443, socket.AF_INET)

    assert [record["host"] for record in records] == [address]


@pytest.mark.parametrize("address", ["127.0.0.1", "::1", "169.254.169.254", "fe80::1"])
async def test_validated_resolver_rejects_loopback_and_link_local_answers(monkeypatch, address):
    resolver = _ValidatedResolver()

    async def resolve(host, port=0, family=socket.AF_INET):
        return [{"host": address, "hostname": host, "port": port, "family": family}]

    monkeypatch.setattr(resolver._resolver, "resolve", resolve)

    with pytest.raises(WifiError) as raised:
        await resolver.resolve("router.example.invalid", 443, socket.AF_INET)
    assert raised.value.code == "invalid_url"


async def test_validated_resolver_rejects_a_mixed_answer_containing_a_blocked_address(
    monkeypatch,
):
    resolver = _ValidatedResolver()
    records = [
        {"host": "192.0.2.10", "hostname": "router.example.invalid", "port": 443},
        {"host": "127.0.0.1", "hostname": "router.example.invalid", "port": 443},
    ]

    async def resolve(host, port=0, family=socket.AF_INET):
        return list(records)

    monkeypatch.setattr(resolver._resolver, "resolve", resolve)

    with pytest.raises(WifiError) as raised:
        await resolver.resolve("router.example.invalid", 443, socket.AF_INET)
    assert raised.value.code == "invalid_url"


@pytest.mark.parametrize(("pattern", "value"), [(ID_RE, "abc\n"), (NETWORK_RE, "iot\n")])
def test_identifier_patterns_reject_a_trailing_newline_with_match_and_fullmatch(pattern, value):
    assert pattern.match(value) is None
    assert pattern.fullmatch(value) is None


def test_normalize_fingerprint_accepts_plain_and_colon_forms():
    assert normalize_fingerprint("AB" * 32) == FINGERPRINT
    pairs = [FINGERPRINT[index : index + 2] for index in range(0, 64, 2)]
    assert normalize_fingerprint(":".join(pairs).upper()) == FINGERPRINT


@pytest.mark.parametrize(
    "value",
    [
        "a" * 63,
        "a" * 65,
        "g" * 64,
        ":".join(["ab"] * 31),
        ":".join(["ab"] * 33),
        None,
        123,
    ],
)
def test_normalize_fingerprint_rejects_malformed_values(value):
    with pytest.raises(WifiError) as raised:
        normalize_fingerprint(value)
    assert raised.value.code == "invalid_fingerprint"


@pytest.mark.parametrize(
    "value",
    [
        "Sensor 01",
        "x" * NAME_MAX_BYTES,
        "\u00e9" * (NAME_MAX_BYTES // 2),
        "A" * 119 + "!",
    ],
)
def test_valid_name_accepts_bounded_printable_text(value):
    assert valid_name(value) is True


@pytest.mark.parametrize(
    "value",
    [
        "",
        "x" * (NAME_MAX_BYTES + 1),
        "\u00e9" * (NAME_MAX_BYTES // 2 + 1),
        " Sensor 01",
        "Sensor 01 ",
        "Sensor\x0101",
        "Sensor\x7f01",
        "Sensor\n01",
        None,
        123,
    ],
)
def test_valid_name_rejects_invalid_text(value):
    assert valid_name(value) is False


@pytest.mark.parametrize("value", ["cabc1234", "c0", "a" * 16])
def test_validate_client_id_accepts_lowercase_identifiers(value):
    assert validate_client_id(value) == value


@pytest.mark.parametrize("value", ["", "CABC1234", "c" * 17, "client-1", None])
def test_validate_client_id_rejects_invalid_identifiers(value):
    with pytest.raises(WifiError) as raised:
        validate_client_id(value)
    assert raised.value.code == "unknown_client"


@pytest.mark.parametrize("value", ["default", "iot", "a" * 8])
def test_validate_network_id_accepts_lowercase_identifiers(value):
    assert validate_network_id(value) == value


@pytest.mark.parametrize("value", ["", "Default", "a" * 9, "iot-1", None])
def test_validate_network_id_rejects_invalid_identifiers(value):
    with pytest.raises(WifiError) as raised:
        validate_network_id(value)
    assert raised.value.code == "unknown_network"


class _Content:
    def __init__(self, chunks) -> None:
        self.chunks = list(chunks)

    def iter_chunked(self, size):
        async def iterator():
            for chunk in self.chunks:
                yield chunk

        return iterator()


class _Response:
    def __init__(self, status=200, body=b"", chunks=None) -> None:
        self.status = status
        self.content = _Content(chunks if chunks is not None else [body])


class _PostContext:
    def __init__(self, outcome) -> None:
        self.outcome = outcome

    async def __aenter__(self):
        if isinstance(self.outcome, BaseException):
            raise self.outcome
        return self.outcome

    async def __aexit__(self, *exc_info):
        return False


class FakeSession:
    def __init__(self, responder, **options) -> None:
        self.responder = responder
        self.options = options
        self.calls = []
        self.closed = False

    def post(self, url, **kwargs):
        self.calls.append({"url": url, **kwargs})
        return _PostContext(self.responder(kwargs["json"], len(self.calls)))

    async def close(self) -> None:
        self.closed = True


def _reply(request, result, *, version="2.0", request_id=None):
    envelope = {
        "jsonrpc": version,
        "id": request["id"] if request_id is None else request_id,
        "result": result,
    }
    return _Response(body=json.dumps(envelope).encode())


def _error(request, code, message):
    envelope = {
        "jsonrpc": "2.0",
        "id": request["id"],
        "error": {"code": code, "message": message},
    }
    return _Response(body=json.dumps(envelope).encode())


def _is_login(request):
    return request["params"][1] == "session"


def _login_reply(request, session_id="session-1"):
    return _reply(request, [0, {"ubus_rpc_session": session_id}])


def _edge_payload(request, payload=None):
    return _reply(request, [0, payload if payload is not None else {"ok": True}])


async def test_call_caches_the_ubus_session_across_calls():
    def responder(request, _count):
        if _is_login(request):
            return _login_reply(request)
        return _edge_payload(request, {"clients": []})

    session = FakeSession(responder)
    router = Router(_settings(), session=session)
    await router.call("list")
    await router.call("list")

    logins = [call for call in session.calls if _is_login(call["json"])]
    assert len(logins) == 1
    assert len(session.calls) == 3
    assert router.sid == "session-1"


@pytest.mark.parametrize("failure", ["jsonrpc", "ubus"])
async def test_permission_denial_triggers_exactly_one_relogin(failure):
    edge_calls = []

    def responder(request, _count):
        if _is_login(request):
            return _login_reply(request)
        edge_calls.append(request)
        if len(edge_calls) == 1:
            if failure == "jsonrpc":
                return _error(request, -32002, "access denied")
            return _reply(request, [6, {}])
        return _edge_payload(request, {"id": "cabc1234"})

    session = FakeSession(responder)
    router = Router(_settings(), session=session)
    assert await router.call("list") == {"id": "cabc1234"}

    logins = [call for call in session.calls if _is_login(call["json"])]
    assert len(logins) == 2
    assert len(edge_calls) == 2


async def test_acl_denied_method_never_logs_in():
    session = FakeSession(lambda request, _count: pytest.fail("must not send a request"))
    router = Router(_settings(), session=session)

    with pytest.raises(WifiError) as raised:
        await router.call("pin")

    assert raised.value.code == "permission_denied"
    assert session.calls == []


async def test_timeout_is_not_retried():
    session = FakeSession(lambda request, _count: TimeoutError())
    router = Router(_settings(), session=session)

    with pytest.raises(WifiError) as raised:
        await router.call("list")

    assert raised.value.code == "timeout"
    assert len(session.calls) == 1


async def test_oversized_response_is_rejected():
    def responder(request, _count):
        if _is_login(request):
            return _login_reply(request)
        return _Response(chunks=[b"x" * (MAX_RESPONSE_BYTES + 1)])

    router = Router(_settings(), session=FakeSession(responder))
    with pytest.raises(WifiError) as raised:
        await router.call("list")
    assert raised.value.code == "malformed_response"


async def test_json_rpc_id_mismatch_is_rejected():
    def responder(request, _count):
        if _is_login(request):
            return _login_reply(request)
        return _reply(request, [0, {}], request_id=request["id"] + 1000)

    router = Router(_settings(), session=FakeSession(responder))
    with pytest.raises(WifiError) as raised:
        await router.call("list")
    assert raised.value.code == "malformed_response"


async def test_non_json_rpc_2_reply_is_rejected():
    def responder(request, _count):
        if _is_login(request):
            return _login_reply(request)
        return _reply(request, [0, {}], version="1.0")

    router = Router(_settings(), session=FakeSession(responder))
    with pytest.raises(WifiError) as raised:
        await router.call("list")
    assert raised.value.code == "malformed_response"


async def test_fingerprint_mismatch_maps_to_a_specific_error():
    mismatch = aiohttp.ServerFingerprintMismatch(
        b"a" * 32, b"b" * 32, "router.example.invalid", 443
    )
    session = FakeSession(lambda request, _count: mismatch)
    router = Router(_settings(), session=session)

    with pytest.raises(WifiError) as raised:
        await router.call("list")

    assert raised.value.code == "tls_fingerprint_mismatch"
    assert len(session.calls) == 1


async def test_router_error_detail_is_never_exposed():
    canary = "router-detail-" + secrets.token_hex(8)

    def responder(request, _count):
        if _is_login(request):
            return _login_reply(request)
        return _edge_payload(request, {"error": canary})

    router = Router(_settings(), session=FakeSession(responder))
    with pytest.raises(WifiError) as raised:
        await router.call("list")

    assert raised.value.code == "router_error"
    assert canary not in raised.value.message
    assert canary not in str(raised.value)


async def test_companion_save_failure_maps_to_save_failed():
    def responder(request, _count):
        if _is_login(request):
            return _login_reply(request)
        return _edge_payload(request, {"error": "not saved"})

    router = Router(_settings(), session=FakeSession(responder))
    with pytest.raises(WifiError) as raised:
        await router.call("add", {"name": "Sensor 01", "network": "default"})

    assert raised.value.code == "save_failed"


async def test_json_rpc_error_message_is_never_exposed():
    canary = "jsonrpc-detail-" + secrets.token_hex(8)

    def responder(request, _count):
        if _is_login(request):
            return _login_reply(request)
        return _error(request, -32603, canary)

    router = Router(_settings(), session=FakeSession(responder))
    with pytest.raises(WifiError) as raised:
        await router.call("list")

    assert raised.value.code == "router_error"
    assert canary not in raised.value.message
    assert canary not in str(raised.value)


async def test_requests_are_pinned_and_redirects_are_disabled():
    session = FakeSession(
        lambda request, _count: (
            _login_reply(request) if _is_login(request) else _edge_payload(request)
        )
    )
    router = Router(_settings(), session=session)
    await router.call("list")

    first = session.calls[0]
    assert first["url"] == ROUTER_URL + "/ubus"
    assert first["allow_redirects"] is False
    assert isinstance(first["ssl"], aiohttp.Fingerprint)
    assert first["ssl"].fingerprint == bytes.fromhex(FINGERPRINT)
    assert first["timeout"].total == 10


async def test_owned_session_and_resolver_are_closed_by_async_close(monkeypatch):
    created = {}

    def responder(request, _count):
        if _is_login(request):
            return _login_reply(request)
        return _edge_payload(request)

    def session_factory(**options):
        session = FakeSession(responder, **options)
        created["session"] = session
        return session

    monkeypatch.setattr(aiohttp, "ClientSession", session_factory)
    monkeypatch.setattr(aiohttp, "TCPConnector", lambda **options: object())

    router = Router(_settings())
    assert router._owned is True
    await router.call("list")
    session = created["session"]
    resolver = router._resolver
    assert session.closed is False
    assert router.sid == "session-1"

    await router.async_close()

    assert session.closed is True
    assert router._session is None
    assert router._resolver is None
    assert router.sid is None
    assert resolver is not None


async def test_non_200_status_is_rejected():
    session = FakeSession(lambda request, _count: _Response(status=500))
    router = Router(_settings(), session=session)

    with pytest.raises(WifiError) as raised:
        await router.call("list")

    assert raised.value.code == "router_error"


async def test_malformed_json_is_rejected():
    def responder(request, _count):
        if _is_login(request):
            return _login_reply(request)
        return _Response(body=b"{not-json")

    router = Router(_settings(), session=FakeSession(responder))
    with pytest.raises(WifiError) as raised:
        await router.call("list")
    assert raised.value.code == "malformed_response"


@pytest.mark.parametrize(
    ("result", "code"),
    [
        ([0, []], "malformed_response"),
        ([1, {}], "router_error"),
        ([0, "value"], "malformed_response"),
    ],
)
async def test_unexpected_result_shapes_are_rejected(result, code):
    def responder(request, _count):
        if _is_login(request):
            return _login_reply(request)
        return _reply(request, result)

    router = Router(_settings(), session=FakeSession(responder))
    with pytest.raises(WifiError) as raised:
        await router.call("list")
    assert raised.value.code == code


async def test_unsupported_companion_methods_are_rejected_before_any_request():
    session = FakeSession(lambda request, _count: pytest.fail("must not send a request"))
    router = Router(_settings(), session=session)

    with pytest.raises(WifiError) as raised:
        await router.call("set_ap")

    assert raised.value.code == "permission_denied"
    assert session.calls == []
