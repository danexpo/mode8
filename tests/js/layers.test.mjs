// Unit tests for the Studio's pure layer-stack helpers. Run with Node's built-in runner:
//   node --test tests/js/*.test.mjs
import test from 'node:test';
import assert from 'node:assert/strict';

import {
  OPACITY_MAX,
  LAYER_NAME_MAX,
  MAX_LAYERS,
  layerKind,
  isLayerKind,
  layerIdOf,
  clampOpacity,
  opacityLabel,
  normalizeStack,
  isLayered,
  layerIndex,
  findLayer,
  stackSignature,
  displayOrder,
  canMoveUp,
  canMoveDown,
  moveLayerOrder,
  canMergeDown,
  canDelete,
  canAddLayer,
  resolveActiveLayerId,
  neighborLayerId,
  patchStack,
  cleanLayerName,
  nextLayerName,
  scaleAlpha,
  blendOver,
  layerShows,
  missingLayerBuffers,
  compositeVisibleLayers,
} from '../../mode8/studio/static/layers.js';

// ---------------------------------------------------------------------------- helpers

/** A stack entry as the server returns it. */
const layer = (id, props = {}) => ({ id, name: id, visible: true, opacity: 255, file: `${id}.png`, sha256: null, ...props });

/** Three layers, stored bottom -> top: base, mid, top. */
const three = () => [layer('base'), layer('mid'), layer('top')];

/** RGBA buffer from [[r,g,b,a], ...]. */
const rgba = (pixels) => new Uint8ClampedArray(pixels.flat());

/** w×h buffer filled with one RGBA pixel. */
const solid = (w, h, px) => rgba(Array.from({ length: w * h }, () => px));

/** [[r,g,b,a], ...] view of an RGBA buffer. */
const pixelsOf = (buf) => {
  const out = [];
  for (let i = 0; i < buf.length; i += 4) out.push([buf[i], buf[i + 1], buf[i + 2], buf[i + 3]]);
  return out;
};

const ids = (stack) => stack.map((l) => l.id);

const CLEAR = [0, 0, 0, 0];
const RED = [255, 0, 0, 255];
const GREEN = [0, 255, 0, 255];
const BLUE = [0, 0, 255, 255];

// ---------------------------------------------------------------------------- kinds & ids

test('layerKind / isLayerKind / layerIdOf round-trip layer ids', () => {
  assert.equal(layerKind('base'), 'layer:base');
  assert.equal(layerIdOf(layerKind('layer-2')), 'layer-2');
  assert.equal(isLayerKind('layer:base'), true);
  // An id may itself contain a colon-free prefix look-alike: only the first prefix is stripped.
  assert.equal(layerIdOf('layer:layer'), 'layer');
});

test('isLayerKind / layerIdOf reject every other buffer kind', () => {
  for (const kind of ['master', 'pins', 'parts', 'draft', 'frame:walk_0', 'layer:', 'layers:base', '', null, undefined, 7]) {
    assert.equal(isLayerKind(kind), false, String(kind));
    assert.equal(layerIdOf(kind), null, String(kind));
  }
});

// ---------------------------------------------------------------------------- opacity

test('clampOpacity: integers 0..255, rounded and clamped', () => {
  assert.equal(clampOpacity(0), 0);
  assert.equal(clampOpacity(255), 255);
  assert.equal(clampOpacity(127.5), 128);
  assert.equal(clampOpacity(-4), 0);
  assert.equal(clampOpacity(999), 255);
  assert.equal(clampOpacity('64'), 64);
});

test('clampOpacity: unreadable input counts as fully opaque', () => {
  for (const v of [undefined, null, NaN, Infinity, '', '  ', 'abc', {}, true]) {
    assert.equal(clampOpacity(v), OPACITY_MAX, String(v));
  }
});

test('opacityLabel: percent readout of a 0..255 slider', () => {
  assert.equal(opacityLabel(255), '100%');
  assert.equal(opacityLabel(0), '0%');
  assert.equal(opacityLabel(128), '50%');
  assert.equal(opacityLabel(64), '25%');
  assert.equal(opacityLabel(1), '0%');
});

