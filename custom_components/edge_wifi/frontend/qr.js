// Byte-mode QR encoding, error correction M, versions 1 to 10.

// Each version lists the ECC codewords per block and groups of equal data block size.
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

const EXP = new Uint8Array(512);
const LOG = new Uint8Array(256);
for (let exponent = 0, value = 1; exponent < 255; exponent++) {
  EXP[exponent] = value;
  LOG[value] = exponent;
  value = (value << 1) ^ (value & 0x80 ? 0x11d : 0);
}
for (let exponent = 255; exponent < EXP.length; exponent++) {
  EXP[exponent] = EXP[exponent - 255];
}

const multiply = (a, b) => a && b ? EXP[LOG[a] + LOG[b]] : 0;
const bit = (value, position) => ((value >>> position) & 1) === 1;
const lengthBits = version => version < 10 ? 8 : 16;
const dataCapacity = groups => groups.reduce((sum, [count, size]) => sum + count * size, 0);

function reedSolomon(data, degree) {
  // Multiply by each root factor, with the highest coefficient first.
  let generator = [1];
  for (let i = 0; i < degree; i++) {
    const next = new Array(generator.length + 1).fill(0);
    generator.forEach((coefficient, j) => {
      next[j] ^= coefficient;
      next[j + 1] ^= multiply(coefficient, EXP[i]);
    });
    generator = next;
  }

  const remainder = new Array(degree).fill(0);
  for (const byte of data) {
    const factor = byte ^ remainder.shift();
    remainder.push(0);
    for (let j = 0; j < degree; j++) {
      remainder[j] ^= multiply(generator[j + 1], factor);
    }
  }
  return remainder;
}

function codewords(bytes, version, utf8Eci) {
  const [eccLength, ...groups] = BLOCKS[version];
  const capacity = dataCapacity(groups);
  const bits = [];
  const appendBits = (value, length) => {
    for (let i = length - 1; i >= 0; i--) bits.push((value >>> i) & 1);
  };

  if (utf8Eci) {
    appendBits(7, 4);   // ECI mode
    appendBits(26, 8);  // UTF-8 assignment
  }
  appendBits(4, 4);     // Byte mode
  appendBits(bytes.length, lengthBits(version));
  for (const byte of bytes) appendBits(byte, 8);
  appendBits(0, Math.min(4, capacity * 8 - bits.length));
  while (bits.length % 8) bits.push(0);

  const data = [];
  for (let offset = 0; offset < bits.length; offset += 8) {
    data.push(bits.slice(offset, offset + 8).reduce((value, nextBit) => (value << 1) | nextBit, 0));
  }
  for (let pad = 0xec; data.length < capacity; pad ^= 0xec ^ 0x11) data.push(pad);

  const blocks = [];
  let offset = 0;
  for (const [count, size] of groups) {
    for (let i = 0; i < count; i++, offset += size) {
      blocks.push(data.slice(offset, offset + size));
    }
  }
  const eccBlocks = blocks.map(block => reedSolomon(block, eccLength));
  const result = [];
  const longestBlock = Math.max(...blocks.map(block => block.length));
  for (let i = 0; i < longestBlock; i++) {
    for (const block of blocks) {
      if (i < block.length) result.push(block[i]);
    }
  }
  for (let i = 0; i < eccLength; i++) {
    for (const block of eccBlocks) result.push(block[i]);
  }
  return result;
}

const MASKS = [
  (x, y) => (x + y) % 2 === 0,
  (x, y) => y % 2 === 0,
  x => x % 3 === 0,
  (x, y) => (x + y) % 3 === 0,
  (x, y) => (Math.floor(x / 3) + Math.floor(y / 2)) % 2 === 0,
  (x, y) => (x * y) % 2 + (x * y) % 3 === 0,
  (x, y) => ((x * y) % 2 + (x * y) % 3) % 2 === 0,
  (x, y) => ((x + y) % 2 + (x * y) % 3) % 2 === 0,
];

