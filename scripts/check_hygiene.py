#!/usr/bin/env python3
"""Repository hygiene gate: no secrets, real network identities or private data.

The gate reads every tracked file line by line and reports material that must
never enter this repository: private keys and access tokens, real MAC
addresses, private LAN, tailnet and IPv6 ULA addresses, local operating-system
user paths, personal e-mail addresses, hardcoded OpenWrt credentials and
shipped secret files such as dot-env or ``secrets.yaml``.

Private identifiers that only exist in one deployment (house, network or SSID
names) never belong in this public repository. Operators can add them for a
local or CI run through ``EDGE_WIFI_PRIVATE_DENYLIST``: newline- or
comma-separated, case-insensitive tokens that are checked across every scanned
text, including history, without ever committing the names themselves.

Two structural checks run on top of the line scan: the translations directory
may contain only ``en.json`` and it must mirror ``strings.json`` byte for byte,
and the brand icon, when present, must be a 256x256 eight-bit RGBA PNG without
text or EXIF metadata chunks.

``--history`` scans everything git still remembers: every commit message, every
author and committer name and address, every branch and tag name, and every
blob reachable from any ref, including files that were deleted long ago.

Reported lines never repeat the matched text, only ``path:line: [rule]
message``, so the output is safe to publish in CI logs.

This file is scanned with the credential rules only: its own rule table has to
spell out the pattern sources it searches for, while a real key or token left
here must still fail the gate.

Usage:
    python3 scripts/check_hygiene.py            # tracked files
    python3 scripts/check_hygiene.py --all      # tracked and untracked files
    python3 scripts/check_hygiene.py --history  # every commit, ref and blob

Exit code 0 means clean, 1 means at least one finding.
"""

from __future__ import annotations

import argparse
import os
import re
import struct
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SELF = Path(__file__).resolve()
SELF_RELATIVE = SELF.relative_to(ROOT).as_posix()

MAX_BYTES = 4 * 1024 * 1024
MAX_REPORTED = 100

DENYLIST_ENV = "EDGE_WIFI_PRIVATE_DENYLIST"

EXCLUDED_DIRS = frozenset(
    {
        ".git",
        ".venv",
        ".runtime",
        ".storage",
        "__pycache__",
        ".pytest_cache",
        ".ruff_cache",
        ".mypy_cache",
        "node_modules",
        "dist",
        "build",
    }
)

# Private keys, password hashes and access tokens. The sources are split where a
# literal would match its own rule, so this file never contains the token shape
# it searches for.
CREDENTIAL_RULES_SOURCE = (
    (
        "private-key",
        "private key material",
        r"-----BEGIN(?: [A-Z0-9]+)* PRIVATE KEY(?: BLOCK)?-----",
    ),
    (
        "putty-key",
        "PuTTY private key material",
        r"\bPuTTY-User-Key-File-\d\b",
    ),
    (
        "github-token",
        "GitHub access token",
        r"\bgithub" + r"_pat_[A-Za-z0-9_]{20,}",
    ),
    (
        "github-token",
        "GitHub access token",
        r"\bgh[pousr]" + r"_[A-Za-z0-9]{20,}",
    ),
    (
        "aws-key",
        "AWS access key id",
        r"\bAKIA[0-9A-Z]{16}\b",
    ),
    (
        "crypt-hash",
        "hardcoded password hash",
        r"\$[156y]" + r"\$[A-Za-z0-9./$]{8,}",
    ),
)

# Real MAC addresses are identity leaks; only documentation values are allowed:
# the unspecified and broadcast addresses, the locally administered 02:00:00/8
# block and the RFC 7042 documentation prefix 00:00:5e:00:53/8.
MAC_ADDRESS = re.compile(r"(?<![0-9A-Fa-f:])(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}(?![0-9A-Fa-f:])")
MAC_DOCUMENTATION = re.compile(
    r"\A(?:"
    r"00:00:00:00:00:00"
    r"|ff:ff:ff:ff:ff:ff"
    r"|02:00:00(?::[0-9a-f]{2}){3}"
    r"|00:00:5e:00:53(?::[0-9a-f]{2}){1}"
    r")\Z",
    re.IGNORECASE,
)

