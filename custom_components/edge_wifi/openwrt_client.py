"""Pinned HTTPS transport for the router companion."""

import asyncio
import ipaddress
import json
import re
import socket
from urllib.parse import urlsplit

import aiohttp
from aiohttp.resolver import DefaultResolver

from .const import (
    FINGERPRINT_RE,
    ID_RE,
    MAX_RESPONSE_BYTES,
    NAME_MAX_BYTES,
    NETWORK_RE,
    RPC_TIMEOUT,
)


class WifiError(Exception):
    """A public error safe to display to an administrator."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def valid_name(value: object) -> bool:
    if not isinstance(value, str) or value != value.strip():
        return False
    try:
        return 1 <= len(value.encode()) <= NAME_MAX_BYTES and all(
            ord(c) >= 32 and ord(c) != 127 for c in value
        )
    except UnicodeError:
        return False


def validate_client_id(value: object) -> str:
    if not isinstance(value, str) or not ID_RE.fullmatch(value):
        raise WifiError("unknown_client", "Invalid client identifier.")
    return value


def validate_network_id(value: object) -> str:
    if not isinstance(value, str) or not NETWORK_RE.fullmatch(value):
        raise WifiError("unknown_network", "Invalid network identifier.")
    return value


def normalize_fingerprint(value: object) -> str:
    if isinstance(value, str):
        if re.fullmatch(r"(?:[a-fA-F0-9]{2}:){31}[a-fA-F0-9]{2}", value):
            value = value.replace(":", "")
        if FINGERPRINT_RE.fullmatch(value.lower()):
            return value.lower()
    raise WifiError("invalid_fingerprint", "Enter a SHA-256 certificate fingerprint.")


def validate_ip_address(ip_str: str) -> None:
    try:
        ip = ipaddress.ip_address(ip_str)
        ip = getattr(ip, "ipv4_mapped", None) or ip
        if "%" not in ip_str and not (
            ip.is_loopback or ip.is_unspecified or ip.is_link_local or ip.is_multicast
        ):
            return
    except ValueError:
        pass
    raise WifiError("invalid_url", "The router address is invalid or restricted.")


def validate_router_url(value: object) -> str:
    error = WifiError("invalid_url", "Enter a valid HTTPS router origin.")
    if not isinstance(value, str) or not value.isascii() or not value.startswith("https://"):
        raise error
    if any(ord(c) <= 32 or ord(c) == 127 or c in "@?#%\\" for c in value):
        raise error
    try:
        parts = urlsplit(value)
        host = parts.hostname
        port = parts.port
    except ValueError:
        raise error from None
    if not host or parts.path not in ("", "/") or port == 0:
        raise error
    if not re.fullmatch(r"(?:\[[a-fA-F0-9:.]+\]|[a-zA-Z0-9.-]+)(?::[0-9]+)?", parts.netloc):
        raise error
    try:
        ipaddress.ip_address(host)
    except ValueError:
        labels = host.removesuffix(".").split(".")
        if len(host) > 254 or not all(
            re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) for label in labels
        ):
            raise error from None
        # Reject historical short, octal and hexadecimal IPv4 literal syntax.
        try:
            socket.inet_aton(host.removesuffix("."))
        except OSError:
            pass
        else:
            raise error from None
    else:
        validate_ip_address(host)
    return value.rstrip("/")


class _ValidatedResolver(aiohttp.abc.AbstractResolver):
    def __init__(self):
        self._resolver = DefaultResolver()

    async def resolve(self, host, port=0, family=socket.AF_INET):
        records = await self._resolver.resolve(host, port, family)
        for record in records:
            validate_ip_address(record["host"])
        return records

    async def close(self):
        await self._resolver.close()


def malformed():
    return WifiError("malformed_response", "The router returned an invalid response.")


class Router:
    def __init__(self, settings: dict[str, str], *, session: aiohttp.ClientSession | None = None):
        self._url = validate_router_url(settings["url"]) + "/ubus"
        self._pin = aiohttp.Fingerprint(
            bytes.fromhex(normalize_fingerprint(settings["fingerprint"]))
        )
        self._credentials = {k: settings[k] for k in ("username", "password")}
        self._session = session
        self._owned = session is None
        self._resolver = None
        self._lock = asyncio.Lock()
        self._id = 0
        self.sid = None

    async def async_close(self) -> None:
        self.sid = None
        if self._owned and self._session is not None:
            await self._session.close()
            self._session = None
        if self._resolver is not None:
            await self._resolver.close()
            self._resolver = None

    async def _rpc(self, params):
        if self._session is None:
            self._resolver = _ValidatedResolver()
            self._session = aiohttp.ClientSession(
                connector=aiohttp.TCPConnector(resolver=self._resolver),
                cookie_jar=aiohttp.DummyCookieJar(),
                trust_env=False,
            )
        self._id += 1
        request = {"jsonrpc": "2.0", "id": self._id, "method": "call", "params": params}
        try:
            async with self._session.post(
                self._url,
                json=request,
                allow_redirects=False,
                ssl=self._pin,
                timeout=aiohttp.ClientTimeout(total=RPC_TIMEOUT),
            ) as response:
                if response.status != 200:
                    raise WifiError("router_error", "The router rejected the request.")
                body = bytearray()
                async for chunk in response.content.iter_chunked(8192):
                    if len(body) + len(chunk) > MAX_RESPONSE_BYTES:
                        raise malformed()
                    body.extend(chunk)
                reply = json.loads(body)
        except aiohttp.ServerFingerprintMismatch:
            raise WifiError(
                "tls_fingerprint_mismatch", "The certificate fingerprint changed."
            ) from None
        except TimeoutError:
            raise WifiError("timeout", "The router request timed out.") from None
        except aiohttp.ClientError, OSError:
            raise WifiError("unreachable", "Could not reach the router.") from None
        except ValueError, RecursionError:
            raise malformed() from None
        if (
            not isinstance(reply, dict)
            or reply.get("jsonrpc") != "2.0"
            or type(reply.get("id")) is not int
            or reply["id"] != self._id
        ):
            raise malformed()
        if "error" in reply:
            err = reply["error"]
            if isinstance(err, dict) and type(err.get("code")) is int and err["code"] == -32002:
                raise WifiError("permission_denied", "The router denied access.")
            raise WifiError("router_error", "The router rejected the request.")
        result = reply.get("result")
        if not isinstance(result, list) or not result or type(result[0]) is not int:
            raise malformed()
        if result[0] == 6:
            raise WifiError("permission_denied", "The router denied access.")
        if result[0] != 0:
            raise WifiError("router_error", "The router operation failed.")
        if len(result) != 2 or not isinstance(result[1], dict):
            raise malformed()
        payload = result[1]
        if "error" in payload:
            if payload["error"] in ("save_failed", "save failed", "not saved"):
                raise WifiError("save_failed", "The router could not save the change.")
            for code in (
                "unknown_client",
                "unknown_network",
                "invalid_name",
                "too_many_clients",
            ):
                if payload["error"] in (code, code.replace("_", " ")):
                    raise WifiError(code, code.replace("_", " ").capitalize() + ".")
            raise WifiError("router_error", "The router operation failed.")
        return payload

    async def call(self, method: str, args: dict | None = None) -> dict:
        if method not in ("list", "add", "rename", "move", "reveal", "unpin", "remove"):
            raise WifiError("permission_denied", "Unsupported router method.")
        async with self._lock:
            for attempt in range(2):
                if self.sid is None:
                    try:
                        login = await self._rpc(["0" * 32, "session", "login", self._credentials])
                    except WifiError as exc:
                        if exc.code == "permission_denied":
                            raise WifiError(
                                "auth_failed", "Router authentication failed."
                            ) from None
                        raise
                    sid = login.get("ubus_rpc_session")
                    if not isinstance(sid, str) or not sid or len(sid) > 256:
                        raise malformed()
                    self.sid = sid
                try:
                    return await self._rpc([self.sid, "edge-wifi", method, args or {}])
                except WifiError as exc:
                    if exc.code != "permission_denied":
                        raise
                    self.sid = None
                    if attempt:
                        raise
