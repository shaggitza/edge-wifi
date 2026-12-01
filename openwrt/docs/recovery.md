# Recovery and maintenance

This page covers the failures you can repair without guessing: a rotated certificate, a
corrupt client database, a PSK file that drifted from the database, a deleted VLAN, and a
clean rollback.

> Work on a spare access point. A mistake in `/etc/edge-wifi`, `/etc/config/wireless` or
> `/etc/config/uhttpd` can disconnect every client or lock you out of the management UI.
> Keep a serial or SSH rescue path available.

## 1. Certificate rotation and Home Assistant Reconfigure

Home Assistant pins the SHA-256 fingerprint of the leaf certificate. When the certificate
changes, the old pin must be replaced deliberately. There is no trust-on-first-use and no
"ignore certificate" switch.

### Rotate on the router

1. Back up the current pair:

```sh
cp -p /etc/uhttpd.crt /etc/uhttpd.crt.before-rotation
cp -p /etc/uhttpd.key /etc/uhttpd.key.before-rotation
```

2. Install the new certificate and key at the paths `uhttpd` uses (default
   `/etc/uhttpd.crt` and `/etc/uhttpd.key`). Keep the key mode `0600` and owned by root.
3. Restart `uhttpd`:

```sh
/etc/init.d/uhttpd restart
```

4. Verify HTTPS from the management LAN and read the new fingerprint:

```sh
openssl x509 -in /etc/uhttpd.crt -noout -fingerprint -sha256
# or, as 64 hex digits:
openssl x509 -in /etc/uhttpd.crt -outform DER | sha256sum
```

Do not copy a fingerprint from a chat, a ticket or another router. Read it from the
certificate the router is actually serving.

### Update Home Assistant

1. **Settings → Devices & services → Edge Wi-Fi → ⋮ → Reconfigure.**
2. Enter the same URL and `rpcd` credentials, with the new fingerprint.
3. Submit. Home Assistant probes the candidate connection with a real `edge-wifi list`
   before it saves anything. A wrong fingerprint leaves the existing entry unchanged and
   shows `tls_fingerprint_mismatch`.

If the integration currently reports `tls_fingerprint_mismatch` on every refresh, that is
expected after the router changed its certificate. Reconfigure is the repair. Do not disable
the integration, delete the config entry or edit `.storage/edge_wifi` by hand.

### If you lose the certificate or key

Regenerate a self-signed pair on the router, then restart `uhttpd` and reconfigure Home
Assistant:

```sh
openssl req -x509 -newkey rsa:3072 -nodes \
	-keyout /etc/uhttpd.key -out /etc/uhttpd.crt -days 825 \
	-subj '/CN=router.example.invalid'
chmod 600 /etc/uhttpd.key
/etc/init.d/uhttpd restart
```

The CN does not need to match a public CA name because the pin, not a CA, authenticates the
router. It does need to be the certificate `uhttpd` serves.

### Roll back a rotation

Restore the old `.crt` and `.key` pair, restart `uhttpd`, and use **Reconfigure** with the
old fingerprint. Keeping the old pair until the new one is verified avoids a lockout.

## 2. Corrupt `clients.json`

Symptoms:

- the panel reports the router is reachable but `list` fails;
- the error is `corrupt database` or `router_error` with that text;
- `ubus call edge-wifi list` also fails;
- add/rename/move/unpin/remove refuse to run.

The plugin validates the whole database before every write and **never overwrites a corrupt
file**. That is why the failure is safe but persistent: you must restore or rebuild.

### Diagnose

As root:

```sh
ls -l /etc/edge-wifi/clients.json /etc/edge-wifi/psk
ubus call edge-wifi list
logread -e edge-wifi
```

`clients.json` must be a regular file owned by `root`, group `network`, mode `0600`, and
contain a JSON object with a `clients` object. A truncated write, a hand edit with a syntax
error, a wrong file type (symlink or directory) or an out-of-bounds record makes the whole
file invalid. A missing file is treated as an **empty** database only when the PSK file is
absent or empty; if a non-empty PSK file exists, the plugin refuses with `migration required`
instead of erasing working passphrases. See the warning below.

### Restore a backup

1. Stop the writer by disabling the Home Assistant integration, or at least stop making
   changes:

```text
Settings → Devices & services → Edge Wi-Fi → ⋮ → Disable
```

