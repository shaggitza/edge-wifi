"""Static and behavioural checks for the portable OpenWrt companion.

The shell tests execute the real watcher body from `init.d/edge-wifi` and the
real installer under `/bin/sh`, with small `ubus`, `logread` and command stubs
on `PATH`.  No router, network or production system is contacted.
"""

import json
import os
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
OPENWRT = ROOT / "openwrt"
INIT = OPENWRT / "files/etc/init.d/edge-wifi"
ACL = OPENWRT / "files/usr/share/rpcd/acl.d/edge-wifi.json"
UCODE = OPENWRT / "files/usr/share/rpcd/ucode/edge-wifi"
INSTALL = OPENWRT / "scripts/install.sh"
PREFLIGHT = OPENWRT / "scripts/preflight.sh"
SHELL_SCRIPTS = (INIT, PREFLIGHT, INSTALL)
TEMPLATES = sorted(path for path in (OPENWRT / "templates").iterdir() if path.is_file())
SCRIPTS = sorted(path for path in (OPENWRT / "scripts").iterdir() if path.is_file())
WIRELESS_TEMPLATE = OPENWRT / "templates" / "wireless.uci.example"

# Commands that change the router.  The dry run must never execute one.
MUTATING_COMMANDS = (
    "install",
    "cp",
    "mkdir",
    "chmod",
    "chown",
    "mv",
    "rm",
    "ln",
    "tee",
    "sed",
    "opkg",
    "uci",
)


def test_companion_inputs_exist():
    """Guard every static loop below against an empty (vacuous) match set."""
    assert TEMPLATES, "no OpenWrt templates were found"
    assert SCRIPTS, "no OpenWrt scripts were found"
    assert len(SHELL_SCRIPTS) == 3
    for path in (*SHELL_SCRIPTS, *TEMPLATES, *SCRIPTS):
        assert path.is_file(), path


@pytest.mark.parametrize("script", SHELL_SCRIPTS, ids=lambda path: path.name)
def test_shell_syntax(script):
    assert SHELL_SCRIPTS
    completed = subprocess.run(
        ["sh", "-n", str(script)], check=False, capture_output=True, text=True
    )
    assert completed.returncode == 0, completed.stderr


def test_acl_is_least_privilege():
    acl = json.loads(ACL.read_text())
    entry = acl["edge-wifi"]
    read = entry["read"]["ubus"]["edge-wifi"]
    write = entry["write"]["ubus"]["edge-wifi"]
    assert read == ["list", "reveal"]
    assert write == ["add", "rename", "move", "unpin", "remove"]
    granted = set(read) | set(write)
    assert not granted & {"pin", "import", "reconcile", "status_iface"}


def test_ucode_contract_is_parameterized_and_fails_closed():
    source = UCODE.read_text()
    assert "phy0-ap0" not in source
    assert ("Net" + "WORK" + "_IoT") not in source
    assert not re.search(r"\b101\b", source), "a hardcoded GID must not appear"
    assert re.search(r"\.lock\(['\"]x['\"]\)", source), "exclusive lock is missing"
    assert re.search(r"['\"]wx['\"]", source), "exclusive temp creation is missing"
    assert "hostapd_cli" in source
    assert re.search(r"trim\(out\)\s*==\s*['\"]OK['\"]", source)
    assert "rc === 0" in source
    assert "'corrupt database'" in source
    assert re.search(
        r"try\s*\{\s*db = json\(text\);\s*\}\s*catch \(e\)\s*\{\s*return null;", source
    )
    assert "No such file or directory" in source
    assert "network.wireless" in source
    assert "status_iface" in source
    assert "network_missing" in source
    assert re.search(r"if\s*\(net\s*==\s*null\)\s*\n\s*continue;", source), (
        "missing networks must not fall back to the default PSK line"
    )


def test_ucode_merges_every_main_section():
    """`get()` hides duplicate sections behind the first one; `get_all()` does not."""
    source = UCODE.read_text()
    assert re.search(r"get_all\(\s*['\"]edge-wifi['\"]\s*,\s*['\"]main['\"]\s*\)", source), (
        "the settings section must be read with get_all('edge-wifi', 'main')"
    )
    assert not re.search(r"\bget\(\s*['\"]edge-wifi['\"]\s*,\s*['\"]main['\"]", source), (
        "get('edge-wifi', 'main') silently ignores every later 'main' section"
    )


