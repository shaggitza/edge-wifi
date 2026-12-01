#!/usr/bin/env python3
"""Disposable live Home Assistant 2026.10.2 end-to-end test for Edge Wi-Fi.

Everything runs against a temporary configuration directory, a throw-away
Docker bridge and an in-network HTTPS mock of the OpenWrt JSON-RPC endpoint.
No project files, no production Home Assistant and no router are touched.  The
temporary directory, containers and network are removed in a ``finally`` block.
"""

from __future__ import annotations

import argparse
import asyncio
import ipaddress
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from contextlib import asynccontextmanager, suppress
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import aiohttp
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

ROOT = Path(__file__).resolve().parents[1]
INTEGRATION = ROOT / "custom_components" / "edge_wifi"
HA_IMAGE = "ghcr.io/home-assistant/home-assistant:2026.10.2"
HASSFEST_IMAGE = "ghcr.io/home-assistant/hassfest:latest"
DOMAIN = "edge_wifi"
HOSTNAME = "mock-router"
CERT_NAME = f"{HOSTNAME}"

MOCK_SERVER = r"""
import http.server
import json
import os
import secrets
import ssl
import sys
import threading
import time

CERT, KEY, STATE, SSID = sys.argv[1:5]
ALPHABET = "abcdefghijkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789"
LOCK = threading.Lock()
STATE_DATA = {
    "ready": False,
    "logins": 0,
    "requests": [],
    "last_login_username": None,
    "session": None,
    "clients": {},
    "unknown": [
        {"mac": "02:00:00:00:00:21", "hostname": "phone", "ip": "192.0.2.21",
         "signal": -67, "connected_time": 15},
    ],
}


def random_key():
    return "".join(secrets.choice(ALPHABET) for _ in range(20))


def seed():
    now = int(time.time())
    STATE_DATA["clients"] = {
        "cseed": {
            "id": "cseed", "name": "Seed Sensor", "network": "iot",
            "pinned": "02:00:00:00:00:11", "created": now, "key": random_key(),
        },
        "cmiss": {
            "id": "cmiss", "name": "Missing Network", "network": "oldnet",
            "pinned": None, "created": now, "key": random_key(),
        },
    }


def save():
    temporary = STATE + ".tmp"
    with open(temporary, "w", encoding="utf-8") as handle:
        json.dump(STATE_DATA, handle)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, STATE)


def network_ids():
    return {"iot", "guest"}


def client_view(client):
    network = client.get("network", "default")
    return {
        "id": client["id"],
        "name": client["name"],
        "network": network,
        "pinned": client.get("pinned"),
        "mac": client.get("pinned"),
        "online": client["id"] == "cseed",
        "network_missing": network not in network_ids(),
        "signal": -51 if client["id"] == "cseed" else None,
        "connected_time": 120 if client["id"] == "cseed" else None,
        "hostname": "sensor" if client["id"] == "cseed" else None,
        "ip": "192.0.2.31" if client["id"] == "cseed" else None,
        # Deliberately injected: the integration must strip this.
        "key": client["key"],
    }


def call_method(method, args):
    clients = STATE_DATA["clients"]
    if method == "list":
        return {
            "ssid": SSID,
            "networks": [
                {"id": "iot", "name": "IoT", "vid": 20, "default": True},
                {"id": "guest", "name": "Guest", "vid": 30, "default": False},
            ],
            "clients": [client_view(client) for client in clients.values()],
            "unknown": STATE_DATA["unknown"],
            # Deliberately injected: the integration must strip this.
            "url": "https://leak.invalid/",
            "key": "leaked-key",
        }
    if method == "add":
        name = args.get("name", "")
        network = args.get("network", "default")
        if network not in network_ids():
            return {"error": "unknown network"}
        if not isinstance(name, str) or not name or len(name.encode()) > 120:
            return {"error": "invalid name"}
        if len(clients) >= 64:
            return {"error": "too many clients"}
        identifier = None
        for _ in range(20):
            candidate = "c" + "".join(secrets.choice(ALPHABET).lower() for _ in range(7))
            if candidate not in clients:
                identifier = candidate
                break
        if identifier is None:
            return {"error": "not saved"}
        clients[identifier] = {
            "id": identifier, "name": name, "network": network,
            "pinned": None, "created": int(time.time()), "key": random_key(),
        }
        return {
            "id": identifier, "name": name, "network": network,
            "key": clients[identifier]["key"],
        }
    if method in ("rename", "move", "unpin", "remove", "reveal"):
        identifier = args.get("id", "")
        client = clients.get(identifier)
        if client is None:
            return {"error": "unknown client"}
        if method == "reveal":
            return {"id": identifier, "key": client["key"]}
        if method == "rename":
            client["name"] = args.get("name", "")
        elif method == "move":
            client["network"] = args.get("network", "default")
        elif method == "unpin":
            client["pinned"] = None
        else:
            del clients[identifier]
            return {"id": identifier}
        return {"id": identifier, "network": client.get("network", "default")}
    return {"error": "unsupported method"}


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_args):
        pass

    def do_POST(self):
        if self.path != "/ubus":
            self.send_error(404)
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            request = json.loads(self.rfile.read(length))
        except (ValueError, TypeError):
            self.send_error(400)
            return
        response = self.handle_request(request)
        body = json.dumps(response).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def handle_request(self, request):
        with LOCK:
            request_id = request.get("id")
            params = request.get("params")
            if not isinstance(params, list) or len(params) < 3:
                return {"jsonrpc": "2.0", "id": request_id,
                        "error": {"code": -32600, "message": "Invalid Request"}}
            if params[1:3] == ["session", "login"]:
                credentials = params[3] if len(params) > 3 else {}
                username = credentials.get("username")
                STATE_DATA["logins"] += 1
                STATE_DATA["last_login_username"] = username
                STATE_DATA["session"] = secrets.token_hex(16)
                save()
                return {"jsonrpc": "2.0", "id": request_id,
                        "result": [0, {"ubus_rpc_session": STATE_DATA["session"]}]}
            if params[0] != STATE_DATA["session"] or len(params) < 4:
                return {"jsonrpc": "2.0", "id": request_id, "result": [6]}
            method = params[2]
            args = params[3] if isinstance(params[3], dict) else {}
            STATE_DATA["requests"].append(method)
            result = call_method(method, args)
            save()
            return {"jsonrpc": "2.0", "id": request_id, "result": [0, result]}


def main():
    seed()
    server = http.server.ThreadingHTTPServer(("0.0.0.0", 8443), Handler)
    server.daemon_threads = True
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(CERT, KEY)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    # Publish readiness only after the TLS listener exists: the constructor
    # binds and listens, so a reader of the marker connects without racing the
    # bind, and "ready" now means "accepting connections".
    with LOCK:
        STATE_DATA["ready"] = True
        save()
    server.serve_forever()


main()
"""