function buildMatrix(version, data, mask) {
  const size = 17 + 4 * version;
  const dark = Array.from({ length: size }, () => new Array(size).fill(false));
  const fixed = Array.from({ length: size }, () => new Array(size).fill(false));
  const set = (x, y, on) => {
    dark[y][x] = on;
    fixed[y][x] = true;
  };

  // Draw the timing lines, then the finder patterns and separators at the corners.
  for (let i = 0; i < size; i++) {
    set(6, i, i % 2 === 0);
    set(i, 6, i % 2 === 0);
  }
  for (const [centerX, centerY] of [[3, 3], [size - 4, 3], [3, size - 4]]) {
    for (let dy = -4; dy <= 4; dy++) {
      for (let dx = -4; dx <= 4; dx++) {
        const x = centerX + dx;
        const y = centerY + dy;
        const distance = Math.max(Math.abs(dx), Math.abs(dy));
        if (x >= 0 && x < size && y >= 0 && y < size) {
          set(x, y, distance !== 2 && distance !== 4);
        }
      }
    }
  }

  const alignment = ALIGNMENT[version];
  const first = alignment[0];
  const last = alignment.at(-1);
  for (const x of alignment) {
    for (const y of alignment) {
      const overlapsFinder = (x === first && (y === first || y === last)) || (x === last && y === first);
      if (overlapsFinder) continue;
      for (let dy = -2; dy <= 2; dy++) {
        for (let dx = -2; dx <= 2; dx++) {
          set(x + dx, y + dy, Math.max(Math.abs(dx), Math.abs(dy)) !== 1);
        }
      }
    }
  }

  // The format bits contain level M (00) and the mask, protected by BCH(15,5).
  let remainder = mask;
  for (let i = 0; i < 10; i++) remainder = (remainder << 1) ^ ((remainder >>> 9) * 0x537);
  const format = ((mask << 10) | remainder) ^ 0x5412;
  for (let i = 0; i <= 5; i++) set(8, i, bit(format, i));
  set(8, 7, bit(format, 6));
  set(8, 8, bit(format, 7));
  set(7, 8, bit(format, 8));
  for (let i = 9; i < 15; i++) set(14 - i, 8, bit(format, i));
  for (let i = 0; i < 8; i++) set(size - 1 - i, 8, bit(format, i));
  for (let i = 8; i < 15; i++) set(8, size - 15 + i, bit(format, i));
  set(8, size - 8, true);
  if (version >= 7) {
    let versionRemainder = version;
    for (let i = 0; i < 12; i++) {
      versionRemainder = (versionRemainder << 1) ^ ((versionRemainder >>> 11) * 0x1f25);
    }
    const versionBits = (version << 12) | versionRemainder;
    for (let i = 0; i < 18; i++) {
      const x = size - 11 + i % 3;
      const y = Math.floor(i / 3);
      set(x, y, bit(versionBits, i));
      set(y, x, bit(versionBits, i));
    }
  }

  // Place data in column pairs, alternating the direction and skipping the timing column.
  let index = 0;
  for (let right = size - 1; right >= 1; right -= 2) {
    if (right === 6) right = 5;
    const upwards = ((right + 1) & 2) === 0;
    for (let row = 0; row < size; row++) {
      const y = upwards ? size - 1 - row : row;
      for (let x = right; x >= right - 1; x--) {
        if (fixed[y][x]) continue;
        const on = index < data.length * 8 && bit(data[index >>> 3], 7 - (index & 7));
        dark[y][x] = on !== MASKS[mask](x, y);
        index++;
      }
    }
  }
  return dark;
}