def test_ucode_never_truncates_the_lock_file():
    """Opening a held lock file with 'w' truncates it and drops the flock."""
    source = UCODE.read_text()
    truncating = [
        argument
        for argument in re.findall(r"open\(([^;\n]*?),\s*['\"]w", source)
        if "lock" in argument.lower() or re.search(r"\blk\b", argument)
    ]
    assert not truncating, f"the lock file is opened for truncation: {truncating}"
    appending = [
        argument
        for argument in re.findall(r"open\(([^;\n]*?),\s*['\"]a", source)
        if "lock" in argument.lower() or re.search(r"\blk\b", argument)
    ]
    assert appending, "the lock file must be opened in append mode ('a')"


def test_ucode_preserves_an_existing_psk_file():
    """An existing, non-empty wpa_psk_file must never be silently regenerated."""
    source = UCODE.read_text()
    assert "migration required" in source, (
        "a non-empty wpa_psk_file must fail closed with 'migration required'"
    )
    assert re.search(
        r"(?:size|length|readfile|stat)[^\n]{0,120}(?:psk_file|psk)",
        source,
    ), "the migration guard must inspect the existing PSK file"


def test_ucode_tracks_a_pending_apply():
    """A failed PSK write or reload must stay visible in the database."""
    source = UCODE.read_text()
    assert source.count("pending_apply") >= 2, (
        "pending_apply must be recorded when an apply is incomplete and cleared on success"
    )


def function_bodies(source: str) -> list[tuple[str, str]]:
    """Split ucode source into top-level `function name(...) { ... }` bodies."""
    bodies = []
    for match in re.finditer(r"\bfunction\s*(\w*)\s*\([^)]*\)\s*\{", source):
        depth, index = 1, match.end()
        while index < len(source) and depth:
            if source[index] == "{":
                depth += 1
            elif source[index] == "}":
                depth -= 1
            index += 1
        bodies.append((match.group(1), source[match.end() : index - 1]))
    return bodies


def collision_checks(body: str, field: str) -> bool:
    """True when `body` compares or collects a stored `.key` / `.mac` value."""
    return bool(
        re.search(
            rf"index\(\s*[A-Za-z_]\w*\s*,\s*[\w.?]*\.{field}\b"
            rf"|\w+\[[^;\n]{{0,60}}?\.{field}\s*\]"
            rf"|\.{field}\s*==|==\s*[\w.?]*\.{field}\b",
            body,
        )
    )


def test_ucode_rejects_duplicate_keys_and_macs():
    """Two clients sharing a passphrase or a device would make pinning ambiguous."""
    source = UCODE.read_text()
    guards = [
        name
        for name, body in function_bodies(source)
        if re.search(r"for\s*\(\s*let\s+\w+\s+in\s+[\w.]+\s*\)", body)
        and collision_checks(body, "key")
        and collision_checks(body, "mac")
        and re.search(r"return\s+false", body)
    ]
    assert guards, "no guard rejects a repeated passphrase and a repeated MAC"
    for name in guards:
        assert source.count(name) >= 2, f"{name} is dead code: nothing calls it"


def test_ucode_skips_expired_dhcp_leases():
    """A stale lease would report an address the device no longer holds."""
    source = UCODE.read_text()
    body = re.search(r"function leases\(\)\s*\{([\s\S]*?)\n\}", source)
    assert body, "the lease reader is missing"
    assert re.search(r"[<>]=?\s*time\(\)|time\(\)\s*[<>]=?", body.group(1)), (
        "leases must be compared against the current time and expired ones skipped"
    )


def test_wireless_template_uses_psk2_ccmp():
    """WPA2-Enterprise (`wpa2+ccmp`) ignores wpa_psk_file; WPA2-PSK is `psk2+ccmp`."""
    text = WIRELESS_TEMPLATE.read_text()
    assert "option encryption 'psk2+ccmp'" in text
    assert "wpa2+ccmp" not in text, "wpa2+ccmp is 802.1X, not a PSK network"


