# Migrating from the legacy `edge_rules` Wi-Fi tab

This page is for installations that already use the Wi-Fi tab of the legacy `edge_rules`
integration and want to move to the standalone `edge_wifi` integration without losing
clients, pins or router state.

If you are installing Edge Wi-Fi for the first time, skip this page.

> **Read this first.** The legacy Wi-Fi tab is part of the same `edge_rules` native entry
> that may also run the mesh. There is no separate "Wi-Fi only" switch. Disabling the entry
> to release the Wi-Fi writer also unloads its other features. If you still depend on the
> legacy mesh, do not migrate the Wi-Fi tab until you have migrated or retired that mesh
> separately.

## What is actually shared

| Piece | Location | Shared? |
| --- | --- | --- |
| Legacy connection settings | `.storage/edge_rules_wifi` | Read by the new flow; **never modified** |
| New connection settings | `.storage/edge_wifi` | Created by the new flow |
| Router client database | `/etc/edge-wifi/clients.json` | Shared, preserved |
| Router PSK file | `/etc/edge-wifi/psk` | Shared, re-derived on demand |
| Router wireless config | `/etc/config/wireless` | Shared; changing it changes the AP |
| Client passphrases | Only on the router | Never imported into Home Assistant |

Both integrations are front ends to the same router files. The client database is not
duplicated into Home Assistant, so there is nothing to export from the legacy panel and
nothing to re-key on the router.

## Why you must not run both writers

The legacy tab writes `clients.json` and reloads hostapd. The new integration does the same.
Two writers can read the same old database, apply different changes and save in the opposite
order; one client's passphrase or VLAN assignment is then silently lost, and the PSK file may
no longer match either writer's view.

The new integration therefore refuses every mutation while the legacy Wi-Fi writer is
active:

- `list` still works, so the panel can tell you what is wrong;
- `add`, `rename`, `move`, `unpin` and `remove` fail with `legacy_writer_active`;
- the view shows `legacy_conflict: true`;
- a reveal of an existing client still works, because it does not write.

Do not treat the refusal as a bug and do not remove the check. Disable the legacy entry.

## Before you start

1. **Back up Home Assistant.** At minimum:
   - `.storage/core.config_entries`
   - `.storage/edge_rules_wifi`
   - `.storage/edge_wifi`, if a previous attempt created one
   - a full configuration backup if you have room
2. **Back up the router files** (as root, preserving modes):
   - `/etc/edge-wifi/clients.json`
   - `/etc/edge-wifi/psk`
   - `/etc/config/wireless`
3. **Record the current state** from the legacy Wi-Fi tab:
   - the SSID and the list of clients with their networks;
   - which clients are pinned and to which MAC;
   - the router URL and certificate fingerprint (the password is in the legacy store; you
     do not need to write it down);
   - the VLAN names and VIDs that exist.
4. **Confirm the router runs the companion version you intend to keep.** Reinstalling the
   companion during the cutover is unnecessary; the data files are the same. If you do
   reinstall, use the normal `install.sh`, which preserves an existing `clients.json`.
5. **Schedule a quiet moment.** Disabling the legacy entry unloads its other features and
   removes its panel and guard sensors. Do not start this while an automation depends on
   them and you cannot tolerate the gap.

## Procedure

### 1. Install the new integration

1. In HACS, add `https://github.com/shaggitza/edge-wifi` as a custom repository of type
   **Integration** and install **Edge Wi-Fi**.
2. Restart Home Assistant. Installation alone does not load the integration; it loads when
   you add the config entry.

HACS only copies files. It does not touch the router, the legacy store or the legacy entry.

### 2. Add the integration and adopt the legacy settings

1. **Settings → Devices & services → Add integration → Edge Wi-Fi.**
2. The flow offers the **Use existing router settings** / **Enter router settings** menu
   only when `.storage/edge_rules_wifi` is valid or `.storage/edge_wifi` is already
   configured. If a destination store exists but is malformed or was written by an
   unsupported version, it is preserved for inspection rather than overwritten: the flow
   stops with `store_error` instead of replacing it. With no store to adopt, the flow goes
   straight to manual entry.
3. Choose **Use existing router settings** and confirm.

What adoption does:

- it reads `.storage/edge_rules_wifi` with a plain read; it does not rename, rewrite,
  truncate or delete it;
- it validates the URL, username, password and fingerprint with the same rules as a manual
  entry;
- it opens a real pinned HTTPS connection and calls `edge-wifi list` before saving anything;
- it writes a new `.storage/edge_wifi` with `migration_source: "legacy"`;
- the config entry is created with empty `data`.

If the legacy store is malformed or unreadable, adoption is refused safely. Choose **Enter
router settings** and fill in the URL, `rpcd` username, password and SHA-256 fingerprint
manually. A malformed legacy store is not repaired by the new integration.

If `.storage/edge_wifi` itself is malformed or unreadable, the config entry cannot load and
startup does not silently replace the file. Back it up, stop Home Assistant, move the
damaged file aside, start Home Assistant and configure the router again. The router data is
not affected by a damaged Home Assistant store.

If `.storage/edge_wifi` already exists and is valid, adoption uses it as-is and does not
rewrite it; its recorded migration source is kept. That is the intended path for a retry or
a reinstall.

### 3. Observe the fence, then disable the legacy entry