function maskPenalty(matrix) {
  const size = matrix.length;
  let score = 0;
  let darkCount = 0;
  const lines = [...matrix, ...matrix[0].map((_, x) => matrix.map(row => row[x]))];
  for (const line of lines) {
    // Alternate light and dark runs, starting with light even at a dark edge.
    const runs = [0];
    let dark = false;
    for (const module of line) {
      if (module !== dark) {
        runs.push(0);
        dark = module;
      }
      runs[runs.length - 1]++;
    }
    for (const length of runs) {
      if (length >= 5) score += length - 2;
    }
    // Treat the area beyond either edge as light for finder-like patterns.
    if (dark) runs.push(0);
    runs[0] += size;
    runs[runs.length - 1] += size;
    for (let i = 1; i + 5 < runs.length; i += 2) {
      const unit = runs[i];
      if (runs[i + 1] === unit && runs[i + 2] === 3 * unit &&
          runs[i + 3] === unit && runs[i + 4] === unit) {
        const before = runs[i - 1];
        const after = runs[i + 5];
        if (before >= 4 * unit && after >= unit) score += 40;
        if (after >= 4 * unit && before >= unit) score += 40;
      }
    }
  }
  for (let y = 0; y < size; y++) {
    for (let x = 0; x < size; x++) {
      const value = matrix[y][x];
      if (value) darkCount++;
      if (x + 1 < size && y + 1 < size &&
          value === matrix[y][x + 1] && value === matrix[y + 1][x] && value === matrix[y + 1][x + 1]) {
        score += 3;
      }
    }
  }
  const darkPercent = darkCount * 100 / (size * size);
  return score + 10 * Math.floor(Math.abs(darkPercent - 50) / 5);
}

// The module matrix (true = dark), or null for empty or oversized input.
export function qrMatrix(text) {
  if (typeof text !== "string" || !text.length || text.length > 213) return null;
  const bytes = new TextEncoder().encode(text);
  const utf8Eci = bytes.some(byte => byte >= 0x80);
  const payloadBits = version => bytes.length * 8 + 4 + lengthBits(version) + (utf8Eci ? 12 : 0);
  const version = BLOCKS.findIndex((spec, version) =>
    spec && dataCapacity(spec.slice(1)) * 8 >= payloadBits(version));
  if (version < 0) return null;
  const data = codewords(bytes, version, utf8Eci);
  let best = null;
  let bestScore = Infinity;
  for (let mask = 0; mask < MASKS.length; mask++) {
    const matrix = buildMatrix(version, data, mask);
    const score = maskPenalty(matrix);
    if (score < bestScore) {
      best = matrix;
      bestScore = score;
    }
  }
  return best;
}

// The "join this network" text phone cameras understand.
export function wifiText(ssid, key) {
  const escape = s => s.replace(/([\\;,:"])/g, "\\$1");
  return `WIFI:T:WPA;S:${escape(ssid)};P:${escape(key)};;`;
}

const QUIET_ZONE = 4;
const SVG_NS = "http://www.w3.org/2000/svg";

export function qrSvg(text, scale = 6) {
  const matrix = qrMatrix(text);
  if (!matrix) return null;
  const size = matrix.length + 2 * QUIET_ZONE;
  const svg = document.createElementNS(SVG_NS, "svg");
  svg.setAttribute("viewBox", `0 0 ${size} ${size}`);
  svg.setAttribute("width", String(size * scale));
  svg.setAttribute("height", String(size * scale));
  svg.setAttribute("shape-rendering", "crispEdges");

  const background = document.createElementNS(SVG_NS, "rect");
  background.setAttribute("width", String(size));
  background.setAttribute("height", String(size));
  background.setAttribute("fill", "#fff");

  const modules = document.createElementNS(SVG_NS, "path");
  let path = "";
  matrix.forEach((row, y) => row.forEach((dark, x) => {
    if (dark) path += `M${x + QUIET_ZONE} ${y + QUIET_ZONE}h1v1h-1z`;
  }));
  modules.setAttribute("d", path);
  modules.setAttribute("fill", "#000");
  svg.append(background, modules);
  return svg;
}

export function qrToCanvas(matrix, canvas, scale = 6) {
  if (!matrix?.length) return null;
  const pixels = Number.isFinite(scale) ? Math.max(1, Math.floor(scale)) : 6;
  canvas.width = canvas.height = (matrix.length + 2 * QUIET_ZONE) * pixels;
  const context = canvas.getContext("2d");
  if (!context) return null;

  context.fillStyle = "#fff";
  context.fillRect(0, 0, canvas.width, canvas.height);
  context.fillStyle = "#000";
  matrix.forEach((row, y) => row.forEach((dark, x) => {
    if (dark) context.fillRect((x + QUIET_ZONE) * pixels, (y + QUIET_ZONE) * pixels, pixels, pixels);
  }));
  return canvas;
}