// ---------------------------------------------------------------------------- normalizeStack

test('normalizeStack: a flat asset (null, empty, not a list) is null', () => {
  for (const v of [null, undefined, [], {}, 'layers', 0]) assert.equal(normalizeStack(v), null);
});

test('normalizeStack: keeps storage order and fills in defaults', () => {
  const stack = normalizeStack([
    { id: 'base', name: 'Base', visible: true, opacity: 255, file: 'base.png', sha256: 'aa' },
    { id: 'ink' },
    { id: 'glow', name: '', visible: false, opacity: 90 },
  ]);
  assert.deepEqual(stack, [
    { id: 'base', name: 'Base', visible: true, opacity: 255, file: 'base.png', sha256: 'aa' },
    { id: 'ink', name: 'ink', visible: true, opacity: 255, file: 'ink.png', sha256: null },
    { id: 'glow', name: 'glow', visible: false, opacity: 90, file: 'glow.png', sha256: null },
  ]);
});

test('normalizeStack: drops junk entries and repeated ids, and never aliases its input', () => {
  const raw = [{ id: 'a' }, null, 'x', { name: 'no id' }, { id: '' }, { id: 'a', name: 'dup' }, { id: 5 }];
  const stack = normalizeStack(raw);
  assert.deepEqual(ids(stack), ['a', '5']);
  assert.equal(stack[0].name, 'a');
  stack[0].name = 'changed';
  assert.equal(raw[0].name, undefined);
  assert.equal(normalizeStack([null, { name: 'no id' }]), null);
});

test('isLayered / layerIndex / findLayer', () => {
  const stack = three();
  assert.equal(isLayered(stack), true);
  assert.equal(isLayered(null), false);
  assert.equal(isLayered([]), false);
  assert.equal(layerIndex(stack, 'base'), 0);
  assert.equal(layerIndex(stack, 'top'), 2);
  assert.equal(layerIndex(stack, 'nope'), -1);
  assert.equal(layerIndex(stack, null), -1);
  assert.equal(layerIndex(null, 'base'), -1);
  assert.equal(findLayer(stack, 'mid'), stack[1]);
  assert.equal(findLayer(stack, 'nope'), null);
  assert.equal(findLayer(null, 'mid'), null);
});

test('stackSignature: changes with order, name, visibility, opacity and pixels — and nothing else', () => {
  const base = stackSignature(three());
  assert.equal(stackSignature(null), '');
  assert.equal(stackSignature([]), '');
  assert.equal(stackSignature(three()), base);
  assert.equal(stackSignature(three().map((l) => ({ ...l, file: 'other.png' }))), base);
  const variants = [
    three().reverse(),
    patchStack(three(), 'mid', { name: 'Middle' }),
    patchStack(three(), 'mid', { visible: false }),
    patchStack(three(), 'mid', { opacity: 254 }),
    three().map((l) => (l.id === 'mid' ? { ...l, sha256: 'abc' } : l)),
    three().slice(0, 2),
  ];
  const seen = new Set([base]);
  for (const v of variants) {
    const sig = stackSignature(v);
    assert.equal(seen.has(sig), false, sig);
    seen.add(sig);
  }
});

// ---------------------------------------------------------------------------- display order

test('displayOrder: top-most layer first, as a new array', () => {
  const stack = three();
  const shown = displayOrder(stack);
  assert.deepEqual(ids(shown), ['top', 'mid', 'base']);
  assert.deepEqual(ids(stack), ['base', 'mid', 'top'], 'the stored stack is not reversed in place');
  assert.notEqual(shown, stack);
  assert.equal(shown[0], stack[2], 'entries are shared, only the order differs');
});

test('displayOrder: a flat asset lists nothing', () => {
  assert.deepEqual(displayOrder(null), []);
  assert.deepEqual(displayOrder(undefined), []);
  assert.deepEqual(displayOrder([]), []);
});