2. Preserve the broken file for inspection:

```sh
cp -p /etc/edge-wifi/clients.json /etc/edge-wifi/clients.json.corrupt
```

3. Restore the last known-good file over the broken one, keeping the expected ownership and
   mode:

```sh
cp -p /path/to/backup/clients.json /etc/edge-wifi/clients.json
chown root:network /etc/edge-wifi/clients.json
chmod 0600 /etc/edge-wifi/clients.json
```

4. Rebuild the PSK file from the restored database and reload hostapd:

```sh
ubus call edge-wifi reconcile
```

5. Verify:

```sh
ubus call edge-wifi list
wc -l /etc/edge-wifi/psk
grep -c '^keyid=' /etc/edge-wifi/psk
```

6. Re-enable the Home Assistant integration and confirm the client list, pins and networks.

### If there is no backup

There is no safe automatic reconstruction of names, pins and network assignments from the
PSK file alone. The PSK file maps key IDs to passphrases and MACs, but not to the names,
creation times or intended VLANs a restored database needs.

- If the database is missing while a non-empty PSK file still exists, `reconcile` and every
  mutation now refuse with `migration required` instead of treating the database as empty.
  This prevents a boot or a reinstall from erasing working passphrases. Preserve the PSK
  file, restore the database from a backup, or run the root one-time `import`; do not delete
  the PSK file to "unblock" the error.
- If the database is gone and you cannot restore it, the old PSK file cannot be turned back
  into named clients. Export or record the passphrases you still need, move the orphaned PSK
  file aside, then add the clients again through the Home Assistant panel. Each client gets
  a new passphrase; re-provision the devices.
- A root one-time `import` exists for pre-plugin client lists, but it requires the client
  IDs, names, keys and optional MACs. Do not hand-write records unless you have a verified
  export.

### After a power cut

The database and PSK file are replaced with atomic renames, so a reader sees a complete old
or new file. The pair can still disagree if power is lost between the two renames. Run:

```sh
ubus call edge-wifi reconcile
```

`reconcile` re-renders the PSK file from the database (with missing VLANs withheld) and
reloads hostapd. It does not modify the database. If it reports `corrupt database`, follow
the restore procedure above instead.

## 3. Reconcile the PSK file

`reconcile` is the supported repair when the database is valid but hostapd's file is stale
or does not match:

```sh
ubus call edge-wifi reconcile
```

When to use it:

- after restoring `clients.json`;
- after changing `/etc/config/wireless`, the PSK path or a VLAN;
- after a failed reload or a manual PSK file edit;
- after boot, when the init script's best-effort reconcile ran before `rpcd` was ready;
- when the panel lists a client but the device cannot associate.

What it does:

1. loads and validates the database (a corrupt file is refused, not repaired);
2. resolves the managed AP (ambiguous or missing → `access point unresolved`);
3. renders the PSK file, omitting clients whose VLAN is missing;
4. writes the PSK file atomically with mode `0640 root:<hostapd group>`;
5. calls `hostapd_cli -i <iface> reload_wpa_psk` and requires exit `0` and `OK`;
6. returns the number of clients in the database.

Before any of that, `reconcile` (and every mutation) refuses with `migration required` when
`clients.json` is absent while the PSK file is non-empty. The same guard runs at boot, so an
uninstall or a wiped state directory cannot silently erase passphrases.

It is root-only and is not in the Home Assistant ACL. It does not add, rename, move, unpin
or remove anything.

If it fails:

| Error | Check |
| --- | --- |
| `corrupt database` | Restore a backup; do not delete the file |
| `access point unresolved` | Exactly one `wifi-iface` uses the configured `wpa_psk_file`, or set `wireless_section` |
| `hostapd group not found` | `/etc/group` contains the configured `hostapd_group` (`network` by default) |
| `reload failed` | `hostapd_cli -i <iface> ping`; the AP is up; the interface name is the live one from `ubus call edge-wifi status_iface` |
| `cannot lock` | `/var/lock` is writable and no stale process holds the lock |
| `migration required` | `clients.json` is absent while the PSK file is non-empty; restore the database or run the root one-time `import` (section 2) |

After a successful reconcile:

```sh
ls -l /etc/edge-wifi/psk
grep -c '^keyid=' /etc/edge-wifi/psk
```

