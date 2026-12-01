"""Router lifecycle, filtered views and single-use passphrase delivery."""

import asyncio
import ipaddress
import re
import secrets
from dataclasses import dataclass, field

from homeassistant.config_entries import SOURCE_IGNORE
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import device_registry as dr

from .const import (
    DEFAULT_NETWORK,
    ID_RE,
    LEGACY_DOMAIN,
    MAX_CLIENTS,
    MAX_NETWORKS,
    NETWORK_RE,
    REVEAL_MAX_PENDING,
    REVEAL_TTL_SECONDS,
    SSID_MAX_BYTES,
    STORE_VERSION,
)
from .migration import (
    DestStatus,
    async_inspect_destination_store,
    async_save_settings_verified,
    validate_settings_dict,
)
from .openwrt_client import (
    Router,
    WifiError,
    malformed,
    valid_name,
    validate_client_id,
    validate_network_id,
)


def is_legacy_writer_active(hass) -> bool:
    if (hass.data.get(LEGACY_DOMAIN) or {}).get("wifi") is not None:
        return True
    running = {"loaded", "setup_in_progress", "setup_retry", "unload_in_progress", "failed_unload"}
    return any(
        (
            entry.data.get("backend") == "native"
            or ("backend" not in entry.data and "api_key" not in entry.data)
        )
        and (entry.disabled_by is None or entry.state in running)
        for entry in hass.config_entries.async_entries(LEGACY_DOMAIN)
        if getattr(entry, "source", None) != SOURCE_IGNORE
    )


@dataclass(repr=False)
class _Reveal:
    token: str
    expiry: float
    key: str | None
    timer: asyncio.TimerHandle = field(init=False)

    def expire(self):
        self.key = None
        self.expiry = 0.0


def _key(raw):
    value = raw.get("key")
    if not isinstance(value, str) or not re.fullmatch(r"[ -~]{8,63}", value):
        raise malformed()
    return value


def _rows(raw, field_name, limit):
    rows = raw.get(field_name, [])
    if not isinstance(rows, list):
        raise malformed()
    return (row for row in rows[:limit] if isinstance(row, dict))


def _text(value, limit):
    if not isinstance(value, str) or not value.isprintable():
        return None
    try:
        return value if len(value.encode()) <= limit else None
    except UnicodeError:
        return None


def _valid_mac(value):
    return isinstance(value, str) and bool(
        re.fullmatch(
            r"(?:[a-fA-F0-9]{12}|(?:[a-fA-F0-9]{2}:){5}[a-fA-F0-9]{2}|(?:[a-fA-F0-9]{2}-){5}[a-fA-F0-9]{2})",
            value,
        )
    )


def _source(value):
    return value if value in ("legacy", "manual", "reconfigure", "existing") else "unknown"