def docker(*args: str, timeout: int = 120, check: bool = True) -> subprocess.CompletedProcess:
    completed = subprocess.run(
        ["docker", *args], check=False, capture_output=True, text=True, timeout=timeout
    )
    if check and completed.returncode != 0:
        raise RuntimeError(f"docker {' '.join(args[:3])} failed: {completed.stderr.strip()}")
    return completed


def random_name(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:12]}"


def free_room(path: Path, mode: int = 0o700) -> Path:
    path.mkdir(mode=mode, parents=False, exist_ok=False)
    path.chmod(mode)
    return path


def write_certificates(directory: Path) -> tuple[Path, Path, str]:
    directory.mkdir(parents=True, exist_ok=True)
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = x509.Name(
        [
            x509.NameAttribute(NameOID.COMMON_NAME, CERT_NAME),
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Edge Wi-Fi Lab"),
        ]
    )
    now = datetime.now(UTC)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(hours=1))
        .not_valid_after(now + timedelta(days=2))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(CERT_NAME)]), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    cert_path = directory / "cert.pem"
    key_path = directory / "key.pem"
    cert_path.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    key_path.chmod(0o600)
    return cert_path, key_path, certificate.fingerprint(hashes.SHA256()).hex()


class Lab:
    def __init__(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="edge-wifi-e2e-"))
        self.root.chmod(0o700)
        self.uid = f"{os.getuid()}:{os.getgid()}"
        self.network = random_name("edge-wifi-net")
        self.containers: list[str] = []
        self.ha_names: dict[str, str] = {}
        self.mock_name = random_name("edge-wifi-mock")
        self.mock_state = self.root / "mock" / "state.json"
        self.cert_path = self.root / "certs" / "cert.pem"
        self.key_path = self.root / "certs" / "key.pem"
        self.fingerprint = ""
        self.ssid = "Edge Lab Wi-Fi"
        self.router_user = f"router-{secrets.token_hex(6)}"
        self.router_password = secrets.token_urlsafe(24)
        self.rotated_user = f"router-{secrets.token_hex(6)}"
        self.rotated_password = secrets.token_urlsafe(24)
        self.owner_user = f"owner-{secrets.token_hex(6)}"
        self.owner_password = secrets.token_urlsafe(24)
        self.ordinary_user = f"member-{secrets.token_hex(6)}"
        self.ordinary_password = secrets.token_urlsafe(24)
        self.admin_user = f"admin-{secrets.token_hex(6)}"
        self.admin_password = secrets.token_urlsafe(24)
        self.observed_keys: set[str] = set()

    def initialize(self) -> None:
        docker("network", "create", self.network)
        cert_path, key_path, fingerprint = write_certificates(self.root / "certs")
        self.cert_path, self.key_path, self.fingerprint = cert_path, key_path, fingerprint
        mock_dir = self.root / "mock"
        mock_dir.mkdir(parents=True, exist_ok=True)
        (mock_dir / "server.py").write_text(MOCK_SERVER)
        self.start_mock()

    def start_mock(self) -> None:
        mount = f"type=bind,source={self.root},target=/lab"
        self.containers.append(self.mock_name)
        docker(
            "run",
            "-d",
            "--name",
            self.mock_name,
            "--network",
            self.network,
            "--network-alias",
            HOSTNAME,
            "--hostname",
            HOSTNAME,
            "--user",
            self.uid,
            "--security-opt",
            "no-new-privileges:true",
            "--cap-drop",
            "ALL",
            "--mount",
            mount,
            "--entrypoint",
            "python3",
            HA_IMAGE,
            "/lab/mock/server.py",
            "/lab/certs/cert.pem",
            "/lab/certs/key.pem",
            "/lab/mock/state.json",
            self.ssid,
        )
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            if self.mock_state.exists():
                with suppress(ValueError, OSError):
                    data = json.loads(self.mock_state.read_text())
                    if data.get("ready") is True:
                        inspection = json.loads(docker("inspect", self.mock_name).stdout)[0]
                        address = inspection["NetworkSettings"]["Networks"][self.network][
                            "IPAddress"
                        ]
                        assert ipaddress.ip_address(address).is_private, address
                        return
            time.sleep(0.2)
        logs = docker("logs", self.mock_name, check=False)
        raise RuntimeError(
            "the mock OpenWrt endpoint did not become ready:\n" + logs.stdout + logs.stderr
        )

    def start_ha(self, role: str) -> str:
        config = free_room(self.root / role)
        (config / "custom_components").mkdir()
        (config / "configuration.yaml").write_text(
            "homeassistant:\n"
            "  name: Edge Wi-Fi Disposable Lab\n"
            "  country: US\n"
            "  time_zone: UTC\n"
            "frontend:\n"
            "logger:\n"
            "  default: warning\n"
            "  logs:\n"
            "    homeassistant.components.websocket_api.http.connection: debug\n"
        )
        name = random_name(f"edge-wifi-{role}")
        self.ha_names[role] = name
        self.containers.append(name)
        docker(
            "run",
            "-d",
            "--name",
            name,
            "--network",
            self.network,
            "--user",
            self.uid,
            "--security-opt",
            "no-new-privileges:true",
            "--cap-drop",
            "ALL",
            "--publish",
            "127.0.0.1::8123",
            "--env",
            "HOME=/config",
            "--env",
            "PYTHONDONTWRITEBYTECODE=1",
            "--mount",
            f"type=bind,source={config},target=/config",
            "--mount",
            (f"type=bind,source={INTEGRATION},target=/config/custom_components/edge_wifi,readonly"),
            "--entrypoint",
            "python3",
            HA_IMAGE,
            "-m",
            "homeassistant",
            "--config",
            "/config",
        )
        return self.bound_base(name)

    def bound_base(self, name: str) -> str:
        bound = docker("port", name, "8123/tcp").stdout.strip()
        address, port = bound.rsplit(":", 1)
        if address != "127.0.0.1" or not port.isdecimal():
            raise RuntimeError(f"unexpected HA port binding: {bound!r}")
        return f"http://127.0.0.1:{port}"

    def mock_data(self) -> dict[str, Any]:
        return json.loads(self.mock_state.read_text())

    def logs(self, name: str) -> str:
        completed = docker("logs", name, check=False)
        return completed.stdout + completed.stderr

    def cleanup(self) -> None:
        # Each step is independent: a failing Docker call must never keep the
        # temporary directory (which holds router credentials) on disk.
        for name in reversed(dict.fromkeys(self.containers)):
            try:
                docker("rm", "-f", name, check=False)
            except OSError, RuntimeError, subprocess.SubprocessError:
                pass
        try:
            docker("network", "rm", self.network, check=False)
        except OSError, RuntimeError, subprocess.SubprocessError:
            pass
        try:
            shutil.rmtree(self.root)
        except FileNotFoundError:
            pass
        except OSError as err:
            shutil.rmtree(self.root, ignore_errors=True)
            print(f"WARNING: leftover lab directory {self.root}: {err}", file=sys.stderr)


