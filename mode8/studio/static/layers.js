// Mode 8 Studio — layer-stack helpers: ordering, guards and the live compositing preview.
// Pure functions over plain data (no DOM, no network), so Node can unit-test them directly.
//
// A stack is `null` (flat asset) or an array of `{id, name, visible, opacity, file, sha256}` stored
// bottom -> top, exactly as the server returns it. The Layers panel lists it top -> bottom.

export const OPACITY_MAX = 255;
export const LAYER_NAME_MAX = 128;
export const LAYER_KIND_PREFIX = 'layer:';

// ---------------------------------------------------------------------------
// Kinds, ids and normalization
// ---------------------------------------------------------------------------

/** Pixel-buffer kind of a layer id: `base` -> `layer:base`. */
export const layerKind = (id) => `${LAYER_KIND_PREFIX}${id}`;

export const isLayerKind = (kind) => typeof kind === 'string' && kind.startsWith(LAYER_KIND_PREFIX)
  && kind.length > LAYER_KIND_PREFIX.length;

/** Layer id of a `layer:<id>` kind, or null for any other kind. */
export const layerIdOf = (kind) => (isLayerKind(kind) ? kind.slice(LAYER_KIND_PREFIX.length) : null);

/** Integer opacity 0..255 from any input; anything unreadable counts as fully opaque. */
export function clampOpacity(value) {
  const n = typeof value === 'string' && value.trim() !== '' ? Number(value) : value;
  if (typeof n !== 'number' || !Number.isFinite(n)) return OPACITY_MAX;
  return Math.max(0, Math.min(OPACITY_MAX, Math.round(n)));
}

/** Readout for an opacity slider: 255 -> `100%`, 128 -> `50%`. */
export const opacityLabel = (opacity) => `${Math.round((clampOpacity(opacity) / OPACITY_MAX) * 100)}%`;

/**
 * A clean copy of a server stack, or null when the asset is flat (no stack, an empty list, or
 * something that is not a list). Entries without a usable id and repeated ids are dropped.
 */
export function normalizeStack(layers) {
  if (!Array.isArray(layers)) return null;
  const out = [];
  const seen = new Set();
  for (const l of layers) {
    if (!l || typeof l !== 'object') continue;
    const id = typeof l.id === 'string' || typeof l.id === 'number' ? String(l.id) : '';
    if (!id || seen.has(id)) continue;
    seen.add(id);
    out.push({
      id,
      name: typeof l.name === 'string' && l.name !== '' ? l.name : id,
      visible: l.visible !== false,
      opacity: clampOpacity(l.opacity === undefined || l.opacity === null ? OPACITY_MAX : l.opacity),
      file: typeof l.file === 'string' ? l.file : `${id}.png`,
      sha256: typeof l.sha256 === 'string' ? l.sha256 : null,
    });
  }
  return out.length ? out : null;
}

export const isLayered = (stack) => Array.isArray(stack) && stack.length > 0;

/** Index of a layer in storage order (0 = bottom), or -1. */
export function layerIndex(stack, id) {
  if (!isLayered(stack) || id === null || id === undefined) return -1;
  return stack.findIndex((l) => l.id === id);
}

export function findLayer(stack, id) {
  const i = layerIndex(stack, id);
  return i < 0 ? null : stack[i];
}

/** Everything the panel and the flattened image depend on, as one comparable string. */
export function stackSignature(stack) {
  if (!isLayered(stack)) return '';
  return JSON.stringify(stack.map((l) => [l.id, l.name, !!l.visible, l.opacity, l.sha256 || '']));
}

// ---------------------------------------------------------------------------
// Display order & reordering
// ---------------------------------------------------------------------------

/** The stack as the panel lists it: top-most layer first. Always a new array. */
export function displayOrder(stack) {
  return isLayered(stack) ? stack.slice().reverse() : [];
}

/** A layer can move one row up in the panel unless it is already the top-most layer. */
export function canMoveUp(stack, id) {
  const i = layerIndex(stack, id);
  return i >= 0 && i < stack.length - 1;
}

