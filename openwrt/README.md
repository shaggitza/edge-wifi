# OpenWrt companion

This directory is the router side of Edge Wi-Fi. It owns the per-client passphrases, the
MAC pins, the `wpa_psk_file` and the VLAN list that Home Assistant chooses from.

> **Preview.** The companion has been statically verified (shell syntax, ucode review, JSON
> and ACL review) and reviewed against the OpenWrt APIs it uses. It has **not** been run on
> a real router, radio or hostapd instance. Test it on a spare access point first.

## Files

| Path | Installed as | Purpose |
| --- | --- | --- |
| `files/usr/share/rpcd/ucode/edge-wifi` | `/usr/share/rpcd/ucode/edge-wifi` | `rpcd` ucode plugin; the `edge-wifi` ubus object |
| `files/usr/share/rpcd/acl.d/edge-wifi.json` | `/usr/share/rpcd/acl.d/edge-wifi.json` | Least-privilege ACL for the Home Assistant account |
| `files/etc/init.d/edge-wifi` | `/etc/init.d/edge-wifi` | `procd` service that pins a client to its first MAC and reconciles at boot |
| `scripts/preflight.sh` | Run in place | Read-only readiness check; prints the TLS fingerprint |
| `scripts/install.sh` | Run in place | Copies the three files, creates the data directory, preserves client data |
| `templates/edge-wifi.uci.example` | `/etc/config/edge-wifi` (optional) | Paths, lock file, hostapd group and optional `wireless_section` |
| `templates/rpcd.uci.example` | `/etc/config/rpcd` (merge) | Dedicated `edge-wifi` login block |
| `templates/wireless.uci.example` | `/etc/config/wireless` (merge) | Example IoT AP, `wpa_psk_file`, `dynamic_vlan` and `wifi-vlan` sections |

The example files contain placeholders only. Replace the radio, bridge, VLAN names and
addresses locally; never commit a real SSID, passphrase, MAC address or private address
range.

## Requirements

- An OpenWrt release with:
  - `ucode` and the `fs`, `ubus`, `uci` and `nl80211` modules;
  - `rpcd` and its ubus plugin;
  - `uhttpd` with the UBUS plugin and TLS;
  - hostapd or wpad with `wpa_psk_file` and dynamic VLAN support;
  - `hostapd_cli` (`hostapd-utils`), `openssl-util`, `uci` and `ubus`.
- One dedicated IoT `wifi-iface` whose `wpa_psk_file` is `/etc/edge-wifi/psk` (or the file
  named in `/etc/config/edge-wifi`).
- A writable `/var/lock` and a persistent `/etc/edge-wifi`.
- Root access for installation and for the root-only methods.
- A TLS certificate on `uhttpd` (self-signed is expected) reachable from Home Assistant on
  the management LAN.

No interface name, SSID, group ID or VLAN is assumed. The plugin resolves the managed AP
from UCI and netifd; ambiguity is an error, not a guess.

## Security properties

- **Per-client passphrases.** No shared PSK is written to `/etc/config/wireless`. hostapd
  reads `keyid=<id> [vlanid=<vid> ]<mac> <passphrase>` from the PSK file.
- **MAC pinning.** A new client carries the wildcard MAC; the first association binds it.
  The `pin` method is root-only and is never in the Home Assistant ACL.
- **Least privilege.** The Home Assistant account may call only `list`, `reveal`, `add`,
  `rename`, `move`, `unpin` and `remove`. `pin`, `import`, `reconcile` and `status_iface` are
  root-only.
- **Secret-free Home Assistant.** The plugin generates keys from `/dev/urandom`; they never
  enter Home Assistant state, and no WebSocket payload returns one. The HTTP reveal is
  admin-only, single-use and uncached.
- **Fail-closed VLANs.** A client whose VLAN is missing is reported as `network_missing` and
  its PSK line is withheld. It never falls back to the default network.
- **Fail-closed configuration.** An invalid path, group, section or PSK file rejects the
  whole configuration; a corrupt database is never overwritten.
- **Serialized writes.** An exclusive `flock` covers the whole read-modify-write, including
  the pin update.
- **Atomic files and verified reload.** Files are written to a temporary name and renamed
  into place; success requires hostapd to answer `OK` to `reload_wpa_psk`.
- **File modes.** Directory `0750 root:network`, `clients.json` `0600`, PSK file
  `0640 root:network`. The group is resolved from `/etc/group`; no numeric GID is hardcoded.
- **TLS pinning.** The integration pins the SHA-256 leaf fingerprint; `uhttpd` should be
  bound and firewalled to the LAN only.

## Install and recovery

- [docs/install.md](docs/install.md) — prerequisites, `preflight.sh`, `install.sh`, wireless
  configuration, the interactive `rpcd` account, TLS restriction, fingerprint and the Home
  Assistant connection.
- [docs/recovery.md](docs/recovery.md) — certificate rotation, corrupt database, PSK
  reconciliation, VLAN deletion, rollback and uninstall.

Read [../SECURITY.md](../SECURITY.md) before exposing `uhttpd`, and
[../docs/architecture.md](../docs/architecture.md) for the full contract.