// ---------------------------------------------------------------------------- move up / down

test('canMoveUp / canMoveDown: bounded by the top and bottom of the stack', () => {
  const stack = three();
  assert.equal(canMoveUp(stack, 'base'), true);
  assert.equal(canMoveUp(stack, 'mid'), true);
  assert.equal(canMoveUp(stack, 'top'), false);
  assert.equal(canMoveDown(stack, 'top'), true);
  assert.equal(canMoveDown(stack, 'mid'), true);
  assert.equal(canMoveDown(stack, 'base'), false);
});

test('canMoveUp / canMoveDown: unknown ids, flat assets and single layers never move', () => {
  for (const stack of [null, [], [layer('only')]]) {
    for (const id of ['only', 'nope', null]) {
      assert.equal(canMoveUp(stack, id), false);
      assert.equal(canMoveDown(stack, id), false);
    }
  }
  assert.equal(canMoveUp(three(), 'nope'), false);
  assert.equal(canMoveDown(three(), 'nope'), false);
});

test('moveLayerOrder: one row up in the panel is one step towards the top of the stack', () => {
  assert.deepEqual(moveLayerOrder(three(), 'base', -1), ['mid', 'base', 'top']);
  assert.deepEqual(moveLayerOrder(three(), 'mid', -1), ['base', 'top', 'mid']);
});

test('moveLayerOrder: one row down in the panel is one step towards the bottom', () => {
  assert.deepEqual(moveLayerOrder(three(), 'top', 1), ['base', 'top', 'mid']);
  assert.deepEqual(moveLayerOrder(three(), 'mid', 1), ['mid', 'base', 'top']);
});

test('moveLayerOrder: returns bottom -> top ids that display in the moved order', () => {
  const stack = three();
  const order = moveLayerOrder(stack, 'base', -1);
  const moved = order.map((id) => findLayer(stack, id));
  assert.deepEqual(ids(displayOrder(moved)), ['top', 'base', 'mid']);
  assert.deepEqual(ids(stack), ['base', 'mid', 'top'], 'the input stack is untouched');
});

test('moveLayerOrder: nothing to do at either end, for no delta, or for an unknown layer', () => {
  assert.equal(moveLayerOrder(three(), 'top', -1), null);
  assert.equal(moveLayerOrder(three(), 'base', 1), null);
  assert.equal(moveLayerOrder(three(), 'mid', 0), null);
  assert.equal(moveLayerOrder(three(), 'mid', NaN), null);
  assert.equal(moveLayerOrder(three(), 'nope', -1), null);
  assert.equal(moveLayerOrder(null, 'mid', -1), null);
  assert.equal(moveLayerOrder([layer('only')], 'only', -1), null);
});

test('moveLayerOrder: larger moves stop at the ends (to top / to bottom)', () => {
  assert.deepEqual(moveLayerOrder(three(), 'base', -2), ['mid', 'top', 'base']);
  assert.deepEqual(moveLayerOrder(three(), 'base', -99), ['mid', 'top', 'base']);
  assert.deepEqual(moveLayerOrder(three(), 'top', 99), ['top', 'base', 'mid']);
  assert.deepEqual(moveLayerOrder(three(), 'mid', -Infinity), null, 'a non-finite delta is not a move');
});

test('moveLayerOrder agrees with canMoveUp / canMoveDown for every layer', () => {
  const stack = [layer('a'), layer('b'), layer('c'), layer('d')];
  for (const l of stack) {
    assert.equal(moveLayerOrder(stack, l.id, -1) !== null, canMoveUp(stack, l.id), `up ${l.id}`);
    assert.equal(moveLayerOrder(stack, l.id, 1) !== null, canMoveDown(stack, l.id), `down ${l.id}`);
    for (const delta of [-1, 1]) {
      const order = moveLayerOrder(stack, l.id, delta);
      if (order) assert.deepEqual(order.slice().sort(), ['a', 'b', 'c', 'd'], 'a permutation of the same ids');
    }
  }
});