class EdgeWifiManager:
    def __init__(self, hass):
        self.hass = hass
        self._router = None
        self._generation = 0
        self._accepting = True
        self._stopped = False
        self._active_calls = 0
        self._drain_event = asyncio.Event()
        self._drain_event.set()
        self._lifecycle = asyncio.Lock()
        self._dispatch = asyncio.Lock()
        self._reveals = {}
        self._last_error_code = None
        self._cached_counts = (0, 0)
        self._migration_source = "unknown"

    async def async_load(self) -> None:
        status, settings = await async_inspect_destination_store(self.hass)
        if status == DestStatus.CONFIGURED:
            self._router = Router(settings)
            self._migration_source = _source(settings.get("migration_source"))
        elif status not in (DestStatus.ABSENT, DestStatus.UNCONFIGURED):
            raise ConfigEntryNotReady("Could not load the Edge Wi-Fi store.")

    def _fence(self):
        self._accepting = False
        self._generation += 1
        for reveal in self._reveals.values():
            reveal.timer.cancel()
        self._reveals.clear()
        self._cached_counts = (0, 0)
        self._last_error_code = None

    async def _drain(self):
        await self._drain_event.wait()
        if self._router is not None:
            await self._router.async_close()
            self._router = None

    async def async_apply_settings(
        self, settings: dict[str, str], *, migration_source: str, probed: bool = False
    ) -> None:
        settings = validate_settings_dict(settings)
        async with self._lifecycle:
            if self._stopped:
                raise WifiError("not_ready", "The integration is unloading.")
            if not probed:
                probe = Router(settings)
                try:
                    await probe.call("list")
                finally:
                    await probe.async_close()
            if self._stopped:
                raise WifiError("not_ready", "The integration is unloading.")
            # Once disk I/O starts, finish the swap even if its caller disconnects.
            commit = self.hass.loop.create_task(self._commit(settings, migration_source))
            try:
                await asyncio.shield(commit)
            except asyncio.CancelledError:
                await commit
                raise

    async def _commit(self, settings, migration_source):
        await async_save_settings_verified(self.hass, settings, migration_source=migration_source)
        self._fence()
        await self._drain()
        if not self._stopped:
            self._router = Router(settings)
            self._migration_source = _source(migration_source)
            self._accepting = True

    async def async_stop(self) -> None:
        self._stopped = True
        self._fence()
        async with self._lifecycle:
            await self._drain()

    def _admit(self):
        if not self._accepting:
            raise WifiError("not_ready", "The integration is unavailable.")
        if self._router is None:
            raise WifiError("not_configured", "Configure a router first.")

    async def _call(self, method, args=None, *, mutation=False):
        self._admit()
        generation = self._generation
        self._active_calls += 1
        self._drain_event.clear()
        try:
            async with self._dispatch:
                if generation != self._generation:
                    raise WifiError("not_ready", "The router settings have changed.")
                if mutation and is_legacy_writer_active(self.hass):
                    raise WifiError(
                        "legacy_writer_active", "Disable the legacy Wi-Fi writer first."
                    )
                result = await self._router.call(method, args)
                if generation != self._generation:
                    raise WifiError("not_ready", "The router settings have changed.")
                self._last_error_code = None
                return result
        except WifiError as exc:
            self._last_error_code = exc.code
            raise
        finally:
            self._active_calls -= 1
            if not self._active_calls:
                self._drain_event.set()

    def _station(self, row):
        station = {}
        mac = row.get("mac") or row.get("pinned")
        if _valid_mac(mac):
            mac = dr.format_mac(mac)
            station["mac"] = mac
            device = dr.async_get(self.hass).async_get_device(
                connections={(dr.CONNECTION_NETWORK_MAC, mac)}
            )
            if device:
                station["device"] = _text(device.name_by_user or device.name, 120)
        if hostname := _text(row.get("hostname"), 253):
            station["hostname"] = hostname
        if ip := _text(row.get("ip"), 45):
            try:
                station["ip"] = str(ipaddress.ip_address(ip))
            except ValueError:
                pass
        for field_name, low, high in (("signal", -150, 0), ("connected_time", 0, 2**32 - 1)):
            value = row.get(field_name)
            if type(value) is int and low <= value <= high:
                station[field_name] = value
        station["online"] = row.get("online") is True
        return station

    async def async_view(self) -> dict:
        if self._accepting and self._router is None:
            return {
                "configured": False,
                "reachable": False,
                "ssid": None,
                "clients": [],
                "networks": [],
                "unknown": [],
                "legacy_conflict": is_legacy_writer_active(self.hass),
            }
        raw = await self._call("list")
        networks = []
        for row in _rows(raw, "networks", MAX_NETWORKS):
            nid, name, vid = row.get("id"), row.get("name"), row.get("vid")
            if (
                isinstance(nid, str)
                and NETWORK_RE.fullmatch(nid)
                and valid_name(name)
                and type(vid) is int
                and 0 <= vid <= 4094
            ):
                networks.append(
                    {"id": nid, "name": name, "vid": vid, "default": row.get("default") is True}
                )
        if "networks" not in raw:
            networks.append({"id": DEFAULT_NETWORK, "name": "IoT", "vid": 0})
        clients = []
        for row in _rows(raw, "clients", MAX_CLIENTS):
            cid, name = row.get("id"), row.get("name")
            network = row.get("network", DEFAULT_NETWORK)
            if (
                isinstance(cid, str)
                and ID_RE.fullmatch(cid)
                and valid_name(name)
                and isinstance(network, str)
                and NETWORK_RE.fullmatch(network)
            ):
                clients.append(
                    {
                        **self._station(row),
                        "id": cid,
                        "name": name,
                        "network": network,
                        "pinned": row.get("pinned") is True or _valid_mac(row.get("pinned")),
                        "network_missing": row.get("network_missing") is True,
                    }
                )
        unknown = [self._station(row) for row in _rows(raw, "unknown", MAX_CLIENTS)]
        self._cached_counts = len(networks), len(clients)
        return {
            "configured": True,
            "reachable": True,
            "ssid": _text(raw.get("ssid"), SSID_MAX_BYTES),
            "clients": clients,
            "networks": networks,
            "unknown": unknown,
            "legacy_conflict": is_legacy_writer_active(self.hass),
        }

    def _issue(self, user_id, client, key=None):
        self._admit()
        slot = (user_id, client, self._generation)
        if old := self._reveals.pop(slot, None):
            old.timer.cancel()
        if len(self._reveals) >= REVEAL_MAX_PENDING:
            self._reveals.pop(next(iter(self._reveals))).timer.cancel()
        loop = self.hass.loop
        reveal = _Reveal(secrets.token_urlsafe(24), loop.time() + REVEAL_TTL_SECONDS, key)
        reveal.timer = loop.call_later(REVEAL_TTL_SECONDS, reveal.expire)
        self._reveals[slot] = reveal
        return reveal.token

    async def async_add(self, user_id: str, name: str, network: str = DEFAULT_NETWORK) -> dict:
        if not valid_name(name):
            raise WifiError("invalid_name", "Enter a valid client name.")
        validate_network_id(network)
        result = await self._call("add", {"name": name, "network": network}, mutation=True)
        cid = validate_client_id(result.get("id"))
        cname = result.get("name", name)
        if not valid_name(cname):
            raise malformed()
        cnet = validate_network_id(result.get("network", network))
        token = self._issue(user_id, cid, _key(result))
        return {"client": cid, "id": cid, "name": cname, "network": cnet, "reveal_id": token}

    async def async_rename(self, client, name):
        if not valid_name(name):
            raise WifiError("invalid_name", "Enter a valid client name.")
        await self._call("rename", {"id": validate_client_id(client), "name": name}, mutation=True)
        return await self.async_view()

    async def async_move(self, client, network):
        await self._call(
            "move",
            {"id": validate_client_id(client), "network": validate_network_id(network)},
            mutation=True,
        )
        return await self.async_view()

    async def async_unpin(self, client):
        await self._call("unpin", {"id": validate_client_id(client)}, mutation=True)
        return await self.async_view()

    async def async_remove(self, client):
        await self._call("remove", {"id": validate_client_id(client)}, mutation=True)
        for slot in tuple(self._reveals):
            if slot[1] == client:
                self._reveals.pop(slot).timer.cancel()
        return await self.async_view()

    async def async_authorize_reveal(self, user_id: str, client: str) -> dict:
        return {"client": validate_client_id(client), "reveal_id": self._issue(user_id, client)}

    async def async_consume_reveal(self, user_id: str, client: str, reveal_id: str) -> dict:
        self._admit()
        slot = (user_id, validate_client_id(client), self._generation)
        reveal = self._reveals.get(slot)
        if (
            reveal is None
            or not isinstance(reveal_id, str)
            or len(reveal_id) != len(reveal.token)
            or not reveal_id.isascii()
            or not secrets.compare_digest(reveal.token, reveal_id)
        ):
            raise WifiError("invalid_reveal", "Invalid passphrase request.")
        del self._reveals[slot]
        reveal.timer.cancel()
        if self.hass.loop.time() >= reveal.expiry:
            raise WifiError("expired_reveal", "Passphrase request expired.")
        key = reveal.key
        if key is None:
            result = await self._call("reveal", {"id": client})
            if result.get("id") != client:
                raise malformed()
            key = _key(result)
        return {"client": client, "id": client, "key": key}

    def diagnostics_data(self) -> dict:
        return {
            "store_version": STORE_VERSION,
            "configured": self._router is not None,
            "migration_source": self._migration_source,
            "legacy_conflict": is_legacy_writer_active(self.hass),
            "last_error_code": self._last_error_code,
            "network_count": self._cached_counts[0],
            "client_count": self._cached_counts[1],
        }
