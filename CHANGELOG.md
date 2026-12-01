# Changelog

All notable changes to Edge Wi-Fi are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to
[Semantic Versioning](https://semver.org/spec/v2.0.0.html) with pre-release identifiers
while it remains a developer preview.

## [Unreleased]

_Nothing yet._

## [0.1.0-alpha.1] - 2026-12-01

First standalone developer preview. The integration was extracted from the Wi-Fi tab of the
legacy `edge_rules` integration; the router data files keep the same layout.

### Added

- Home Assistant custom integration `edge_wifi` with a single config entry, a strict config
  flow and an administrator panel at `/edge-wifi`.
- Per-client WPA passphrases written to hostapd's `wpa_psk_file`, with key IDs and optional
  dynamic VLAN assignment from the router's own `wifi-vlan` sections.
- MAC pinning on first association through a root-only ubus `pin` call, plus `unpin` and
  `remove` operations that disconnect the device.
- Secret-free WebSocket API: `list`, `add`, `rename`, `move`, `reveal`, `unpin` and `remove`
  never return a passphrase.
- Single-use HTTP reveal view at `POST /api/edge_wifi/reveal`, restricted to administrators,
  bound to the user, client and settings generation, expiring after 30 seconds, and served
  with `Cache-Control: no-store`.
- TLS leaf certificate pinning by SHA-256 fingerprint, with a connection-time IP/DNS policy
  that rejects loopback, link-local, unspecified, multicast and obfuscated IPv4 addresses.
- Generation fencing across settings changes and unload: in-flight router calls are
  discarded, pending reveals are cancelled, and a new transport is installed only after the
  saved settings have been read back and verified.
- Read-only adoption of the legacy `.storage/edge_rules_wifi` settings, recorded as
  `migration_source: legacy` in the new private store.
- Dual-writer fence: mutations are refused with `legacy_writer_active` while the legacy
  `edge_rules` Wi-Fi writer is loaded, while the metadata view remains readable.
- Hardened OpenWrt companion: ucode plugin with a lock around read-modify-write, atomic file
  replacement, hostapd reload verification, a least-privilege `rpcd` ACL, a `procd` pin
  watcher, `preflight.sh`, `install.sh`, and a root-only `reconcile` method.
- Missing-VLAN PSK withholding: a client whose network disappeared is reported as
  `network_missing` and its passphrase line is omitted instead of falling back to the
  default network.
- HACS metadata, brand icon, translations, unit tests and CI checks for hygiene, bounds
  parity, Ruff, Python tests, hassfest, HACS, script syntax and frontend syntax.

### Security

- Router credentials are stored only in the private `.storage/edge_wifi` store; the config
  entry itself carries no credentials.
- Passphrases are generated on the router from `/dev/urandom` and never enter Home
  Assistant's state machine, recorder, diagnostics or logs.
- The dedicated `rpcd` account may list, reveal and change clients but may not call `pin`,
  `import` or `reconcile`; those remain root-only.

### Known limitations

- No real router hardware has been tested. The OpenWrt companion is statically verified
  only; dynamic VLANs, hostapd reloads, MAC pinning and certificate rotation on a physical
  access point remain unverified.
- The integration has no third-party security review.
- One Home Assistant instance per router is supported. The integration fences the legacy
  writer, not a second Home Assistant.
- At most 64 clients and 16 networks per router; names are limited to 120 UTF-8 bytes.
- A revealed passphrase is plain text in the administrator's browser while the reveal dialog
  is open (the panel's display timer is 60 seconds).
  It can be copied by anyone who already controls that administrator session.
- No 802.1X/EAP, no per-client bandwidth policy, no scheduled key rotation and no audit log
  of reveals beyond normal Home Assistant authentication logs.
