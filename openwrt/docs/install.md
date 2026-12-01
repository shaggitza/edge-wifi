# Installing the OpenWrt companion

This procedure prepares one OpenWrt router to serve the IoT SSID that Edge Wi-Fi manages.
It is written for a **spare or lab access point**. Do not start on the router that carries
your production Wi-Fi.

The companion does not create the SSID, the VLANs, the `rpcd` user or the firewall rules for
you. It installs the plugin, ACL and pin watcher, and then prints the remaining manual steps.
That is deliberate: changing `/etc/config/wireless` or `/etc/config/uhttpd` without review can
take the access point down.

## 1. Prerequisites

On the router:

- an OpenWrt release with `ucode`, `rpcd`, `uhttpd` with the UBUS plugin and TLS, hostapd or
  wpad with `wpa_psk_file` and dynamic VLAN support, `hostapd_cli`, `openssl-util`, `uci`
  and `ubus`;
- a `uhttpd` JSON-RPC endpoint at `/ubus` (the integration always appends `/ubus` to the
  origin; a different `ubus_prefix` is not configurable from Home Assistant);
- a dedicated IoT `wifi-iface` (the example uses `iot`, SSID `Example-IoT`);
- a persistent directory for client data (default `/etc/edge-wifi`);
- a TLS certificate and key for `uhttpd` (`/etc/uhttpd.crt` and `/etc/uhttpd.key`);
- root SSH access for installation;
- a management LAN from which Home Assistant can reach `uhttpd` on TCP 443.

On the Home Assistant side:

- Home Assistant `2026.10.2` or newer;
- the Edge Wi-Fi integration installed through HACS or a manual copy;
- the router's management address or DNS name and its certificate fingerprint.

Record the router's LAN address and hostname before you start. The examples use
`192.0.2.1` and `router.example.invalid`; replace them locally and never commit the real
values.

## 2. Copy the companion to the router

Copy the `openwrt/` directory to a temporary location, for example:

```sh
scp -r openwrt root@router.example.invalid:/tmp/edge-wifi
ssh root@router.example.invalid
cd /tmp/edge-wifi
```

The scripts expect `scripts/` and `files/` to stay together. Do not copy only the ucode
plugin (`files/usr/share/rpcd/ucode/edge-wifi`); the ACL and init script are part of the
contract.

## 3. Run the read-only preflight

```sh
sh scripts/preflight.sh
```

It changes nothing, creates nothing and starts nothing. Exit status:

| Exit | Meaning |
| --- | --- |
| `0` | Every required check passed |
| `1` | At least one required check failed; fix it first |
| `2` | Required checks passed, but warnings need review |

The check looks for `ucode`, `uci`, a reachable `ubus`, `rpcd` and its init script,
`hostapd_cli`, `uhttpd`, a hostapd control socket, `/etc/config/wireless`, a `wpa_psk_file`
interface, the optional `/etc/config/edge-wifi`, the three installed files and the
`uhttpd` certificate. When OpenSSL is available it prints the certificate's SHA-256
fingerprint; nothing is written to disk.

Before the wireless step, a `no wifi-iface has option wpa_psk_file` failure is expected.
Continue with the install and the wireless configuration, then run preflight again. Treat
every other `FAIL` as a blocker. Read warnings, especially:

- more than one interface uses `wpa_psk_file` — set `option wireless_section` in
  `/etc/config/edge-wifi` to disambiguate;
- `rpcd` or `uhttpd` is not running;
- `/etc/uhttpd.crt` is missing;
- `/etc/config/edge-wifi` is absent (defaults will be used).

## 4. Run the installer

Preview first:

```sh
sh scripts/install.sh --dry-run
```

Then install as root:

```sh
sh scripts/install.sh
```

What it does:

1. requires `/etc/group` to contain the `network` group (hostapd's group);
2. creates `/etc/edge-wifi` with mode `0750 root:network`;
3. installs the plugin (`0644`), the ACL (`0644`) and the init script (`0755`);
4. **preserves** an existing `/etc/edge-wifi/clients.json` and PSK data;
5. restarts `rpcd`, enables and restarts the `edge-wifi` service.

It does **not**:

- modify `/etc/config/wireless`, `/etc/config/uhttpd`, `/etc/config/rpcd` or the firewall;
- create a login or a password;
- accept a password on the command line (`--password`, `-p` and similar are rejected);
- write a default passphrase;
- create the SSID or any VLAN.

Useful options:

```text
--dry-run       print the actions without changing anything
--source DIR    use a tree containing usr/ and etc/ instead of ../files
```

If the installer reports a missing input, the copy is incomplete. Re-copy the whole
`openwrt/` directory. The installer uses only POSIX shell and BusyBox tools (`mkdir`, `cp`,
`chown`, `chmod`, `mv`, `mktemp`); it does not require an `install` binary.

## 5. Configure the managed access point

Back up the wireless configuration first:

```sh
cp /etc/config/wireless /etc/config/wireless.before-edge-wifi
```

Start from `templates/wireless.uci.example`. The important parts are:

```uci
config wifi-iface 'iot'
	option device 'radio0'
	option mode 'ap'
	option network 'iot'
	option ssid 'Example-IoT'
	option encryption 'psk2+ccmp'
	option wpa_psk_file '/etc/edge-wifi/psk'
	option dynamic_vlan '2'
	option vlan_tagged_interface 'eth0'
	option edge_label 'IoT'
	option disabled '0'
```

- `wpa_psk_file` must be the same path as `psk_file` in `/etc/config/edge-wifi` (default
  `/etc/edge-wifi/psk`).
- **Do not add `option key` or `option sae_password`.** There is no shared passphrase in this
  design; hostapd reads one line per client.
- `dynamic_vlan '2'` enables VLAN assignment from the client's `vlanid=` field. `'1'` is also
  accepted by the plugin as "dynamic VLAN enabled"; use the value your hostapd build
  documents.
- `vlan_tagged_interface` must be the bridge or interface that carries the VLANs on your
  device. Replace `eth0` with the local name.
- `edge_label` is only the panel label for the default network.

Add one `wifi-vlan` section per network you want Home Assistant to offer:

```uci
config wifi-vlan
	option iface 'iot'
	option name 'vlan100'
	option vid '100'
	option network 'iotvlan'
	option edge_label 'Example VLAN 100'
```

Rules:

- `iface` must match the `wifi-iface` section name (`iot` here);
- `name` is the network ID clients use (`^[a-z0-9]{1,8}$`, not `default`);
- `vid` is unique per interface, `1..4094`;
- `network` is the OpenWrt network/bridge for that VLAN;
- `edge_label` is display text only;
- at most 16 networks are offered, including `default`.

Apply the change:

```sh
wifi reload
```

Then verify the AP is up and the plugin can resolve it:

```sh
ubus call network.wireless status
ubus call edge-wifi status_iface
```

The second command is root-only. If it returns `access point unresolved`, check that exactly
one `wifi-iface` uses the configured `wpa_psk_file`, or set `wireless_section` in
`/etc/config/edge-wifi`.

If you want to pin the section explicitly:

```sh
cp /etc/config/edge-wifi /etc/config/edge-wifi.before-edit 2>/dev/null || true
uci set edge-wifi.main=settings
uci set edge-wifi.main.wireless_section='iot'
uci commit edge-wifi
```

An explicitly set invalid path, group or section rejects the whole plugin configuration; it
does not fall back to defaults.

## 6. Create the dedicated `rpcd` account

Home Assistant must not log in as `root`. Create one least-privilege login that is granted
only the `edge-wifi` ACL.

Generate the hash interactively with `openssl passwd -6` on a trusted admin host. The
command prompts twice and never takes the password as an argument, so the plaintext cannot
appear in the process list, a command-line flag or shell history:

```sh
openssl passwd -6
```

Paste only the printed SHA-512 crypt hash (`$6$...`) into the `password` option below; never
paste the plaintext. On the router:

```sh
uci set rpcd.edge_wifi='login'
uci set rpcd.edge_wifi.username='edge-wifi'
uci set rpcd.edge_wifi.password='<REPLACE_WITH_PASSWORD_HASH>'
uci add_list rpcd.edge_wifi.read='edge-wifi'
uci add_list rpcd.edge_wifi.write='edge-wifi'
uci commit rpcd

/etc/init.d/rpcd restart
```

The single quotes around the hash keep the shell from expanding `$6$`; copy the hash exactly
as printed.

Notes:

- `openssl passwd -6` produces a salted SHA-512 crypt hash that OpenWrt's `rpcd` accepts.
  Use a long random password; do not reuse it anywhere and protect `/etc/config/rpcd`.
- `uhttpd -m` is a legacy fallback only: it takes the password as a command-line argument
  (briefly visible in the local process list) and prints a weaker MD5-crypt hash. Prefer
  `openssl passwd -6`.
- The ACL file defines the `edge-wifi` permission group. The login's `read`/`write` lists
  name that group. Do not add `pin`, `import`, `reconcile` or `status_iface` to it.
- If you prefer editing files, merge `templates/rpcd.uci.example` into `/etc/config/rpcd`
  and paste only the printed hash. Do not paste the plaintext password.
- Do not use the router's root password for Home Assistant, and do not enable uhttpd's
  `-a` "no authentication for JSON-RPC" option.

Restarting `rpcd` is enough; the plugin and ACL are reloaded. The `edge-wifi` service was
started by the installer and retries resolution when the AP appears.

## 7. Restrict `uhttpd` HTTPS to the management LAN

The JSON-RPC endpoint is administrative. It must not be reachable from the internet or from
the guest/IoT VLANs.

1. Find the router's management LAN address (the example uses `192.0.2.1`).
2. Bind `uhttpd` HTTPS to that address instead of all addresses, and redirect HTTP:

```sh
uci set uhttpd.main.redirect_https='1'
uci -q del_list uhttpd.main.listen_https='0.0.0.0:443'
uci add_list uhttpd.main.listen_https='192.0.2.1:443'
# If an IPv6 wildcard listener exists, remove it as well:
uci -q del_list uhttpd.main.listen_https='[::]:443'
uci commit uhttpd
/etc/init.d/uhttpd restart
```

3. Keep the firewall's input policy for the WAN zone at `REJECT`/`DROP`. Do not add a WAN
   port-forward or an input rule for 443. If you add an explicit LAN allow rule, scope it to
   `src lan`, `proto tcp`, `dest_port 443`.
4. Confirm that the UBUS endpoint is at `/ubus` and that uhttpd was not started with `-a`
   (no authentication):

```sh
uci get uhttpd.main.ubus_prefix   # must print /ubus
```

If it prints something else, set it and restart uhttpd:

```sh
uci set uhttpd.main.ubus_prefix='/ubus'
uci commit uhttpd
/etc/init.d/uhttpd restart
```

5. Confirm from the LAN that `https://192.0.2.1/` (or your hostname) answers, and from
   outside the LAN that TCP 443 is closed.

The default OpenWrt installation already generates `/etc/uhttpd.crt` and
`/etc/uhttpd.key`. If they are missing, create a self-signed certificate for the management
hostname:

```sh
opkg update
opkg install openssl-util
openssl req -x509 -newkey rsa:3072 -nodes \
	-keyout /etc/uhttpd.key -out /etc/uhttpd.crt -days 825 \
	-subj '/CN=router.example.invalid'
chmod 600 /etc/uhttpd.key
/etc/init.d/uhttpd restart
```

The certificate does not need to be publicly trusted: Home Assistant pins its leaf
fingerprint. It does need to be the certificate `uhttpd` actually serves.

## 8. Read the certificate fingerprint

Home Assistant accepts 64 hex digits with or without colons. Preflight prints the OpenSSL
form; either command below is fine:

```sh
openssl x509 -in /etc/uhttpd.crt -noout -fingerprint -sha256
```

```sh
openssl x509 -in /etc/uhttpd.crt -outform DER | sha256sum
```

Copy the value exactly. Do not trust a fingerprint sent over chat or taken from a different
router. If you rotate the certificate, update Home Assistant with **Reconfigure**; see
[recovery.md](recovery.md).

## 9. Add the router in Home Assistant

1. Install **Edge Wi-Fi** through HACS (or copy `custom_components/edge_wifi/`) and restart
   Home Assistant.
2. **Settings → Devices & services → Add integration → Edge Wi-Fi.**
3. Choose **Enter router settings** unless a legacy store is offered; in that case see
   [../../docs/migration.md](../../docs/migration.md).
4. Enter:
   - **Router URL**: `https://router.example.invalid` or `https://192.0.2.1` (the exact
     origin, no path);
   - **Router username**: `edge-wifi`;
   - **Router password**: the password you entered in step 6;
   - **SHA-256 certificate fingerprint**: the value from step 8.
5. Submit. The integration opens a pinned connection and calls `edge-wifi list` before it
   saves anything.

Expected result: the entry is created, the **Edge Wi-Fi** panel appears, and the SSID and
networks are listed. Common form errors:

| Error | Check |
| --- | --- |
| `cannot_connect` | DNS/host, TCP 443, firewall, `uhttpd` running, URL has no path |
| `auth_failed` | `rpcd` username/password, the login block in `/etc/config/rpcd`, `rpcd` restarted |
| `tls_fingerprint_mismatch` | You copied the fingerprint of a different certificate, or the certificate changed |
| `invalid_url` | Use `https://` and an IP or DNS name, no userinfo, path, query or fragment |
| `legacy_writer_active` on a mutation | The legacy `edge_rules` Wi-Fi writer is still loaded; disable it (migration page) |

## 10. First client check

1. In the panel, **Add** a client with a name and the `default` network.
2. Reveal its passphrase once and show the QR code or copy the key.
3. Join a spare device to `Example-IoT` with that key.
4. Within a few seconds the panel should show it `online` and `pinned`, with a MAC and an
   IP lease. The router log should contain `AP-STA-CONNECTED` with the client's `keyid=`.
5. Move the client to a VLAN, confirm it disconnects and rejoins on that network, then move
   it back.
6. Remove the test client and confirm the device is disconnected and can no longer join with
   the old key.

Do not proceed to production-like use until this works on the spare AP. If it does not,
read [recovery.md](recovery.md) before changing files by hand.

## 11. Keep it healthy

- Re-run `preflight.sh` after OpenWrt upgrades, `hostapd` changes, certificate changes or
  wireless reloads.
- The init script calls `reconcile` at boot and re-resolves the interface if the AP is
  renamed.
- After adding or deleting a `wifi-vlan`, run `wifi reload` and then, as root:

```sh
ubus call edge-wifi reconcile
```

`reconcile` rewrites the PSK file from the database (still withholding missing VLANs) and
reloads hostapd. It never modifies `clients.json`.

- Do not edit `/etc/edge-wifi/clients.json` or `/etc/edge-wifi/psk` by hand. If you must
  restore a backup, use the recovery page.