class HomeAssistant:
    def __init__(self, base: str, session: aiohttp.ClientSession) -> None:
        self.base = base
        self.oauth_client_id = base + "/"
        self.session = session
        self.token: str | None = None
        self.refresh_token: str | None = None

    @property
    def client_id(self) -> str:
        return self.oauth_client_id

    async def raw(self, method: str, path: str, **kwargs: Any):
        token = kwargs.pop("token", self.token)
        headers = kwargs.pop("headers", {})
        if token:
            headers["Authorization"] = f"Bearer {token}"
        async with self.session.request(
            method, self.base + path, headers=headers, allow_redirects=False, **kwargs
        ) as response:
            text = await response.text()
            try:
                body = json.loads(text) if text else None
            except ValueError:
                body = None
            return response.status, body, text, dict(response.headers)

    async def ok(self, method: str, path: str, **kwargs: Any):
        status, body, _text, _headers = await self.raw(method, path, **kwargs)
        if status >= 300:
            raise AssertionError(f"HA {method} {path} returned HTTP {status}")
        return body

    async def ready(self) -> None:
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            try:
                status, _body, _text, _headers = await self.raw("GET", "/onboarding.html", token="")
                if status == 200:
                    return
            except aiohttp.ClientError, TimeoutError:
                pass
            await asyncio.sleep(0.5)
        raise RuntimeError("HA HTTP endpoint did not become ready")

    async def running(self) -> None:
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            try:
                config = await self.ok("GET", "/api/config")
                if config["version"] == "2026.10.2" and config["state"] == "RUNNING":
                    return
            except AssertionError, aiohttp.ClientError, TimeoutError:
                pass
            await asyncio.sleep(0.5)
        raise RuntimeError("HA did not reach the RUNNING state")

    async def onboard(self, lab: Lab) -> None:
        await self.ready()
        client_id = self.client_id
        steps = await self.ok("GET", "/api/onboarding")
        owner = await self.ok(
            "POST",
            "/api/onboarding/users",
            json={
                "name": "Edge Wi-Fi Lab Owner",
                "username": lab.owner_user,
                "password": lab.owner_password,
                "client_id": client_id,
                "language": "en",
            },
        )
        tokens = await self.ok(
            "POST",
            "/auth/token",
            data={
                "grant_type": "authorization_code",
                "code": owner["auth_code"],
                "client_id": client_id,
            },
        )
        self.token = tokens["access_token"]
        self.refresh_token = tokens["refresh_token"]
        for step in steps:
            name = step["step"]
            if step["done"] or name == "user":
                continue
            data = (
                {"client_id": client_id, "redirect_uri": client_id} if name == "integration" else {}
            )
            await self.ok("POST", f"/api/onboarding/{name}", json=data)
        await self.running()

    async def refresh(self) -> None:
        tokens = await self.ok(
            "POST",
            "/auth/token",
            token="",
            data={
                "grant_type": "refresh_token",
                "refresh_token": self.refresh_token,
                "client_id": self.client_id,
            },
        )
        self.token = tokens["access_token"]
        self.refresh_token = tokens.get("refresh_token", self.refresh_token)

    async def entries(self) -> list[dict[str, Any]]:
        return await self.ok("GET", f"/api/config/config_entries/entry?domain={DOMAIN}")


