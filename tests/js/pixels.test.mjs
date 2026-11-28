// Unit tests for the Studio's pure pixel helpers. Run with Node's built-in runner:
//   node --test tests/js/*.test.mjs
import test from 'node:test';
import assert from 'node:assert/strict';

import {
  shiftWrap,
  pixelPerfectPoints,
  remapRgbaToPalette,
  floodRegion,
  extractRect,
  pasteRect,
  flipRectH,
  flipRectV,
  buildColorRamps,
  stepShadeColor,
  generateHueShiftedRamp,
} from '../../mode8/studio/static/pixels.js';

// ---------------------------------------------------------------------------- helpers

/** 1-bpp w×h canvas whose pixel at index i holds i + 1 (so 0 never appears). */
const indexed = (w, h) => Uint8Array.from({ length: w * h }, (_, i) => i + 1);

/** RGBA buffer from [[r,g,b,a], ...]. */
const rgba = (pixels) => new Uint8ClampedArray(pixels.flat());

/** [[r,g,b,a], ...] view of an RGBA buffer. */
const pixelsOf = (buf) => {
  const out = [];
  for (let i = 0; i < buf.length; i += 4) out.push([buf[i], buf[i + 1], buf[i + 2], buf[i + 3]]);
  return out;
};

const sorted = (arr) => Array.from(arr).sort((a, b) => a - b);
const isBlack = (c) => c[0] === 0 && c[1] === 0 && c[2] === 0;

// ---------------------------------------------------------------------------- shiftWrap

test('shiftWrap: positive dx moves pixels right and wraps the right edge to the left', () => {
  const src = indexed(4, 1);                          // [1,2,3,4]
  assert.deepEqual(Array.from(shiftWrap(src, 4, 1, 1, 0, 1)), [4, 1, 2, 3]);
});

test('shiftWrap: negative dx moves pixels left and wraps the left edge to the right', () => {
  const src = indexed(4, 1);
  assert.deepEqual(Array.from(shiftWrap(src, 4, 1, -1, 0, 1)), [2, 3, 4, 1]);
  assert.deepEqual(Array.from(shiftWrap(src, 4, 1, -5, 0, 1)), [2, 3, 4, 1]);   // |dx| > w
});

test('shiftWrap: positive and negative dy wrap rows', () => {
  const src = indexed(2, 3);                          // rows [1,2] [3,4] [5,6]
  assert.deepEqual(Array.from(shiftWrap(src, 2, 3, 0, 1, 1)), [5, 6, 1, 2, 3, 4]);
  assert.deepEqual(Array.from(shiftWrap(src, 2, 3, 0, -1, 1)), [3, 4, 5, 6, 1, 2]);
});

test('shiftWrap: whole-canvas multiples are the identity and shifts compose / invert', () => {
  const src = indexed(5, 3);
  assert.deepEqual(shiftWrap(src, 5, 3, 10, -6, 1), src);
  assert.deepEqual(shiftWrap(src, 5, 3, 0, 0, 1), src);
  const there = shiftWrap(src, 5, 3, 3, -2, 1);
  assert.deepEqual(shiftWrap(there, 5, 3, -3, 2, 1), src);
  assert.deepEqual(shiftWrap(shiftWrap(src, 5, 3, 1, 1, 1), 5, 3, 2, -3, 1), shiftWrap(src, 5, 3, 3, -2, 1));
});

test('shiftWrap: RGBA keeps each 4-byte pixel together and does not mutate the source', () => {
  const src = rgba([[1, 2, 3, 255], [4, 5, 6, 128], [7, 8, 9, 0]]);
  const copy = new Uint8ClampedArray(src);
  const out = shiftWrap(src, 3, 1, -1, 0);
  assert.deepEqual(pixelsOf(out), [[4, 5, 6, 128], [7, 8, 9, 0], [1, 2, 3, 255]]);
  assert.ok(out instanceof Uint8ClampedArray);
  assert.deepEqual(src, copy);
});