# Private IPv4 space: RFC 1918 and nothing else. Loopback and the RFC 5737
# documentation ranges (192.0.2.0/24, 198.51.100.0/24, 203.0.113.0/24) are not
# matched.
RFC1918_ADDRESS = re.compile(
    r"\b(?:"
    r"10\.\d{1,3}\.\d{1,3}\.\d{1,3}"
    r"|192\.168\.\d{1,3}\.\d{1,3}"
    r"|172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}"
    r")\b"
)
# RFC 6598 carrier-grade NAT, the block a tailnet hands out.
CGNAT_ADDRESS = re.compile(r"\b100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3}\b")

# IPv6 unique local addresses (fc00::/7). The IANA prefix definitions fc00::/7
# and fd00::/8 are subnet documentation, not host addresses, and are allowed;
# the RFC 3849 documentation prefix 2001:db8::/32 is outside this range.
ULA_ADDRESS = re.compile(
    r"(?<![0-9A-Fa-f:])(?:f[cd][0-9a-f]{2}:)(?:[0-9a-f]{0,4}:){0,7}[0-9a-f]{0,4}"
    r"(?![0-9A-Fa-f:])(?!/[78]\b)",
    re.IGNORECASE,
)

# A local operating-system account directory is public only by accident.
LOCAL_USER_PATH = re.compile(r"/(?:home|Users)/[A-Za-z0-9._-]+/")

# Personal e-mail addresses are identity leaks. RFC 2606 documentation domains
# and GitHub's anonymous noreply domain are allowed, including documentation
# subdomains such as ``router.example.invalid``.
EMAIL_ADDRESS = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
DOCUMENTATION_EMAIL = re.compile(
    r"\A[A-Za-z0-9._%+-]+@(?:[A-Za-z0-9-]+\.)*"
    r"(?:example\.(?:com|org|invalid)|users\.noreply\.github\.com)\Z",
    re.IGNORECASE,
)

# Hardcoded Wi-Fi credentials in OpenWrt configuration; placeholders are fine.
OPENWRT_CREDENTIAL = re.compile(
    r"^\s*(?:option|list)\s+(?:password|key|sae_password)\s+(?P<value>\S+)\s*$",
    re.IGNORECASE,
)
OPENWRT_PLACEHOLDER = re.compile(
    r"\A[\"']?(?:"
    r"<REPLACE_WITH_[A-Z0-9_]+>"
    r"|\{\{.*\}\}"
    r"|\$\{.*\}"
    r"|[A-Z_]*PLACEHOLDER[A-Z_]*"
    r")[\"']?\Z",
    re.IGNORECASE,
)

FORBIDDEN_FILE_NAMES = frozenset({"clients.json", "secrets.yaml"})
FORBIDDEN_SUFFIXES = (".pem", ".key", ".p12", ".pfx", ".jks")
FORBIDDEN_KEY_PREFIXES = ("id_rsa",)

BRAND_ICON_COLOUR_TYPE_RGBA = 6
BRAND_ICON_BIT_DEPTH = 8


@dataclass(frozen=True)
class Rule:
    """One forbidden pattern, optionally limited to a set of path prefixes."""

    name: str
    message: str
    pattern: re.Pattern[str]
    directories: tuple[str, ...] | None = None
    allow: re.Pattern[str] | None = None
    except_paths: frozenset[str] = frozenset()

    def applies_to(self, relative: str) -> bool:
        if relative in self.except_paths:
            return False
        return self.directories is None or relative.startswith(self.directories)


@dataclass(frozen=True)
class Finding:
    path: str
    line: int
    rule: str
    message: str


def private_denylist_rules() -> tuple[Rule, ...]:
    """Private tokens supplied for this run only, never committed to the repo."""
    raw = os.environ.get(DENYLIST_ENV, "")
    unique: dict[str, str] = {}
    for token in re.split(r"[\n,]+", raw):
        token = token.strip()
        if token:
            unique.setdefault(token.casefold(), token)
    return tuple(
        Rule("private-denylist", "private identifier", re.compile(re.escape(token), re.IGNORECASE))
        for token in unique.values()
    )


def credential_rules() -> tuple[Rule, ...]:
    return tuple(
        Rule(name, message, re.compile(source)) for name, message, source in CREDENTIAL_RULES_SOURCE
    )


