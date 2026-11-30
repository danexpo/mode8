// Mode 8 Studio — pure pixel helpers (no DOM). Shared by the editor and testable under Node.

/** Stepped zoom levels (sprite pixel -> CSS px), 1x to 64x. */
export const ZOOM_LEVELS = [1, 2, 3, 4, 6, 8, 12, 16, 24, 32, 48, 64];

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
 * Pixels of the ellipse inscribed in the box (x0, y0)-(x1, y1), outline or `filled`. The outline is
 * one pixel thick and 8-connected with no doubled corners (midpoint algorithm on the box), so circles
 * drawn at 1 px read as clean pixel art; even and odd box sizes are both exact.
 */
export function ellipsePixels(x0, y0, x1, y1, filled, fn) {
  const ax = Math.min(x0, x1), bx = Math.max(x0, x1);
  const ay = Math.min(y0, y1), by = Math.max(y0, y1);
  const w = bx - ax, hgt = by - ay;
  if (w < 2 || hgt < 2) {
    rectPixels(ax, ay, bx, by, true, fn);
    return;
  }
  // Rows: for each y, the horizontal extent of the ellipse (centre and radii on half-pixel grid).
  const cx = (ax + bx) / 2, cy = (ay + by) / 2;
  const rx = w / 2 + 0.5, ry = hgt / 2 + 0.5;
  const span = [];
  for (let y = ay; y <= by; y++) {
    const dy = (y - cy) / ry;
    const t = Math.max(0, 1 - dy * dy);
    const half = rx * Math.sqrt(t);
    let l = Math.round(cx - half + 0.5), r = Math.round(cx + half - 0.5);
    l = Math.max(ax, Math.min(l, Math.floor(cx)));
    r = Math.min(bx, Math.max(r, Math.ceil(cx)));
    span.push([l, r]);
  }
  const seen = new Set();
  const put = (x, y) => {
    const k = `${x},${y}`;
    if (seen.has(k)) return;
    seen.add(k);
    fn(x, y);
  };
  for (let i = 0; i < span.length; i++) {
    const y = ay + i;
    const [l, r] = span[i];
    if (filled) {
      for (let x = l; x <= r; x++) put(x, y);
      continue;
    }
    // The outline runs from this row's end to just short of the narrower neighbour's end, so it stays
    // 8-connected on the flat parts and one pixel wide on the steep ones.
    const prev = span[i - 1], next = span[i + 1];
    const innerL = Math.max(prev ? prev[0] : l, next ? next[0] : l);
    const innerR = Math.min(prev ? prev[1] : r, next ? next[1] : r);
    const endL = i === 0 || i === span.length - 1 ? r : Math.max(l, innerL - 1);
    const endR = i === 0 || i === span.length - 1 ? l : Math.min(r, innerR + 1);
    for (let x = l; x <= Math.max(l, endL); x++) put(x, y);
    for (let x = Math.min(r, endR); x <= r; x++) put(x, y);
  }
}

/**
 * `data` (w x h, `bpp` bytes per pixel) moved by (dx, dy); what moves off the canvas is dropped and the
 * uncovered area is transparent (0). The Move tool's preview; `shiftWrap` is the tiled variant.
 */
export function shiftClear(data, w, h, dx, dy, bpp = 4) {
  const out = new data.constructor(data.length);
  for (let y = 0; y < h; y++) {
    const ty = y + dy;
    if (ty < 0 || ty >= h) continue;
    const x0 = Math.max(0, -dx), x1 = Math.min(w, w - dx);
    if (x1 <= x0) continue;
    out.set(data.subarray((y * w + x0) * bpp, (y * w + x1) * bpp), (ty * w + x0 + dx) * bpp);
  }
  return out;
}

/**
 * Contiguous 4-way flood region. `same(i, seedIndex)` compares pixel index i to the seed.
 * With `wrap` the canvas is a torus (a seamless tile): neighbours carry on from the opposite edge.
 * Returns an Int32Array of the pixel indices in the region.
 */
