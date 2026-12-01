# Contributing to Edge Wi-Fi

Edge Wi-Fi is a developer preview: a Home Assistant integration plus an OpenWrt companion
that gives every IoT device its own Wi-Fi passphrase. Contributions are welcome, but the
safety boundaries below are part of the product, not style preferences.

## Ground rules

- **Never test on a production Home Assistant or a production router.** Use a disposable
  container and a spare access point, or the simulated router used by the tests. Do not
  install the companion on a router you do not own, and do not reload Wi-Fi on a network
  other people depend on.
- **Keep secrets and PII out of Git.** No passwords, real SSIDs, real MAC addresses, private
  LAN or Tailscale addresses, hostnames, room names, personal paths or email addresses.
  Use `router.example.invalid`, documentation addresses such as `192.0.2.1` or
  `198.51.100.10`, the SSID `Example-IoT`, and MACs from the documentation range such as
  `02:00:00:00:00:01`.
- **Do not weaken the fences.** TLS certificate pinning, administrator checks on WebSocket
  and HTTP, the least-privilege `rpcd` ACL, the root-only `pin`/`import`/`reconcile`
  methods, atomic writes, the client-count bounds and missing-VLAN withholding must stay
  intact. There is no hidden bypass and no "just this once" mode.
- **No router credentials or generated passphrases in logs, diagnostics, tests or fixtures.**
  Tests use explicit dummy values and a fake transport.
- **Report security issues privately** through [SECURITY.md](SECURITY.md), never in a pull
  request or public issue.

## Architecture invariants

1. Home Assistant owns the desired client names and network choices. The router owns the
   passphrases, the MAC pins, the client database and the PSK file.
2. A passphrase is generated on the router from `/dev/urandom`; Home Assistant never invents
   one, stores one in its state, or returns one over a WebSocket command.
3. A passphrase starts with the wildcard MAC and is pinned to the first device that
   associates with it. Only a root caller may `pin`; the Home Assistant account may not.
4. A client whose VLAN is missing must have its PSK line withheld. Never silently move it to
   the default network.
5. The legacy `edge_rules` Wi-Fi writer and the standalone integration must not write at the
   same time. The integration refuses mutations while the legacy writer is active.
6. A settings change fences in-flight calls and reveals before the new transport is used;
   never apply a response from an older generation.

## Development

Requires Python 3.14 and [uv](https://docs.astral.sh/uv/).

```bash
uv sync --locked --group dev
uv run pytest -q
uvx --from ruff==0.17.1 ruff check custom_components scripts tests
uvx --from ruff==0.17.1 ruff format --check custom_components scripts tests
```

The repository hygiene gate and the cross-language bounds check are part of CI:

```bash
python3 scripts/check_hygiene.py
python3 scripts/check_hygiene.py --history
python3 scripts/check_bounds_parity.py
```

The hygiene gate scans tracked files (and, with `--history`, every reachable commit) for
secrets, real network identities, private paths and other data that must not be published.
Run it before you commit, not after you push.

### Checks for the files you touched

| Change | Expected |
| --- | --- |
| Python integration | `uv run pytest -q` and Ruff |
| Config flow or strings | Valid JSON, `strings.json` and `translations/en.json` in sync, hassfest |
| WebSocket or HTTP surface | Tests for the admin check, schema, reveal lifetime and `Cache-Control` headers |
| Frontend panel or QR code | `node --check custom_components/edge_wifi/frontend/edge-wifi-panel.js`, `node --check custom_components/edge_wifi/frontend/qr.js` |
| OpenWrt scripts | `sh -n openwrt/scripts/preflight.sh`, `sh -n openwrt/scripts/install.sh`, `sh -n openwrt/files/etc/init.d/edge-wifi` |
| OpenWrt plugin or ACL | Valid JSON for the ACL; review every method against its caller and permission; run the bounds check |
| Any network/protocol constant | Update Home Assistant, ucode and frontend copies together; `scripts/check_bounds_parity.py` must pass |

`hassfest` and the HACS validation run in CI through `.github/workflows/validate.yml`. Run
them locally with the same action versions when changing `manifest.json`, `hacs.json`, the
brand assets or the integration's structure.

### Disposable Home Assistant E2E

The end-to-end suite starts a **throwaway Home Assistant `2026.10.2` container** and points
the integration at a simulated OpenWrt JSON-RPC endpoint. It covers setup, the config flow,
the panel registration, the WebSocket commands, the HTTP reveal, reconfigure and the legacy
adoption path. Run it on a workstation with Docker from the repository root:

```bash
uv run python scripts/test_ha_e2e.py
```

It must never be pointed at a real router, a real `uhttpd` or a production Home Assistant.
When the E2E harness needs Docker, run it on a workstation, not on a router and not on the
Home Assistant instance you use at home.

### OpenWrt work

The companion is not executed on OpenWrt by CI; only the host-stubbed init-watcher shell test
runs in pytest. A change is not "tested" because `sh -n` passed:

- validate ucode syntax and JSON on a disposable OpenWrt image or container;
- exercise `add`/`rename`/`move`/`unpin`/`remove` and a hostapd reload on a spare AP when
  the change touches the PSK file;
- verify that a failed reload is reported, not silently ignored;
- state in the pull request exactly what ran on real hardware and what did not.

## Pull requests

- Keep the change focused, and say whether the evidence is **unit-tested**, **simulated**,
  **statically verified** or **verified on real hardware**.
- Add or update tests for behaviour changes. A fix without a test needs a note explaining
  why a test is not practical.
- Update `CHANGELOG.md` under `Unreleased`.
- Do not reformat unrelated files.
- Do not include generated keys, certificates, `.storage` dumps, packet captures or router
  configuration backups.

## Licensing

By contributing you agree that your work is licensed under the Apache License 2.0, as
described in [LICENSE](LICENSE).