def private_addresses(text: str) -> list[str]:
    """Find RFC 1918 literals without embedding one in this source file."""
    found = []
    for token in re.findall(r"\b\d{1,3}(?:\.\d{1,3}){3}\b", text):
        parts = [int(part) for part in token.split(".")]
        first, second = parts[0], parts[1]
        if first == 10 or (first == 172 and 16 <= second <= 31) or (first == 192 and second == 168):
            found.append(token)
    return found


def test_templates_scripts_contain_no_secrets_or_private_addresses():
    assert TEMPLATES
    assert SCRIPTS
    crypt = re.compile(r"\$(?:1|2[abxy]?|5|6|y)\$[./A-Za-z0-9]{8,}")
    mac = re.compile(r"\b(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}\b")
    paths = [*TEMPLATES, *SCRIPTS]
    assert paths, "no template or script was checked"
    for path in paths:
        text = path.read_text()
        assert not private_addresses(text), f"private address in {path.name}"
        assert not crypt.search(text), f"crypt hash in {path.name}"
        assert not mac.search(text), f"hardcoded MAC in {path.name}"
        assert "BEGIN PRIVATE KEY" not in text
        assert "wpa_passphrase" not in text
        for line in text.splitlines():
            stripped = line.strip()
            if stripped.startswith("option password"):
                assert "<REPLACE_WITH" in stripped, f"literal password in {path.name}"
            if re.match(r"option\s+(?:key|sae_password)\s+", stripped):
                raise AssertionError(f"shared passphrase option in {path.name}")


def test_installer_avoids_non_busybox_tools_and_echoes_no_options():
    """OpenWrt ships BusyBox only: no `install` binary, and no argument echo."""
    text = INSTALL.read_text()
    assert not re.search(r"(?m)^\s*(?:run\s+)?install\s+-", text), (
        "the non-BusyBox 'install' binary does not exist on OpenWrt"
    )
    assert re.search(r"(?m)^\s*(?:run\s+)?mkdir\s", text), "directories must use mkdir"
    assert re.search(r"(?m)^\s*(?:run\s+)?cp\s", text), "files must be copied with cp"

    parsing = text[text.index("while [ $# -gt 0 ]") :]
    branch = re.search(r"(?m)^\s*\*\)(.*?);;", parsing, re.DOTALL)
    assert branch, "the unknown-argument branch was not found"
    assert "$1" not in branch.group(1), "an unknown option must not be echoed"
    assert "%s" not in branch.group(1), "an unknown option must not be formatted into a message"


def test_init_script_reloads_the_watcher_on_wireless_changes():
    text = INIT.read_text()
    triggers = re.search(r"service_triggers\(\)\s*\{([\s\S]*?)\n\}", text)
    assert triggers, "service_triggers() is missing from init.d/edge-wifi"
    body = triggers.group(1)
    assert "procd_add_reload_trigger" in body
    assert "wireless" in body, "a wireless reload must restart the pin watcher"


def stub_mutating_commands(tmp_path: Path) -> tuple[Path, Path]:
    """Build a PATH entry whose mutating commands log the call and fail."""
    binaries = tmp_path / "stub-bin"
    binaries.mkdir()
    call_log = tmp_path / "mutations.log"
    for name in MUTATING_COMMANDS:
        stub = binaries / name
        stub.write_text(f'#!/bin/sh\nprintf "%s %s\\n" "{name}" "$*" >> "$CALL_LOG"\nexit 42\n')
        stub.chmod(0o755)
    return binaries, call_log


def installer_environment(binaries: Path, call_log: Path) -> dict[str, str]:
    return {
        **os.environ,
        # Prepend the stubs; the real PATH still provides dirname and cat.
        "PATH": f"{binaries}{os.pathsep}{os.environ['PATH']}",
        "CALL_LOG": str(call_log),
    }