def rules() -> tuple[Rule, ...]:
    found = list(credential_rules())
    found.append(Rule("mac-address", "real MAC address", MAC_ADDRESS, allow=MAC_DOCUMENTATION))
    found.append(
        Rule(
            "lan-address",
            "private LAN address",
            RFC1918_ADDRESS,
            # This unit test proves that a private LAN address is accepted; it uses
            # documentation-derived literals instead of a real subnet.
            except_paths=frozenset({"tests/test_openwrt_client.py"}),
        )
    )
    found.append(Rule("tailnet-address", "tailnet carrier-grade NAT address", CGNAT_ADDRESS))
    found.append(Rule("ula-address", "private IPv6 unique local address", ULA_ADDRESS))
    found.append(Rule("local-user-path", "local operating-system user path", LOCAL_USER_PATH))
    found.append(
        Rule(
            "personal-email",
            "personal e-mail address",
            EMAIL_ADDRESS,
            allow=DOCUMENTATION_EMAIL,
        )
    )
    found.extend(private_denylist_rules())
    return tuple(found)


def path_findings(relative: str) -> list[Finding]:
    """Forbidden file names, extensions and directories, by path only."""
    name = relative.rsplit("/", 1)[-1]
    parts = relative.split("/")
    findings: list[Finding] = []
    if name == ".env" or name.startswith(".env."):
        findings.append(Finding(relative, 1, "forbidden-path", "environment file with secrets"))
    elif name in FORBIDDEN_FILE_NAMES:
        findings.append(Finding(relative, 1, "forbidden-path", "shipped secret file"))
    elif name.endswith(FORBIDDEN_SUFFIXES):
        findings.append(Finding(relative, 1, "forbidden-path", "private key or certificate"))
    elif name.startswith(FORBIDDEN_KEY_PREFIXES):
        findings.append(Finding(relative, 1, "forbidden-path", "private SSH key"))
    if ".storage" in parts[:-1] or name == ".storage":
        findings.append(Finding(relative, 1, "forbidden-path", "Home Assistant storage state"))
    return findings


def scan(relative: str, text: str, active: tuple[Rule, ...]) -> list[Finding]:
    findings = []
    for number, line in enumerate(text.splitlines(), start=1):
        for rule in active:
            for match in rule.pattern.finditer(line):
                if rule.allow is not None and rule.allow.match(match.group(0)):
                    continue
                findings.append(Finding(relative, number, rule.name, rule.message))
    return findings


def openwrt_credential_findings(relative: str, text: str) -> list[Finding]:
    """Literal Wi-Fi keys and passwords in OpenWrt configuration files."""
    if not (relative.startswith("openwrt/") or relative.endswith(".uci")):
        return []
    findings = []
    for number, line in enumerate(text.splitlines(), start=1):
        match = OPENWRT_CREDENTIAL.match(line.split("#", 1)[0].rstrip())
        if match is None:
            continue
        value = match.group("value").strip()
        if value in {"''", '""'} or OPENWRT_PLACEHOLDER.match(value):
            continue
        findings.append(
            Finding(
                relative,
                number,
                "openwrt-credential",
                "hardcoded Wi-Fi credential in OpenWrt configuration",
            )
        )
    return findings


def check_translations() -> list[Finding]:
    """Only en.json may ship, and it must equal strings.json byte for byte."""
    component = ROOT / "custom_components/edge_wifi"
    directory = component / "translations"
    strings = component / "strings.json"
    if not directory.is_dir():
        return []
    findings: list[Finding] = []
    for entry in sorted(directory.iterdir()):
        if entry.name != "en.json" or not entry.is_file():
            findings.append(
                Finding(
                    entry.relative_to(ROOT).as_posix(),
                    1,
                    "translations",
                    "only en.json may ship in the translations directory",
                )
            )
    english = directory / "en.json"
    english_path = english.relative_to(ROOT).as_posix()
    if not english.is_file():
        findings.append(Finding(english_path, 1, "translations", "en.json is missing"))
    elif not strings.is_file():
        findings.append(Finding(english_path, 1, "translations", "strings.json is missing"))
    elif english.read_bytes() != strings.read_bytes():
        findings.append(
            Finding(
                english_path, 1, "translations", "en.json must match strings.json byte for byte"
            )
        )
    return findings