Open **Edge Wi-Fi** in the sidebar. If the legacy entry is still loaded, the panel reports a
legacy conflict and mutation controls fail. Reads are allowed.

1. **Settings → Devices & services → Edge Rules → ⋮ → Disable.** Do not choose **Delete**.
2. Wait for the entry to unload. A restart is the simplest way to be certain.
3. Reload the Edge Wi-Fi panel. `legacy_conflict` must be false and mutations must work.

Why **Disable** and not **Delete**:

- Disabling unloads the integration immediately and keeps the config entry on disk.
- Deleting an `edge_rules` native entry while its code is installed runs its
  `async_remove_entry` uninstall hook. That hook can take mesh rules off the nodes and strip
  guard conditions from automations — destructive work that has nothing to do with Wi-Fi.
- A disabled entry is inert: it cannot load, cannot write `.storage/edge_rules_wifi`, cannot
  call the router and cannot compete with Edge Wi-Fi.

If the UI cannot disable the entry because it is stuck in `setup_retry`, stop Home
Assistant, set `"disabled_by": "user"` on the `edge_rules` entry in
`.storage/core.config_entries`, and start Home Assistant again. Editing while stopped is
what matters; nothing may be writing during the change.

### 4. Verify on the router

Do not skip this table. The migration is only complete when the router state and Home
Assistant agree.

| Check | Pass condition |
| --- | --- |
| Panel | SSID matches, every client is listed with the expected network, `legacy_conflict` is false |
| Pins | Previously pinned clients still show a MAC; they were not re-keyed |
| Database | `/etc/edge-wifi/clients.json` is present, mode `0600`, with the same client IDs |
| PSK file | `/etc/edge-wifi/psk` exists, mode `0640`, one line per client that has a valid network |
| VLANs | The same `wifi-vlan` names and VIDs appear in the panel |
| Add | Add a test client; reveal its key once; join a spare device; it becomes `online` and `pinned` |
| Move | Move the test client between networks; it disconnects and rejoins on the target VLAN |
| Remove | Remove the test client; it disconnects and the passphrase stops working |
| Legacy | The old panel is gone or disabled; no legacy Wi-Fi write is possible |

If a device does not appear after joining, check the router log for
`AP-STA-CONNECTED` and the `keyid=`, then read
[openwrt/docs/recovery.md](../openwrt/docs/recovery.md).

### 5. Optional cleanup

Do this only after the verification table passes and you are sure the legacy entry will not
be re-enabled.

- **Keep the router files.** Do not delete `/etc/edge-wifi/clients.json` or
  `/etc/edge-wifi/psk`; they are the live state of every client. Deleting them forces every
  device to be re-provisioned.
- **Keep `.storage/edge_wifi`.** It holds the `rpcd` password and the fingerprint. Losing it
  means re-entering the connection settings; it does not lose clients.
- **Deleting `.storage/edge_rules_wifi` is optional and irreversible.** With Home Assistant
  stopped, back it up, then remove it. Edge Wi-Fi does not read it again. A future re-enable
  of the legacy integration would then require its settings to be entered again.
- **Do not delete the disabled `edge_rules` entry while its code is installed.** The removal
  hook can still run. If you want the entry gone, first stop Home Assistant, remove
  `custom_components/edge_rules/` (only if no other feature of it is needed), start Home
  Assistant, then delete the entry. If you still use the legacy mesh, leave the entry
  disabled indefinitely; that is a supported end state.
- Do not remove the legacy panel assets or frontend cards while the entry is merely disabled;
  they are inert once the code is gone.

## Rollback

The migration is reversible because the destructive step (deleting router data) is never
part of it.

1. **Disable** the Edge Wi-Fi config entry. Unloading it stops its transport and removes its
   panel; it does not change the router.
2. **Enable** the legacy `edge_rules` entry again.
3. Reopen the legacy Wi-Fi tab. It reads the same `.storage/edge_rules_wifi` that was never
   modified, and the router still has the same `clients.json` and `psk`.
4. If the legacy store was deleted during cleanup, configure the legacy tab manually with the
   same URL, username, password and fingerprint.

If Edge Wi-Fi and the legacy entry are ever loaded at the same time, the fence blocks
Edge Wi-Fi writes. That is the designed safe state while you decide which one to keep. Do
not run two Home Assistant instances against the same router; the fence cannot see the
second instance.

## Common questions

**Do I need to re-provision every device?**
No. Passphrases live on the router and are unchanged by the Home Assistant migration. A
device keeps its key and its MAC pin.

**Do I need to run `reconcile`?**
No, not for a normal migration. The companion continues to own the same files. Run
`ubus call edge-wifi reconcile` only when the PSK file and database are suspected to
disagree, or after restoring a backup; see
[openwrt/docs/recovery.md](../openwrt/docs/recovery.md).

**Can I keep the legacy integration for the mesh and use Edge Wi-Fi for Wi-Fi?**
Not while both are loaded. The fence is intentionally conservative: the legacy native entry
and the standalone Wi-Fi integration both write the same router files. Finish the mesh
migration or keep the legacy Wi-Fi tab until you can disable the entry.

**What if the legacy password is not readable?**
Adoption will fail the `list` probe. Enter the settings manually. The router password is the
one for the dedicated `rpcd` account, not the router's root password.
