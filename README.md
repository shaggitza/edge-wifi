# Edge Wi-Fi

Per-device Wi-Fi passphrases, MAC pinning and dynamic VLAN assignment for Home Assistant
and OpenWrt.

Every device on your IoT Wi-Fi gets **its own WPA passphrase**. The passphrase is bound to
the first device that uses it, so once pinned a leaked key does not open the network to a
second device. Home Assistant names the clients and picks a VLAN; the router generates the
keys, owns the binding and writes the `wpa_psk_file` that hostapd reads.

> **Developer preview — `v0.1.0-alpha.1`**
>
> Unit-tested, and exercised against a live Home Assistant `2026.10.2` Docker instance with
> a simulated OpenWrt endpoint. The OpenWrt companion has only been statically verified
> (shell syntax, ACL JSON, and code review against the OpenWrt and hostapd APIs). **Nothing
> in this repository has run on a real router**, real radio or real access point yet. **Not
> for production.**

## What it is

- **One Home Assistant integration** (`edge_wifi`, installed with HACS) with a single config
  entry, an admin panel at `/edge-wifi`, and a strict, secret-free WebSocket API.
- **One OpenWrt companion**: a `rpcd` ucode plugin (`ubus` object `edge-wifi`), a `procd`
  helper that pins a passphrase to the first device that connects with it, an ACL, and
  `preflight.sh` / `install.sh`.
- **Per-device WPA PSKs.** hostapd reads one line per client from `/etc/edge-wifi/psk`
  (`keyid=<id> <mac> <passphrase>`). A new client starts with the wildcard MAC
  `00:00:00:00:00:00`; its first association with that passphrase binds the real MAC.
- **MAC pinning.** After the first association, only that MAC may use the passphrase. The
  router logs the `keyid` reported by hostapd and the helper calls the root-only `pin`
  method. `unpin` forgets the device; `remove` deletes the client and disconnects it.
- **Dynamic VLANs.** A client joins the IoT SSID itself (`default`) or one of the router's
  own `wifi-vlan` sections. Home Assistant only chooses among the networks the router
  defines; it cannot create a VLAN. Moving a client rewrites its line with `vlanid=<vid>`
  and disconnects the device so it rejoins on the new network.
- **Fail closed when a VLAN is missing.** If a client's VLAN no longer exists, its passphrase
  line is **withheld** instead of falling back to the default network. The client is shown
  as `network_missing` and cannot join the wrong segment. Restore the VLAN or move the
  client explicitly.

## How a client is added

1. An administrator adds a client in the panel: a name and one of the router's networks.
2. The router generates a 20-character passphrase from an unambiguous alphabet using
   `/dev/urandom` and stores it in `/etc/edge-wifi/clients.json` (mode `0600`). The
   passphrase never enters Home Assistant's state, recorder, diagnostics or logs.
3. Home Assistant receives the client ID and a **single-use reveal authorization**. The
   panel exchanges that authorization at `POST /api/edge_wifi/reveal` for the passphrase,
   once, within 30 seconds, and shows it for copying or as a QR code.
4. The device joins `Example-IoT`. hostapd reports `AP-STA-CONNECTED <mac> ... keyid=<id>`;
   the companion pins the client to that MAC.
5. If the device is replaced, use **Unpin** before the new device connects, or **Remove**
   the client and add a new one. The old passphrase stops working immediately after the
   PSK file is reloaded.

## Architecture: two parts

| Part | Runs on | Owns |
| --- | --- | --- |
| `custom_components/edge_wifi` | Home Assistant Core | Config entry, config flow, panel, administrator WebSocket API, one-time HTTP reveal, pinned HTTPS JSON-RPC client, read-only legacy adoption |
| `openwrt/` | The router | Client database, passphrases, MAC pins, PSK file, VLAN discovery, hostapd reload, `rpcd` ACL, `procd` pin watcher |

The two parts talk over **HTTPS JSON-RPC** at `https://<router>/ubus`, using a dedicated
least-privilege `rpcd` account. The router's certificate is self-signed, so Home Assistant
pins the **SHA-256 fingerprint of the leaf certificate** instead of trusting a CA. There is
no shared broker, cloud service or add-on.

