"""The standalone QR encoder (`frontend/qr.js`) under Node and zbarimg.

The matrix and SVG assertions run whenever Node is available.  The round-trip
decoder assertions additionally need `zbarimg`.  A CI run where either tool is
missing fails loudly through `test_qr_tools_available_in_ci` instead of silently
skipping coverage, and the individual tests still skip cleanly on a developer
machine that has not installed the optional tools.
"""

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
QR = ROOT / "custom_components/edge_wifi/frontend/qr.js"

VERSION_LENGTHS = [14, 26, 42, 62, 84, 106, 122, 152, 180, 213]
VERSION_SIZES = [21, 25, 29, 33, 37, 41, 45, 49, 53, 57]

NODE = shutil.which("node")
ZBAR = shutil.which("zbarimg")
needs_node = pytest.mark.skipif(not NODE, reason="node is needed")
needs_zbar = pytest.mark.skipif(not ZBAR, reason="zbarimg is needed")


def ci_enabled() -> bool:
    return bool(os.environ.get("CI"))


def test_qr_tools_available_in_ci():
    """Fail CI when the QR tooling is missing instead of skipping its coverage."""
    if not ci_enabled():
        return
    missing = [name for name in ("node", "zbarimg") if not shutil.which(name)]
    assert not missing, (
        "CI requires node and zbarimg so QR coverage never silently skips; missing: "
        + ", ".join(missing)
    )