def test_installer_dry_run_executes_no_mutating_command(tmp_path):
    binaries, call_log = stub_mutating_commands(tmp_path)
    completed = subprocess.run(
        ["/bin/sh", str(INSTALL), "--dry-run"],
        env=installer_environment(binaries, call_log),
        cwd=tmp_path,
        check=False,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert completed.returncode == 0, completed.stderr
    assert "DRY-RUN:" in completed.stdout
    assert not call_log.exists(), call_log.read_text() if call_log.exists() else ""


@pytest.mark.parametrize(
    "arguments",
    [["--password", "s3cretPassw0rdZ9"], ["--password=s3cretPassw0rdZ9"]],
    ids=["separate", "joined"],
)
def test_installer_rejects_a_password_on_the_command_line(tmp_path, arguments):
    secret = "s3cretPassw0rdZ9"
    binaries, call_log = stub_mutating_commands(tmp_path)
    completed = subprocess.run(
        ["/bin/sh", str(INSTALL), *arguments],
        env=installer_environment(binaries, call_log),
        cwd=tmp_path,
        check=False,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert completed.returncode != 0, "the installer accepted a command-line password"
    output = completed.stdout + completed.stderr
    assert secret not in output, "the installer echoed the rejected password"
    assert not call_log.exists(), "a rejected password still reached the install steps"


def test_installer_rejects_an_unknown_option_without_echoing_it(tmp_path):
    binaries, call_log = stub_mutating_commands(tmp_path)
    marker = "unknown-option-9f2c"
    completed = subprocess.run(
        ["/bin/sh", str(INSTALL), f"--{marker}"],
        env=installer_environment(binaries, call_log),
        cwd=tmp_path,
        check=False,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert completed.returncode != 0
    output = completed.stdout + completed.stderr
    assert marker not in output, "the installer echoed an attacker-supplied option"
    assert not call_log.exists()


WATCHER_MARKER = "procd_set_param command /bin/sh -c '"


def watcher_body() -> str:
    """Extract the single-quoted watcher script from the init script.

    The body ends at the last single quote before the next procd parameter, so
    a quote inside the watcher cannot truncate the extracted script.
    """
    text = INIT.read_text()
    start = text.index(WATCHER_MARKER) + len(WATCHER_MARKER)
    respawn = text.index("procd_set_param respawn", start)
    end = text.rindex("'", start, respawn)
    body = text[start:end]
    assert body.strip(), "the watcher body is empty"
    assert "AP-STA-CONNECTED" in body
    return body


def run_watcher(tmp_path, lines, ifname="test-ap0"):
    binaries = tmp_path / "bin"
    binaries.mkdir()
    ubus = binaries / "ubus"
    ubus.write_text(
        "#!/bin/sh\n"
        'printf "%s\\n" "$*" >> "$UBUS_LOG"\n'
        'if [ "$1" = call ] && [ "$2" = edge-wifi ] && [ "$3" = status_iface ]; then\n'
        f"  printf '{{\\\"ifname\\\":\\\"%s\\\"}}\\n' '{ifname}'\n"
        "fi\n"
    )
    logread = binaries / "logread"
    logread.write_text('#!/bin/sh\ncat "$LOGREAD_INPUT"\n')
    ubus.chmod(0o755)
    logread.chmod(0o755)
    input_file = tmp_path / "logread.txt"
    input_file.write_text("\n".join(lines) + "\n")
    ubus_log = tmp_path / "ubus.log"
    environment = {
        **os.environ,
        "PATH": f"{binaries}{os.pathsep}{os.environ['PATH']}",
        "UBUS_LOG": str(ubus_log),
        "LOGREAD_INPUT": str(input_file),
    }
    completed = subprocess.run(
        ["sh", "-c", watcher_body()],
        cwd=tmp_path,
        env=environment,
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert completed.returncode == 0, completed.stderr
    calls = ubus_log.read_text().splitlines()
    pins = [line.split("pin ", 1)[1] for line in calls if " pin " in line]
    return calls, [json.loads(pin) for pin in pins]


@pytest.mark.parametrize(
    "line",
    [
        "Jan  1 00:00:00 gw daemon.info hostapd: test-ap0: AP-STA-CONNECTED "
        "02:00:00:00:00:01 IEEE 802.11: authenticated keyid=c1234567",
        "hostapd: test-ap0: AP-STA-CONNECTED 02:00:00:00:00:01 keyid=c1234567",
    ],
)
def test_watcher_pins_only_the_matching_managed_event(tmp_path, line):
    calls, pins = run_watcher(tmp_path, [line])
    assert calls[0] == "call edge-wifi status_iface"
    assert pins == [{"id": "c1234567", "mac": "02:00:00:00:00:01"}]


def test_watcher_rejects_other_interfaces_and_malformed_tokens(tmp_path):
    pwn = tmp_path / "pwn"
    lines = [
        "Jan  1 00:00:00 gw daemon.info hostapd: test-ap0: AP-STA-CONNECTED "
        "02:00:00:00:00:01 IEEE 802.11: authenticated keyid=c1234567",
        "Jan  1 00:00:01 gw daemon.info hostapd: other-ap0: AP-STA-CONNECTED "
        "02:00:00:00:00:02 IEEE 802.11: authenticated keyid=c2222222",
        "Jan  1 00:00:02 gw daemon.info hostapd: test-ap00: AP-STA-CONNECTED "
        "02:00:00:00:00:03 IEEE 802.11: authenticated keyid=c3333333",
        "Jan  1 00:00:03 gw daemon.info hostapd: test-ap0: AP-STA-CONNECTED "
        "02:00:00:00:00:04 IEEE 802.11: authenticated keyid=c12345678901234567890",
        "Jan  1 00:00:04 gw daemon.info hostapd: test-ap0: AP-STA-CONNECTED "
        "zz:00:00:00:00:05 IEEE 802.11: authenticated keyid=c5555555",
        "Jan  1 00:00:05 gw daemon.info hostapd: test-ap0: AP-STA-CONNECTED "
        "02:00:00:00:00:06 IEEE 802.11: authenticated keyid=ABCDEF",
        "Jan  1 00:00:06 gw daemon.info hostapd: test-ap0: AP-STA-CONNECTED "
        f"02:00:00:00:00:07 IEEE 802.11: authenticated keyid=$(touch {pwn})",
        "Jan  1 00:00:07 gw daemon.info hostapd: test-ap0: AP-STA-CONNECTED "
        "02:00:00:00:00:08 IEEE 802.11: authenticated keyid=c8888888;",
        "Jan  1 00:00:08 gw daemon.info hostapd: test-ap0: AP-STA-CONNECTED "
        "02:00:00:00:00:09ff IEEE 802.11: authenticated keyid=c9999999",
        "Jan  1 00:00:09 gw daemon.info hostapd: test-ap0: AP-STA-CONNECTED "
        "02:00:00:00:00:0A IEEE 802.11: authenticated keyid=c6666666",
        "Jan  1 00:00:10 gw daemon.info unrelated: test-ap0: AP-STA-CONNECTED "
        "02:00:00:00:00:0b IEEE 802.11: authenticated keyid=c7777777",
        "Jan  1 00:00:11 gw daemon.info hostapd: test-ap0: AP-STA-CONNECTED "
        "02:00:00:00:00:07 IEEE 802.11: authenticated keyid=abcdefghijklmnop",
        "Jan  1 00:00:12 gw daemon.info hostapd: test-ap0: AP-STA-CONNECTED "
        "02:00:00:00:00:08 IEEE 802.11: authenticated keyid=abcdefghijklmnopq",
        "Jan  1 00:00:13 gw daemon.info hostapd: test-ap0: AP-STA-CONNECTED "
        "02:00:00:00:00:0c IEEE 802.11: authenticated keyid=z9",
    ]
    _, pins = run_watcher(tmp_path, lines)
    assert pins == [
        {"id": "c1234567", "mac": "02:00:00:00:00:01"},
        {"id": "abcdefghijklmnop", "mac": "02:00:00:00:00:07"},
        {"id": "z9", "mac": "02:00:00:00:00:0c"},
    ]
    assert not pwn.exists(), "a log line was evaluated by the shell"


def test_watcher_never_uses_eval_or_shell_interpolation():
    text = INIT.read_text()
    assert not re.search(r"\beval\b", text)
    assert not re.search(r"\bsh\s+-c\s+\"?\$", text)


def test_install_and_preflight_are_posix_shell():
    for path in (PREFLIGHT, INSTALL):
        text = path.read_text()
        assert text.startswith("#!/bin/sh\n")
        assert "#!/bin/bash" not in text