@asynccontextmanager
async def websocket(base: str, session: aiohttp.ClientSession, token: str):
    async with session.ws_connect(base + "/api/websocket") as connection:
        assert (await connection.receive_json(timeout=10))["type"] == "auth_required"
        await connection.send_json({"type": "auth", "access_token": token})
        message = await connection.receive_json(timeout=10)
        if message["type"] != "auth_ok":
            raise AssertionError(f"websocket login failed: {message}")
        sequence = 0

        async def call(kind: str, *, error: str | None = None, **fields: Any):
            nonlocal sequence
            sequence += 1
            await connection.send_json({"id": sequence, "type": kind, **fields})
            while True:
                reply = await connection.receive_json(timeout=120)
                if reply.get("id") == sequence:
                    break
            assert reply["type"] == "result", (kind, reply)
            if error is not None:
                assert reply["success"] is False, (kind, reply)
                assert reply["error"]["code"] == error, (kind, reply)
                return None
            assert reply["success"] is True, (kind, reply)
            return reply["result"]

        yield call


async def invalid_login(base: str, session: aiohttp.ClientSession) -> None:
    async with session.ws_connect(base + "/api/websocket") as connection:
        assert (await connection.receive_json(timeout=10))["type"] == "auth_required"
        await connection.send_json({"type": "auth", "access_token": "expired-token"})
        message = await connection.receive_json(timeout=10)
        assert message["type"] == "auth_invalid", message


async def login_password(
    base: str, session: aiohttp.ClientSession, username: str, password: str
) -> str:
    client_id = base + "/"
    async with session.post(
        base + "/auth/login_flow",
        json={
            "client_id": client_id,
            "handler": ["homeassistant", None],
            "redirect_uri": client_id,
        },
    ) as response:
        assert response.status == 200, await response.text()
        flow = await response.json()
    async with session.post(
        base + f"/auth/login_flow/{flow['flow_id']}",
        json={"client_id": client_id, "username": username, "password": password},
    ) as response:
        assert response.status == 200, await response.text()
        step = await response.json()
    assert step["type"] == "create_entry", step
    async with session.post(
        base + "/auth/token",
        data={
            "grant_type": "authorization_code",
            "code": step["result"],
            "client_id": client_id,
        },
    ) as response:
        assert response.status == 200, await response.text()
        return (await response.json())["access_token"]