## Install

### 1. Home Assistant (HACS)

1. **HACS → Integrations → ⋮ → Custom repositories.**
2. Repository: `https://github.com/shaggitza/edge-wifi`, category **Integration**.
3. Install **Edge Wi-Fi**, then restart Home Assistant.
4. **Settings → Devices & services → Add integration → Edge Wi-Fi.**
5. Choose **Enter router settings** and fill in:
   - **Router URL** — an `https://` origin such as `https://router.example.invalid` or
     `https://192.0.2.1`.
   - **Router username** — the dedicated `rpcd` account, for example `edge-wifi`.
   - **Router password** — its password.
   - **SHA-256 certificate fingerprint** — 64 hex digits, with or without colons.
6. Home Assistant probes `edge-wifi list` through the pinned connection before saving. A
   wrong password, unreachable router or certificate mismatch is rejected in the form.

The flow offers **Use existing router settings** only when a legacy `edge_rules` Wi-Fi store
is valid or a destination `.storage/edge_wifi` store is already configured. A malformed or
unsupported destination store stops the flow with `store_error` and is preserved rather
than silently overwritten; with no store to adopt it goes straight to manual entry. Adoption
is read-only for the legacy store; see [docs/migration.md](docs/migration.md).

Manual install: copy `custom_components/edge_wifi/` to `config/custom_components/` and
restart. HACS is recommended because it tracks the release you run.

### 2. OpenWrt companion (summary)

The full procedure is [openwrt/docs/install.md](openwrt/docs/install.md). In short:

1. Copy the `openwrt/` directory to the router.
2. Run `sh scripts/preflight.sh` — read-only checks for OpenWrt, `ucode`, `rpcd`, `uhttpd`
   TLS, hostapd PSK support and the expected paths.
3. Run `sh scripts/install.sh` — installs the plugin, ACL and init script, preserves any
   existing `/etc/edge-wifi/clients.json`, and prints the remaining manual steps.
4. Add `option wpa_psk_file '/etc/edge-wifi/psk'` to the IoT `wifi-iface`, optionally
   `option dynamic_vlan '1'` plus `wifi-vlan` sections, then reload Wi-Fi.
5. Create the dedicated `rpcd` account interactively and restrict `uhttpd` HTTPS to the LAN
   zone.
6. Read the certificate fingerprint and add the integration in Home Assistant.

## Configuration and TLS pinning

The config flow stores the connection record in the private Home Assistant store
`.storage/edge_wifi`; the config entry is a singleton and carries no router credentials in
its `data`. Settings are validated before they are saved:

- the URL must be an ASCII `https://` origin with no userinfo, path, query or fragment;
- the host must be an IP literal or a DNS name; loopback, unspecified, link-local,
  multicast and IPv4-mapped restricted addresses are refused, and every DNS answer is
  checked again at connection time;
- the fingerprint is normalized to 64 lowercase hex digits;
- the candidate settings are probed with a real `list` call before the old connection is
  replaced.

The pin is the leaf certificate's SHA-256 digest, checked by the HTTP client on every
request. Certificate rotation is therefore an explicit action: read the new fingerprint and
use **Reconfigure** in Home Assistant. Certificate pinning has no trust-on-first-use and no
silent re-pinning.

## Zero-secret WebSocket security note

The administrator panel is fed by `edge_wifi/*` WebSocket commands. **No WebSocket payload
contains a passphrase**, including the response to `add`:

| Command | Returns |
| --- | --- |
| `edge_wifi/list` | SSID, networks, clients (metadata only), unknown stations, legacy conflict flag |
| `edge_wifi/add` | Client ID, name, network and a short-lived `reveal_id` |
| `edge_wifi/rename` / `move` / `unpin` / `remove` | The refreshed metadata view |
| `edge_wifi/reveal` | A short-lived `reveal_id`, never the passphrase |

