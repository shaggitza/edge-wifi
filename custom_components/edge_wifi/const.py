"""Integration and protocol constants."""

import re

DOMAIN = "edge_wifi"
LEGACY_DOMAIN = "edge_rules"
LEGACY_STORE_KEY = "edge_rules_wifi"
STORE_KEY = "edge_wifi"
STORE_VERSION = 1

PANEL_URL_PATH = "edge-wifi"
PANEL_TITLE = "Edge Wi-Fi"
PANEL_ICON = "mdi:wifi"
PANEL_ELEMENT = "edge-wifi-panel"
STATIC_URL_PATH = "/edge_wifi_static"
ASSET_VERSION = "1"

REVEAL_API_PATH = "/api/edge_wifi/reveal"
REVEAL_API_NAME = "api:edge_wifi:reveal"
REVEAL_TTL_SECONDS = 30
REVEAL_MAX_PENDING = 32

DEFAULT_NETWORK = "default"
NAME_MAX_BYTES = 120
SSID_MAX_BYTES = 32
MAX_CLIENTS = 64
MAX_NETWORKS = 16
RPC_TIMEOUT = 10
MAX_RESPONSE_BYTES = 262_144
ID_RE = re.compile(r"\A[a-z0-9]{1,16}\Z")
NETWORK_RE = re.compile(r"\A[a-z0-9]{1,8}\Z")
FINGERPRINT_RE = re.compile(r"\A[0-9a-f]{64}\Z")
USERNAME_MAX = 64
PASSWORD_MAX = 256
