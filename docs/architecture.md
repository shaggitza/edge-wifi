# Architecture

Edge Wi-Fi is deliberately split into two programs with different jobs:

- a Home Assistant integration that names clients and chooses networks;
- an OpenWrt companion that generates passphrases, pins devices, writes hostapd's PSK file
  and owns the VLAN view.

Neither side can do the other's job. Home Assistant never sees a stored passphrase in its
state, and the router never decides which Home Assistant user may reveal one.

## 1. Trust boundaries

```text
┌──────────────────────────────┐
│ administrator browser        │
│  panel / WebSocket / fetch   │
└──────────────┬───────────────┘
               │ Home Assistant session (admin required)
┌──────────────▼───────────────────────────────────────────────┐
│ Home Assistant Core                                          │
│                                                              │
│  panel ── edge_wifi/* WebSocket ──┐                          │
│                                   ├── EdgeWifiManager        │
│  POST /api/edge_wifi/reveal ──────┘   │                      │
│                                       │ pinned HTTPS JSON-RPC│
│  .storage/edge_wifi (private) ◀───────┘                      │
└───────────────────────────────────────┬──────────────────────┘
                                        │ https://router.example.invalid/ubus
┌───────────────────────────────────────▼──────────────────────┐
│ OpenWrt                                                      │
│  uhttpd ──▶ rpcd ──▶ ubus object edge-wifi ──▶ ucode plugin  │
│                              │                    │          │
│                              │                    ├─ clients.json (0600)
│                              │                    ├─ psk (0640 root:network)
│                              │                    └─ hostapd reload
│                              │                               │
│  procd helper ── logread ──▶ pin (root only)                  │
│                                                              │
│  hostapd ── wpa_psk_file ──▶ Wi-Fi clients                    │
└──────────────────────────────────────────────────────────────┘
```

Trust assumptions:

- The administrator session is trusted to reveal any client's passphrase.
- Home Assistant is trusted with the `rpcd` password and the authority to change clients.
- The router is trusted to generate keys, pin MACs and write the PSK file.
- The network between Home Assistant and the router may be monitored; the TLS pin protects
  integrity and confidentiality, not the router's availability.
- Wi-Fi clients are untrusted. A pinned client owns its passphrase; the design does not
  inspect its traffic.

## 2. Home Assistant integration

Domain `edge_wifi`, one config entry, one manager.

| Module | Responsibility |
| --- | --- |
| `__init__.py` | Owns `hass.data["edge_wifi"]`, loads the manager, registers static assets, panel, WebSocket commands and the HTTP view, unloads cleanly |
| `config_flow.py` | Singleton flow, adoption menu, manual credentials, reconfigure; probes before saving |
| `wifi.py` | `EdgeWifiManager`: lifecycle, generation fence, dispatch lock, view filtering, reveal authorizations |
| `openwrt_client.py` | URL policy, validating resolver, pinned `aiohttp` transport, JSON-RPC session, error mapping |
| `websocket_api.py` | Seven admin commands with strict schemas |
| `http_api.py` | `POST /api/edge_wifi/reveal`, admin-only, single-use consumption |
| `migration.py` | Read-only inspection of the legacy store, private destination store, verified save |
| `panel.py` | `/edge-wifi` sidebar panel and `/edge_wifi_static` assets |
| `diagnostics.py` | Counts and error code only; no credentials or passphrases |

### State

`.storage/edge_wifi` is a Home Assistant `Store` with `private=True` and atomic writes:

```json
{
  "version": 1,
  "key": "edge_wifi",
  "data": {
    "url": "https://router.example.invalid",
    "username": "edge-wifi",
    "password": "<REPLACE_WITH_RPCD_PASSWORD>",
    "fingerprint": "<64 lowercase hex digits>",
    "generation": "<32 lowercase hex digits from uuid4().hex, replaced on every save>",
    "migration_source": "manual"
  }
}
```

The config entry's `data` is empty; it is the singleton marker. The store is the credential
record, so backups of `.storage` are sensitive. See [SECURITY.md](../SECURITY.md).

### View filtering

`list` is the only background read the integration performs. The router's payload is not
passed through blindly:

- `networks` is limited to 16 rows with a valid id (`^[a-z0-9]{1,8}$`), a printable name and
  a VID in `0..4094`;
- `clients` is limited to 64 rows with a valid id, name, network and bounded station fields;
- MACs are normalized and matched against Home Assistant's device registry for a display
  name;
- IPs are parsed with `ipaddress`, signal is bounded to `-150..0`, connected time to
  `0..2^32-1`;
- an absent `networks` key falls back to a single `default` / `IoT` network;
- `unknown` stations are bounded the same way;
- no `key` field is ever copied into the view.

The view also reports `legacy_conflict: true` when a legacy writer is active.

## 3. OpenWrt companion

Installed layout:

| Path | Purpose |
| --- | --- |
| `/usr/share/rpcd/ucode/edge-wifi` | The ubus object and all methods |
| `/usr/share/rpcd/acl.d/edge-wifi.json` | Least-privilege ACL for the Home Assistant account |
| `/etc/init.d/edge-wifi` | `procd` pin watcher |
| `/etc/config/edge-wifi` | Optional settings; invalid explicit options reject the whole config |
| `/etc/edge-wifi/clients.json` | Client records, mode `0600` |
| `/etc/edge-wifi/psk` | hostapd `wpa_psk_file`, mode `0640`, `root:network` |
| `/etc/edge-wifi/` | Directory, mode `0750`, `root:network` |

The companion is installed from the repository by `openwrt/scripts/install.sh`; the
read-only checks are in `openwrt/scripts/preflight.sh`. See
[openwrt/README.md](../openwrt/README.md).

### Configuration and access-point resolution

The optional `/etc/config/edge-wifi` section `main` may set:

| Option | Default | Meaning |
| --- | --- | --- |
| `dir` | `/etc/edge-wifi` | Data directory |
| `psk_file` | `<dir>/psk` | The file hostapd reads |
| `lock_file` | `/var/lock/edge-wifi.lock` | Transaction lock |
| `hostapd_group` | `network` | Group resolved from `/etc/group` on each save |
| `wireless_section` | unset | Explicit `wifi-iface` section |

Paths must be absolute and 2–200 bytes, and may not contain spaces, control bytes, empty
segments (such as a trailing slash), `.`, or `..`. An explicitly set invalid value rejects
the whole configuration; it never falls back to a default the administrator did not ask for.

The plugin finds the managed access point by one of two fail-closed rules:

- with `wireless_section`, that UCI `wifi-iface` must also use the configured
  `wpa_psk_file`;
- without it, **exactly one** `wifi-iface` must use that file.

Zero matches or several matches make every method that needs the AP fail with
`access point unresolved`. The live interface name comes from netifd's reply to
`network.wireless status`, with the UCI `ifname` as a fallback, and is checked against a
strict interface-name pattern. No interface name is hardcoded and no SSID is assumed.

The hostapd group is looked up in `/etc/group` on every save; no numeric group ID is
hardcoded. If the group is missing, the operation fails rather than writing a file hostapd
cannot read.

### Network discovery

- `default` is the interface's own network, with VID `0` and display name from the optional
  `edge_label` (or `IoT`).
- A `wifi-vlan` section is included only when its `iface` matches that interface, its `name`
  is a valid network id other than `default`, its `vid` is an integer in `1..4094`, and the
  id and VID are not already used.
- At most 16 networks are exposed.
- When `dynamic_vlan` is not `1` or `2`, only `default` exists.

Home Assistant can only choose from this list. A network name that is not in the list is
rejected by the router before any file is written.

### Client record and PSK line

```json
{
  "clients": {
    "c7k2m4q": {
      "name": "Example sensor",
      "key": "<REPLACE_WITH_20_CHARACTER_PASSPHRASE>",
      "mac": null,
      "created": 1790000000
    }
  }
}
```

`mac: null` means the wildcard `00:00:00:00:00:00` in the PSK line. A pinned client carries
its MAC and `pinned_at`. The PSK line is:

```text
keyid=<id> [vlanid=<vid> ]<mac> <key>
```

- A new client uses the wildcard MAC until the first association.
- `move` switches to the target network's VID, or removes the `vlanid=` field for
  `default`.
