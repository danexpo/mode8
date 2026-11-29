// Studio v1.1 front-end helpers (round 1 of the quality push): zoom range, shade-brush hue band,
// icon set and per-tool cursors. Run with Node's built-in runner:  node --test tests/js/*.test.mjs
import test from 'node:test';
import assert from 'node:assert/strict';

import { ZOOM_LEVELS, stepShadeColor, rgbToOklab } from '../../mode8/studio/static/pixels.js';
import { ICONS, iconMarkup, cursorFor } from '../../mode8/studio/static/icons.js';

const TOOLS = ['pencil', 'eraser', 'fill', 'shade', 'line', 'rect', 'select', 'eyedropper', 'mask', 'pin'];

const hue = (rgb) => {
  const [, a, b] = rgbToOklab(...rgb);
  return ((Math.atan2(b, a) * 180) / Math.PI + 360) % 360;
};
const hueDist = (p, q) => Math.min(Math.abs(p - q), 360 - Math.abs(p - q));

test('zoom levels run from 1x to 64x, strictly ascending', () => {
  assert.equal(ZOOM_LEVELS[0], 1);
  assert.equal(ZOOM_LEVELS[ZOOM_LEVELS.length - 1], 64);
  for (let i = 1; i < ZOOM_LEVELS.length; i++) assert.ok(ZOOM_LEVELS[i] > ZOOM_LEVELS[i - 1]);
  for (const z of [1, 2, 4, 8, 16, 32, 64]) assert.ok(ZOOM_LEVELS.includes(z), `${z}x missing`);
});

test('shade brush: a lone hue never steps into a different hue family', () => {
  // vibrant_16-like: one purple, blues, greys. Darkening the purple used to land on a blue.
  const pal = [[30, 30, 46], [90, 90, 110], [200, 200, 215], [40, 70, 190], [70, 120, 230], [150, 60, 190]];
  const purple = [150, 60, 190];
  for (const d of [-1, 1]) {
    const out = stepShadeColor(pal, purple, d);
    const [, a, b] = rgbToOklab(...out);
    const neutral = Math.hypot(a, b) < 0.035;
    assert.ok(neutral || hueDist(hue(out), hue(purple)) <= 40, `${purple} ${d} -> ${out}`);
  }
});

test('shade brush: a lone hue still darkens through the neutral ramp', () => {
  const pal = [[30, 30, 30], [200, 200, 200], [200, 180, 20]];
  assert.deepEqual(stepShadeColor(pal, [200, 180, 20], -1), [30, 30, 30]);
});

test('every tool and every icon the markup names has a drawing', () => {
  for (const id of TOOLS) assert.ok(Array.isArray(ICONS[id]) && ICONS[id].length, `no icon for ${id}`);
  for (const name of ['undo', 'redo', 'play', 'pause', 'eye', 'eye-off', 'grid', 'panel-left', 'panel-right',
    'sparkles', 'checks', 'export', 'history', 'folder', 'search', 'copy', 'trash', 'more', 'refresh', 'wand', 'outline']) {
    assert.ok(Array.isArray(ICONS[name]) && ICONS[name].length, `no icon ${name}`);
  }
  for (const name of Object.keys(ICONS)) {
    const svg = iconMarkup(name);
    assert.ok(svg.length > 10, name);
    assert.doesNotMatch(svg, /undefined|NaN/, name);
  }
});

test('each tool has its own cursor with a centred hotspot and a crosshair fallback', () => {
  const seen = new Set();
  for (const id of TOOLS) {
    const css = cursorFor(id);
    assert.match(css, /^url\("data:image\/svg\+xml,[^"]+"\) 9 9, crosshair$/, id);
    assert.ok(!seen.has(css), `${id} shares a cursor`);
    seen.add(css);
    const svg = decodeURIComponent(css.slice('url("data:image/svg+xml,'.length, css.indexOf('")')));
    assert.match(svg, /^<svg xmlns="http:\/\/www\.w3\.org\/2000\/svg" width="32" height="32"/, id);
  }
});