test('shiftWrap: empty canvas returns an empty copy', () => {
  assert.equal(shiftWrap(new Uint8Array(0), 0, 0, 3, 3, 1).length, 0);
});

// ---------------------------------------------------------------------------- floodRegion

test('floodRegion: wrap=false stops at the canvas edge', () => {
  // 4×1 strip: 1 1 0 1  — seed at x=0 reaches x=0..1 only.
  const px = [1, 1, 0, 1];
  const same = (i, s) => px[i] === px[s];
  assert.deepEqual(sorted(floodRegion(4, 1, 0, 0, same, false)), [0, 1]);
  assert.deepEqual(sorted(floodRegion(4, 1, 3, 0, same, false)), [3]);
});

test('floodRegion: wrap=true continues across the left/right seam', () => {
  const px = [1, 1, 0, 1];
  const same = (i, s) => px[i] === px[s];
  assert.deepEqual(sorted(floodRegion(4, 1, 0, 0, same, true)), [0, 1, 3]);
  assert.deepEqual(sorted(floodRegion(4, 1, 3, 0, same, true)), [0, 1, 3]);
});

test('floodRegion: wrap=true continues across the top/bottom seam', () => {
  // 1×4 column: 1 0 1 1 — seed at y=0 joins y=3 (and y=2) only when wrapping.
  const px = [1, 0, 1, 1];
  const same = (i, s) => px[i] === px[s];
  assert.deepEqual(sorted(floodRegion(1, 4, 0, 0, same, false)), [0]);
  assert.deepEqual(sorted(floodRegion(1, 4, 0, 0, same, true)), [0, 2, 3]);
});

test('floodRegion: 4-way only — diagonal neighbours are not connected', () => {
  // 1 0
  // 0 1
  const px = [1, 0, 0, 1];
  const same = (i, s) => px[i] === px[s];
  assert.deepEqual(sorted(floodRegion(2, 2, 0, 0, same, false)), [0]);
  // With wrap, 2×2 neighbours via the seam are still edge neighbours of 0 (index 1 and 2 = 0s).
  assert.deepEqual(sorted(floodRegion(2, 2, 0, 0, same, true)), [0]);
});

test('floodRegion: wrap=true never duplicates pixels and fills a uniform torus exactly once', () => {
  const w = 5, h = 4;
  const region = floodRegion(w, h, 2, 1, () => true, true);
  assert.equal(region.length, w * h);
  assert.equal(new Set(region).size, w * h);
});

test('floodRegion: out-of-bounds seeds return an empty region', () => {
  const same = () => true;
  for (const [x, y] of [[-1, 0], [0, -1], [3, 0], [0, 3]]) {
    const r = floodRegion(3, 3, x, y, same, true);
    assert.ok(r instanceof Int32Array);
    assert.equal(r.length, 0);
  }
});

test('floodRegion: region is contiguous inside an enclosed shape', () => {
  // 5×5 ring of 1s around a 3×3 hole of 0s; seed inside fills exactly the hole.
  const w = 5, h = 5;
  const px = Array.from({ length: w * h }, (_, i) => {
    const x = i % w, y = Math.floor(i / w);
    return x === 0 || y === 0 || x === w - 1 || y === h - 1 ? 1 : 0;
  });
  const same = (i, s) => px[i] === px[s];
  assert.deepEqual(sorted(floodRegion(w, h, 2, 2, same, false)), [6, 7, 8, 11, 12, 13, 16, 17, 18]);
  // The ring wraps onto itself but cannot reach the hole.
  assert.equal(floodRegion(w, h, 0, 0, same, true).length, 16);
});

// ---------------------------------------------------------------------------- pixelPerfectPoints

test('pixelPerfectPoints: strips the elbow of an L-corner', () => {
  assert.deepEqual(pixelPerfectPoints([[0, 0], [1, 0], [1, 1]]), [[0, 0], [1, 1]]);
  assert.deepEqual(pixelPerfectPoints([[0, 0], [0, 1], [1, 1]]), [[0, 0], [1, 1]]);
});