async def wait_entry(
    ha: HomeAssistant, entry_id: str, state: str = "loaded", present: bool = True
) -> dict[str, Any] | None:
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        entries = await ha.entries()
        match = next((row for row in entries if row["entry_id"] == entry_id), None)
        if not present and match is None:
            return None
        if match is not None and match.get("state") == state:
            return match
        await asyncio.sleep(0.5)
    raise AssertionError(f"config entry {entry_id} did not reach {state!r}")


async def create_ha_user(
    ha: HomeAssistant, name: str, username: str, password: str, group: str
) -> str:
    async with websocket(ha.base, ha.session, ha.token) as call:
        created = await call("config/auth/create", name=name, group_ids=[group])
        user_id = created["user"]["id"]
        await call(
            "config/auth_provider/homeassistant/create",
            user_id=user_id,
            username=username,
            password=password,
        )
    return user_id


def find_panel(panels: dict[str, Any]) -> dict[str, Any] | None:
    return panels.get("edge-wifi") or panels.get("/edge-wifi")


async def panel_checks(ha: HomeAssistant) -> None:
    async with websocket(ha.base, ha.session, ha.token) as call:
        panels = await call("get_panels")
    panel = find_panel(panels)
    assert panel is not None, "the Edge Wi-Fi panel is not registered"
    assert panel["require_admin"] is True
    assert panel["component_name"] == "custom"
    custom = panel["config"].get("_panel_custom", {})
    assert custom.get("module_url", "").endswith("/edge-wifi-panel.js?v=1")
    for path, marker in (
        ("/edge_wifi_static/edge-wifi-panel.js?v=1", b"customElements.define"),
        ("/edge_wifi_static/qr.js?v=1", b"qrMatrix"),
    ):
        status, _body, text, headers = await ha.raw("GET", path)
        assert status == 200, f"{path} returned {status}"
        assert marker.decode() in text
        assert "javascript" in headers.get("Content-Type", "")


async def config_flow_checks(lab: Lab, ha: HomeAssistant) -> str:
    flow = await ha.ok("POST", "/api/config/config_entries/flow", json={"handler": DOMAIN})
    assert flow["type"] == "form" and flow["step_id"] == "manual", flow
    flow_id = flow["flow_id"]
    before = lab.mock_data()["logins"]
    bad = await ha.ok(
        "POST",
        f"/api/config/config_entries/flow/{flow_id}",
        json={
            "url": f"https://{HOSTNAME}:8443",
            "username": lab.router_user,
            "password": lab.router_password,
            "fingerprint": "0" * 64,
        },
    )
    assert bad["type"] == "form", bad
    assert bad["errors"]["base"] == "tls_fingerprint_mismatch", bad
    assert lab.mock_data()["logins"] == before, "a bad pin reached the router login"
    created = await ha.ok(
        "POST",
        f"/api/config/config_entries/flow/{flow_id}",
        json={
            "url": f"https://{HOSTNAME}:8443",
            "username": lab.router_user,
            "password": lab.router_password,
            "fingerprint": lab.fingerprint,
        },
    )
    assert created["type"] == "create_entry", created
    entry_id = created["result"]["entry_id"]
    await wait_entry(ha, entry_id)
    return entry_id


def assert_list_reply_has_no_router_credentials(lab: Lab, view: Any) -> None:
    """A serialized list reply must never carry a router login."""
    serialized = json.dumps(view)
    for password in (lab.router_password, lab.rotated_password):
        assert password not in serialized, "a router password reached an edge_wifi/list reply"


async def ws_command_checks(lab: Lab, ha: HomeAssistant) -> str:
    async with websocket(ha.base, ha.session, ha.token) as call:
        view = await call("edge_wifi/list")
        assert_list_reply_has_no_router_credentials(lab, view)
        assert view["configured"] is True
        assert "url" not in view
        assert all("key" not in client for client in view["clients"])
        added = await call("edge_wifi/add", name="Sensor 01", network="iot")
        assert "key" not in added
        assert added.get("reveal_id")
        client = added["client"]
        status, body, _text, headers = await ha.raw(
            "POST",
            "/api/edge_wifi/reveal",
            json={"client": client, "reveal_id": added["reveal_id"]},
        )
        assert status == 200, body
        assert isinstance(body.get("key"), str) and body["key"]
        assert "no-store" in headers.get("Cache-Control", "")
        lab.observed_keys.add(body["key"])
        replay, replay_body, _text, _headers = await ha.raw(
            "POST",
            "/api/edge_wifi/reveal",
            json={"client": client, "reveal_id": added["reveal_id"]},
        )
        assert replay == 403, replay_body

        renamed = await call("edge_wifi/rename", client=client, name="Sensor Renamed")
        assert any(
            row["id"] == client and row["name"] == "Sensor Renamed" for row in renamed["clients"]
        )
        moved = await call("edge_wifi/move", client=client, network="guest")
        assert any(row["id"] == client and row["network"] == "guest" for row in moved["clients"])
        reveal = await call("edge_wifi/reveal", client=client)
        assert "key" not in reveal
        status, body, _text, headers = await ha.raw(
            "POST",
            "/api/edge_wifi/reveal",
            json={"client": client, "reveal_id": reveal["reveal_id"]},
        )
        assert status == 200 and body["client"] == client and body["key"]
        assert "no-store" in headers.get("Cache-Control", "")
        lab.observed_keys.add(body["key"])
        unpinned = await call("edge_wifi/unpin", client=client)
        assert any(row["id"] == client and row["pinned"] is False for row in unpinned["clients"])
        removed = await call("edge_wifi/remove", client=client)
        assert all(row["id"] != client for row in removed["clients"])
        assert client not in lab.mock_data()["clients"]
    return client