PROBE = r"""
import { readFileSync, writeFileSync } from "node:fs";
import { qrMatrix, qrSvg, qrToCanvas, wifiText } from "./qr.mjs";

const source = readFileSync("./qr.mjs", "utf8");
const result = {};

const BLOCKS = [
  null,
  [10, [1, 16]],
  [16, [1, 28]],
  [26, [1, 44]],
  [18, [2, 32]],
  [24, [2, 43]],
  [16, [4, 27]],
  [18, [4, 31]],
  [22, [2, 38], [2, 39]],
  [22, [3, 36], [2, 37]],
  [26, [4, 43], [1, 44]],
];

const ALIGNMENT = [
  null, [], [6, 18], [6, 22], [6, 26], [6, 30], [6, 34],
  [6, 22, 38], [6, 24, 42], [6, 26, 46], [6, 28, 50],
];

const MASK_FUNCTIONS = [
  (x, y) => (x + y) % 2 === 0,
  (x, y) => y % 2 === 0,
  x => x % 3 === 0,
  (x, y) => (x + y) % 3 === 0,
  (x, y) => (Math.floor(x / 3) + Math.floor(y / 2)) % 2 === 0,
  (x, y) => (x * y) % 2 + (x * y) % 3 === 0,
  (x, y) => ((x * y) % 2 + (x * y) % 3) % 2 === 0,
  (x, y) => ((x + y) % 2 + (x * y) % 3) % 2 === 0,
];

// Decode the leading data bits of a matrix so the test can prove the UTF-8 ECI
// header is present rather than only inferring it from the chosen version.
function leadingDataBits(matrix) {
  const size = matrix.length;
  const version = (size - 17) / 4;
  const formatPositions = [];
  for (let i = 0; i <= 5; i++) formatPositions.push([8, i]);
  formatPositions.push([8, 7], [8, 8], [7, 8]);
  for (let i = 9; i < 15; i++) formatPositions.push([14 - i, 8]);
  let format = 0;
  formatPositions.forEach(([x, y], index) => {
    if (matrix[y][x]) format |= 1 << index;
  });
  format ^= 0x5412;
  const mask = (format >> 10) & 0x7;

  const fixed = Array.from({ length: size }, () => new Array(size).fill(false));
  const mark = (x, y) => { fixed[y][x] = true; };
  for (let i = 0; i < size; i++) { mark(6, i); mark(i, 6); }
  for (const [centerX, centerY] of [[3, 3], [size - 4, 3], [3, size - 4]]) {
    for (let dy = -4; dy <= 4; dy++) {
      for (let dx = -4; dx <= 4; dx++) {
        const x = centerX + dx;
        const y = centerY + dy;
        if (x >= 0 && x < size && y >= 0 && y < size) mark(x, y);
      }
    }
  }
  const alignment = ALIGNMENT[version] ?? [];
  const first = alignment[0];
  const last = alignment.at(-1);
  for (const x of alignment) {
    for (const y of alignment) {
      const overlapsFinder =
        (x === first && (y === first || y === last)) || (x === last && y === first);
      if (overlapsFinder) continue;
      for (let dy = -2; dy <= 2; dy++) {
        for (let dx = -2; dx <= 2; dx++) mark(x + dx, y + dy);
      }
    }
  }
  for (let i = 0; i <= 5; i++) mark(8, i);
  mark(8, 7);
  mark(8, 8);
  mark(7, 8);
  for (let i = 9; i < 15; i++) mark(14 - i, 8);
  for (let i = 0; i < 8; i++) mark(size - 1 - i, 8);
  for (let i = 8; i < 15; i++) mark(8, size - 15 + i);
  mark(8, size - 8);
  if (version >= 7) {
    for (let i = 0; i < 18; i++) {
      const x = size - 11 + i % 3;
      const y = Math.floor(i / 3);
      mark(x, y);
      mark(y, x);
    }
  }

  const maskFunction = MASK_FUNCTIONS[mask];
  const stream = [];
  let value = 0;
  let count = 0;
  for (let right = size - 1; right >= 1; right -= 2) {
    if (right === 6) right = 5;
    const upwards = ((right + 1) & 2) === 0;
    for (let row = 0; row < size; row++) {
      const y = upwards ? size - 1 - row : row;
      for (let x = right; x >= right - 1; x--) {
        if (fixed[y][x]) continue;
        value = (value << 1) | (matrix[y][x] !== maskFunction(x, y) ? 1 : 0);
        if (++count === 8) {
          stream.push(value);
          value = 0;
          count = 0;
        }
      }
    }
  }

  const [, ...groups] = BLOCKS[version];
  const sizes = [];
  for (const [blockCount, blockSize] of groups) {
    for (let i = 0; i < blockCount; i++) sizes.push(blockSize);
  }
  const capacity = sizes.reduce((sum, blockSize) => sum + blockSize, 0);
  const dataStream = stream.slice(0, capacity);
  const blocks = sizes.map(() => []);
  let index = 0;
  const longest = Math.max(...sizes);
  for (let i = 0; i < longest; i++) {
    for (let block = 0; block < sizes.length; block++) {
      if (i < sizes[block]) blocks[block].push(dataStream[index++]);
    }
  }
  const data = blocks.flat();
  const header = data.slice(0, 4)
    .map(byte => byte.toString(2).padStart(8, "0"))
    .join("");
  return { mask, header: header.slice(0, 16) };
}

result.wifi = [
  wifiText('Net;WORK:"IoT"', 'pa\\ss,word'),
  wifiText("plain", "simple"),
  wifiText('semi;colon', 'comma,value'),
  wifiText('back\\slash', 'quote"value'),
];

const versionLengths = JSON.parse(process.argv[2]);
result.matrices = versionLengths.map(length => {
  const matrix = qrMatrix("a".repeat(length));
  return matrix && {
    size: matrix.length,
    rows: matrix.map(row => row.map(cell => (cell ? "1" : "0")).join("")),
  };
});
result.oneAbove = versionLengths.map(length => qrMatrix("a".repeat(length + 1))?.length ?? null);
result.empty = qrMatrix("");
result.tooLong = qrMatrix("x".repeat(214));
result.utf8Boundary = {
  asciiV1: qrMatrix("a".repeat(14))?.length ?? null,
  v1: qrMatrix("é".repeat(7))?.length ?? null,
  v2: qrMatrix("é".repeat(8))?.length ?? null,
  max: qrMatrix("é".repeat(106))?.length ?? null,
  over: qrMatrix("é".repeat(107))?.length ?? null,
};

const wifiUtf8 = wifiText("Ioé", "01234567890123456789");
const wifiUtf8Matrix = qrMatrix(wifiUtf8);
result.utf8Eci = {
  bytes: new TextEncoder().encode(wifiUtf8).length,
  size: wifiUtf8Matrix?.length ?? null,
  version: wifiUtf8Matrix ? (wifiUtf8Matrix.length - 17) / 4 : null,
  header: wifiUtf8Matrix ? leadingDataBits(wifiUtf8Matrix).header : null,
};

const nonAscii = length => "é" + "a".repeat(length - 2);
result.capacity = {
  asciiMax: qrMatrix("a".repeat(213))?.length ?? null,
  asciiOver: qrMatrix("a".repeat(214))?.length ?? null,
  utf8Max: qrMatrix(nonAscii(212))?.length ?? null,
  utf8Over: qrMatrix(nonAscii(213))?.length ?? null,
};

result.deterministic = JSON.stringify(qrMatrix("deterministic payload"))
  === JSON.stringify(qrMatrix("deterministic payload"));

const created = [];
globalThis.document = {
  createElementNS(namespace, tag) {
    const node = {
      namespace, tag, attributes: {}, children: [],
      setAttribute(name, value) { this.attributes[name] = String(value); },
      append(...children) { this.children.push(...children); },
    };
    created.push(node);
    return node;
  },
};
function snapshot(node) {
  return {
    namespace: node.namespace,
    tag: node.tag,
    attributes: node.attributes,
    children: node.children.map(snapshot),
  };
}

const svg = qrSvg("x");
result.svg = svg && snapshot(svg);
const scaled = qrSvg("x", 9);
result.scaledWidth = scaled?.attributes.width ?? null;
result.svgEmpty = qrSvg("");
result.svgTooLong = qrSvg("x".repeat(214));

let painted = 0;
const canvas = {
  width: 0, height: 0,
  getContext() {
    return {
      fillStyle: "",
      fillRect(x, y, width, height) {
        painted += width * height;
        if (this.fillStyle === "#000") canvas.darkPixels = (canvas.darkPixels || 0) + 1;
      },
    };
  },
};
const canvasMatrix = qrMatrix("canvas");
qrToCanvas(canvasMatrix, canvas, 3);
result.canvas = {
  width: canvas.width,
  height: canvas.height,
  darkModules: canvas.darkPixels || 0,
  expectedDark: canvasMatrix.flat().filter(Boolean).length,
};

result.usesInnerHtml = source.includes("innerHTML");
console.log(JSON.stringify(result));

if (process.argv[3]) {
  const jobs = JSON.parse(readFileSync(process.argv[3], "utf8"));
  const quiet = 4, scale = 4;
  jobs.forEach((job, index) => {
    const matrix = qrMatrix(job.text);
    if (!matrix) throw new Error(`job ${index} did not encode`);
    const size = (matrix.length + 2 * quiet) * scale;
    let pgm = `P2\n${size} ${size}\n255\n`;
    for (let y = 0; y < size; y++) {
      const row = [];
      for (let x = 0; x < size; x++) {
        const my = Math.floor(y / scale) - quiet;
        const mx = Math.floor(x / scale) - quiet;
        row.push(my >= 0 && mx >= 0 && my < matrix.length && mx < matrix.length
          && matrix[my][mx] ? 0 : 255);
      }
      pgm += row.join(" ") + "\n";
    }
    writeFileSync(job.path, pgm);
  });
}
"""