The line count should equal the number of clients with a valid network. Clients reported as
`network_missing` are intentionally absent.

## 4. VLAN deletion recovery

If a `wifi-vlan` section is deleted or renamed while clients still point at it:

- the clients stay in `clients.json`;
- the panel shows them with `network_missing: true`;
- their PSK lines are **withheld**, so they cannot associate at all;
- they are **not** moved to `default` — that would silently change their segment.

### Restore the VLAN

Re-add the section with the same `name` (the network ID the clients use), a valid `vid`, the
same `iface` and the intended `network`:

```uci
config wifi-vlan
	option iface 'iot'
	option name 'examplevlan'
	option vid '100'
	option network 'iotvlan'
	option edge_label 'Example VLAN 100'
```

Then:

```sh
wifi reload
ubus call edge-wifi reconcile
```

The clients' lines reappear with the VLAN tag and the devices can rejoin. The VID may change
as long as the `name` stays the same; the panel and database reference the name.

### Move the clients instead

If the VLAN is intentionally gone, move each affected client to `default` or another
existing network in the panel. A move rewrites the PSK line and disconnects the device so it
rejoins on the chosen network. Then reconcile if the panel and PSK file disagree.

Never edit `clients.json` to change a network by hand. The plugin validates the file, but a
hand edit bypasses the move/kick sequence and can leave a device associated under the old
key.

### If the AP section itself was deleted

The plugin reports `access point unresolved`; `list`, mutations and reconcile fail. Restore
the `wifi-iface` with the configured `wpa_psk_file` (or set `wireless_section` to the new
section), run `wifi reload`, and reconcile. The client database is untouched.

## 5. Lost `rpcd` password

1. Generate a new hash interactively with `openssl passwd -6` on a trusted admin host. It
   prompts twice and never takes the password as an argument, so the plaintext stays out of
   the process list, command-line flags and shell history:

```sh
openssl passwd -6
```

2. On the router, replace the password with the printed SHA-512 crypt hash and restart
   `rpcd`:

```sh
uci set rpcd.edge_wifi.password='<REPLACE_WITH_PASSWORD_HASH>'
uci commit rpcd
/etc/init.d/rpcd restart
```

   Keep the single quotes so the shell does not expand `$6$`.

3. In Home Assistant, **Reconfigure** the Edge Wi-Fi entry with the new password. The
   certificate fingerprint and URL do not change.
4. Confirm the old password no longer works. If the hash was exposed, treat the router's
   management access as compromised and review the firewall and `uhttpd` listeners.

Do not reset the router's root password or the whole configuration for this. The dedicated
login is independent. `uhttpd -m` remains only as a legacy fallback: it takes the password
as a command-line argument and prints a weaker MD5-crypt hash, so prefer `openssl passwd -6`.

## 6. Service and access-point problems

| Symptom | Diagnosis and repair |
| --- | --- |
| `access point unresolved` | Check `uci show wireless` for exactly one `wpa_psk_file` interface, or set `wireless_section`; confirm `ubus call network.wireless status` shows the interface; `wifi reload` |
| `status_iface` fails | The AP is down or renamed; restore it or fix `wireless_section`; restart `/etc/init.d/edge-wifi` |
| Devices connect but never pin | The `edge-wifi` service is stopped or `logread` has no `AP-STA-CONNECTED`; start/enable it; confirm hostapd logs the `keyid` |
| A client is pinned to the wrong device | **Unpin** it, disconnect the wrong device, connect the intended device, confirm the new pin |
| A client cannot join after a VLAN change | Check `network_missing`; restore the VLAN or move the client; reconcile |
| `reload failed` | `hostapd_cli -i <iface> ping`; check the AP is up; reconcile again |
| Panel shows `legacy_conflict` | The legacy `edge_rules` writer is loaded; disable it (migration page), do not remove the fence |

Restart the service after changing its configuration:

```sh
/etc/init.d/edge-wifi restart
```

The service is best-effort at boot: it calls `reconcile` once, then follows `logread`. If the
AP appears later, it re-resolves the interface on later events or every 64 events.

## 7. Backups

Back up together:

```sh
cp -p /etc/edge-wifi/clients.json /root/edge-wifi-backup/clients.json
cp -p /etc/edge-wifi/psk /root/edge-wifi-backup/psk
cp -p /etc/config/wireless /root/edge-wifi-backup/wireless
cp -p /etc/config/edge-wifi /root/edge-wifi-backup/edge-wifi.uci 2>/dev/null || true
```