- **A client whose network is missing is omitted from the PSK file entirely.** The record is
  kept, `list` reports `network_missing: true`, and the device cannot associate. The plugin
  does not fall back to `default`. This is the fail-closed VLAN rule.
- A client assigned to `default` is always emitted.

### Bounds

The Python integration and the ucode plugin mirror every client, network, default-network
and regex limit. The frontend mirrors only `NAME_MAX_BYTES` (120 UTF-8 bytes) and
`ASSET_VERSION`. `scripts/check_bounds_parity.py` enforces exactly those pairs, so a limit
cannot drift silently across the three layers:

| Bound | Value |
| --- | --- |
| Clients | 64 |
| Networks | 16 |
| Name | 1–120 UTF-8 bytes, printable, no surrounding whitespace |
| Client id | `^[a-z0-9]{1,16}$` |
| Network id | `^[a-z0-9]{1,8}$` |
| VID | 1–4094 for VLANs; 0 for `default` |
| Passphrase | 20 characters from an unambiguous alphabet |
| SSID display | 32 UTF-8 bytes |

Passphrases are generated from `/dev/urandom` with rejection sampling, so every character is
equally likely. The alphabet excludes `0/O` and `1/l/I` because keys are read aloud and typed
on phones.

### Locking, atomic writes and hostapd reload verification

Every mutating method takes an exclusive `flock` on the configured lock file for the whole
read-modify-write, including the MAC pin update. A concurrent caller waits for the lock; if
it cannot be opened or locked, the call returns `cannot lock`. Reads (`list`, `reveal`) are
lock-free and rely on the atomic rename of the database and PSK file.

The save order is:

1. load and validate the whole database; a malformed file is **never** overwritten;
2. resolve the managed AP; ambiguity aborts before any write;
3. write a temporary file (`<path>.tmp.<pid>`, exclusive create, full-write check, symlink
   refusal), set owner `root:<hostapd group>` and the final mode, rename it over
   `clients.json`;
4. render the PSK text from the candidate (missing-VLAN clients are withheld), then do the
   same temporary-file/rename sequence for the PSK file with mode `0640`;
5. ask hostapd to reload the PSK file on the resolved interface;
6. report success only if `hostapd_cli` exits `0` **and** prints exactly `OK`.

A crash cannot expose a half-written file at the final path: readers see the old inode or
the new one. Without a filesystem barrier, a power cut can still lose the newest contents,
but it cannot make hostapd parse a partial line. If step 5 fails the caller sees
`reload failed`; the files are already new, and the next root `reconcile` re-derives the PSK
file from the database. The plugin never reports "saved" for a change the running hostapd
has not accepted.

### MAC pinning

`/etc/init.d/edge-wifi` asks the root-only `status_iface` method for the live interface,
then follows hostapd's association log:

```text
AP-STA-CONNECTED 02:00:00:00:00:01 ... keyid=c7k2m4q
```

It accepts only lines tagged `hostapd:`, only the exact event for the resolved interface,
and only a whole six-octet MAC and a 1–16 character `[a-z0-9]` key ID; overlong or prefixed
tokens are ignored. It re-resolves the interface every 64 events and whenever it is unknown.
It then calls the root-only ubus method:

```text
ubus call edge-wifi pin '{"id":"c7k2m4q","mac":"02:00:00:00:00:01"}'
```

`pin` accepts unicast MACs only and sets the MAC only when the record has no MAC yet. A
second device that learns a passphrase before the first device connects can win the pin —
that is the honest limit of trust-on-first-use. Provision the device promptly, and use
**Unpin** before replacing it.

`unpin` clears the MAC and `pinned_at` and disconnects the device. `remove` deletes the
record, rewrites the PSK file and disconnects the device.

## 4. HTTPS JSON-RPC contract

### Endpoint and session

- URL: `https://<router>/ubus`, POST, `Content-Type: application/json`.
- JSON-RPC 2.0 envelope: `{"jsonrpc":"2.0","id":N,"method":"call","params":[...]}`.
- Login: `["00000000000000000000000000000000","session","login",
  {"username":"...","password":"..."}]`; the result carries `ubus_rpc_session`.