/** A layer can move one row down in the panel unless it is already the bottom layer. */
export function canMoveDown(stack, id) {
  return layerIndex(stack, id) > 0;
}

/**
 * Move a layer by `delta` rows in the panel (negative = up, towards the top of the stack;
 * positive = down, towards the bottom) and return the new id order bottom -> top, ready for the
 * reorder endpoint. Moves past either end stop there; null when nothing would change.
 */
export function moveLayerOrder(stack, id, delta) {
  const from = layerIndex(stack, id);
  const rows = Math.trunc(Number(delta));
  if (from < 0 || !Number.isFinite(rows) || rows === 0) return null;
  // One row up in the panel is one step towards the end of the storage order.
  const to = Math.max(0, Math.min(stack.length - 1, from - rows));
  if (to === from) return null;
  const order = stack.map((l) => l.id);
  order.splice(from, 1);
  order.splice(to, 0, id);
  return order;
}

/** Merge-down needs a layer underneath. */
export function canMergeDown(stack, id) {
  return layerIndex(stack, id) > 0;
}

/** The last remaining layer cannot be deleted (flatten the asset instead). */
export function canDelete(stack, id) {
  return layerIndex(stack, id) >= 0 && stack.length > 1;
}

/** Mirrors the server's cap on layers per asset. */
export const MAX_LAYERS = 32;

export function canAddLayer(stack, max = MAX_LAYERS) {
  return !isLayered(stack) || stack.length < max;
}

// ---------------------------------------------------------------------------
// Active layer
// ---------------------------------------------------------------------------

/**
 * The layer that should be active for `stack`: `currentId` while it still exists, otherwise the
 * top-most layer; null for a flat asset.
 */
export function resolveActiveLayerId(stack, currentId) {
  if (!isLayered(stack)) return null;
  if (layerIndex(stack, currentId) >= 0) return currentId;
  return stack[stack.length - 1].id;
}

/** Which layer to activate once `id` is gone (deleted, merged down): the one below, else the one above. */
export function neighborLayerId(stack, id) {
  const i = layerIndex(stack, id);
  if (i < 0) return resolveActiveLayerId(stack, null);
  if (i > 0) return stack[i - 1].id;
  return stack.length > 1 ? stack[1].id : null;
}

/** A copy of the stack with `props` merged into one layer (optimistic UI updates); null stays null. */
export function patchStack(stack, id, props) {
  if (!isLayered(stack)) return null;
  return stack.map((l) => {
    if (l.id !== id) return l;
    const next = { ...l };
    if (props && typeof props.name === 'string') next.name = props.name;
    if (props && typeof props.visible === 'boolean') next.visible = props.visible;
    if (props && props.opacity !== undefined && props.opacity !== null) next.opacity = clampOpacity(props.opacity);
    return next;
  });
}

/** A trimmed, valid layer name, or null when the text cannot be used as one. */
export function cleanLayerName(text) {
  if (typeof text !== 'string') return null;
  const name = text.trim();
  if (!name || name.length > LAYER_NAME_MAX) return null;
  for (let i = 0; i < name.length; i++) if (name.charCodeAt(i) < 32) return null;
  return name;
}

/** `Layer N` for the next added layer, skipping names already in use. */
export function nextLayerName(stack, base = 'Layer') {
  const used = new Set(isLayered(stack) ? stack.map((l) => l.name) : []);
  // A flat asset becomes "Base" + the new layer, so numbering starts at 1 either way.
  for (let n = isLayered(stack) ? stack.length : 1; ; n++) {
    const name = `${base} ${n}`;
    if (!used.has(name)) return name;
  }
}

// ---------------------------------------------------------------------------
// Compositing (live preview)
// ---------------------------------------------------------------------------

/** Alpha of a pixel on a layer with the given opacity: the server's `(a * opacity + 127) // 255`. */
export function scaleAlpha(alpha, opacity) {
  return Math.floor((alpha * opacity + 127) / 255);
}