test('pixelPerfectPoints: a staircase stroke collapses to a clean diagonal', () => {
  const stairs = [[0, 0], [1, 0], [1, 1], [2, 1], [2, 2], [3, 2], [3, 3]];
  assert.deepEqual(pixelPerfectPoints(stairs), [[0, 0], [1, 1], [2, 2], [3, 3]]);
});

test('pixelPerfectPoints: straight lines and true diagonals are untouched', () => {
  const line = [[0, 0], [1, 0], [2, 0], [3, 0]];
  assert.deepEqual(pixelPerfectPoints(line), line);
  const diag = [[0, 0], [1, 1], [2, 2]];
  assert.deepEqual(pixelPerfectPoints(diag), diag);
});

test('pixelPerfectPoints: consecutive repeats are dropped before corner detection', () => {
  assert.deepEqual(pixelPerfectPoints([[2, 2], [2, 2], [3, 2], [3, 2], [3, 3]]), [[2, 2], [3, 3]]);
});

test('pixelPerfectPoints: a U-turn (a and c on the same axis) is not an L-corner', () => {
  const back = [[0, 0], [1, 0], [0, 0]];
  assert.deepEqual(pixelPerfectPoints(back), back);
});

test('pixelPerfectPoints: empty and single-point paths pass through', () => {
  assert.deepEqual(pixelPerfectPoints([]), []);
  assert.deepEqual(pixelPerfectPoints([[4, 5]]), [[4, 5]]);
});

// ---------------------------------------------------------------------------- remapRgbaToPalette

const PALETTE = [[255, 0, 0], [0, 0, 255], [0, 200, 0], [255, 255, 255], [40, 40, 40]];

for (const metric of ['redmean', 'oklab']) {
  test(`remapRgbaToPalette(${metric}): snaps opaque pixels to the nearest palette color`, () => {
    const src = rgba([[250, 10, 10, 255], [10, 10, 240, 255], [20, 190, 30, 200], [245, 245, 250, 255]]);
    const out = pixelsOf(remapRgbaToPalette(src, PALETTE, metric));
    assert.deepEqual(out, [[255, 0, 0, 255], [0, 0, 255, 255], [0, 200, 0, 200], [255, 255, 255, 255]]);
  });

  test(`remapRgbaToPalette(${metric}): alpha is preserved, transparent and #000000 pixels are verbatim`, () => {
    const src = rgba([
      [0, 0, 0, 255],        // outline black: never remapped (palette has no black)
      [250, 10, 10, 0],      // fully transparent: untouched
      [250, 10, 10, 127],    // below the 128 opacity threshold: untouched
      [250, 10, 10, 128],    // at the threshold: remapped, alpha kept
      [0, 0, 0, 64],
    ]);
    const before = new Uint8ClampedArray(src);
    const out = pixelsOf(remapRgbaToPalette(src, PALETTE, metric));
    assert.deepEqual(out, [
      [0, 0, 0, 255],
      [250, 10, 10, 0],
      [250, 10, 10, 127],
      [255, 0, 0, 128],
      [0, 0, 0, 64],
    ]);
    assert.deepEqual(src, before, 'source buffer must not be modified');
  });

  test(`remapRgbaToPalette(${metric}): output only uses palette colors (plus black / transparent)`, () => {
    const px = [];
    for (let i = 0; i < 64; i++) px.push([(i * 37) & 255, (i * 91) & 255, (i * 53) & 255, 255]);
    const out = pixelsOf(remapRgbaToPalette(rgba(px), PALETTE, metric));
    const allowed = new Set(PALETTE.map((c) => c.join(',')));
    out.forEach((p, i) => {
      if (isBlack(px[i])) assert.deepEqual(p, px[i]);
      else assert.ok(allowed.has(p.slice(0, 3).join(',')), `pixel ${i} -> ${p} not in palette`);
      assert.equal(p[3], 255);
    });
  });
}