- Calls: `[<session>, "edge-wifi", <method>, <args>]`.
- A reply must be a JSON object with the same `id`, a `result` array whose first element is
  the ubus status integer. `0` means success and the second element must be an object.
- `-32002` ("Access denied") is a permission error; the client drops the session and logs in
  again once, then gives up. Status `6` is the same condition.
- Timeout: 10 seconds per request. Response body: at most 256 KiB. Redirects are not
  followed.

### Methods used by Home Assistant

| Method | Arguments | Router result | Notes |
| --- | --- | --- | --- |
| `list` | `{}` | `{ssid?, networks?, clients?, unknown?}` | Read-only; no passphrases |
| `add` | `{name, network}` | `{id, name, key, network}` | Key stays in Home Assistant memory for the reveal window only |
| `rename` | `{id, name}` | `{id}` | No PSK change |
| `move` | `{id, network}` | `{id, network}` | Rewrites `vlanid=`, disconnects the station |
| `reveal` | `{id}` | `{id, key}` | Called only when a reveal authorization is consumed |
| `unpin` | `{id}` | `{id}` | Clears the MAC and disconnects |
| `remove` | `{id}` | `{id}` | Deletes and disconnects |

Root-only methods, never reachable through the Home Assistant account:

| Method | Caller | Purpose |
| --- | --- | --- |
| `pin` | `procd` helper | Bind a client to the first MAC that used it |
| `import` | root operator | One-time, all-or-nothing import of pre-plugin clients |
| `reconcile` | root operator | Re-derive the PSK file from the database and reload |
| `status_iface` | `procd` helper | Return the exact live interface of the managed AP |

The Home Assistant client also enforces the seven-method allowlist locally, so a compromised
or confused router response cannot make it call `pin`.

### Error mapping

The router returns `{"error": "..."}` in a successful ubus payload for expected refusals.
The client maps the known codes and collapses everything else to a safe public error:

| Router error | Home Assistant code | Meaning |
| --- | --- | --- |
| `invalid name` | `invalid_name` | Name failed the byte/printability bound |
| `unknown network` | `unknown_network` | Network not defined on the router |
| `unknown client` | `unknown_client` | Client id not in the database |
| `too many clients` | `too_many_clients` | 64-client bound reached |
| `not saved` | `save_failed` | File write failed |
| `reload failed` | `router_error` | hostapd did not answer `OK`; files are new but not loaded |
| `corrupt database`, `access point unresolved`, `cannot lock`, `hostapd group not found`, `invalid configuration` | `router_error` | Router-side state is not safe to use |
| ubus `6` / JSON-RPC `-32002` | `permission_denied` | ACL or expired session |
| login refused | `auth_failed` | Wrong `rpcd` credentials |
| certificate mismatch | `tls_fingerprint_mismatch` | Pin does not match the leaf |
| timeout / connection failure | `timeout` / `unreachable` | No usable answer |
| malformed JSON or shape | `malformed_response` | Bounded parser rejected it |

Messages are written for an administrator and never echo a passphrase or password.

## 5. Connection-time IP/DNS policy

The URL is validated both when it is saved and when a `Router` is constructed:

- ASCII only; must start with `https://`.
- Reject control characters, spaces and the characters `@ ? # % \` (no userinfo, query,
  fragment or escape tricks).
- `urlsplit` must yield a hostname and a path of `""` or `/`; a port is optional, but when
  supplied it must be non-zero (`1..65535`).
- The authority must match either a bracketed IPv6 literal or a DNS name with an optional
  port. DNS labels are 1–63 characters, alphanumeric with internal hyphens.
- A host that is not an IP literal must not parse as a historical short, octal or
  hexadecimal IPv4 address (`socket.inet_aton` check).
- An IP literal is normalized through `ipaddress`; IPv4-mapped IPv6 is unwrapped. Loopback,
  unspecified, link-local, multicast and any address containing `%` are refused.

At connection time a custom resolver wraps aiohttp's default resolver and validates **every**
returned address with the same function. This closes the gap between "the name looked fine at
save time" and "the name now points at a restricted address". Private LAN addresses are
allowed by design; the policy is about never reaching loopback, link-local or multicast
targets, not about rejecting RFC 1918 space.

The HTTP session also uses `trust_env=False` (ignore proxy environment variables), a
`DummyCookieJar` (no cookies) and `allow_redirects=False`.

## 6. TLS leaf pinning

The pinned value is the SHA-256 digest of the router's leaf certificate in DER form, stored
as 64 lowercase hex digits (colons are accepted in the form and stripped). `aiohttp` checks
it during the TLS handshake with `aiohttp.Fingerprint`.

Consequences:

- No CA, hostname or system trust store participates in the decision.
- A certificate change is a hard failure (`tls_fingerprint_mismatch`), not a warning.
- **Reconfigure** is the only supported rotation path. It probes the new URL, credentials and
  fingerprint before replacing the saved settings.
- The pin protects against an impostor on the path; it does not protect a router whose own
  key is stolen.

## 7. Secret-free WebSocket and HTTP reveal

### WebSocket surface

All commands are registered with `require_admin`, a strict schema with
`extra=PREVENT_EXTRA`, and a ready-manager check.

These guarantees are scoped to the credential fields (`password`, `key`) and to the
operations the panel performs. Home Assistant's own WebSocket debug logger records raw
frames, including incoming frames before schema validation, and does not apply this
integration's schema or redaction; treat such a log as sensitive and enable it only
deliberately.

| Command | Payload | Response |
| --- | --- | --- |
| `edge_wifi/list` | `{}` | View: SSID, networks, clients, unknown, `legacy_conflict` |
| `edge_wifi/add` | `{name, network?}` | `{client, id, name, network, reveal_id}` |
| `edge_wifi/rename` | `{client, name}` | Refreshed view |
| `edge_wifi/move` | `{client, network}` | Refreshed view |
| `edge_wifi/reveal` | `{client}` | `{client, reveal_id}` |
| `edge_wifi/unpin` | `{client}` | Refreshed view |
| `edge_wifi/remove` | `{client}` | Refreshed view |

No response contains a `key`. `add` receives the key from the router, but immediately stores
it in a pending reveal object and returns only the authorization id. If the add response is
lost, the client exists; reveal it later.

### Reveal flow

```text
admin clicks Add or Reveal
        │
        ▼
WebSocket command ──▶ manager._issue(user, client)
        │                 token = secrets.token_urlsafe(24)
        │                 expiry = now + 30 s
        │                 slot = (user, client, generation)
        │                 max 32 pending, oldest evicted
        ▼
{reveal_id}  ──▶ browser
        │
        │ POST /api/edge_wifi/reveal
        │ Authorization: Home Assistant session
        │ {"client": "...", "reveal_id": "..."}
        ▼