// ---------------------------------------------------------------------------- merge / delete / add guards

test('canMergeDown: every layer but the bottom one', () => {
  const stack = three();
  assert.equal(canMergeDown(stack, 'top'), true);
  assert.equal(canMergeDown(stack, 'mid'), true);
  assert.equal(canMergeDown(stack, 'base'), false);
  assert.equal(canMergeDown(stack, 'nope'), false);
  assert.equal(canMergeDown([layer('only')], 'only'), false);
  assert.equal(canMergeDown(null, 'base'), false);
});

test('canDelete: any existing layer, but never the last one', () => {
  const stack = three();
  for (const id of ['base', 'mid', 'top']) assert.equal(canDelete(stack, id), true);
  assert.equal(canDelete(stack, 'nope'), false);
  assert.equal(canDelete(stack, null), false);
  assert.equal(canDelete([layer('only')], 'only'), false);
  assert.equal(canDelete(null, 'only'), false);
  assert.equal(canDelete([], 'only'), false);
});

test('canAddLayer: a flat asset can always start a stack; a full stack cannot grow', () => {
  assert.equal(canAddLayer(null), true);
  assert.equal(canAddLayer(three()), true);
  const full = Array.from({ length: MAX_LAYERS }, (_, i) => layer(`l${i}`));
  assert.equal(canAddLayer(full), false);
  assert.equal(canAddLayer(full.slice(1)), true);
  assert.equal(canAddLayer(three(), 3), false);
});

// ---------------------------------------------------------------------------- active layer

test('resolveActiveLayerId: keeps the current layer while it exists', () => {
  const stack = three();
  for (const id of ['base', 'mid', 'top']) assert.equal(resolveActiveLayerId(stack, id), id);
});

test('resolveActiveLayerId: falls back to the top-most layer', () => {
  const stack = three();
  assert.equal(resolveActiveLayerId(stack, null), 'top');
  assert.equal(resolveActiveLayerId(stack, undefined), 'top');
  assert.equal(resolveActiveLayerId(stack, 'deleted'), 'top');
  assert.equal(resolveActiveLayerId([layer('only')], 'gone'), 'only');
});

test('resolveActiveLayerId: a flat asset has no active layer', () => {
  assert.equal(resolveActiveLayerId(null, 'base'), null);
  assert.equal(resolveActiveLayerId([], 'base'), null);
  assert.equal(resolveActiveLayerId(undefined, null), null);
});

test('neighborLayerId: the layer below, else the one above', () => {
  const stack = three();
  assert.equal(neighborLayerId(stack, 'top'), 'mid');
  assert.equal(neighborLayerId(stack, 'mid'), 'base');
  assert.equal(neighborLayerId(stack, 'base'), 'mid');
  assert.equal(neighborLayerId([layer('only')], 'only'), null);
  assert.equal(neighborLayerId(stack, 'nope'), 'top');
  assert.equal(neighborLayerId(null, 'base'), null);
});

test('patchStack: merges props into one layer of a new stack', () => {
  const stack = three();
  const next = patchStack(stack, 'mid', { visible: false, opacity: 300, name: 'Shading' });
  assert.deepEqual(next[1], { ...stack[1], visible: false, opacity: 255, name: 'Shading' });
  assert.equal(stack[1].visible, true, 'the input stack is untouched');
  assert.equal(next[0], stack[0], 'other layers are shared');
  assert.deepEqual(patchStack(stack, 'mid', { opacity: 0 })[1].opacity, 0);
  assert.deepEqual(patchStack(stack, 'nope', { visible: false }), stack);
  assert.deepEqual(patchStack(stack, 'mid', { visible: 'no', name: 7, opacity: null }), stack, 'unusable props are ignored');
  assert.equal(patchStack(null, 'mid', { visible: false }), null);
});

