# Security policy

Edge Wi-Fi hands out Wi-Fi access to real devices. It is a **developer preview** and should
not be treated as production ready. This page describes the threats the design addresses,
the ones it does not, and how to report a problem.

## Supported versions

| Version | Supported |
| --- | --- |
| `0.1.0-alpha.x` | ✅ (preview) |

Only the latest published pre-release receives fixes. The integration and the OpenWrt
companion are released together; run matching versions.

## Reporting a vulnerability

Please **do not** open a public issue for a security problem.

Report privately through GitHub Security Advisories:

<https://github.com/shaggitza/edge-wifi/security/advisories/new>

Include, when possible:

- the integration version and the companion version (or commit),
- the OpenWrt release, `hostapd`/`wpad` variant and access-point hardware,
- what an attacker gains and the preconditions required: administrator access, the `rpcd`
  password, local network access, the router's TLS key, or physical access,
- whether the legacy `edge_rules` Wi-Fi writer was loaded at the time,
- a minimal reproduction with secrets and real addresses removed.

We aim to acknowledge a report within 7 days and to agree a disclosure timeline before any
public write-up. Please allow a coordinated fix window before publishing details.

## Threat model

### Assets

- The per-client Wi-Fi passphrases and the router's `/etc/edge-wifi/psk` file.
- The dedicated `rpcd` password and the router's TLS private key.
- The client database `/etc/edge-wifi/clients.json` (names, MAC pins, passphrases).
- The Home Assistant administrator session and the private `.storage/edge_wifi` store.
- The integrity of the VLAN boundary: which segment a device may join.

### Trust boundaries

```text
administrator browser
        │  authenticated Home Assistant session (admin)
        ▼
Home Assistant integration ── pinned HTTPS ──▶ uhttpd /ubus ──▶ rpcd ──▶ ucode plugin
        │                                                            │
        │ private .storage/edge_wifi                                 ▼
        │                                                    hostapd + wpa_psk_file
        ▼                                                            │
   panel / WebSocket                                      Wi-Fi client devices
```

Home Assistant is trusted to hold the router password and to make client changes. The router
is trusted to generate keys, bind MACs and write the PSK file. The browser is trusted only
for the administrator session that is currently using it.

### TLS leaf certificate pinning

The router's certificate is expected to be self-signed. Home Assistant does **not** trust a
CA for this connection; it compares the SHA-256 digest of the leaf certificate with the
fingerprint entered in the config flow, on every request.

- A mismatch fails closed with `tls_fingerprint_mismatch`; the integration does not retry
  without the pin and does not offer to trust the new certificate.
- Rotation is explicit: read the new fingerprint on the router and use **Reconfigure**.
  Reconfigure probes the new settings before replacing the old connection.
- A wrong hostname is therefore not enough to impersonate the router, but a wrong
  fingerprint makes the router unreachable until an administrator updates it.
- DNS is resolved again at connection time, and every answer is checked against the address
  policy. Loopback, unspecified, link-local, multicast and obfuscated IPv4 forms are
  refused, redirects are not followed, environment proxies are ignored and cookies are not
  kept. Private LAN addressing is allowed because the router lives on the LAN.

### Administrator-only metadata and reveal

All `edge_wifi/*` WebSocket commands require an administrator. `list` and the mutation
commands return client metadata only. No WebSocket payload contains a passphrase:

- `add` creates a reveal authorization and returns its ID;
- `edge_wifi/reveal` creates an authorization and returns only that ID;
- the passphrase is delivered by `POST /api/edge_wifi/reveal`, which also requires an
  administrator.

These guarantees cover the credential fields (`password`, `key`) and the operations the
panel performs. Home Assistant's own WebSocket debug logger records raw frames, including
incoming frames before schema validation, and does not apply this integration's schema or
redaction; treat such a log as sensitive and enable it only deliberately.

The HTTP response and every error produced by the view use `Cache-Control: no-store`; the
success response also uses `no-cache, must-revalidate` and `Pragma: no-cache`. An
authorization is:

- single-use and consumed with a constant-time comparison;
- valid for 30 seconds;
- bound to the administrator, the client and the current settings generation;
- limited to 32 pending authorizations, with the oldest evicted.

A passphrase is never written to the state machine, recorder, diagnostics or logs. A
revealed passphrase is still plain text in the administrator's browser while the reveal
dialog is open; the panel keeps it for 60 seconds or until dismissed. Anyone who already
controls that session can read it.

### Private Home Assistant storage