def run_probe(tmp_path, jobs=None):
    shutil.copyfile(QR, tmp_path / "qr.mjs")
    (tmp_path / "probe.mjs").write_text(PROBE)
    jobs_file = None
    if jobs is not None:
        jobs_file = tmp_path / "jobs.json"
        jobs_file.write_text(json.dumps(jobs))
    command = ["node", "probe.mjs", json.dumps(VERSION_LENGTHS)]
    if jobs_file is not None:
        command.append(str(jobs_file))
    completed = subprocess.run(
        command, cwd=tmp_path, check=False, capture_output=True, text=True, timeout=120
    )
    assert completed.returncode == 0, completed.stderr
    return json.loads(completed.stdout)


@needs_node
def test_wifi_text_escapes_every_delimiter(tmp_path):
    result = run_probe(tmp_path)
    assert result["wifi"] == [
        'WIFI:T:WPA;S:Net\\;WORK\\:\\"IoT\\";P:pa\\\\ss\\,word;;',
        "WIFI:T:WPA;S:plain;P:simple;;",
        "WIFI:T:WPA;S:semi\\;colon;P:comma\\,value;;",
        'WIFI:T:WPA;S:back\\\\slash;P:quote\\"value;;',
    ]


@needs_node
def test_every_version_has_the_exact_matrix_size(tmp_path):
    result = run_probe(tmp_path)
    for expected, matrix in zip(VERSION_SIZES, result["matrices"], strict=True):
        assert matrix is not None
        assert matrix["size"] == expected
        assert len(matrix["rows"]) == expected
        assert all(len(row) == expected for row in matrix["rows"])


@needs_node
def test_one_more_byte_moves_to_the_next_version(tmp_path):
    result = run_probe(tmp_path)
    assert result["oneAbove"] == [*VERSION_SIZES[1:], None]


@needs_node
def test_byte_capacity_boundaries_use_utf8_length(tmp_path):
    result = run_probe(tmp_path)
    assert result["utf8Boundary"] == {
        "asciiV1": 21,
        "v1": 25,
        "v2": 25,
        "max": 57,
        "over": None,
    }
    # Seven accented characters are fourteen UTF-8 bytes, but the 12-bit
    # UTF-8 ECI segment pushes them past version 1 (fourteen ASCII bytes fit).
    assert result["utf8Boundary"]["v1"] > result["utf8Boundary"]["asciiV1"]
    assert result["empty"] is None
    assert result["tooLong"] is None


@needs_node
def test_utf8_payload_carries_the_eci_header_and_upgrades_the_version(tmp_path):
    result = run_probe(tmp_path)
    payload = result["utf8Eci"]
    assert payload["bytes"] == 42
    # Without the ECI segment this payload fits version 3 (29 modules).  The
    # encoder must reserve the 12 extra bits and move to version 4 (33 modules)
    # rather than silently drop the ECI header.
    assert payload["version"] == 4
    assert payload["size"] == VERSION_SIZES[3]
    # ECI mode 0111, UTF-8 assignment 00011010, then byte mode 0100.
    assert payload["header"] == "0111000110100100"