async def admin_reveal_denials(lab: Lab, ha: HomeAssistant, admin_token: str) -> None:
    async with websocket(ha.base, ha.session, ha.token) as call:
        token = await call("edge_wifi/reveal", client="cseed")
    status, body, _text, _headers = await ha.raw(
        "POST",
        "/api/edge_wifi/reveal",
        token=admin_token,
        json={"client": "cseed", "reveal_id": token["reveal_id"]},
    )
    assert status == 403, body
    async with websocket(ha.base, ha.session, ha.token) as call:
        token = await call("edge_wifi/reveal", client="cseed")
    status, body, _text, _headers = await ha.raw(
        "POST",
        "/api/edge_wifi/reveal",
        json={"client": "wrong", "reveal_id": token["reveal_id"]},
    )
    assert status == 403, body
    status, body, _text, _headers = await ha.raw(
        "POST",
        "/api/edge_wifi/reveal",
        json={"client": "cseed", "reveal_id": token["reveal_id"]},
    )
    assert status == 200 and body["key"]
    lab.observed_keys.add(body["key"])


async def non_admin_checks(ha: HomeAssistant, ordinary_token: str) -> None:
    cases = [
        ("edge_wifi/list", {}),
        ("edge_wifi/add", {"name": "Blocked", "network": "iot"}),
        ("edge_wifi/rename", {"client": "cseed", "name": "Blocked"}),
        ("edge_wifi/move", {"client": "cseed", "network": "guest"}),
        ("edge_wifi/reveal", {"client": "cseed"}),
        ("edge_wifi/unpin", {"client": "cseed"}),
        ("edge_wifi/remove", {"client": "cseed"}),
    ]
    async with websocket(ha.base, ha.session, ordinary_token) as call:
        for kind, fields in cases:
            await call(kind, error="unauthorized", **fields)
    status, _body, _text, _headers = await ha.raw(
        "POST",
        "/api/edge_wifi/reveal",
        token=ordinary_token,
        json={"client": "cseed", "reveal_id": "any-token"},
    )
    assert status == 403


async def reconfigure_checks(lab: Lab, ha: HomeAssistant, entry_id: str) -> None:
    async with websocket(ha.base, ha.session, ha.token) as call:
        live_token = await call("edge_wifi/reveal", client="cseed")
    flow = await ha.ok(
        "POST",
        "/api/config/config_entries/flow",
        json={"handler": DOMAIN, "entry_id": entry_id},
    )
    assert flow["type"] == "form" and flow["step_id"] == "reconfigure", flow
    flow_id = flow["flow_id"]
    before = lab.mock_data()["logins"]
    bad = await ha.ok(
        "POST",
        f"/api/config/config_entries/flow/{flow_id}",
        json={
            "url": f"https://{HOSTNAME}:8443",
            "username": lab.rotated_user,
            "password": lab.rotated_password,
            "fingerprint": "f" * 64,
        },
    )
    assert bad["type"] == "form", bad
    assert bad["errors"]["base"] == "tls_fingerprint_mismatch", bad
    assert lab.mock_data()["logins"] == before, "a bad reconfigure pin reached the router login"
    await wait_entry(ha, entry_id)
    status, body, _text, _headers = await ha.raw(
        "POST",
        "/api/edge_wifi/reveal",
        json={"client": "cseed", "reveal_id": live_token["reveal_id"]},
    )
    assert status == 200, "a failed reconfigure discarded a working router"
    lab.observed_keys.add(body["key"])
    async with websocket(ha.base, ha.session, ha.token) as call:
        pending = await call("edge_wifi/reveal", client="cseed")
    rotated = await ha.ok(
        "POST",
        f"/api/config/config_entries/flow/{flow_id}",
        json={
            "url": f"https://{HOSTNAME}:8443",
            "username": lab.rotated_user,
            "password": lab.rotated_password,
            "fingerprint": lab.fingerprint,
        },
    )
    assert rotated["type"] == "abort", rotated
    assert rotated["reason"] == "reconfigure_successful", rotated
    await wait_entry(ha, entry_id)
    status, _body, _text, _headers = await ha.raw(
        "POST",
        "/api/edge_wifi/reveal",
        json={"client": "cseed", "reveal_id": pending["reveal_id"]},
    )
    assert status == 403, "reconfigure did not invalidate a pending reveal"
    async with websocket(ha.base, ha.session, ha.token) as call:
        view = await call("edge_wifi/list")
    assert_list_reply_has_no_router_credentials(lab, view)
    assert view["configured"] is True
    assert lab.mock_data()["last_login_username"] == lab.rotated_user