The connection record lives in `.storage/edge_wifi` with `private=True` and atomic writes:
router URL, `rpcd` username, `rpcd` password, pinned fingerprint, a 32-hex random generation
token (`uuid4().hex`) and the migration source. The config entry's `data` is empty; it is
the singleton marker, not a credential store.

**Backups of the Home Assistant configuration contain the router password.** A full backup,
a copied `.storage` directory or a support bundle can therefore be used to log in to
`uhttpd` as the Edge Wi-Fi account. Protect backups like router credentials:

- encrypt them and restrict who can download them;
- do not attach them to public issues;
- after a suspected leak, rotate the `rpcd` password and the router certificate, then
  **Reconfigure** Home Assistant;
- deleting the integration removes `.storage/edge_wifi`; deleting a backup is a separate
  action.

The legacy `.storage/edge_rules_wifi` file, if present, contains the same kind of
credentials in the legacy format. Adoption reads it without modifying it; delete it only
after the legacy integration will never be re-enabled. See
[docs/migration.md](docs/migration.md).

### Least-privilege `rpcd` account

Home Assistant logs in as a dedicated `rpcd` account, not as `root`. The companion's ACL
grants only the `edge-wifi` ubus object and only the methods Home Assistant needs:

| Allowed for the Home Assistant account | Root-only |
| --- | --- |
| `list`, `reveal`, `add`, `rename`, `move`, `unpin`, `remove` | `pin`, `import`, `reconcile`, `status_iface` |

`pin` is called by the local `procd` helper after hostapd reports a first association.
`status_iface` lets that helper resolve the live interface. `import` is a one-time migration
helper. `reconcile` rewrites the PSK file from the database. Giving the Home Assistant
account any of these would let a compromised Home Assistant bypass the pinning rule or
rewrite router state. Do not add them to the ACL.

The password hash is created interactively with `openssl passwd -6` on a trusted admin host;
the plaintext must never appear in process arguments, shell history, a script, a UCI command
line, a chat message or a repository file. Paste only the SHA-512 crypt hash into
`/etc/config/rpcd`. `uhttpd` HTTPS should be bound and firewalled to the LAN only, never
exposed to the internet.

### Missing-VLAN PSK withholding

A client's network is a router-side fact. If a `wifi-vlan` section is deleted or renamed and
a client still points at it, the companion:

- reports `network_missing: true` for that client;
- **omits the client's line from the PSK file** instead of falling back to the default
  network;
- keeps the client record so the assignment can be restored.

This is deliberate fail-closed behaviour. A device assigned to a segmented VLAN must not
silently appear on the default IoT segment, where it may reach more devices. Restoring the
VLAN or explicitly moving the client are the only ways back.

### OpenWrt file and write safety

- The client database is mode `0600`; the PSK file is `0640` `root:network`; the directory is
  `0750` `root:network`, so hostapd can read the PSK file and nothing else.
- Reads and writes are serialized with an exclusive lock around the whole read-modify-write,
  including the pin update.
- Files are written to a temporary file, given their final ownership and mode, and renamed
  into place, so a power cut leaves the old file or the new file, not half of one.
- A change is reported as successful only after hostapd accepts
  `reload_wpa_psk`; a failed reload is surfaced to the caller.

## What is out of scope

- An attacker who already has Home Assistant administrator access, the `rpcd` password, the
  router's TLS private key or root on the router.
- A compromised or malicious Wi-Fi client after it has been pinned. Pinning prevents a
  second device from using the passphrase; it does not inspect the traffic of the device
  that owns it.
- Physical access to, or recovery of, a device the attacker already controls.
- Vulnerabilities in Home Assistant core, OpenWrt, hostapd, `uhttpd`, `rpcd` or HACS;
  report those upstream.
- Internet exposure. The design assumes `uhttpd` is reachable only from the local
  management network.
- Guaranteed erasure of secrets from process memory, swap, browser memory or flash wear
  levelling.

## Safety properties we try to keep

- Passphrases are generated on the router and never stored in Home Assistant state.
- WebSocket payloads never contain a passphrase; the reveal is administrator-only,
  single-use, short-lived and uncached.
- The TLS leaf is pinned; rotation is explicit.
- The Home Assistant `rpcd` account cannot pin, import or reconcile.
- A missing VLAN withholds the PSK; it never falls back to the default network.
- The legacy and standalone Wi-Fi writers never write at the same time.
- Settings changes fence in-flight calls and reveals before a new transport is installed.
- Writes are locked, atomic and confirmed by hostapd before success is reported.