test('cleanLayerName: trims; rejects empty, oversized and control characters', () => {
  assert.equal(cleanLayerName('  Line art '), 'Line art');
  assert.equal(cleanLayerName('x'.repeat(LAYER_NAME_MAX)), 'x'.repeat(LAYER_NAME_MAX));
  for (const bad of ['', '   ', 'x'.repeat(LAYER_NAME_MAX + 1), 'a\nb', 'tab\there', null, undefined, 5]) {
    assert.equal(cleanLayerName(bad), null, JSON.stringify(bad));
  }
});

test('nextLayerName: numbered after the stack size, skipping names in use', () => {
  assert.equal(nextLayerName(null), 'Layer 1');
  assert.equal(nextLayerName([layer('base', { name: 'Base' })]), 'Layer 1');
  assert.equal(nextLayerName([layer('base', { name: 'Base' }), layer('layer-1', { name: 'Layer 1' })]), 'Layer 2');
  assert.equal(nextLayerName([layer('base', { name: 'Layer 1' })]), 'Layer 2');
  assert.equal(nextLayerName([layer('a', { name: 'Layer 2' }), layer('b', { name: 'Layer 3' })]), 'Layer 4');
  assert.equal(nextLayerName(null, 'Glow'), 'Glow 1');
});

// ---------------------------------------------------------------------------- blending

test('scaleAlpha: rounded alpha × opacity / 255', () => {
  assert.equal(scaleAlpha(255, 255), 255);
  assert.equal(scaleAlpha(255, 128), 128);
  assert.equal(scaleAlpha(128, 128), 64);
  assert.equal(scaleAlpha(255, 0), 0);
  assert.equal(scaleAlpha(0, 255), 0);
  assert.equal(scaleAlpha(1, 127), 0);
  assert.equal(scaleAlpha(1, 128), 1);
  for (let a = 0; a < 256; a++) assert.equal(scaleAlpha(a, 255), a);
});

test('blendOver: a transparent source leaves the destination alone', () => {
  const dst = rgba([[12, 34, 56, 78]]);
  blendOver(dst, 0, 255, 255, 255, 0);
  assert.deepEqual(pixelsOf(dst), [[12, 34, 56, 78]]);
});

test('blendOver: an opaque source replaces the destination; any source replaces a clear one', () => {
  for (let v = 0; v < 256; v += 5) {
    const over = rgba([[90, 91, 92, 200]]);
    blendOver(over, 0, v, 255 - v, 7, 255);
    assert.deepEqual(pixelsOf(over), [[v, 255 - v, 7, 255]]);
    const onClear = rgba([[90, 91, 92, 0]]);
    blendOver(onClear, 0, v, 255 - v, 7, Math.max(1, v));
    assert.deepEqual(pixelsOf(onClear), [[v, 255 - v, 7, Math.max(1, v)]]);
  }
});

test('blendOver: writes only the addressed pixel', () => {
  const dst = rgba([[1, 2, 3, 255], [10, 20, 30, 255], [4, 5, 6, 255]]);
  blendOver(dst, 4, 200, 100, 50, 128);
  assert.deepEqual(pixelsOf(dst), [[1, 2, 3, 255], [105, 60, 40, 255], [4, 5, 6, 255]]);
});

/** [below, above, opacity of the layer above, flattened result] — reference values of the server's flattening. */
const BLEND_VECTORS = [
  [[10, 20, 30, 255], [200, 100, 50, 255], 128, [105, 60, 40, 255]],
  [[10, 20, 30, 255], [200, 100, 50, 128], 255, [105, 60, 40, 255]],
  [[255, 0, 0, 128], [0, 0, 255, 128], 255, [85, 0, 170, 192]],
  [[255, 0, 0, 128], [0, 0, 255, 128], 128, [153, 0, 102, 160]],
  [[0, 255, 0, 64], [255, 255, 255, 200], 77, [140, 255, 140, 109]],
  [[12, 34, 56, 0], [200, 100, 50, 255], 1, [200, 100, 50, 1]],
  [[12, 34, 56, 255], [200, 100, 50, 255], 1, [13, 34, 56, 255]],
  [[12, 34, 56, 255], [200, 100, 50, 1], 255, [13, 34, 56, 255]],
  [[12, 34, 56, 200], [200, 100, 50, 255], 254, [199, 100, 50, 255]],
  [[90, 90, 90, 255], [255, 255, 255, 255], 0, [90, 90, 90, 255]],
  [[1, 2, 3, 7], [250, 251, 252, 3], 255, [76, 77, 78, 10]],
];