async def lifecycle_checks(lab: Lab, ha: HomeAssistant, entry_id: str, config: Path) -> None:
    reloaded = await ha.ok("POST", f"/api/config/config_entries/entry/{entry_id}/reload")
    assert reloaded.get("require_restart") is False, reloaded
    await wait_entry(ha, entry_id)
    async with websocket(ha.base, ha.session, ha.token) as call:
        view = await call("edge_wifi/list")
    assert_list_reply_has_no_router_credentials(lab, view)
    assert view["configured"] is True
    async with websocket(ha.base, ha.session, ha.token) as call:
        await call("config_entries/disable", entry_id=entry_id, disabled_by="user")
    await wait_entry(ha, entry_id, state="not_loaded")
    async with websocket(ha.base, ha.session, ha.token) as call:
        panels = await call("get_panels")
        assert find_panel(panels) is None, "the panel survived disabling the entry"
        await call("edge_wifi/list", error="not_ready")
    async with websocket(ha.base, ha.session, ha.token) as call:
        await call("config_entries/disable", entry_id=entry_id, disabled_by=None)
    await wait_entry(ha, entry_id)
    async with websocket(ha.base, ha.session, ha.token) as call:
        panels = await call("get_panels")
        assert find_panel(panels) is not None
    await ha.ok("DELETE", f"/api/config/config_entries/entry/{entry_id}")
    await wait_entry(ha, entry_id, present=False)
    async with websocket(ha.base, ha.session, ha.token) as call:
        panels = await call("get_panels")
        assert find_panel(panels) is None
    assert not (config / ".storage" / "edge_wifi").exists(), "the private store survived removal"


async def legacy_checks(lab: Lab, ha: HomeAssistant, config: Path) -> None:
    storage = config / ".storage"
    storage.mkdir(parents=True, exist_ok=True)
    legacy = storage / "edge_rules_wifi"
    envelope = {
        "version": 1,
        "minor_version": 1,
        "key": "edge_rules_wifi",
        "data": {
            "url": f"https://{HOSTNAME}:8443",
            "username": lab.router_user,
            "password": lab.router_password,
            "fingerprint": lab.fingerprint,
        },
    }
    legacy.write_text(json.dumps(envelope))
    legacy_bytes = legacy.read_bytes()
    await ha.onboard(lab)
    flow = await ha.ok("POST", "/api/config/config_entries/flow", json={"handler": DOMAIN})
    assert flow["type"] == "menu" and flow["step_id"] == "user", flow
    adopted_form = await ha.ok(
        "POST",
        f"/api/config/config_entries/flow/{flow['flow_id']}",
        json={"next_step_id": "adopt"},
    )
    assert adopted_form["type"] == "form" and adopted_form["step_id"] == "adopt", adopted_form
    created = await ha.ok("POST", f"/api/config/config_entries/flow/{flow['flow_id']}", json={})
    assert created["type"] == "create_entry", created
    entry_id = created["result"]["entry_id"]
    await wait_entry(ha, entry_id)
    destination_path = storage / "edge_wifi"
    destination = json.loads(destination_path.read_text())
    assert destination["data"]["migration_source"] == "legacy", destination
    assert destination["data"]["url"] == envelope["data"]["url"]
    store_mode = destination_path.stat().st_mode & 0o777
    assert (store_mode & 0o077) == 0, f"the private store is not private: {store_mode:04o}"
    assert store_mode == 0o600, f"the private store must be 0600, not {store_mode:04o}"
    assert legacy.read_bytes() == legacy_bytes, "the legacy store was modified"
    async with websocket(ha.base, ha.session, ha.token) as call:
        view = await call("edge_wifi/list")
    assert_list_reply_has_no_router_credentials(lab, view)
    assert view["configured"] is True
    container = lab.ha_names["legacy"]
    docker("restart", container)
    ha.base = lab.bound_base(container)
    await ha.ready()
    await ha.refresh()
    await ha.running()
    async with websocket(ha.base, ha.session, ha.token) as call:
        view = await call("edge_wifi/list")
    assert_list_reply_has_no_router_credentials(lab, view)
    assert view["configured"] is True
    assert (storage / "edge_wifi").exists(), "migration did not survive a restart"
    assert legacy.read_bytes() == legacy_bytes, "the legacy store changed after restart"