test('remapRgbaToPalette: the two metrics can disagree but both stay in-palette', () => {
  const pal = [[128, 0, 128], [0, 128, 128]];
  const src = rgba([[64, 64, 128, 255]]);
  for (const metric of ['redmean', 'oklab']) {
    const [p] = pixelsOf(remapRgbaToPalette(src, pal, metric));
    assert.ok(pal.some((c) => c.join(',') === p.slice(0, 3).join(',')));
  }
});

test('remapRgbaToPalette: unknown metric throws a RangeError', () => {
  assert.throws(() => remapRgbaToPalette(rgba([[1, 2, 3, 255]]), PALETTE, 'euclid'), RangeError);
});

test('remapRgbaToPalette: empty palette returns an unchanged copy', () => {
  const src = rgba([[12, 34, 56, 255]]);
  const out = remapRgbaToPalette(src, []);
  assert.notEqual(out, src);
  assert.deepEqual(out, src);
});

test('remapRgbaToPalette(bayer4): a mid-tone dithers into a mix of both neighbours', () => {
  const w = 8, h = 8;
  const pal = [[60, 60, 60], [200, 200, 200]];
  const src = rgba(Array.from({ length: w * h }, () => [130, 130, 130, 255]));
  for (const metric of ['redmean', 'oklab']) {
    const out = pixelsOf(remapRgbaToPalette(src, pal, metric, { dither: 'bayer4', width: w }));
    const counts = new Map();
    for (const p of out) {
      const key = p.slice(0, 3).join(',');
      assert.ok(pal.some((c) => c.join(',') === key), `${key} not in palette`);
      assert.equal(p[3], 255);
      counts.set(key, (counts.get(key) || 0) + 1);
    }
    assert.equal(counts.size, 2, `${metric}: expected both palette colors in the dither`);
    // Ordered dither is periodic: the 4×4 tile repeats across the 8×8 image.
    for (let y = 0; y < h; y++) {
      for (let x = 0; x < w; x++) {
        assert.deepEqual(out[y * w + x], out[(y % 4) * w + (x % 4)]);
      }
    }
  }
});

test('remapRgbaToPalette(bayer4): alpha and #000000 survive dithering untouched', () => {
  const w = 4;
  const px = [
    [0, 0, 0, 255], [130, 130, 130, 50], [130, 130, 130, 255], [0, 0, 0, 0],
    [130, 130, 130, 200], [0, 0, 0, 255], [130, 130, 130, 0], [130, 130, 130, 255],
  ];
  const pal = [[60, 60, 60], [200, 200, 200]];
  const out = pixelsOf(remapRgbaToPalette(rgba(px), pal, 'redmean', { dither: 'bayer4', width: w }));
  out.forEach((p, i) => {
    assert.equal(p[3], px[i][3], `alpha changed at ${i}`);
    if (isBlack(px[i]) || px[i][3] < 128) assert.deepEqual(p, px[i], `pixel ${i} should be verbatim`);
    else assert.ok(pal.some((c) => c.join(',') === p.slice(0, 3).join(',')));
  });
});

test('remapRgbaToPalette(bayer4): exact palette colors far from others stay put', () => {
  const pal = [[255, 0, 0], [0, 0, 255]];
  const src = rgba(Array.from({ length: 16 }, (_, i) => (i % 2 ? [0, 0, 255, 255] : [255, 0, 0, 255])));
  const out = remapRgbaToPalette(src, pal, 'oklab', { dither: 'bayer4', width: 4 });
  assert.deepEqual(out, src);
});

// ---------------------------------------------------------------------------- rect helpers