The client database contains every passphrase. Store the backup like a credential: encrypted,
access-controlled and never in Git. A backup of the PSK file alone is not enough to restore
names, pins or VLAN assignments.

Restore the database, then reconcile:

```sh
cp -p /root/edge-wifi-backup/clients.json /etc/edge-wifi/clients.json
chown root:network /etc/edge-wifi/clients.json
chmod 0600 /etc/edge-wifi/clients.json
ubus call edge-wifi reconcile
```

Do not restore an old PSK file over a newer database; reconcile should regenerate it from
the database. If you restore both, restore the matching pair.

## 8. Clean rollback and uninstall

### Roll back to the legacy `edge_rules` Wi-Fi tab

1. Disable the Edge Wi-Fi config entry (do not delete it yet).
2. Re-enable the legacy `edge_rules` entry.
3. Keep `/etc/edge-wifi/clients.json` and `/etc/edge-wifi/psk` in place. The legacy tab uses
   the same files, so devices keep their keys and pins.
4. Verify the legacy panel lists the clients. If it does not, its `.storage/edge_rules_wifi`
   was deleted during cleanup; enter the connection settings again.

The router was never changed by the Home Assistant migration, so rollback is a Home
Assistant-side action.

### Remove the companion from the router

Do this in order. Removing the AP's `wpa_psk_file` option first prevents hostapd from
referencing a file you are about to delete.

1. **Export any keys you still need.** Once `/etc/edge-wifi/psk` is deleted, the passphrases
   exist only in backups. If devices will move to a shared PSK, provision them before the
   cutover.
2. Restore the wireless configuration you saved before installation, or remove only the
   Edge Wi-Fi additions:

```sh
cp /etc/config/wireless.before-edge-wifi /etc/config/wireless
wifi reload
```

If you merged the example by hand, remove `wpa_psk_file`, `dynamic_vlan`, the
`vlan_tagged_interface` you added for this AP, and the `wifi-vlan` sections that belong to
it. Do not remove unrelated VLANs.

3. Stop and disable the service:

```sh
/etc/init.d/edge-wifi stop
/etc/init.d/edge-wifi disable
```

4. Remove the installed files and the optional configuration:

```sh
rm -f /usr/share/rpcd/ucode/edge-wifi
rm -f /usr/share/rpcd/acl.d/edge-wifi.json
rm -f /etc/init.d/edge-wifi
rm -f /etc/config/edge-wifi
```

5. Remove the data directory **only after the keys are exported and the AP no longer uses
   it**:

```sh
rm -rf /etc/edge-wifi
```

6. Remove the dedicated login and restart `rpcd`:

```sh
uci delete rpcd.edge_wifi
uci commit rpcd
/etc/init.d/rpcd restart
```

7. Restart `uhttpd` if you also changed its listeners or certificate. If the management
   interface no longer needs to be reachable from Home Assistant, restore the previous
   `uhttpd` and firewall configuration; do not leave TCP 443 exposed to the WAN.

### Remove the Home Assistant integration

1. Back up `.storage/edge_wifi` if you may reinstall and want to keep the `rpcd` password and
   fingerprint. It is a credential file.
2. **Settings → Devices & services → Edge Wi-Fi → ⋮ → Delete.**
3. Remove the HACS repository/integration files if you no longer want updates, then restart
   Home Assistant.
4. The router is not touched by this step. Deleting the config entry removes
   `.storage/edge_wifi`; it does not remove `/etc/edge-wifi`.

### Full decommission checklist

- [ ] Devices were given new credentials, or their per-client keys were exported.
- [ ] `/etc/config/wireless` no longer references `/etc/edge-wifi/psk`.
- [ ] The `edge-wifi` service is stopped and disabled.
- [ ] Plugin, ACL, init script, `/etc/config/edge-wifi` and `/etc/edge-wifi` are removed.
- [ ] The `rpcd.edge_wifi` login is deleted and `rpcd` restarted.
- [ ] `uhttpd` and the firewall are back to the intended management-only state.
- [ ] The Home Assistant entry and, if desired, the integration files are removed.
- [ ] Backups containing passphrases are encrypted or destroyed.