def check_logs(lab: Lab, ha_names: list[str], secrets_to_hide: set[str]) -> None:
    combined = ""
    denials = 0
    denial = re.compile(r"Error handling message: Unauthorized \(unauthorized\)")
    for name in ha_names:
        logs = lab.logs(name)
        combined += logs
        assert "edge_wifi/list" in logs, (
            f"the WebSocket debug canary did not fire in container {name}"
        )
        for line in logs.splitlines():
            # Home Assistant's write-protected WebSocket layer logs an ERROR
            # for each denied command.  Those expected denials (exactly the
            # seven commands exercised above) are the only permitted ERROR
            # lines; every other ERROR, CRITICAL or traceback is a failure.
            if denial.search(line):
                denials += 1
                continue
            assert not re.search(r"\b(?:ERROR|CRITICAL)\b", line), line
            assert "Traceback (most recent call last)" not in line, line
    assert denials == 7, f"expected exactly 7 authorization denials, saw {denials}"
    for secret in secrets_to_hide:
        assert secret and secret not in combined, "a secret reached the Home Assistant logs"


def run_hassfest(lab: Lab) -> None:
    name = random_name("edge-wifi-hassfest")
    # Tracked like every other container, so a timeout or a crash still gets
    # it removed by Lab.cleanup(); a successful run removes itself with --rm.
    lab.containers.append(name)
    completed = subprocess.run(
        [
            "docker",
            "run",
            "--rm",
            "--name",
            name,
            "--network",
            "none",
            "-v",
            f"{ROOT}:/github/workspace:ro",
            HASSFEST_IMAGE,
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=900,
    )
    output = completed.stdout + completed.stderr
    assert completed.returncode == 0, output[-4000:]
    assert "Invalid integrations: 0" in output, output[-4000:]
    assert "Integrations: 1" in output, output[-4000:]
    manifest = ROOT / "custom_components" / DOMAIN / "manifest.json"
    assert json.loads(manifest.read_text())["domain"] == DOMAIN


async def run(lab: Lab, session: aiohttp.ClientSession) -> None:
    ha = HomeAssistant(lab.start_ha("primary"), session)
    await ha.onboard(lab)
    assert ha.token and ha.refresh_token
    await create_ha_user(
        ha, "Household Member", lab.ordinary_user, lab.ordinary_password, "system-users"
    )
    ordinary_token = await login_password(
        ha.base, session, lab.ordinary_user, lab.ordinary_password
    )
    await create_ha_user(
        ha, "Second Administrator", lab.admin_user, lab.admin_password, "system-admin"
    )
    admin_token = await login_password(ha.base, session, lab.admin_user, lab.admin_password)
    print("PASS onboarding, owner, ordinary user and second administrator", flush=True)

    entry_id = await config_flow_checks(lab, ha)
    print("PASS config flow rejects a bad pin and accepts a pinned router", flush=True)

    await panel_checks(ha)
    print("PASS administrator panel and static assets", flush=True)

    await ws_command_checks(lab, ha)
    print("PASS all seven WebSocket commands and the HTTP reveal boundary", flush=True)

    await admin_reveal_denials(lab, ha, admin_token)
    print("PASS reveal replay, wrong-user and wrong-client denial", flush=True)

    await non_admin_checks(ha, ordinary_token)
    print("PASS ordinary user is denied every command and the reveal view", flush=True)

    await invalid_login(ha.base, session)
    await ha.refresh()
    async with websocket(ha.base, ha.session, ha.token) as call:
        assert (await call("edge_wifi/list"))["configured"] is True
    print("PASS expired session and single re-login", flush=True)

    await reconfigure_checks(lab, ha, entry_id)
    print("PASS reconfigure preserves the router on failure and invalidates reveals", flush=True)

    primary_config = lab.root / "primary"
    await lifecycle_checks(lab, ha, entry_id, primary_config)
    print("PASS reload, disable, re-enable and removal", flush=True)

    legacy = HomeAssistant(lab.start_ha("legacy"), session)
    await legacy_checks(lab, legacy, lab.root / "legacy")
    print("PASS read-only legacy adoption survives a restart", flush=True)

    secrets_to_hide = {
        lab.router_password,
        lab.rotated_password,
        *lab.observed_keys,
    }
    check_logs(lab, [lab.ha_names["primary"], lab.ha_names["legacy"]], secrets_to_hide)
    print("PASS HA logs are clean and contain no router or Wi-Fi secrets", flush=True)

    run_hassfest(lab)
    print("PASS hassfest validation", flush=True)


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    lab = Lab()
    try:
        lab.initialize()
        timeout = aiohttp.ClientTimeout(total=300)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            await run(lab, session)
        print("ALL EDGE WI-FI LIVE DOCKER E2E CHECKS PASSED", flush=True)
        return 0
    finally:
        lab.cleanup()


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