const div255 = (a) => ((a >> 8) + a) >> 8;
const PRECISION = 7;
const HALF = 0x80 << PRECISION;

/**
 * Source-over one straight-alpha RGBA pixel onto `dst[o..o+3]` in place. Integer math identical to
 * the server's flattening, so the live preview and the saved master agree bit for bit.
 */
export function blendOver(dst, o, sr, sg, sb, sa) {
  if (sa === 0) return;
  const da = dst[o + 3];
  if (sa === 255 || da === 0) {
    dst[o] = sr; dst[o + 1] = sg; dst[o + 2] = sb; dst[o + 3] = sa;
    return;
  }
  const outA255 = sa * 255 + da * (255 - sa);
  const coefSrc = Math.floor((sa * 255 * 255 * (1 << PRECISION)) / outA255);
  const coefDst = 255 * (1 << PRECISION) - coefSrc;
  dst[o] = div255(sr * coefSrc + dst[o] * coefDst + HALF) >> PRECISION;
  dst[o + 1] = div255(sg * coefSrc + dst[o + 1] * coefDst + HALF) >> PRECISION;
  dst[o + 2] = div255(sb * coefSrc + dst[o + 2] * coefDst + HALF) >> PRECISION;
  dst[o + 3] = div255(outA255 + 0x80);
}

/** The RGBA bytes of a buffer entry: a typed array itself, or an edit buffer's `.data`. */
const pixelsOf = (entry) => (entry && entry.data !== undefined ? entry.data : entry) || null;

const usable = (entry, width, height) => {
  const px = pixelsOf(entry);
  return !!px && px.length === width * height * 4;
};

/** Does this layer contribute to the flattened image at all? */
export const layerShows = (layer) => !!layer && layer.visible !== false && clampOpacity(layer.opacity) > 0;

/** Ids of showing layers whose pixel buffer is missing or the wrong size: the preview needs them. */
export function missingLayerBuffers(width, height, stack, buffersById) {
  if (!isLayered(stack)) return [];
  const bufs = buffersById || {};
  return stack.filter((l) => layerShows(l) && !usable(bufs[l.id], width, height)).map((l) => l.id);
}

/**
 * Flatten the showing layers bottom -> top with source-over, honoring `visible` and `opacity`.
 * `buffersById` maps layer id -> RGBA bytes (or an object with `.data`). Returns a new
 * Uint8ClampedArray of `width * height * 4`; a layer without a usable buffer is skipped (see
 * `missingLayerBuffers`), and a flat asset composites to full transparency.
 */
export function compositeVisibleLayers(width, height, stack, buffersById) {
  const w = Math.max(0, width | 0), h = Math.max(0, height | 0);
  const out = new Uint8ClampedArray(w * h * 4);
  if (!isLayered(stack)) return out;
  const bufs = buffersById || {};
  let first = true;
  for (const layer of stack) {
    if (!layerShows(layer) || !usable(bufs[layer.id], w, h)) continue;
    const src = pixelsOf(bufs[layer.id]);
    const opacity = clampOpacity(layer.opacity);
    if (first && opacity === OPACITY_MAX) {
      // The first full-opacity layer lands on an empty canvas: a copy, minus invisible pixels.
      out.set(src);
      for (let o = 3; o < out.length; o += 4) {
        if (out[o] === 0) { out[o - 3] = 0; out[o - 2] = 0; out[o - 1] = 0; }
      }
    } else if (opacity === OPACITY_MAX) {
      for (let o = 0; o < out.length; o += 4) blendOver(out, o, src[o], src[o + 1], src[o + 2], src[o + 3]);
    } else {
      for (let o = 0; o < out.length; o += 4) {
        const a = src[o + 3];
        if (a) blendOver(out, o, src[o], src[o + 1], src[o + 2], scaleAlpha(a, opacity));
      }
    }
    first = false;
  }
  return out;
}