test('compositeVisibleLayers: translucent blends match the server flattening bit for bit', () => {
  for (const [below, above, opacity, want] of BLEND_VECTORS) {
    const stack = [layer('a'), layer('b', { opacity })];
    const out = compositeVisibleLayers(1, 1, stack, { a: rgba([below]), b: rgba([above]) });
    assert.deepEqual(pixelsOf(out), [want], JSON.stringify([below, above, opacity]));
  }
});

// ---------------------------------------------------------------------------- compositeVisibleLayers

test('compositeVisibleLayers: a flat asset or no layers gives a transparent canvas of the right size', () => {
  for (const stack of [null, undefined, []]) {
    const out = compositeVisibleLayers(3, 2, stack, {});
    assert.ok(out instanceof Uint8ClampedArray);
    assert.equal(out.length, 3 * 2 * 4);
    assert.ok(out.every((v) => v === 0));
  }
  assert.equal(compositeVisibleLayers(0, 0, three(), {}).length, 0);
});

test('compositeVisibleLayers: a single opaque layer comes out unchanged, in a new buffer', () => {
  const base = rgba([RED, GREEN, BLUE, [9, 8, 7, 255]]);
  const out = compositeVisibleLayers(2, 2, [layer('base')], { base });
  assert.deepEqual(pixelsOf(out), [RED, GREEN, BLUE, [9, 8, 7, 255]]);
  assert.notEqual(out, base);
  out[0] = 1;
  assert.equal(base[0], 255, 'the layer buffer is never written');
});

test('compositeVisibleLayers: fully transparent pixels flatten to transparent black', () => {
  const out = compositeVisibleLayers(2, 1, [layer('base')], { base: rgba([[200, 100, 50, 0], [200, 100, 50, 1]]) });
  assert.deepEqual(pixelsOf(out), [CLEAR, [200, 100, 50, 1]]);
});

test('compositeVisibleLayers: opaque pixels of an upper layer cover the layers below', () => {
  const stack = three();
  const out = compositeVisibleLayers(3, 1, stack, {
    base: rgba([RED, RED, RED]),
    mid: rgba([CLEAR, GREEN, GREEN]),
    top: rgba([CLEAR, CLEAR, BLUE]),
  });
  assert.deepEqual(pixelsOf(out), [RED, GREEN, BLUE]);
});

test('compositeVisibleLayers: storage order is bottom -> top (the last layer wins)', () => {
  const bufs = { a: rgba([RED]), b: rgba([BLUE]) };
  assert.deepEqual(pixelsOf(compositeVisibleLayers(1, 1, [layer('a'), layer('b')], bufs)), [BLUE]);
  assert.deepEqual(pixelsOf(compositeVisibleLayers(1, 1, [layer('b'), layer('a')], bufs)), [RED]);
});

test('compositeVisibleLayers: a hidden layer contributes nothing', () => {
  const bufs = { base: rgba([RED, RED]), mid: rgba([GREEN, CLEAR]), top: rgba([CLEAR, BLUE]) };
  const hideMid = patchStack(three(), 'mid', { visible: false });
  assert.deepEqual(pixelsOf(compositeVisibleLayers(2, 1, hideMid, bufs)), [RED, BLUE]);
  const hideTop = patchStack(three(), 'top', { visible: false });
  assert.deepEqual(pixelsOf(compositeVisibleLayers(2, 1, hideTop, bufs)), [GREEN, RED]);
  const hideBase = patchStack(three(), 'base', { visible: false });
  assert.deepEqual(pixelsOf(compositeVisibleLayers(1, 1, hideBase, { base: rgba([RED]), mid: rgba([CLEAR]), top: rgba([CLEAR]) })), [CLEAR]);
});

