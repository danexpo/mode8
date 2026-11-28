// Mode 8 Studio — pure pixel helpers (no DOM). Shared by the editor and testable under Node.

export const ZOOM_LEVELS = [2, 4, 6, 8, 12, 16, 24];

export const BAYER2 = [
  [0, 2],
  [3, 1],
];

export const BAYER4 = [
  [0, 8, 2, 10],
  [12, 4, 14, 6],
  [3, 11, 1, 9],
  [15, 7, 13, 5],
];

// Same table the backend uses for part overlays (id 1 -> first entry).
const PART_COLORS = [
  [230, 60, 60], [60, 160, 230], [250, 200, 40], [70, 200, 90], [190, 90, 220], [250, 130, 30],
  [40, 210, 200], [240, 100, 170], [150, 200, 40], [120, 120, 250], [200, 150, 100], [255, 255, 255],
  [100, 60, 200], [0, 140, 110], [180, 30, 90], [130, 130, 130],
];

export function partColor(id) {
  if (id <= 0) return [0, 0, 0];
  if (id <= PART_COLORS.length) return PART_COLORS[id - 1];
  const hue = (id * 47) % 360;
  return hslToRgb(hue, 0.7, 0.6);
}

function hslToRgb(h, s, l) {
  const k = (n) => (n + h / 30) % 12;
  const a = s * Math.min(l, 1 - l);
  const f = (n) => l - a * Math.max(-1, Math.min(k(n) - 3, Math.min(9 - k(n), 1)));
  return [Math.round(f(0) * 255), Math.round(f(8) * 255), Math.round(f(4) * 255)];
}

/** True when the ordered-dither pattern selects the primary color at (x, y). */
export function ditherPick(x, y, size, level) {
  if (size === 2) return BAYER2[y & 1][x & 1] < level;
  return BAYER4[y & 3][x & 3] < level;
}

/** Bresenham line; calls fn(x, y) for every pixel including both endpoints. */
export function bresenham(x0, y0, x1, y1, fn) {
  let dx = Math.abs(x1 - x0);
  let dy = -Math.abs(y1 - y0);
  const sx = x0 < x1 ? 1 : -1;
  const sy = y0 < y1 ? 1 : -1;
  let err = dx + dy;
  for (;;) {
    fn(x0, y0);
    if (x0 === x1 && y0 === y1) break;
    const e2 = 2 * err;
    if (e2 >= dy) { err += dy; x0 += sx; }
    if (e2 <= dx) { err += dx; y0 += sy; }
  }
}

/** Rectangle between two corners (inclusive); outline or filled. */
export function rectPixels(x0, y0, x1, y1, filled, fn) {
  const ax = Math.min(x0, x1), bx = Math.max(x0, x1);
  const ay = Math.min(y0, y1), by = Math.max(y0, y1);
  for (let y = ay; y <= by; y++) {
    for (let x = ax; x <= bx; x++) {
      if (filled || y === ay || y === by || x === ax || x === bx) fn(x, y);
    }
  }
}

/**
 * Contiguous 4-way flood region. `same(i, seedIndex)` compares pixel index i to the seed.
 * Returns an Int32Array of the pixel indices in the region.
 */
export function floodRegion(w, h, sx, sy, same) {
  if (sx < 0 || sy < 0 || sx >= w || sy >= h) return new Int32Array(0);
  const seed = sy * w + sx;
  const seen = new Uint8Array(w * h);
  const stack = new Int32Array(w * h);
  const out = new Int32Array(w * h);
  let sp = 0, n = 0;
  stack[sp++] = seed;
  seen[seed] = 1;
  while (sp > 0) {
    const i = stack[--sp];
    out[n++] = i;
    const x = i % w;
    if (x > 0 && !seen[i - 1] && same(i - 1, seed)) { seen[i - 1] = 1; stack[sp++] = i - 1; }
    if (x < w - 1 && !seen[i + 1] && same(i + 1, seed)) { seen[i + 1] = 1; stack[sp++] = i + 1; }
    if (i >= w && !seen[i - w] && same(i - w, seed)) { seen[i - w] = 1; stack[sp++] = i - w; }
    if (i < w * (h - 1) && !seen[i + w] && same(i + w, seed)) { seen[i + w] = 1; stack[sp++] = i + w; }
  }
  return out.subarray(0, n);
}

export function bytesToB64(bytes) {
  let s = '';
  const CH = 0x8000;
  for (let i = 0; i < bytes.length; i += CH) {
    s += String.fromCharCode.apply(null, bytes.subarray(i, i + CH));
  }
  return btoa(s);
}

export function b64ToBytes(b64) {
  const s = atob(b64);
  const out = new Uint8Array(s.length);
  for (let i = 0; i < s.length; i++) out[i] = s.charCodeAt(i);
  return out;
}

export function rgbToHex(r, g, b) {
  return '#' + [r, g, b].map((v) => v.toString(16).padStart(2, '0')).join('');
}

export function hexToRgb(hex) {
  const m = /^#?([0-9a-f]{6})$/i.exec(String(hex).trim());
  if (!m) return null;
  const n = parseInt(m[1], 16);
  return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
}

/** Index of the nearest color in `colors` ([[r,g,b],...]) using the redmean metric. */
export function nearestColor(colors, r, g, b) {
  let best = -1, bestD = Infinity;
  for (let i = 0; i < colors.length; i++) {
    const c = colors[i];
    const rm = (c[0] + r) / 2;
    const dr = c[0] - r, dg = c[1] - g, db = c[2] - b;
    const d = (2 + rm / 256) * dr * dr + 4 * dg * dg + (2 + (255 - rm) / 256) * db * db;
    if (d < bestD) { bestD = d; best = i; }
  }
  return best;
}

/** Unique opaque colors in an RGBA buffer, capped at `limit`. Returns [[r,g,b],...]. */
export function uniqueColors(rgba, limit = 64) {
  const seen = new Set();
  const out = [];
  for (let i = 0; i < rgba.length; i += 4) {
    if (rgba[i + 3] === 0) continue;
    const key = (rgba[i] << 16) | (rgba[i + 1] << 8) | rgba[i + 2];
    if (seen.has(key)) continue;
    seen.add(key);
    out.push([rgba[i], rgba[i + 1], rgba[i + 2]]);
    if (out.length >= limit) break;
  }
  return out;
}

export function buffersEqual(a, b) {
  if (a.length !== b.length) return false;
  for (let i = 0; i < a.length; i++) if (a[i] !== b[i]) return false;
  return true;
}

/** Group frame names into animations by stripping extension and trailing _N. */
export function animationOf(frameName) {
  return String(frameName).replace(/\.png$/i, '').replace(/_\d+$/, '');
}
