"""Packaging, translation, icon and repository hygiene gate tests."""

import importlib.util
import json
import struct
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
COMPONENT = ROOT / "custom_components" / "edge_wifi"
SCRIPTS = ROOT / "scripts"


def _load_script(name):
    path = SCRIPTS / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def test_manifest_key_order_and_required_fields():
    manifest = json.loads((COMPONENT / "manifest.json").read_text(encoding="utf-8"))
    keys = list(manifest)

    assert keys[:2] == ["domain", "name"]
    assert keys[2:] == sorted(keys[2:])
    assert manifest["domain"] == "edge_wifi"
    assert manifest["name"] == "Edge Wi-Fi"
    assert manifest["config_flow"] is True
    assert {"frontend", "http", "websocket_api"} <= set(manifest["dependencies"])
    assert manifest["requirements"] == []
    assert manifest["codeowners"]
    assert all(owner.startswith("@") for owner in manifest["codeowners"])
    assert urlsplit(manifest["documentation"]).scheme == "https"
    assert urlsplit(manifest["issue_tracker"]).scheme == "https"


def test_hacs_manifest_fields():
    hacs = json.loads((ROOT / "hacs.json").read_text(encoding="utf-8"))
    manifest = json.loads((COMPONENT / "manifest.json").read_text(encoding="utf-8"))

    assert hacs["name"] == manifest["name"]
    version = hacs["homeassistant"]
    parts = version.split(".")
    assert len(parts) == 3
    assert parts[0].isdigit() and len(parts[0]) == 4
    assert parts[1].isdigit() and parts[2].isdigit()
    assert hacs["render_readme"] is True


def test_strings_and_english_translation_are_identical_json():
    strings = (COMPONENT / "strings.json").read_bytes()
    english = (COMPONENT / "translations" / "en.json").read_bytes()

    assert strings == english
    assert json.loads(strings) == json.loads(english)
    assert json.loads(strings)["title"] == "Edge Wi-Fi"


def test_translations_directory_ships_only_english():
    names = sorted(path.name for path in (COMPONENT / "translations").iterdir() if path.is_file())

    assert names == ["en.json"]


def _png_chunks(data):
    offset = 8
    while offset + 12 <= len(data):
        size = struct.unpack(">I", data[offset : offset + 4])[0]
        kind = data[offset + 4 : offset + 8]
        body = data[offset + 8 : offset + 8 + size]
        yield kind, body
        offset += 12 + size
        if kind == b"IEND":
            return


def test_brand_icon_is_a_clean_256_pixel_rgba_png():
    data = (COMPONENT / "brand" / "icon.png").read_bytes()

    assert data.startswith(b"\x89PNG\r\n\x1a\n")
    chunks = list(_png_chunks(data))
    assert chunks[0][0] == b"IHDR"
    width, height, depth, colour_type = struct.unpack(">IIBB", chunks[0][1][:10])
    assert (width, height) == (256, 256)
    assert depth == 8
    assert colour_type == 6
    metadata = {b"tEXt", b"iTXt", b"zTXt", b"eXIf"}
    assert metadata.isdisjoint({kind for kind, _body in chunks})
    assert chunks[-1][0] == b"IEND"


def test_hygiene_gate_passes_on_the_repository():
    result = subprocess.run(
        [sys.executable, str(SCRIPTS / "check_hygiene.py"), "--all"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert "passed" in result.stdout


def test_bounds_parity_holds_across_python_ucode_and_frontend():
    parity = _load_script("check_bounds_parity")

    errors, verified = parity.check(ROOT)

    assert errors == []
    assert verified


def test_hygiene_gate_catches_private_key_material():
    gate = _load_script("check_hygiene")
    text = "-----BEGIN " + "RSA PRIVATE KEY-----"

    findings = gate.scan("synthetic.txt", text, gate.rules())

    assert any(finding.rule == "private-key" for finding in findings)


def test_hygiene_gate_catches_real_mac_addresses():
    gate = _load_script("check_hygiene")
    text = "device " + ":".join(("aa", "bb", "cc", "dd", "ee", "ff"))

    findings = gate.scan("synthetic.txt", text, gate.rules())

    assert any(finding.rule == "mac-address" for finding in findings)


def test_hygiene_gate_catches_private_lan_addresses():
    gate = _load_script("check_hygiene")
    text = "host " + ".".join(("10", "0", "0", "7"))

    findings = gate.scan("synthetic.txt", text, gate.rules())

    assert any(finding.rule == "lan-address" for finding in findings)


def test_hygiene_rules_stay_generic_without_owner_specific_tokens(monkeypatch):
    gate = _load_script("check_hygiene")
    monkeypatch.delenv(gate.DENYLIST_ENV, raising=False)

    names = {rule.name for rule in gate.rules()}

    assert gate.DENYLIST_ENV == "EDGE_WIFI_PRIVATE_DENYLIST"
    assert "private-denylist" not in names
    assert {
        "private-host",
        "private-domain",
        "private-os",
        "private-addon",
        "private-path",
        "private-mail",
        "private-network",
        "private-mesh",
    }.isdisjoint(names)


def test_hygiene_gate_catches_tokens_from_the_private_denylist(monkeypatch):
    gate = _load_script("check_hygiene")
    monkeypatch.setenv(
        gate.DENYLIST_ENV,
        "Synthetic-House" + "\n" + "synthetic-garden,ThirdLabel",
    )

    findings = gate.scan(
        "synthetic.txt",
        "host SYNTHETIC-HOUSE and synthetic-garden and thirdlabel",
        gate.rules(),
    )

    assert [finding.rule for finding in findings] == ["private-denylist"] * 3


def test_gitattributes_marks_png_binary_and_enforces_lf():
    path = ROOT / ".gitattributes"
    assert path.is_file()
    rules = [
        line.split("#", 1)[0].strip() for line in path.read_text(encoding="utf-8").splitlines()
    ]
    rules = [rule for rule in rules if rule]
    assert any(rule.split() == ["*.png", "binary"] for rule in rules)
    assert any("eol=lf" in rule.split() for rule in rules)
    assert _git_attribute("binary", "custom_components/edge_wifi/brand/icon.png") == "set"
    assert _git_attribute("eol", "tests/test_hygiene_and_packaging.py") == "lf"


def _git_attribute(attribute, relative):
    result = subprocess.run(
        ["git", "-C", str(ROOT), "check-attr", attribute, "--", relative],
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout.strip().rsplit(": ", 1)[-1]


def test_hygiene_gate_allows_documentation_values():
    gate = _load_script("check_hygiene")
    text = "device 02:00:00:00:00:01 host 192.0.2.10"

    findings = gate.scan("synthetic.txt", text, gate.rules())

    assert findings == []


def test_hygiene_gate_rejects_sensitive_paths():
    gate = _load_script("check_hygiene")

    assert gate.path_findings("secrets.yaml")[0].rule == "forbidden-path"
    assert gate.path_findings(".storage/edge_wifi")[0].rule == "forbidden-path"