HomeAssistantView (requires_auth, admin check, JSON only)
        │
        ├─ exact keys {client, reveal_id}
        ├─ id regex, token length/charset
        ├─ constant-time compare
        ├─ expiry and generation check
        ├─ consume (delete before returning)
        └─ key = held add key, or Router.call("reveal")
        ▼
{"client": "...", "id": "...", "key": "..."}
Cache-Control: no-store, no-cache, must-revalidate
Pragma: no-cache
```

Properties:

- Single use: the slot is removed before the response is written. A retry gets
  `invalid_reveal`.
- Expiry: 30 seconds; a timer also drops the slot.
- Binding: another administrator, another client or a settings change cannot consume it.
- Capacity: 32 pending authorizations; the oldest is evicted, never silently accumulated.
- Errors also carry `Cache-Control: no-store`; the endpoint never returns a key in an error.
- The key is never placed in `hass.states`, entity attributes, diagnostics, the recorder or a
  log message.

The browser is still the weakest point in this flow: the panel keeps a revealed key on
screen for 60 seconds or until dismissed, and it is visible to anything that can read the
administrator's DOM or screen during that time.

## 8. Generation fencing

Two related mechanisms share the word "generation".

### Persisted settings generation

`.storage/edge_wifi` carries a 32-hex random `generation` token (`uuid4().hex`), replaced by
`async_save_settings_verified` on every successful save. It is not a security token and is
not exposed outside the store: diagnostics lists only the seven non-identifying metadata
fields (`store_version`, `configured`, `migration_source`, `legacy_conflict`,
`last_error_code`, `network_count`, `client_count`), never the generation token. The save is
verified by reading the store back and comparing the exact settings; a save that cannot be
read back is reported as `save_failed` and the new transport is not installed.

### In-memory call generation

`EdgeWifiManager` keeps an integer `_generation` and an `_accepting` flag.

1. Every `_call` captures the current integer, admits the call, increments `_active_calls`
   and clears the drain event.
2. Calls are serialized by `_dispatch`; a configuration change cannot interleave a write.
3. After the router answers, the integer is compared again. If it changed, the answer is
   discarded with `not_ready`; it is never written to a view or a cache.
4. `_fence()` increments the integer, sets `_accepting = False`, cancels every pending reveal,
   clears cached counts and the last error.
5. `async_stop()` fences and drains.
6. `async_apply_settings()` validates, probes the candidate with a real `list`, saves and
   verifies, fences, waits for active calls to drain, then installs the new `Router` and sets
   `_accepting = True`.
7. `_drain()` waits for `_active_calls` to reach zero before closing the old HTTP session.

This is a Home Assistant-side fence. It prevents a response from an old connection, an old
credential set or an old certificate from being applied after the administrator changed the
settings. It does **not** make the router a multi-writer database: edits made concurrently
by a second Home Assistant are governed only by the router's lock, not by a compare-and-swap.

## 9. Legacy writer fence

The legacy `edge_rules` Wi-Fi tab and Edge Wi-Fi use the same router files. Running both
writers at once can interleave `clients.json` reads and writes and lose a passphrase.

`is_legacy_writer_active` returns true when:

- `hass.data["edge_rules"]["wifi"]` exists (the legacy module is loaded), or
- any `edge_rules` config entry is a native/legacy entry and is enabled or in a running
  state (`loaded`, `setup_in_progress`, `setup_retry`, `unload_in_progress`,
  `failed_unload`).

While active:

- `list` still works, so the panel can explain the situation;
- every mutation (`add`, `rename`, `move`, `unpin`, `remove`) fails with
  `legacy_writer_active`;
- the view reports `legacy_conflict: true`;
- the reveal of an already-known client is still possible, because it does not write.

The fence is not a license to run both. It is a safe read-only state while the administrator
disables the legacy entry. See [migration.md](migration.md).

## 10. Failure behaviour

| Condition | Behaviour |
| --- | --- |
| Router unreachable | `unreachable` or `timeout`; no local state is changed; view returns an error |
| Certificate changed | `tls_fingerprint_mismatch`; no retry without a new pin; Reconfigure |
| Wrong `rpcd` password | `auth_failed`; session is not reused |
| Session expired | Drop the session, log in again once, retry the call once |
| ACL denial | `permission_denied`; no loop, no fallback to root |
| Legacy writer loaded | Reads work; writes fail `legacy_writer_active` |
| Settings changed mid-call | The old answer is discarded; caller sees `not_ready` |
| Reveal expired, reused or wrong user | HTTP 403 `invalid_reveal` / `expired_reveal` / `unauthorized` |
| Unknown client | HTTP 404 for reveal; mutation returns `unknown_client` |
| Network missing | Client stays, `network_missing: true`, PSK line withheld |
| hostapd reload fails | Call reports `router_error` (`reload failed`); files are new but the running hostapd is not assumed to have the new key |
| Corrupt `clients.json` | `list` fails safely and the file is never overwritten; restore a backup, then root `reconcile` |
| Power cut during save | Atomic rename hides a partial file; run root `reconcile` if the pair disagrees |
| Unknown station | Shown in `unknown` (connected under no client's passphrase) and should be investigated |

## 11. Verification

The architecture above is implemented and unit-tested, and the Home Assistant side has run
against a simulated OpenWrt endpoint in a disposable `2026.10.2` container. The OpenWrt
plugin, ACL, init script and installers are statically verified only. No part of this design
has been exercised on a real access point, real hostapd reload or real VLAN. See the
verification table in [README.md](../README.md) and the recovery procedures in
[openwrt/docs/recovery.md](../openwrt/docs/recovery.md).