def check_brand_icon() -> list[Finding]:
    """A valid 256x256 eight-bit RGBA PNG without text or EXIF metadata chunks."""
    icon = ROOT / "custom_components/edge_wifi/brand/icon.png"
    if not icon.is_file():
        return []
    relative = icon.relative_to(ROOT).as_posix()
    data = icon.read_bytes()
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        return [Finding(relative, 1, "brand-icon", "is not a PNG image")]

    offset = 8
    width = height = 0
    depth = colour_type = 0
    seen_header = False
    metadata = {b"tEXt", b"iTXt", b"zTXt", b"eXIf"}
    while offset + 12 <= len(data):
        size = struct.unpack(">I", data[offset : offset + 4])[0]
        kind = data[offset + 4 : offset + 8]
        body = data[offset + 8 : offset + 8 + size]
        if len(body) != size:
            break
        if not seen_header:
            if kind != b"IHDR" or size < 10:
                return [Finding(relative, 1, "brand-icon", "does not start with an IHDR chunk")]
            width, height = struct.unpack(">II", body[:8])
            depth, colour_type = body[8], body[9]
            seen_header = True
        if kind in metadata:
            label = kind.decode("ascii", "replace")
            return [Finding(relative, 1, "brand-icon", f"carries a {label} metadata chunk")]
        offset += 12 + size
        if kind == b"IEND":
            break
    if not seen_header:
        return [Finding(relative, 1, "brand-icon", "has no IHDR chunk")]
    if (width, height) != (256, 256):
        return [Finding(relative, 1, "brand-icon", f"is {width}x{height}, expected 256x256")]
    if (depth, colour_type) != (BRAND_ICON_BIT_DEPTH, BRAND_ICON_COLOUR_TYPE_RGBA):
        return [
            Finding(
                relative,
                1,
                "brand-icon",
                f"is {depth}-bit colour type {colour_type}, expected 8-bit RGBA",
            )
        ]
    return []


def git_files(include_untracked: bool) -> list[str] | None:
    """Tracked files, or tracked plus untracked ones; None without a usable git."""
    command = ["git", "-C", str(ROOT), "ls-files", "-z", "--deduplicate"]
    if include_untracked:
        command += ["--cached", "--others", "--exclude-standard"]
    try:
        result = subprocess.run(command, capture_output=True, check=True)
    except OSError, subprocess.CalledProcessError:
        return None
    return [name for name in result.stdout.decode("utf-8", "surrogateescape").split("\0") if name]


def walk_files() -> list[str]:
    """Fallback for a checkout without git: walk the tree, skipping generated dirs."""
    names = []
    for directory, children, files in os.walk(ROOT):
        children[:] = sorted(child for child in children if child not in EXCLUDED_DIRS)
        for name in sorted(files):
            names.append((Path(directory) / name).relative_to(ROOT).as_posix())
    return names


def active_rules(relative: str, all_rules: tuple[Rule, ...]) -> tuple[Rule, ...]:
    if relative == SELF_RELATIVE:
        return credential_rules() + private_denylist_rules()
    return tuple(rule for rule in all_rules if rule.applies_to(relative))


def collect(names: list[str]) -> tuple[list[Finding], int]:
    all_rules = rules()
    findings: list[Finding] = []
    scanned = 0
    for name in names:
        path = ROOT / name
        try:
            if not path.is_file() or path.is_symlink():
                continue
            size = path.stat().st_size
        except OSError:
            continue
        findings.extend(path_findings(name))
        if size > MAX_BYTES:
            print(f"note: skipped oversized file {name} ({size} bytes)", file=sys.stderr)
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError as error:
            print(f"note: cannot read {name}: {error}", file=sys.stderr)
            continue
        scanned += 1
        findings.extend(scan(name, text, active_rules(name, all_rules)))
        findings.extend(openwrt_credential_findings(name, text))
    findings.extend(check_translations())
    findings.extend(check_brand_icon())
    return findings, scanned


def git_output(*arguments: str) -> bytes:
    return subprocess.run(
        ["git", "-C", str(ROOT), *arguments], capture_output=True, check=True
    ).stdout