export function floodRegion(w, h, sx, sy, same, wrap = false) {
  if (sx < 0 || sy < 0 || sx >= w || sy >= h) return new Int32Array(0);
  const seed = sy * w + sx;
  const seen = new Uint8Array(w * h);
  const stack = new Int32Array(w * h);
  const out = new Int32Array(w * h);
  const last = w * (h - 1);
  let sp = 0, n = 0;
  stack[sp++] = seed;
  seen[seed] = 1;
  const visit = (j) => {
    if (!seen[j] && same(j, seed)) { seen[j] = 1; stack[sp++] = j; }
  };
  while (sp > 0) {
    const i = stack[--sp];
    out[n++] = i;
    const x = i % w;
    if (x > 0) visit(i - 1);
    else if (wrap) visit(i + w - 1);
    if (x < w - 1) visit(i + 1);
    else if (wrap) visit(i - w + 1);
    if (i >= w) visit(i - w);
    else if (wrap) visit(i + last);
    if (i < last) visit(i + w);
    else if (wrap) visit(i - last);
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

// ---------------------------------------------------------------------------
// Rectangles: marquee select, clipboard, flips and wrap-shift.
// `bpp` is bytes per pixel — 4 for RGBA layers, 1 for indexed part maps. Rects are {x, y, w, h}.
// ---------------------------------------------------------------------------

/** `rect` clipped to a w×h canvas; `w` / `h` come back 0 when nothing overlaps. */
export function clipRect(rect, w, h) {
  const x0 = Math.max(0, rect.x), y0 = Math.max(0, rect.y);
  const x1 = Math.min(w, rect.x + rect.w), y1 = Math.min(h, rect.y + rect.h);
  return { x: x0, y: y0, w: Math.max(0, x1 - x0), h: Math.max(0, y1 - y0) };
}

/** Copy of the pixels under `rect` (rect.w × rect.h); anything off-canvas comes back transparent / 0. */
export function extractRect(data, w, h, rect, bpp = 4) {
  const out = new data.constructor(Math.max(0, rect.w) * Math.max(0, rect.h) * bpp);
  const c = clipRect(rect, w, h);
  for (let y = 0; y < c.h; y++) {
    const s = ((c.y + y) * w + c.x) * bpp;
    const d = ((c.y - rect.y + y) * rect.w + (c.x - rect.x)) * bpp;
    out.set(data.subarray(s, s + c.w * bpp), d);
  }
  return out;
}

/**
 * Write a rect.w × rect.h block `src` into `dst` at (rect.x, rect.y), clipped to the canvas.
 * With `skipTransparent`, source pixels with alpha 0 (RGBA) or id 0 (indexed) leave `dst` untouched.
 */
export function pasteRect(dst, w, h, src, rect, bpp = 4, skipTransparent = false) {
  const c = clipRect(rect, w, h);
  for (let y = 0; y < c.h; y++) {
    let s = ((c.y - rect.y + y) * rect.w + (c.x - rect.x)) * bpp;
    let d = ((c.y + y) * w + c.x) * bpp;
    if (!skipTransparent) {
      dst.set(src.subarray(s, s + c.w * bpp), d);
      continue;
    }
    for (let x = 0; x < c.w; x++, s += bpp, d += bpp) {
      if (src[s + bpp - 1] === 0) continue;
      for (let k = 0; k < bpp; k++) dst[d + k] = src[s + k];
    }
  }
  return dst;
}

/** Zero (fully transparent / unassigned) every pixel under `rect`, in place. */
export function clearRect(data, w, h, rect, bpp = 4) {
  const c = clipRect(rect, w, h);
  for (let y = 0; y < c.h; y++) {
    const s = ((c.y + y) * w + c.x) * bpp;
    data.fill(0, s, s + c.w * bpp);
  }
  return data;
}

/** Horizontally mirrored copy of an rw × rh block. */
export function flipRectH(src, rw, rh, bpp = 4) {
  const out = new src.constructor(src.length);
  for (let y = 0; y < rh; y++) {
    for (let x = 0; x < rw; x++) {
      const s = (y * rw + x) * bpp, d = (y * rw + (rw - 1 - x)) * bpp;
      for (let k = 0; k < bpp; k++) out[d + k] = src[s + k];
    }
  }
  return out;
}

/** Vertically mirrored copy of an rw × rh block. */
export function flipRectV(src, rw, rh, bpp = 4) {
  const out = new src.constructor(src.length);
  const row = rw * bpp;
  for (let y = 0; y < rh; y++) out.set(src.subarray(y * row, (y + 1) * row), (rh - 1 - y) * row);
  return out;
}

/** Copy of a w×h canvas shifted by (dx, dy) with wrap-around: what leaves one edge re-enters opposite. */
export function shiftWrap(data, w, h, dx, dy, bpp = 4) {
  const out = new data.constructor(data.length);
  if (w <= 0 || h <= 0) return out;
  const sx = ((dx % w) + w) % w, sy = ((dy % h) + h) % h;
  const row = w * bpp, head = (w - sx) * bpp;
  for (let y = 0; y < h; y++) {
    const s = y * row, d = ((y + sy) % h) * row;
    out.set(data.subarray(s, s + head), d + sx * bpp);
    out.set(data.subarray(s + head, s + row), d);
  }
  return out;
}

// ---------------------------------------------------------------------------
// Pixel-perfect strokes
// ---------------------------------------------------------------------------

/** True when b is the elbow of a 3-pixel "L": a–b and b–c touch edge-to-edge, a–c only diagonally. */
export function isLCorner(a, b, c) {
  const edge = (p, q) => Math.abs(p[0] - q[0]) + Math.abs(p[1] - q[1]) === 1;
  return edge(a, b) && edge(b, c) && a[0] !== c[0] && a[1] !== c[1];
}

/** A freehand path ([[x, y], ...]) with repeats and every L-corner elbow removed: no jaggy doubles. */
export function pixelPerfectPoints(points) {
  const out = [];
  for (const p of points) {
    const n = out.length;
    if (n && out[n - 1][0] === p[0] && out[n - 1][1] === p[1]) continue;
    if (n >= 2 && isLCorner(out[n - 2], out[n - 1], p)) out.pop();
    out.push(p);
  }
  return out;
}

// ---------------------------------------------------------------------------
// Color ramps: the shade brush steps along these and never leaves the palette.
// ---------------------------------------------------------------------------

const srgbToLinear = (v) => {
  const c = v / 255;
  return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
};

/** sRGB bytes -> OKLab [L, a, b] (L 0..1). */
export function rgbToOklab(r, g, b) {
  const lr = srgbToLinear(r), lg = srgbToLinear(g), lb = srgbToLinear(b);
  const l = Math.cbrt(0.4122214708 * lr + 0.5363325363 * lg + 0.0514459929 * lb);
  const m = Math.cbrt(0.2119034982 * lr + 0.6806995451 * lg + 0.1073969566 * lb);
  const s = Math.cbrt(0.0883024619 * lr + 0.2817188376 * lg + 0.6299787005 * lb);
  return [
    0.2104542553 * l + 0.793617785 * m - 0.0040720468 * s,
    1.9779984951 * l - 2.428592205 * m + 0.4505937099 * s,
    0.0259040371 * l + 0.7827717662 * m - 0.808675766 * s,
  ];
}

const NEUTRAL_CHROMA = 0.035;   // below this a color reads as grey and joins the neutral ramp
const RAMP_HUE_GAP = 28;        // degrees between hue neighbours that splits two ramps
const RAMP_HUE_SPAN = 52;       // widest hue range a single ramp may cover
const SHADE_HUE_BAND = 40;      // a lone color's shade steps stay within this many degrees of hue

const byLightness = (p, q) => p.L - q.L || p.key - q.key;

/** Unique non-black palette entries with their OKLab lightness, chroma and hue. */
function rampEntries(paletteColors) {
  const seen = new Set();
  const out = [];
  for (const c of paletteColors || []) {
    if (!c || c.length < 3) continue;
    const r = c[0] & 255, g = c[1] & 255, b = c[2] & 255;
    const key = (r << 16) | (g << 8) | b;
    if (key === 0 || seen.has(key)) continue;   // #000000 is the outline ink, never a shade
    seen.add(key);
    const [L, a, bb] = rgbToOklab(r, g, b);
    out.push({ rgb: [r, g, b], key, L, chroma: Math.hypot(a, bb), hue: ((Math.atan2(bb, a) * 180) / Math.PI + 360) % 360 });
  }
  return out;
}

/**
 * Group palette colors ([[r,g,b],...]) into shading ramps: one neutral ramp (greys) plus one ramp
 * per hue family, each sorted dark -> light by OKLab lightness. Pure black is left out of every ramp.
 */
export function buildColorRamps(paletteColors) {
  const entries = rampEntries(paletteColors);
  const neutrals = entries.filter((e) => e.chroma < NEUTRAL_CHROMA);
  const hued = entries.filter((e) => e.chroma >= NEUTRAL_CHROMA).sort((p, q) => p.hue - q.hue || p.key - q.key);
  const groups = neutrals.length ? [neutrals] : [];
  if (hued.length) {
    // Start walking the hue circle just after its widest gap so no ramp straddles the seam.
    let start = 0, widest = -1;
    for (let i = 0; i < hued.length; i++) {
      const prev = hued[(i - 1 + hued.length) % hued.length];
      const gap = (hued[i].hue - prev.hue + 360) % 360;
      if (gap > widest) { widest = gap; start = i; }
    }
    const origin = hued[start].hue;
    let bucket = [], first = 0, last = 0;
    for (let k = 0; k < hued.length; k++) {
      const e = hued[(start + k) % hued.length];
      const u = (e.hue - origin + 360) % 360;
      if (bucket.length && (u - last > RAMP_HUE_GAP || u - first > RAMP_HUE_SPAN)) {
        groups.push(bucket);
        bucket = [];
      }
      if (!bucket.length) first = u;
      bucket.push(e);
      last = u;
    }
    groups.push(bucket);
  }
  return groups.map((g) => g.sort(byLightness).map((e) => e.rgb));
}

/**
 * The palette color one ramp step darker (`delta` < 0) or lighter (`delta` > 0) than `rgb`.
 * An off-palette `rgb` first snaps to its nearest palette color. A color alone in its hue bucket
 * steps along the whole palette's lightness ramp instead. The ends of a ramp stay put, the result
 * is always a palette color, and it is never #000000 (a pure-black input is returned unchanged).
 */
export function stepShadeColor(paletteColors, rgb, delta) {
  const from = [rgb[0] & 255, rgb[1] & 255, rgb[2] & 255];
  const step = delta < 0 ? -1 : delta > 0 ? 1 : 0;
  if (from[0] === 0 && from[1] === 0 && from[2] === 0) return from;
  const ramps = buildColorRamps(paletteColors);
  if (!ramps.length) return from;

  let ramp = null, at = -1;
  const same = (c) => c[0] === from[0] && c[1] === from[1] && c[2] === from[2];
  for (const r of ramps) {
    const i = r.findIndex(same);
    if (i >= 0) { ramp = r; at = i; break; }
  }
  if (!ramp) {
    const [L, a, b] = rgbToOklab(from[0], from[1], from[2]);
    let best = Infinity;
    for (const r of ramps) {
      r.forEach((c, i) => {
        const o = rgbToOklab(c[0], c[1], c[2]);
        const d = (o[0] - L) ** 2 + (o[1] - a) ** 2 + (o[2] - b) ** 2;
        if (d < best) { best = d; ramp = r; at = i; }
      });
    }
  }
  if (ramp.length < 2) {
    // A lone color walks the palette's lightness ramp, but only through colors that keep its hue
    // (within SHADE_HUE_BAND degrees) or are neutral greys: shading never turns purple into blue.
    const anchor = ramp[at];
    const all = rampEntries(ramps.flat());
    const self = all.find((e) => e.rgb[0] === anchor[0] && e.rgb[1] === anchor[1] && e.rgb[2] === anchor[2]);
    const hueDist = (p, q) => Math.min(Math.abs(p - q), 360 - Math.abs(p - q));
    const keeps = (e) => e === self || e.chroma < NEUTRAL_CHROMA
      || (!!self && self.chroma >= NEUTRAL_CHROMA && hueDist(e.hue, self.hue) <= SHADE_HUE_BAND);
    ramp = all.filter(keeps).sort(byLightness).map((e) => e.rgb);
    at = ramp.findIndex((c) => c[0] === anchor[0] && c[1] === anchor[1] && c[2] === anchor[2]);
  }
  const to = ramp[Math.max(0, Math.min(ramp.length - 1, at + step))];
  return [to[0], to[1], to[2]];
}

// ---------------------------------------------------------------------------
// Ramp builder & palette remap: the palette editor's "+ Ramp" and the live palette-swap preview.
// ---------------------------------------------------------------------------

const linearToSrgb = (c) => {
  const v = c <= 0.0031308 ? 12.92 * c : 1.055 * c ** (1 / 2.4) - 0.055;
  return Math.max(0, Math.min(255, Math.round(v * 255)));
};

/** OKLab [L, a, b] -> linear-light sRGB [r, g, b]; channels fall outside 0..1 when out of gamut. */
function oklabToLinear(L, a, b) {
  const l = (L + 0.3963377774 * a + 0.2158037573 * b) ** 3;
  const m = (L - 0.1055613458 * a - 0.0638541728 * b) ** 3;
  const s = (L - 0.0894841775 * a - 1.291485548 * b) ** 3;
  return [
    4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s,
    -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s,
    -0.0041960863 * l - 0.7034186147 * m + 1.707614701 * s,
  ];
}

/** OKLCH (hue in degrees) -> sRGB bytes; chroma is reduced just far enough to fit the sRGB gamut. */
function oklchToRgb(L, chroma, hueDeg) {
  const h = (hueDeg * Math.PI) / 180;
  const ca = Math.cos(h), sb = Math.sin(h);
  const fits = (c) => oklabToLinear(L, c * ca, c * sb).every((v) => v >= -1e-4 && v <= 1 + 1e-4);
  let c = Math.max(0, chroma);
  if (!fits(c)) {
    let lo = 0, hi = c;
    for (let i = 0; i < 16; i++) {
      const mid = (lo + hi) / 2;
      if (fits(mid)) lo = mid;
      else hi = mid;
    }
    c = lo;
  }
  return oklabToLinear(L, c * ca, c * sb).map(linearToSrgb);
}

const RAMP_L_MIN = 0.16;        // darkest ramp step: a deep shade, never the outline black
const RAMP_L_MAX = 0.97;        // lightest ramp step: just under paper white
const RAMP_L_STEP = 0.13;       // OKLab lightness between neighbouring steps
const RAMP_COOL_HUE = 285;      // shadows drift toward blue-violet (OKLab hue, degrees)
const RAMP_WARM_HUE = 100;      // highlights drift toward warm yellow
const RAMP_CHANNEL_FLOOR = 8;   // no channel drops below this, so a step can never read as #000000

/**
 * A `steps`-color pixel-art shading ramp around `baseRgb`, sorted dark -> light, with classic hue
 * shifting: shadows drift cooler (toward blue-violet) and gain saturation, highlights drift warmer
 * (toward yellow) and lose a little. The base color keeps its place in the ramp. Every channel is
 * floored at 8, so no step is ever #000000 (which stays reserved for the outer outline).
 */
export function generateHueShiftedRamp(baseRgb, steps = 4) {
  const n = Math.max(1, Math.min(16, Math.floor(Number(steps)) || 4));
  const floor = (v) => Math.max(RAMP_CHANNEL_FLOOR, Math.min(255, Math.round(Number(v) || 0)));
  const src = Array.isArray(baseRgb) || ArrayBuffer.isView(baseRgb) ? baseRgb : [128, 128, 128];
  const base = [floor(src[0]), floor(src[1]), floor(src[2])];
  const [L, a, b] = rgbToOklab(base[0], base[1], base[2]);
  const chroma = Math.hypot(a, b);
  const neutral = chroma < 0.02;                       // greys have no hue of their own
  const hue = ((Math.atan2(b, a) * 180) / Math.PI + 360) % 360;

  // The base takes the slot that matches its own lightness: dark bases grow upward, light ones down.
  const span = RAMP_L_MAX - RAMP_L_MIN;
  const slot = Math.max(0, Math.min(n - 1, Math.round(((L - RAMP_L_MIN) / span) * (n - 1))));
  const darker = slot, lighter = n - 1 - slot;
  const stepDown = darker ? Math.max(0, Math.min(RAMP_L_STEP, (L - RAMP_L_MIN) / darker)) : 0;
  const stepUp = lighter ? Math.max(0, Math.min(RAMP_L_STEP, (RAMP_L_MAX - L) / lighter)) : 0;

  // Shadows reach blue-violet the classic way: yellows and reds through orange/crimson (falling
  // hue), greens and cyans through teal (rising hue). Highlights take the shortest arc to yellow.
  const coolDir = hue >= RAMP_COOL_HUE || hue <= 125 ? -1 : 1;
  const coolGap = coolDir < 0 ? (hue - RAMP_COOL_HUE + 360) % 360 : (RAMP_COOL_HUE - hue + 360) % 360;
  const warmDelta = ((RAMP_WARM_HUE - hue + 540) % 360) - 180;

  const out = [];
  for (let i = 0; i < n; i++) {
    const k = i - slot;
    if (k === 0) {
      out.push(base);
      continue;
    }
    const m = Math.abs(k);
    let rgb;
    if (k < 0) {
      const h = neutral ? RAMP_COOL_HUE : hue + coolDir * Math.min(coolGap, 10 * m);
      const c = neutral ? chroma + 0.012 * m : chroma * (1 + 0.08 * m);
      rgb = oklchToRgb(L - stepDown * m, c, h);
    } else {
      const h = neutral ? RAMP_WARM_HUE : hue + Math.sign(warmDelta) * Math.min(Math.abs(warmDelta), 8 * m);
      const c = neutral ? chroma + 0.01 * m : chroma * 0.86 ** m;
      rgb = oklchToRgb(L + stepUp * m, c, h);
    }
    out.push(rgb.map(floor));
  }
  const lightness = (c) => rgbToOklab(c[0], c[1], c[2])[0];
  return out.map((c, i) => ({ c, i, L: lightness(c) })).sort((p, q) => p.L - q.L || p.i - q.i).map((e) => e.c);
}

export const REMAP_METRICS = ['redmean', 'oklab'];

/** Typical gap between neighbouring palette colors (RGB units): scales the ordered-dither offsets. */
function ditherSpread(pal) {
  if (pal.length < 2) return 0;
  const nearest = pal.map((p, i) => {
    let best = Infinity;
    for (let j = 0; j < pal.length; j++) {
      if (j !== i) best = Math.min(best, Math.hypot(p[0] - pal[j][0], p[1] - pal[j][1], p[2] - pal[j][2]));
    }
    return best;
  }).sort((x, y) => x - y);
  const mid = nearest.length >> 1;
  return nearest.length % 2 ? nearest[mid] : (nearest[mid - 1] + nearest[mid]) / 2;
}

/**
 * A remapped copy of an RGBA buffer: every opaque (alpha >= 128), non-black pixel moves to its
 * nearest color in `paletteColors` ([[r,g,b],...]) under the `redmean` or `oklab` metric. Alpha is
 * never changed, and transparent pixels and the pure #000000 outline come back verbatim. The source
 * buffer is not modified. `opts.dither` ('bayer4' | 'bayer2', with `opts.width` = image width) adds
 * the same ordered dithering the server-side palette swap applies.
 */
export function remapRgbaToPalette(rgba, paletteColors, metric = 'redmean', opts = {}) {
  if (!REMAP_METRICS.includes(metric)) throw new RangeError(`unknown metric "${metric}"; expected redmean or oklab`);
  const out = new Uint8ClampedArray(rgba);
  // Duplicates are dropped up front: they never win a nearest-color match, but a repeated color
  // sits at distance 0 from its twin and would collapse the dither spread to nothing.
  const pal = [];
  const seen = new Set();
  for (const c of paletteColors || []) {
    if (!c || c.length < 3) continue;
    const rgb = [c[0] & 255, c[1] & 255, c[2] & 255];
    const key = (rgb[0] << 16) | (rgb[1] << 8) | rgb[2];
    if (seen.has(key)) continue;
    seen.add(key);
    pal.push(rgb);
  }
  if (!pal.length) return out;
  const useLab = metric === 'oklab';
  const labs = useLab ? pal.map((c) => rgbToOklab(c[0], c[1], c[2])) : null;

  const nearest = (r, g, b) => {
    let best = 0, bestD = Infinity;
    if (useLab) {
      const [L, A, B] = rgbToOklab(r, g, b);
      for (let i = 0; i < labs.length; i++) {
        const q = labs[i];
        const d = (q[0] - L) ** 2 + (q[1] - A) ** 2 + (q[2] - B) ** 2;
        if (d < bestD) { bestD = d; best = i; }
      }
    } else {
      for (let i = 0; i < pal.length; i++) {
        const q = pal[i];
        const rm = (r + q[0]) / 2;
        const dr = r - q[0], dg = g - q[1], db = b - q[2];
        const d = (2 + rm / 256) * dr * dr + 4 * dg * dg + (2 + (255 - rm) / 256) * db * db;
        if (d < bestD) { bestD = d; best = i; }
      }
    }
    return best;
  };

  const matrix = opts.dither === 'bayer4' ? BAYER4 : opts.dither === 'bayer2' ? BAYER2 : null;
  const width = matrix ? Math.max(1, opts.width | 0) : 1;
  const size = matrix ? matrix.length : 1;
  const spread = matrix ? ditherSpread(pal) : 0;
  const clamp = (v) => Math.max(0, Math.min(255, v));
  const memo = new Map();   // pixel art repeats a handful of colors: resolve each one once
  for (let i = 0, p = 0; i < out.length; i += 4, p++) {
    if (out[i + 3] < 128) continue;
    const r = out[i], g = out[i + 1], b = out[i + 2];
    if (r === 0 && g === 0 && b === 0) continue;
    const cell = matrix ? (Math.floor(p / width) % size) * size + ((p % width) % size) : 0;
    const key = (((r << 16) | (g << 8) | b) * 16) + cell;
    let idx = memo.get(key);
    if (idx === undefined) {
      if (matrix) {
        const off = ((matrix[Math.floor(cell / size)][cell % size] + 0.5) / (size * size) - 0.5) * spread;
        idx = nearest(clamp(r + off), clamp(g + off), clamp(b + off));
      } else {
        idx = nearest(r, g, b);
      }
      memo.set(key, idx);
    }
    const q = pal[idx];
    out[i] = q[0]; out[i + 1] = q[1]; out[i + 2] = q[2];
  }
  return out;
}