test('compositeVisibleLayers: hiding every layer gives a transparent canvas', () => {
  const stack = three().map((l) => ({ ...l, visible: false }));
  const out = compositeVisibleLayers(1, 1, stack, { base: rgba([RED]), mid: rgba([GREEN]), top: rgba([BLUE]) });
  assert.deepEqual(pixelsOf(out), [CLEAR]);
});

test('compositeVisibleLayers: opacity 0 behaves like hidden, even as the bottom layer', () => {
  const bufs = { base: rgba([RED]), top: rgba([BLUE]) };
  assert.deepEqual(pixelsOf(compositeVisibleLayers(1, 1, [layer('base'), layer('top', { opacity: 0 })], bufs)), [RED]);
  assert.deepEqual(pixelsOf(compositeVisibleLayers(1, 1, [layer('base', { opacity: 0 }), layer('top')], bufs)), [BLUE]);
  assert.deepEqual(pixelsOf(compositeVisibleLayers(1, 1, [layer('base', { opacity: 0 })], bufs)), [CLEAR]);
});

test('compositeVisibleLayers: a translucent layer over transparency keeps its color and scales its alpha', () => {
  const out = compositeVisibleLayers(2, 1, [layer('base', { opacity: 128 })], { base: rgba([RED, [10, 20, 30, 100]]) });
  assert.deepEqual(pixelsOf(out), [[255, 0, 0, 128], [10, 20, 30, 50]]);
});

test('compositeVisibleLayers: a half-opaque layer mixes evenly with an opaque layer below', () => {
  const out = compositeVisibleLayers(1, 1, [layer('base'), layer('top', { opacity: 128 })],
    { base: rgba([[0, 0, 0, 255]]), top: rgba([[255, 255, 255, 255]]) });
  assert.deepEqual(pixelsOf(out), [[128, 128, 128, 255]]);
});

test('compositeVisibleLayers: opacity fades monotonically from the lower to the upper layer', () => {
  let last = -1;
  for (let opacity = 0; opacity <= 255; opacity += 15) {
    const out = compositeVisibleLayers(1, 1, [layer('base'), layer('top', { opacity })],
      { base: rgba([[0, 0, 0, 255]]), top: rgba([[255, 255, 255, 255]]) });
    assert.equal(out[3], 255);
    assert.ok(out[0] >= last, `opacity ${opacity}: ${out[0]} < ${last}`);
    assert.ok(Math.abs(out[0] - opacity) <= 1, `opacity ${opacity} mixed to ${out[0]}`);
    last = out[0];
  }
  assert.equal(last, 255);
});

test('compositeVisibleLayers: a translucent bottom layer under an opaque top pixel is covered', () => {
  const out = compositeVisibleLayers(2, 1, [layer('base', { opacity: 100 }), layer('top')],
    { base: rgba([RED, RED]), top: rgba([BLUE, CLEAR]) });
  assert.deepEqual(pixelsOf(out), [BLUE, [255, 0, 0, 100]]);
});

test('compositeVisibleLayers: accepts edit buffers ({data}) as well as raw pixel arrays', () => {
  const stack = [layer('base'), layer('top')];
  const raw = compositeVisibleLayers(2, 1, stack, { base: rgba([RED, RED]), top: rgba([CLEAR, BLUE]) });
  const wrapped = compositeVisibleLayers(2, 1, stack, {
    base: { data: rgba([RED, RED]), w: 2, h: 1 },
    top: { data: rgba([CLEAR, BLUE]), w: 2, h: 1 },
  });
  assert.deepEqual(pixelsOf(wrapped), pixelsOf(raw));
  assert.deepEqual(pixelsOf(raw), [RED, BLUE]);
});