def history_findings() -> tuple[list[Finding], int]:
    """Every commit, ref and reachable blob, including files deleted long ago."""
    all_rules = rules()
    global_rules = tuple(rule for rule in all_rules if rule.directories is None)
    findings: list[Finding] = []
    scanned = 0

    # A checkout without any commit is clean by definition, not an error.
    try:
        if not git_output("rev-list", "--all").strip():
            return [], 0
    except subprocess.CalledProcessError:
        return [], 0

    log = git_output("log", "--all", "--format=%H%x1f%an%x1f%ae%x1f%cn%x1f%ce%x1f%B%x1e").decode(
        "utf-8", "replace"
    )
    for record in log.split("\x1e"):
        record = record.strip("\n")
        if not record:
            continue
        fields = record.split("\x1f", 5)
        if len(fields) != 6:
            continue
        sha, author_name, author_email, committer_name, committer_email, body = fields
        short = sha[:12]
        for label, value in (
            ("author name", author_name),
            ("author email", author_email),
            ("committer name", committer_name),
            ("committer email", committer_email),
        ):
            findings.extend(scan(f"commit {short} {label}", value, global_rules))
        findings.extend(scan(f"commit {short} message", body, global_rules))
        scanned += 1

    for ref in (
        git_output("for-each-ref", "--format=%(refname)", "refs/heads", "refs/tags")
        .decode("utf-8", "replace")
        .split()
    ):
        findings.extend(scan(f"ref {ref}", ref, global_rules))
        scanned += 1

    objects: dict[str, str] = {}
    for line in (
        git_output("rev-list", "--objects", "--all").decode("utf-8", "replace").splitlines()
    ):
        sha, separator, path = line.partition(" ")
        if not separator or not path:
            continue
        findings.extend(path_findings(path))
        objects.setdefault(sha, path)

    oversized = 0
    process = subprocess.Popen(
        ["git", "-C", str(ROOT), "cat-file", "--batch"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    assert process.stdin is not None and process.stdout is not None
    for sha, path in objects.items():
        process.stdin.write(sha.encode("ascii") + b"\n")
        process.stdin.flush()
        header = process.stdout.readline().decode("ascii", "replace").split()
        if len(header) < 3:
            continue
        size = int(header[2])
        data = process.stdout.read(size)
        process.stdout.read(1)
        if header[1] != "blob":
            continue
        if size > MAX_BYTES:
            oversized += 1
            continue
        text = data.decode("utf-8", "replace")
        label = f"history:{sha[:12]}:{path}"
        findings.extend(scan(label, text, active_rules(path, all_rules)))
        findings.extend(openwrt_credential_findings(label, text))
        scanned += 1
    process.stdin.close()
    process.wait()
    if oversized:
        print(f"note: skipped {oversized} oversized blob(s)", file=sys.stderr)
    return findings, scanned


def report(findings: list[Finding], scanned: int, origin: str) -> int:
    if findings:
        for finding in findings[:MAX_REPORTED]:
            print(f"{finding.path}:{finding.line}: [{finding.rule}] {finding.message}")
        if len(findings) > MAX_REPORTED:
            print(f"... {len(findings) - MAX_REPORTED} further finding(s) not shown")
        counts: dict[str, int] = {}
        for finding in findings:
            counts[finding.rule] = counts.get(finding.rule, 0) + 1
        summary = ", ".join(f"{rule}={count}" for rule, count in sorted(counts.items()))
        print(
            f"\nHygiene check failed: {len(findings)} finding(s) in {scanned} scanned "
            f"item(s) ({origin}): {summary}",
            file=sys.stderr,
        )
        print(
            "Replace real identities with documentation values (for example a MAC from the "
            "02:00:00/8 local range) or remove the material.",
            file=sys.stderr,
        )
        return 1
    print(f"Hygiene check passed: {scanned} item(s) scanned ({origin}).")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Repository hygiene gate.")
    parser.add_argument(
        "--all", action="store_true", help="also scan untracked files (use before the first commit)"
    )
    parser.add_argument(
        "--history",
        action="store_true",
        help="scan every commit, ref and reachable blob instead of the tree",
    )
    arguments = parser.parse_args(argv)

    if arguments.history:
        try:
            findings, scanned = history_findings()
        except (OSError, subprocess.CalledProcessError) as error:
            print(f"error: cannot read the git history: {error}", file=sys.stderr)
            return 1
        if not scanned:
            print("Hygiene check passed: the repository has no git history yet.")
            return 0
        return report(findings, scanned, "git history (commits, refs and blobs)")

    names = git_files(arguments.all)
    origin = "git index" if not arguments.all else "git index and untracked files"
    if names is None:
        names, origin = walk_files(), "directory walk"
    elif not names:
        # Before the first commit nothing is tracked yet; scan the working tree.
        names, origin = git_files(True) or [], "git working tree (nothing committed yet)"
    if not names:
        print("error: no files to scan; run this from the repository root", file=sys.stderr)
        return 1

    findings, scanned = collect(names)
    if not scanned:
        print("error: no readable files to scan", file=sys.stderr)
        return 1
    return report(findings, scanned, origin)


if __name__ == "__main__":
    sys.exit(main())