test('extractRect: copies a block and pads off-canvas pixels with zeros', () => {
  const src = indexed(4, 3);   // rows [1..4] [5..8] [9..12]
  assert.deepEqual(Array.from(extractRect(src, 4, 3, { x: 1, y: 1, w: 2, h: 2 }, 1)), [6, 7, 10, 11]);
  assert.deepEqual(Array.from(extractRect(src, 4, 3, { x: -1, y: -1, w: 2, h: 2 }, 1)), [0, 0, 0, 1]);
  assert.deepEqual(Array.from(extractRect(src, 4, 3, { x: 3, y: 2, w: 2, h: 2 }, 1)), [12, 0, 0, 0]);
  assert.equal(extractRect(src, 4, 3, { x: 0, y: 0, w: 0, h: 5 }, 1).length, 0);
});

test('extractRect: RGBA keeps the buffer type and full pixels', () => {
  const src = rgba([[1, 1, 1, 255], [2, 2, 2, 255], [3, 3, 3, 255], [4, 4, 4, 255]]);
  const out = extractRect(src, 2, 2, { x: 1, y: 0, w: 1, h: 2 });
  assert.ok(out instanceof Uint8ClampedArray);
  assert.deepEqual(pixelsOf(out), [[2, 2, 2, 255], [4, 4, 4, 255]]);
});

test('pasteRect: writes a block in place, clipped to the canvas', () => {
  const dst = new Uint8Array(9);
  const ret = pasteRect(dst, 3, 3, Uint8Array.from([1, 2, 3, 4]), { x: 2, y: 2, w: 2, h: 2 }, 1);
  assert.equal(ret, dst);
  assert.deepEqual(Array.from(dst), [0, 0, 0, 0, 0, 0, 0, 0, 1]);
  pasteRect(dst, 3, 3, Uint8Array.from([5, 6, 7, 8]), { x: -1, y: -1, w: 2, h: 2 }, 1);
  assert.deepEqual(Array.from(dst), [8, 0, 0, 0, 0, 0, 0, 0, 1]);
});

test('pasteRect: skipTransparent leaves the destination under alpha-0 / id-0 source pixels', () => {
  const dst = rgba([[9, 9, 9, 255], [9, 9, 9, 255]]);
  const src = rgba([[1, 2, 3, 0], [4, 5, 6, 255]]);
  pasteRect(dst, 2, 1, src, { x: 0, y: 0, w: 2, h: 1 }, 4, true);
  assert.deepEqual(pixelsOf(dst), [[9, 9, 9, 255], [4, 5, 6, 255]]);

  const ids = Uint8Array.from([7, 7, 7]);
  pasteRect(ids, 3, 1, Uint8Array.from([0, 3, 0]), { x: 0, y: 0, w: 3, h: 1 }, 1, true);
  assert.deepEqual(Array.from(ids), [7, 3, 7]);
});

test('extractRect + pasteRect round-trip restores the original canvas', () => {
  const w = 6, h = 5;
  const src = indexed(w, h);
  const rect = { x: 2, y: 1, w: 3, h: 3 };
  const block = extractRect(src, w, h, rect, 1);
  const dst = new Uint8Array(src);
  dst.fill(0);
  pasteRect(dst, w, h, block, rect, 1);
  for (let y = 0; y < h; y++) {
    for (let x = 0; x < w; x++) {
      const inside = x >= rect.x && x < rect.x + rect.w && y >= rect.y && y < rect.y + rect.h;
      assert.equal(dst[y * w + x], inside ? src[y * w + x] : 0);
    }
  }
});

test('flipRectH / flipRectV mirror a block and are their own inverse', () => {
  const block = indexed(3, 2);   // [1 2 3] [4 5 6]
  assert.deepEqual(Array.from(flipRectH(block, 3, 2, 1)), [3, 2, 1, 6, 5, 4]);
  assert.deepEqual(Array.from(flipRectV(block, 3, 2, 1)), [4, 5, 6, 1, 2, 3]);
  assert.deepEqual(flipRectH(flipRectH(block, 3, 2, 1), 3, 2, 1), block);
  assert.deepEqual(flipRectV(flipRectV(block, 3, 2, 1), 3, 2, 1), block);
  // H then V equals a 180° rotation, in either order.
  const both = Array.from(flipRectV(flipRectH(block, 3, 2, 1), 3, 2, 1));
  assert.deepEqual(both, [6, 5, 4, 3, 2, 1]);
  assert.deepEqual(Array.from(flipRectH(flipRectV(block, 3, 2, 1), 3, 2, 1)), both);
});