A reveal is delivered only by an authenticated `POST /api/edge_wifi/reveal` from an
**administrator** session. The authorization is single-use, expires after 30 seconds, is
bound to the administrator, the client and the current settings generation, and at most 32
may be pending. The response and every error carry `Cache-Control: no-store` (the success
also `no-cache, must-revalidate` and `Pragma: no-cache`). The passphrase is not written to
the Home Assistant state machine, recorder, diagnostics or logs.

Treat a revealed key like any other Wi-Fi credential: do not paste it into a ticket, chat,
screenshot or public issue. If it leaks, **Remove** the client and provision the device with
a new passphrase.

## Verification status

| Layer | Evidence | Status |
| --- | --- | --- |
| Python integration | Unit tests with fake Home Assistant and router transports: URL/DNS policy, fingerprint parsing, generation fencing, reveal authorization and one-time consumption, config-flow branches, read-only legacy adoption, the dual-writer legacy conflict fence, strict payload filtering | **Unit-tested** |
| Home Assistant runtime | Live Home Assistant `2026.10.2` in a disposable Docker container against a **simulated OpenWrt** JSON-RPC endpoint: setup, panel registration, add/list/rename/move/unpin/remove, reveal over HTTP, no secret in WebSocket payloads, reconfigure, legacy adoption | **E2E in simulation** |
| OpenWrt companion | `sh -n` on the shell scripts, the host-stubbed init-watcher shell test in pytest, ACL JSON parsing, and review of the ucode, permissions and ubus methods against the OpenWrt APIs; no OpenWrt or ucode execution in the test suite | **Statically verified only** |
| Real router hardware | No physical access point, radio, hostapd reload, `wifi-vlan`, MAC pinning or certificate rotation on a real device has been exercised | **Unverified** |

The integration's own test suite does **not** start a real OpenWrt image, and the OpenWrt
scripts are **not** executed on an OpenWrt system by CI. Do not infer hardware safety from a
passing check. Read [SECURITY.md](SECURITY.md) before exposing the router's `uhttpd` beyond
the LAN.

## Requirements

- Home Assistant `2026.10.2` or newer.
- OpenWrt with:
  - `ucode`, `rpcd`, `uhttpd` with the UBUS plugin and TLS, `hostapd`/`wpad` built with
    `wpa_psk_file` support, and `nl80211`;
  - one dedicated IoT `wifi-iface` whose `wpa_psk_file` is `/etc/edge-wifi/psk`;
  - optional `dynamic_vlan` and `wifi-vlan` sections for segmentation.
- A router certificate (self-signed is expected) and its SHA-256 leaf fingerprint.
- A dedicated `rpcd` account that may call only the `edge-wifi` object. The account must
  **not** be allowed to call `pin`, `import`, `reconcile` or `status_iface`; those are
  root-only.
- One Home Assistant instance per router. Two writers would race the same client database;
  the integration refuses mutations while the legacy Wi-Fi writer is active, but it cannot
  fence a second Home Assistant.

## Documentation

| Document | What it covers |
| --- | --- |
| [docs/architecture.md](docs/architecture.md) | Trust boundaries, the HTTPS JSON-RPC contract, reveal flow, generation fencing, URL/DNS policy, locking and reload verification |
| [docs/migration.md](docs/migration.md) | Cutting over from the legacy `edge_rules` Wi-Fi tab without losing clients or router state |
| [openwrt/README.md](openwrt/README.md) | The companion files, requirements and security properties |
| [openwrt/docs/install.md](openwrt/docs/install.md) | Step-by-step router installation, `rpcd` account, TLS and Home Assistant connection |
| [openwrt/docs/recovery.md](openwrt/docs/recovery.md) | Certificate rotation, corrupt database, PSK reconciliation, VLAN deletion and uninstall |
| [SECURITY.md](SECURITY.md) | Supported versions, private reporting and the threat model |
| [CONTRIBUTING.md](CONTRIBUTING.md) | Lab rules, development commands and review gates |
| [CHANGELOG.md](CHANGELOG.md) | Release notes |

## License

Licensed under the Apache License, Version 2.0. See [LICENSE](LICENSE).

Copyright 2026 shaggitza.