test('compositeVisibleLayers: a layer without a usable buffer is skipped, the rest still composite', () => {
  const stack = three();
  const bufs = { base: rgba([RED, RED]), mid: rgba([GREEN]), top: rgba([CLEAR, BLUE]) };   // mid has the wrong size
  assert.deepEqual(pixelsOf(compositeVisibleLayers(2, 1, stack, bufs)), [RED, BLUE]);
  assert.deepEqual(pixelsOf(compositeVisibleLayers(2, 1, stack, { top: bufs.top })), [CLEAR, BLUE]);
  assert.deepEqual(pixelsOf(compositeVisibleLayers(2, 1, stack, null)), [CLEAR, CLEAR]);
});

test('compositeVisibleLayers: a skipped bottom layer does not turn the next one into a blind copy', () => {
  // The first layer that really composites still drops the color of its invisible pixels.
  const out = compositeVisibleLayers(1, 1, [layer('base', { visible: false }), layer('top')],
    { base: rgba([RED]), top: rgba([[9, 9, 9, 0]]) });
  assert.deepEqual(pixelsOf(out), [CLEAR]);
});

test('compositeVisibleLayers: larger canvases composite every pixel', () => {
  const w = 8, h = 6;
  const base = solid(w, h, RED);
  const top = solid(w, h, CLEAR);
  for (let y = 0; y < h; y++) for (let x = 0; x < w; x++) if ((x + y) % 2) top.set(BLUE, (y * w + x) * 4);
  const out = pixelsOf(compositeVisibleLayers(w, h, [layer('base'), layer('top')], { base, top }));
  assert.equal(out.length, w * h);
  out.forEach((px, i) => assert.deepEqual(px, ((i % w) + Math.floor(i / w)) % 2 ? BLUE : RED, `pixel ${i}`));
});

test('compositeVisibleLayers: painting on the active layer shows up in the next composite', () => {
  // The live preview recomposites from the edit buffers while a stroke is in flight.
  const stack = [layer('base'), layer('ink')];
  const bufs = { base: solid(2, 2, RED), ink: solid(2, 2, CLEAR) };
  assert.deepEqual(pixelsOf(compositeVisibleLayers(2, 2, stack, bufs)), [RED, RED, RED, RED]);
  bufs.ink.set(GREEN, 3 * 4);
  assert.deepEqual(pixelsOf(compositeVisibleLayers(2, 2, stack, bufs)), [RED, RED, RED, GREEN]);
  const hidden = patchStack(stack, 'ink', { visible: false });
  assert.deepEqual(pixelsOf(compositeVisibleLayers(2, 2, hidden, bufs)), [RED, RED, RED, RED]);
});

// ---------------------------------------------------------------------------- layerShows / missing buffers

test('layerShows: visible and not fully transparent', () => {
  assert.equal(layerShows(layer('a')), true);
  assert.equal(layerShows(layer('a', { opacity: 1 })), true);
  assert.equal(layerShows(layer('a', { opacity: 0 })), false);
  assert.equal(layerShows(layer('a', { visible: false })), false);
  assert.equal(layerShows(null), false);
});

test('missingLayerBuffers: showing layers whose pixels are not loaded (or the wrong size)', () => {
  const stack = [layer('base'), layer('mid', { visible: false }), layer('fx', { opacity: 0 }), layer('top')];
  const px = solid(2, 1, RED);
  assert.deepEqual(missingLayerBuffers(2, 1, stack, {}), ['base', 'top']);
  assert.deepEqual(missingLayerBuffers(2, 1, stack, { base: px }), ['top']);
  assert.deepEqual(missingLayerBuffers(2, 1, stack, { base: px, top: { data: px } }), []);
  assert.deepEqual(missingLayerBuffers(2, 1, stack, { base: px, top: solid(1, 1, RED) }), ['top']);
  assert.deepEqual(missingLayerBuffers(2, 1, stack, null), ['base', 'top']);
  assert.deepEqual(missingLayerBuffers(2, 1, null, {}), []);
});