test('flipRectH / flipRectV keep RGBA pixels intact and do not mutate the source', () => {
  const block = rgba([[1, 2, 3, 4], [5, 6, 7, 8]]);
  const copy = new Uint8ClampedArray(block);
  assert.deepEqual(pixelsOf(flipRectH(block, 2, 1)), [[5, 6, 7, 8], [1, 2, 3, 4]]);
  assert.deepEqual(pixelsOf(flipRectV(block, 1, 2)), [[5, 6, 7, 8], [1, 2, 3, 4]]);
  assert.ok(flipRectH(block, 2, 1) instanceof Uint8ClampedArray);
  assert.deepEqual(block, copy);
});

// ---------------------------------------------------------------------------- ramps & shading

const okL = (c) => {
  // Relative-luminance proxy good enough to check dark -> light ordering.
  const lin = (v) => { const s = v / 255; return s <= 0.04045 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4; };
  return 0.2126 * lin(c[0]) + 0.7152 * lin(c[1]) + 0.0722 * lin(c[2]);
};

const RAMP_PALETTE = [
  [0, 0, 0],
  [40, 40, 40], [120, 120, 120], [220, 220, 220],          // neutrals
  [90, 10, 10], [180, 30, 30], [250, 110, 100],             // reds
  [10, 40, 110], [40, 90, 200], [140, 180, 250],            // blues
];

test('buildColorRamps: groups by hue, sorts dark -> light and leaves out #000000', () => {
  const ramps = buildColorRamps(RAMP_PALETTE);
  assert.equal(ramps.length, 3);
  for (const ramp of ramps) {
    assert.ok(!ramp.some(isBlack), 'black must not appear in a ramp');
    for (let i = 1; i < ramp.length; i++) assert.ok(okL(ramp[i - 1]) <= okL(ramp[i]), 'ramp not sorted dark -> light');
  }
  const flat = ramps.flat().map((c) => c.join(','));
  assert.equal(flat.length, RAMP_PALETTE.length - 1);
  assert.equal(new Set(flat).size, flat.length);
  const neutral = ramps.find((r) => r.some((c) => c.join(',') === '120,120,120'));
  assert.deepEqual(neutral, [[40, 40, 40], [120, 120, 120], [220, 220, 220]]);
});

test('buildColorRamps: empty, black-only and duplicate input', () => {
  assert.deepEqual(buildColorRamps([]), []);
  assert.deepEqual(buildColorRamps(null), []);
  assert.deepEqual(buildColorRamps([[0, 0, 0], [0, 0, 0]]), []);
  assert.deepEqual(buildColorRamps([[200, 30, 30], [200, 30, 30]]), [[[200, 30, 30]]]);
});

test('stepShadeColor: steps along a ramp, clamps at the ends, never returns black', () => {
  const red = [[90, 10, 10], [180, 30, 30], [250, 110, 100]];
  assert.deepEqual(stepShadeColor(RAMP_PALETTE, red[1], -1), red[0]);
  assert.deepEqual(stepShadeColor(RAMP_PALETTE, red[1], +1), red[2]);
  assert.deepEqual(stepShadeColor(RAMP_PALETTE, red[0], -1), red[0]);
  assert.deepEqual(stepShadeColor(RAMP_PALETTE, red[2], +1), red[2]);
  assert.deepEqual(stepShadeColor(RAMP_PALETTE, red[1], 0), red[1]);
  assert.deepEqual(stepShadeColor(RAMP_PALETTE, [40, 40, 40], -5), [40, 40, 40]);
  assert.deepEqual(stepShadeColor(RAMP_PALETTE, [0, 0, 0], 1), [0, 0, 0]);
});