@needs_node
def test_version_ten_ascii_capacity_is_213_bytes(tmp_path):
    capacity = run_probe(tmp_path)["capacity"]
    assert capacity["asciiMax"] == VERSION_SIZES[9]
    assert capacity["asciiOver"] is None


@needs_node
def test_version_ten_utf8_capacity_reserves_the_eci_header(tmp_path):
    capacity = run_probe(tmp_path)["capacity"]
    # 212 UTF-8 bytes plus the ECI and length segments exactly fill version 10;
    # 213 UTF-8 bytes need 1736 bits and must be rejected rather than emitted
    # without the ECI header.
    assert capacity["utf8Max"] == VERSION_SIZES[9]
    assert capacity["utf8Over"] is None


@needs_node
def test_matrix_is_deterministic(tmp_path):
    assert run_probe(tmp_path)["deterministic"] is True


@needs_node
def test_svg_is_data_only_with_a_four_module_quiet_zone(tmp_path):
    result = run_probe(tmp_path)
    assert result["usesInnerHtml"] is False
    svg = result["svg"]
    assert svg["tag"] == "svg"
    assert svg["namespace"] == "http://www.w3.org/2000/svg"
    assert svg["attributes"]["viewBox"] == "0 0 29 29"
    assert svg["attributes"]["width"] == "174"
    assert svg["attributes"]["height"] == "174"
    assert svg["attributes"]["shape-rendering"] == "crispEdges"
    rect, path = svg["children"]
    assert (rect["tag"], rect["attributes"]["fill"]) == ("rect", "#fff")
    assert (rect["attributes"]["width"], rect["attributes"]["height"]) == ("29", "29")
    assert (path["tag"], path["attributes"]["fill"]) == ("path", "#000")
    coordinates = [
        (int(x), int(y)) for x, y in re.findall(r"M(\d+) (\d+)", path["attributes"]["d"])
    ]
    assert coordinates
    assert min(min(pair) for pair in coordinates) == 4
    assert max(max(pair) for pair in coordinates) == 24
    assert result["scaledWidth"] == "261"
    assert result["svgEmpty"] is None
    assert result["svgTooLong"] is None


@needs_node
def test_canvas_renderer_is_whole_pixel_black_on_white(tmp_path):
    result = run_probe(tmp_path)
    canvas = result["canvas"]
    assert canvas["width"] == (21 + 8) * 3
    assert canvas["height"] == canvas["width"]
    assert canvas["darkModules"] == canvas["expectedDark"]


TEXT_ALPHABET = "abcdefghijkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def payload(length: int) -> str:
    return (TEXT_ALPHABET * ((length // len(TEXT_ALPHABET)) + 1))[:length]


@needs_node
@needs_zbar
def test_versions_round_trip_through_zbar(tmp_path):
    texts = {length: payload(length) for length in VERSION_LENGTHS}
    jobs = [
        {"text": text, "path": str(tmp_path / f"v{length}.pgm")} for length, text in texts.items()
    ]
    run_probe(tmp_path, jobs)
    for length in VERSION_LENGTHS:
        decoded = (
            subprocess.run(
                ["zbarimg", "-q", "--raw", "-Sbinary", str(tmp_path / f"v{length}.pgm")],
                check=True,
                capture_output=True,
                timeout=60,
            )
            .stdout.decode("utf-8")
            .rstrip("\n")
        )
        assert decoded == texts[length]


@needs_node
@needs_zbar
def test_escaped_wifi_and_utf8_round_trip_through_zbar(tmp_path):
    wifi = 'WIFI:T:WPA;S:Net\\;WORK\\:\\"IoT\\";P:pa\\\\ss\\,word-é;;'
    payloads = [
        ("wifi", wifi),
        ("utf8", "Café ☕ Ünïcode — 192.0.2.1"),
        ("eci", "WIFI:T:WPA;S:Ioé;P:01234567890123456789;;"),
        ("spaces", "  leading and trailing  "),
    ]
    jobs = [{"text": text, "path": str(tmp_path / f"{name}.pgm")} for name, text in payloads]
    run_probe(tmp_path, jobs)
    for name, expected in payloads:
        decoded = (
            subprocess.run(
                ["zbarimg", "-q", "--raw", "-Sbinary", str(tmp_path / f"{name}.pgm")],
                check=True,
                capture_output=True,
                timeout=60,
            )
            .stdout.decode("utf-8")
            .rstrip("\n")
        )
        assert decoded == expected