test('stepShadeColor: an off-palette color snaps first, results are always palette colors', () => {
  const allowed = new Set(RAMP_PALETTE.map((c) => c.join(',')));
  for (const rgb of [[178, 32, 29], [45, 95, 190], [123, 118, 125], [255, 255, 255]]) {
    for (const d of [-1, 1]) {
      const out = stepShadeColor(RAMP_PALETTE, rgb, d);
      assert.ok(allowed.has(out.join(',')), `${rgb} ${d} -> ${out} not in palette`);
      assert.ok(!isBlack(out));
    }
  }
});

test('stepShadeColor: a lone hue walks the palette-wide lightness ramp', () => {
  const pal = [[30, 30, 30], [200, 200, 200], [200, 180, 20]];   // single yellow
  const down = stepShadeColor(pal, [200, 180, 20], -1);
  const up = stepShadeColor(pal, [200, 180, 20], 1);
  assert.notDeepEqual(down, [200, 180, 20]);
  assert.ok(okL(down) < okL([200, 180, 20]));
  assert.ok(okL(up) >= okL([200, 180, 20]));
});

test('generateHueShiftedRamp: never produces #000000, even from black or near-black bases', () => {
  const bases = [
    [0, 0, 0], [1, 1, 1], [5, 0, 0], [0, 0, 5], [20, 10, 40], [255, 255, 255], [255, 0, 0], [0, 255, 0],
    [0, 0, 255], [255, 255, 0], [128, 128, 128], [12, 200, 180], [90, 30, 160],
  ];
  for (const base of bases) {
    for (const steps of [1, 2, 3, 4, 5, 8, 16]) {
      const ramp = generateHueShiftedRamp(base, steps);
      assert.equal(ramp.length, steps, `${base} x${steps}`);
      for (const c of ramp) {
        assert.ok(!isBlack(c), `${base} x${steps} produced #000000`);
        assert.ok(c.every((v) => Number.isInteger(v) && v >= 8 && v <= 255), `${base} x${steps} bad channel ${c}`);
      }
    }
  }
});

test('generateHueShiftedRamp: sorted dark -> light and keeps the base color in the ramp', () => {
  for (const base of [[180, 40, 40], [40, 160, 90], [60, 80, 200], [128, 128, 128], [230, 210, 60]]) {
    const ramp = generateHueShiftedRamp(base, 5);
    assert.ok(ramp.some((c) => c.join(',') === base.join(',')), `${base} missing from its ramp`);
    for (let i = 1; i < ramp.length; i++) assert.ok(okL(ramp[i - 1]) <= okL(ramp[i]) + 1e-9, `${base} ramp unsorted`);
    assert.equal(new Set(ramp.map((c) => c.join(','))).size, ramp.length, `${base} ramp has duplicate steps`);
  }
});

test('generateHueShiftedRamp: shadows drift cooler and highlights warmer for a red base', () => {
  const ramp = generateHueShiftedRamp([200, 40, 40], 5);
  const darkest = ramp[0], lightest = ramp[ramp.length - 1];
  // Cooler shadow: relatively more blue than the base; warmer highlight: more green (toward yellow).
  assert.ok(darkest[2] / Math.max(1, darkest[0]) > 40 / 200, `shadow ${darkest} not cooler`);
  assert.ok(lightest[1] / Math.max(1, lightest[0]) > 40 / 200, `highlight ${lightest} not warmer`);
});

test('generateHueShiftedRamp: tolerates junk input with sane defaults', () => {
  assert.equal(generateHueShiftedRamp(null).length, 4);
  assert.equal(generateHueShiftedRamp([10, 20, 30], 'x').length, 4);
  assert.equal(generateHueShiftedRamp([10, 20, 30], 0).length, 4);
  assert.equal(generateHueShiftedRamp([10, 20, 30], 99).length, 16);
  assert.equal(generateHueShiftedRamp(Uint8Array.from([200, 100, 50]), 3).length, 3);
});
