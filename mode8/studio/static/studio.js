// Mode 8 Studio — interactive pixel-art editor & AI workbench.
// Vanilla ES modules, no build step, no external resources: ships as-is in the wheel.

import {
  ZOOM_LEVELS, partColor, ditherPick, bresenham, rectPixels, floodRegion,
  bytesToB64, b64ToBytes, rgbToHex, hexToRgb, nearestColor, uniqueColors,
  buffersEqual, animationOf,
  extractRect, pasteRect, clearRect, flipRectH, flipRectV, shiftWrap, isLCorner, stepShadeColor,
  generateHueShiftedRamp, remapRgbaToPalette,
} from './pixels.js';
import {
  api, apiBlob, apiBitmap, assetPath, kindSegment, connectEvents,
  listPalettes, savePalette, importPalette, deletePalette,
  listLayers, addLayer, patchLayer, deleteLayer, reorderLayers, duplicateLayer, mergeLayerDown, flattenLayers,
  wrapShift as postWrapShift, lint as postLint, lintFix, outline as postOutline, acceptCandidate, exportAsset,
} from './api.js';
import {
  LAYER_NAME_MAX, layerKind, isLayerKind, layerIdOf, normalizeStack, findLayer, stackSignature,
  displayOrder, canMoveUp, canMoveDown, moveLayerOrder, canMergeDown, canDelete, canAddLayer,
  resolveActiveLayerId, neighborLayerId, patchStack, cleanLayerName, nextLayerName, opacityLabel,
  clampOpacity, layerShows, missingLayerBuffers, compositeVisibleLayers,
} from './layers.js';

// ---------------------------------------------------------------------------
// Small DOM helpers
// ---------------------------------------------------------------------------

const $ = (id) => document.getElementById(id);

/** Element builder: h('button', {class: 'btn', onclick: fn}, 'Label'). Text is never parsed as HTML. */
function h(tag, props, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k.startsWith('on')) el.addEventListener(k.slice(2), v);
    else if (k === 'class') el.className = v;
    else if (k === 'style') el.style.cssText = v;
    else if (k === 'dataset') Object.assign(el.dataset, v);
    else if (k in el && k !== 'list') el[k] = v;
    else el.setAttribute(k, v === true ? '' : v);
  }
  for (const kid of kids.flat()) {
    if (kid === null || kid === undefined || kid === false) continue;
    el.append(kid.nodeType ? kid : document.createTextNode(String(kid)));
  }
  return el;
}

function clear(el) {
  while (el.firstChild) el.removeChild(el.firstChild);
  return el;
}

function pressed(el, on) {
  el.setAttribute('aria-pressed', on ? 'true' : 'false');
}

function toast(message, kind = '', ms = 2600) {
  const el = h('div', { class: `toast ${kind}` }, message);
  $('toasts').append(el);
  setTimeout(() => {
    el.classList.add('out');
    setTimeout(() => el.remove(), 260);
  }, ms);
}

const errText = (err) => (err && err.message) || String(err);

/** Run an async UI action with a busy button and a toast on failure. */
async function run(button, fn) {
  if (button) button.disabled = true;
  try {
    return await fn();
  } catch (err) {
    toast(errText(err), 'error', 4200);
    return undefined;
  } finally {
    if (button) button.disabled = false;
    syncUI();
  }
}

function prefGet(key, fallback) {
  try {
    const v = window.localStorage.getItem(`mode8.studio.${key}`);
    return v === null ? fallback : JSON.parse(v);
  } catch {
    return fallback;
  }
}

function prefSet(key, value) {
  try {
    window.localStorage.setItem(`mode8.studio.${key}`, JSON.stringify(value));
  } catch {
    // Storage unavailable (private window): preferences just don't persist.
  }
}

// ---------------------------------------------------------------------------
// State
// ---------------------------------------------------------------------------

const DEFAULT_RIGS = ['humanoid', 'quadruped', 'boss_quadruped', 'flyer', 'topdown', 'mech', 'vehicle'];
/** Archetypes whose name is not simply `<rig>_<facing>`. */
const ARCHETYPE_RIGS = { knight: 'humanoid', adventurer: 'humanoid', topdown_hero: 'topdown', starfighter: 'vehicle' };
/** Used when /api/info carries no `art_types` (an older server); mirrors the backend catalog. */
const DEFAULT_ART_TYPES = [
  { id: 'sprite', label: 'Sprite', preset: 'kleinedit', default_size: [32, 36], transparent: true, outline_black: true, metric: 'redmean', dither: 'none', tile_x: false, tile_y: false },
  { id: 'portrait', label: 'Portrait / Bust', preset: 'style', default_size: [64, 64], transparent: false, outline_black: false, metric: 'oklab', dither: 'bayer4', tile_x: false, tile_y: false },
  { id: 'isometric', label: 'Isometric Asset', preset: 'style', default_size: [64, 64], transparent: true, outline_black: true, metric: 'oklab', dither: 'none', tile_x: false, tile_y: false },
  { id: 'topdown', label: 'Top-Down RPG', preset: 'kleinedit', default_size: [32, 32], transparent: true, outline_black: true, metric: 'oklab', dither: 'none', tile_x: false, tile_y: false },
  { id: 'scene', label: 'Scene / Cutscene / Title', preset: 'style', default_size: [320, 180], transparent: false, outline_black: false, metric: 'oklab', dither: 'bayer4', tile_x: false, tile_y: false },
  { id: 'icon', label: 'Inventory Icon', preset: 'style', default_size: [24, 24], transparent: true, outline_black: true, metric: 'oklab', dither: 'none', tile_x: false, tile_y: false },
  { id: 'tile', label: 'Seamless Tile / Texture', preset: 'style', default_size: [64, 64], transparent: false, outline_black: false, metric: 'oklab', dither: 'none', tile_x: true, tile_y: true },
];
const SKY = '#080818';
/** Canvas backdrops, cycled with K; `null` paints the transparency checker. */
const BACKDROPS = { sky: SKY, checker: null, charcoal: '#1f222b', light: '#d8dde8' };
const BACKDROP_ORDER = ['sky', 'checker', 'charcoal', 'light'];
const BACKDROP_LABELS = { sky: 'Sky', checker: 'Checker', charcoal: 'Charcoal', light: 'Light' };
const savedBackdrop = prefGet('bg', 'sky');

const S = {
  info: {},
  palettes: [],
  palRev: 0,           // bumped whenever the palette library is re-read
  palEdit: null,       // palette editor working copy: {origin, source, colors, sel, free, dirty, rev}
  swapSpec: null,      // live palette-swap preview: {id, name, colors, metric, dither, unsaved}
  assets: [],
  name: null,
  detail: null,
  epoch: 0,

  mode: 'master',
  layers: {},          // kind -> edit buffer ('master', 'pins', 'frame:<name>', 'layer:<id>', ...)
  stack: null,         // layer stack bottom -> top: [{id, name, visible, opacity, file, sha256}]; null = flat asset
  activeLayerId: null, // the layer the Master tab paints on (null on a flat asset)
  frames: [],          // [{name, has_override, url, bmp}]
  frame: null,         // selected frame name

  tool: 'pencil',
  size: 1,
  rectFill: false,
  mirror: false,
  dither: false,
  perfect: false,      // pixel-perfect 1px strokes
  shadeDir: -1,        // shade brush: -1 darkens on left-drag, +1 lightens
  bayer: 4,
  ditherLevel: 8,
  primary: [255, 255, 255],   // [r,g,b] or null (transparent)
  secondary: null,
  partId: 1,
  outlineSwatch: true,

  mask: null, maskW: 0, maskH: 0, maskRev: 0,

  view: { zoom: 8, ox: 0, oy: 0 },
  gridUser: null,      // null = automatic (>= 8x)
  bg: BACKDROP_ORDER.includes(savedBackdrop) ? savedBackdrop : 'sky',
  tiled: false,        // 3x3 wrap preview + wrap painting
  tiledUser: false,    // the user switched Tiled on by hand: keep it across non-tile assets
  ghost: false,
  lintOverlay: true,
  onion: false,
  showPins: false,

  lint: null,
  quality: null,       // advisory quality report {pass, score, issues, metrics} while Quality checks is on
  focusIssue: null,
  previewScale: prefGet('previewScale', 2),

  playing: false,
  fps: 8,
  anim: '',
  playIdx: 0,
  playAt: 0,

  inspTab: 'lint',
  ai: { mode: 'gen', n: 1, genPreset: null },
  doctor: null,
  job: null,
  peek: null,          // candidate bitmap shown over the canvas (hovered or pinned)
  peekPin: null,       // {bmp, index, card} once a candidate is pinned for compare
  peekHold: false,     // "hold to compare": hide the peek while held
  wipe: 100,           // % of the canvas width showing the pinned candidate
  wipeDrag: null,      // {pointerId, grab} while the compare divider is dragged on the canvas

  sel: null,           // marquee: {x, y, w, h, float, origRect, baseSnap, under, layer}
  clip: null,          // in-memory clipboard {w, h, bpp, cls, data}; survives frame and asset switches

  stroke: null,
  hover: null,
  spaceDown: false,
  pan: null,
  conflict: null,
  lastOwnWrite: 0,
  pendingDisk: false,
};

const canvas = $('canvas');
const ctx = canvas.getContext('2d');
const preview = $('preview');
const pctx = preview.getContext('2d');

let needsDraw = true;
const redraw = () => { needsDraw = true; };

// ---------------------------------------------------------------------------
// Layers
// ---------------------------------------------------------------------------

let layerSerial = 0;

function makeLayer(kind, w, h, data, sha, exists) {
  const type = kind === 'parts' ? 'index' : 'rgba';
  return {
    kind, type, w, h, sha: sha || null, exists: !!exists, uid: ++layerSerial,
    data: data || (type === 'index' ? new Uint8Array(w * h) : new Uint8ClampedArray(w * h * 4)),
    rev: 0, dirty: false, saving: false, queued: false, conflict: false, chain: Promise.resolve(),
    _canvas: null, _rev: -1,
  };
}

function parseSize(size) {
  if (Array.isArray(size) && size.length >= 2) return [size[0] | 0, size[1] | 0];
  if (size && typeof size === 'object') return [size.width | 0 || size.w | 0, size.height | 0 || size.h | 0];
  const m = /^(\d+)\s*[x×,]\s*(\d+)$/.exec(String(size || ''));
  return m ? [parseInt(m[1], 10), parseInt(m[2], 10)] : [0, 0];
}

function baseSize() {
  const m = S.layers.master;
  if (m) return [m.w, m.h];
  const [w, hh] = parseSize(S.detail && S.detail.size);
  return [w || 32, hh || 32];
}

async function fetchLayer(kind) {
  const name = S.name;
  let r;
  try {
    r = await api(assetPath(name, `/pixels/${kindSegment(kind)}`));
  } catch (err) {
    // A layer that is gone has no blank stand-in: painting on one would save into nothing.
    if (err.status !== 404 || isLayerKind(kind)) throw err;
    const [w, hh] = baseSize();
    return makeLayer(kind, w, hh, null, null, false);
  }
  const w = r.width, hh = r.height;
  let data;
  if (kind === 'parts') {
    if (r.parts_b64) {
      data = b64ToBytes(r.parts_b64);
    } else {
      const rgba = b64ToBytes(r.rgba_b64 || '');
      data = new Uint8Array(w * hh);
      for (let i = 0; i < data.length; i++) data[i] = rgba[i * 4] || 0;
    }
    if (data.length !== w * hh) data = new Uint8Array(w * hh);
  } else {
    const bytes = b64ToBytes(r.rgba_b64 || '');
    data = bytes.length === w * hh * 4 ? new Uint8ClampedArray(bytes.buffer) : new Uint8ClampedArray(w * hh * 4);
  }
  return makeLayer(kind, w, hh, data, r.sha256, r.exists !== false);
}

async function ensureLayer(kind) {
  if (S.layers[kind]) return S.layers[kind];
  const epoch = S.epoch;
  const layer = await fetchLayer(kind);
  if (epoch !== S.epoch) return null;
  if (!S.layers[kind]) S.layers[kind] = layer;
  redraw();
  return S.layers[kind];
}

async function reloadLayer(kind) {
  const epoch = S.epoch;
  const fresh = await fetchLayer(kind);
  if (epoch !== S.epoch) return null;
  S.layers[kind] = fresh;
  redraw();
  return fresh;
}

/** The buffer the Master tab edits: the active layer of a layered asset, master.png itself otherwise. */
const masterKind = () => (S.stack && S.activeLayerId ? layerKind(S.activeLayerId) : 'master');
const editKind = () => {
  if (S.mode === 'master') return masterKind();
  if (S.mode === 'frame') return S.frame ? `frame:${S.frame}` : masterKind();
  return S.mode;
};
const cur = () => S.layers[editKind()] || null;
/** Hand edits to the artwork itself (master.png or one of its layers), as opposed to draft / parts / pins / frames. */
const isArtKind = (kind) => kind === 'master' || isLayerKind(kind);
const settled = (l) => !l.dirty && !l.saving && !l.queued && !l.conflict;

/** Offscreen canvas holding a layer's display image, rebuilt only when the layer changed. */
function layerCanvas(layer) {
  if (layer._canvas && layer._rev === layer.rev) return layer._canvas;
  const c = layer._canvas || document.createElement('canvas');
  c.width = layer.w;
  c.height = layer.h;
  const g = c.getContext('2d');
  const img = g.createImageData(layer.w, layer.h);
  const out = img.data;
  if (layer.type === 'index') {
    const colors = partColorTable();
    for (let i = 0; i < layer.data.length; i++) {
      const id = layer.data[i];
      if (!id) continue;
      const col = colors[id] || partColor(id);
      out[i * 4] = col[0]; out[i * 4 + 1] = col[1]; out[i * 4 + 2] = col[2]; out[i * 4 + 3] = 255;
    }
  } else if (layer.kind === 'pins') {
    for (let i = 0; i < layer.data.length; i += 4) {
      if (layer.data[i + 3] < 128) continue;
      out[i] = 94; out[i + 1] = 230; out[i + 2] = 200; out[i + 3] = 255;
    }
  } else {
    out.set(layer.data);
  }
  g.putImageData(img, 0, 0);
  layer._canvas = c;
  layer._rev = layer.rev;
  return c;
}

let maskCanvas = null;
let maskCanvasRev = -1;
function getMaskCanvas() {
  if (!S.mask) return null;
  if (maskCanvas && maskCanvasRev === S.maskRev) return maskCanvas;
  maskCanvas = maskCanvas || document.createElement('canvas');
  maskCanvas.width = S.maskW;
  maskCanvas.height = S.maskH;
  const g = maskCanvas.getContext('2d');
  const img = g.createImageData(S.maskW, S.maskH);
  for (let i = 0; i < S.mask.length; i++) {
    if (!S.mask[i]) continue;
    img.data[i * 4] = 255; img.data[i * 4 + 1] = 59; img.data[i * 4 + 2] = 78; img.data[i * 4 + 3] = 255;
  }
  g.putImageData(img, 0, 0);
  maskCanvasRev = S.maskRev;
  return maskCanvas;
}

function ensureMask() {
  const [w, hh] = baseSize();
  if (!S.mask || S.maskW !== w || S.maskH !== hh) {
    S.mask = new Uint8Array(w * hh);
    S.maskW = w;
    S.maskH = hh;
    S.maskRev++;
  }
  return S.mask;
}

function maskCount() {
  if (!S.mask) return 0;
  let n = 0;
  for (let i = 0; i < S.mask.length; i++) n += S.mask[i];
  return n;
}

// ---------------------------------------------------------------------------
// Saving, conflicts, undo
// ---------------------------------------------------------------------------

/** Queue a buffer save; saves of one buffer run strictly one after another. */
function queueSave(layer, opts = {}) {
  layer.dirty = true;
  if (opts.force) layer.conflict = false;
  if (!layer.queued) {
    layer.queued = true;
    const name = S.name, epoch = S.epoch;
    layer.chain = layer.chain.then(() => {
      layer.queued = false;
      return doSave(layer, name, epoch, opts);
    });
  }
  syncSaveState();
  return layer.chain;
}

async function doSave(layer, name, epoch, opts) {
  if (!layer.dirty || (layer.conflict && !opts.force)) return;
  layer.saving = true;
  layer.dirty = false;
  syncSaveState();
  const body = { width: layer.w, height: layer.h, actor: 'human' };
  if (layer.type === 'index') body.parts_b64 = bytesToB64(layer.data);
  else body.rgba_b64 = bytesToB64(new Uint8Array(layer.data.buffer, layer.data.byteOffset, layer.data.byteLength));
  // A layer save is guarded by that layer's own hash: other layers may have moved on meanwhile.
  const onLayer = isLayerKind(layer.kind);
  if (layer.sha && !opts.force) body[onLayer ? 'expected_layer_sha256' : 'expected_sha256'] = layer.sha;
  if (isArtKind(layer.kind)) body.update_pins = true;   // hand edits are auto-pinned
  try {
    S.lastOwnWrite = performance.now();
    const res = await api(assetPath(name, `/pixels/${kindSegment(layer.kind)}`), { method: 'PUT', body });
    S.lastOwnWrite = performance.now();
    layer.sha = (res && ((onLayer && res.layer_sha256) || res.sha256)) || layer.sha;
    layer.exists = true;
    layer.saveError = false;
    if (epoch === S.epoch) afterSave(layer, res || {});
  } catch (err) {
    layer.dirty = true;
    const live = epoch === S.epoch && S.layers[layer.kind] === layer;
    if (live && ((err.status === 409 && err.layered) || (err.status === 404 && onLayer))) {
      // The stack changed under this buffer (layers were added to a flat asset, or this layer is
      // gone): its pixels have nowhere to land any more, so the editor follows the disk.
      layer.dirty = false;
      toast(onLayer ? 'That layer no longer exists — reloaded the layer stack' : 'This asset now has layers — reloaded the layer stack', 'warn', 4200);
      reloadEverything().catch(() => {});
    } else if (err.status === 409) {
      layer.conflict = true;
      if (epoch === S.epoch) showConflict(layer);
    } else {
      layer.saveError = true;
      toast(`Save failed: ${errText(err)}`, 'error', 4200);
    }
  } finally {
    layer.saving = false;
    syncSaveState();
  }
}

/**
 * A master save auto-pinned the pixels it changed: pick the new pins up, unless a stroke or an
 * uncommitted marquee owns a layer buffer right now (the deferred disk refresh brings them in).
 */
function refreshPinsAfterSave(pins) {
  if (editBusy()) {
    S.pendingDisk = true;
    return;
  }
  const epoch = S.epoch;
  fetchLayer('pins').then((fresh) => {
    if (epoch !== S.epoch || S.layers.pins !== pins) return;
    if (pins.dirty || pins.saving || pins.queued) return;
    if (editBusy()) {
      S.pendingDisk = true;
      return;
    }
    if (S.sel && S.sel.layer === pins) S.sel = null;   // a marquee belongs to one layer buffer
    S.layers.pins = fresh;
    if (S.mode === 'pins' || S.tool === 'select') renderContext();
    redraw();
  }).catch(() => {});
}

function afterSave(layer, res) {
  const d = S.detail;
  if (d) {
    if ('can_undo' in res) d.can_undo = res.can_undo;
    else d.can_undo = true;
    if ('can_redo' in res) d.can_redo = res.can_redo;
    else d.can_redo = false;
    if ('stale' in res) d.stale = res.stale;
  }
  if (isArtKind(layer.kind)) {
    if (isLayerKind(layer.kind)) {
      // The server re-flattened master.png from the stack: follow its hashes, then its pixels.
      if (d && res.master_sha256) d.master_sha256 = res.master_sha256;
      if (Array.isArray(res.layers)) applyStack(res.layers);
      // With another layer save already waiting, that one's answer brings the master up to date.
      if (!Object.values(S.layers).some((l) => isLayerKind(l.kind) && (l.dirty || l.queued))) syncMaster();
    } else {
      if (d) d.master_sha256 = layer.sha;
      refreshAssetThumb(S.name);
    }
    if (res.lint && !lintIsCustom()) setLint(res.lint);
    else requestLint();
    const pins = S.layers.pins;
    if (pins && !pins.dirty && !pins.saving && !pins.queued) refreshPinsAfterSave(pins);
    else if (d) d.has_pins = true;
  } else if (layer.kind === 'draft') {
    if (d) d.has_draft = true;
    requestLint();
  } else if (layer.kind === 'parts') {
    if (d) d.has_parts = true;
  } else if (layer.kind === 'pins') {
    if (d) d.has_pins = true;
  } else if (layer.kind.startsWith('frame:')) {
    const f = S.frames.find((x) => x.name === layer.kind.slice(6));
    if (f) {
      f.has_override = true;
      setFrameBitmapFromLayer(f, layer);
    }
  }
  renderTimelineState();
  syncUI();
}

async function flushSaves() {
  selEnd(true);   // a pending marquee edit lands through the normal save path first
  for (let guard = 0; guard < 4; guard++) {
    const chains = Object.values(S.layers).map((l) => l.chain);
    await Promise.all(chains);
    if (!Object.values(S.layers).some((l) => l.queued || l.saving)) break;
  }
}

function syncSaveState() {
  const layers = Object.values(S.layers);
  const el = $('save-state');
  let state = 'idle', text = 'saved';
  if (layers.some((l) => l.conflict)) { state = 'error'; text = 'conflict'; }
  else if (layers.some((l) => l.saving)) { state = 'saving'; text = 'saving…'; }
  else if (layers.some((l) => l.saveError && l.dirty)) { state = 'error'; text = 'save failed'; }
  else if (layers.some((l) => l.dirty)) { state = 'dirty'; text = 'unsaved'; }
  if (!S.name) text = '';
  el.dataset.state = state;
  el.textContent = text;
}

function showConflict(layer) {
  S.conflict = layer.kind;
  const banner = clear($('banner'));
  const entry = findLayer(S.stack, layerIdOf(layer.kind));
  const label = isLayerKind(layer.kind) ? `layer ${entry ? entry.name : layerIdOf(layer.kind)}` : layer.kind.replace(/^frame:/, 'frame ');
  banner.append(
    h('span', { class: 'msg' }, `"${label}" changed on disk while you were editing. Your pixels are still here — nothing was overwritten.`),
    h('button', {
      class: 'btn sm',
      onclick: () => run(null, async () => {
        hideConflict(layer.kind);
        if (isLayerKind(layer.kind)) {
          // A layer's disk version comes with its stack and the master flattened from it.
          await reloadEverything();
        } else {
          await reloadLayer(layer.kind);
          await refreshDetail();
          afterLayerSwap();
        }
        toast('Took the disk version');
      }),
    }, 'Take Disk Version'),
    h('button', {
      class: 'btn sm primary',
      onclick: () => {
        hideConflict(layer.kind);
        const live = S.layers[layer.kind];
        if (live) queueSave(live, { force: true });
      },
    }, 'Overwrite with Mine'),
  );
  banner.hidden = false;
}

/** Dismiss the banner for `resolvedKind`; any other layer still in conflict gets its banner next. */
function hideConflict(resolvedKind) {
  S.conflict = null;
  $('banner').hidden = true;
  if (resolvedKind) {
    const next = Object.values(S.layers).find((l) => l.conflict && l.kind !== resolvedKind);
    if (next) showConflict(next);
  }
  syncSaveState();
}

/** Undo / redo one journal entry on the server, then follow it. */
function serverUndo(which) {
  return track(undoStep(which));
}

async function undoStep(which) {
  if (!S.name) return;
  // An uncommitted marquee edit is the newest change: undo simply drops it (button, quick bar or Ctrl+Z).
  if (which === 'undo' && S.sel && S.sel.baseSnap) {
    selEnd(false);
    return;
  }
  await flushSaves();
  if (Object.values(S.layers).some((l) => l.conflict)) {
    toast('Resolve the conflict first', 'warn');
    return;
  }
  await api(assetPath(S.name, `/${which}`), { method: 'POST', body: {} });
  await reloadEverything();
  toast(which === 'undo' ? 'Undone' : 'Redone');
}

// ---------------------------------------------------------------------------
// Layer stack: buffers, the live composite and the authoritative master
// ---------------------------------------------------------------------------

/** `stackKey()` at which `S.layers.master` was confirmed to be the server's flattening of the stack. */
let masterKey = null;
/** Display buffer of the live composite (kind `composite`), rebuilt when a layer or the stack changes. */
let composite = null;
let stackChain = Promise.resolve();
let stackOps = 0;        // layer requests in flight: their optimistic state is not on disk yet
let masterSyncSeq = 0;
/** Follow-up work in flight (stack requests, buffer loads, master syncs); `settle()` waits for it. */
const background = new Set();

function track(promise) {
  background.add(promise);
  const done = () => background.delete(promise);
  promise.then(done, done);
  return promise;
}

/** `{ stack, masterSha }` of an asset; a server without the layer API reads as a flat asset. */
async function fetchStack(name) {
  try {
    const r = await listLayers(name);
    return { stack: normalizeStack(r && r.layers), masterSha: (r && r.master_sha256) || null };
  } catch (err) {
    if (err.status === 404 || err.status === 405) return { stack: null, masterSha: null };
    throw err;
  }
}

/** Layer id -> loaded edit buffer, for the layers of the current stack. */
function layerBuffers() {
  const out = {};
  for (const l of S.stack || []) {
    const b = S.layers[layerKind(l.id)];
    if (b) out[l.id] = b;
  }
  return out;
}

/** Identity of everything the flattened image depends on: order, visibility, opacity and each showing buffer's revision. */
function stackKey() {
  return (S.stack || []).map((l) => {
    if (!layerShows(l)) return `${l.id}:-`;
    const b = S.layers[layerKind(l.id)];
    return `${l.id}:${l.opacity}:${b ? `${b.uid}.${b.rev}` : '?'}`;
  }).join('|');
}

/** A stroke or an uncommitted marquee is writing into this very buffer. */
const ownedByEdit = (layer) => (!!S.stroke && !!S.stroke.target && S.stroke.target.layer === layer)
  || (!!S.sel && !!S.sel.baseSnap && S.sel.layer === layer);

/**
 * Record whether the master buffer can stand in for the stack right now: its hash is the one the
 * server last reported, every showing layer is loaded at the stack's hash, and nothing is unsaved,
 * mid-stroke or still on its way to the server. Until then the Master tab shows the live composite.
 */
function vouchMaster() {
  const m = S.layers.master;
  const want = S.detail && S.detail.master_sha256;
  const ok = !!S.stack && !!m && settled(m) && (!want || m.sha === want)
    && stackOps === 0 && !layerUiBusy && !editBusy()
    && S.stack.every((l) => {
      if (!layerShows(l)) return true;
      const b = S.layers[layerKind(l.id)];
      return !!b && settled(b) && (!l.sha256 || b.sha === l.sha256);
    });
  masterKey = ok ? stackKey() : null;
}

/** The showing layers flattened in the browser, or null while one of their buffers is not loaded. */
function liveComposite(w, hh) {
  const bufs = layerBuffers();
  if (missingLayerBuffers(w, hh, S.stack, bufs).length) return null;
  const key = `${w}x${hh}|${stackKey()}`;
  if (!composite || composite.w !== w || composite.h !== hh) composite = makeLayer('composite', w, hh, null, null, true);
  if (composite.key !== key) {
    composite.data = compositeVisibleLayers(w, hh, S.stack, bufs);
    composite.key = key;
    composite.rev++;
  }
  return composite;
}

/**
 * What the canvas shows for the buffer being edited. A layer of a layered asset is shown as the
 * whole stack: the server's own flattening (master.png) while it is in sync, and a bit-identical
 * live composite of the edit buffers from the first painted pixel until the save has landed.
 */
function viewLayer(L = cur()) {
  if (!L || !isLayerKind(L.kind) || !S.stack) return L;
  const m = S.layers.master;
  if (m && masterKey !== null && masterKey === stackKey()) return m;
  return liveComposite(L.w, L.h) || m || L;
}

/**
 * Adopt a server stack: metadata only, pixel buffers stay. The active layer is `activeId` when
 * given, else the current one while it exists, else the top layer. Returns whether anything changed.
 */
function applyStack(raw, activeId) {
  const before = stackSignature(S.stack);
  S.stack = normalizeStack(raw);
  S.activeLayerId = resolveActiveLayerId(S.stack, activeId !== undefined && activeId !== null ? activeId : S.activeLayerId);
  for (const kind of Object.keys(S.layers)) {
    if (isLayerKind(kind) && !findLayer(S.stack, layerIdOf(kind))) delete S.layers[kind];
  }
  if (!S.stack) {
    masterKey = null;
    composite = null;
  }
  if (S.conflict && isLayerKind(S.conflict) && !S.layers[S.conflict]) hideConflict(S.conflict);
  renderLayersPanel();
  return before !== stackSignature(S.stack);
}

/**
 * Load the buffers the stack needs — every showing layer plus the active one — and replace loaded
 * ones whose hash fell behind the stack. Unsaved buffers and the one under the brush are left alone.
 */
function loadLayerBuffers() {
  return track((async () => {
    if (!S.stack || !S.name) return false;
    const epoch = S.epoch;
    const need = S.stack.filter((l) => {
      if (!layerShows(l) && l.id !== S.activeLayerId) return false;
      const b = S.layers[layerKind(l.id)];
      return !b || (settled(b) && !!l.sha256 && b.sha !== l.sha256);
    });
    if (!need.length) return false;
    const fresh = await Promise.all(need.map((l) => fetchLayer(layerKind(l.id)).catch(() => null)));
    if (epoch !== S.epoch) return false;
    let changed = false;
    need.forEach((l, i) => {
      const kind = layerKind(l.id);
      const live = S.layers[kind];
      if (!fresh[i] || !findLayer(S.stack, l.id) || (live && !settled(live))) return;
      if (live && ownedByEdit(live)) {
        S.pendingDisk = true;   // replayed once the stroke or marquee lets go
        return;
      }
      S.layers[kind] = fresh[i];
      changed = true;
    });
    if (changed) afterLayerSwap();
    return changed;
  })());
}

/**
 * Re-read master.png — the server's flattening — after a layer changed, so everything that reads
 * the master (thumbnails, lint marks, the parts and pins tabs, candidate diffs) follows the disk.
 */
function syncMaster() {
  return track((async () => {
    if (!S.name) return;
    const epoch = S.epoch, seq = ++masterSyncSeq;
    let fresh;
    try {
      fresh = await fetchLayer('master');
    } catch {
      return;
    }
    if (epoch !== S.epoch || seq !== masterSyncSeq) return;   // a newer sync is on its way
    const old = S.layers.master;
    if (old && (!settled(old) || ownedByEdit(old))) return;
    S.layers.master = fresh;
    vouchMaster();
    refreshAssetThumb(S.name);
    if (S.sel && S.sel.layer === old) S.sel = null;   // a marquee belongs to one buffer
    renderAiState();
    redraw();
  })());
}

/** Settle on a stack mutation's response: undo flags, hashes, the stack, its buffers, then the master. */
async function adoptStack(res, activeId) {
  const epoch = S.epoch;
  const d = S.detail;
  if (d) {
    if ('can_undo' in res) d.can_undo = res.can_undo;
    if ('can_redo' in res) d.can_redo = res.can_redo;
    if ('stale' in res) d.stale = res.stale;
    if (res.master_sha256 || res.sha256) d.master_sha256 = res.master_sha256 || res.sha256;
  }
  if ('layers' in res) applyStack(res.layers, activeId);
  if (res.lint && !lintIsCustom()) setLint(res.lint);
  else requestLint();
  await loadLayerBuffers();
  await syncMaster();
  if (epoch !== S.epoch) return;
  afterLayerSwap();
  renderTimelineState();
}

/**
 * One layer-stack request, strictly after the previous one. Pending pixel saves land first; the
 * optional `preview` then repaints optimistically, and the server's answer settles the stack, the
 * buffers and the master. A failed request re-reads everything, so no optimistic state lingers.
 * `activate(res)` names the layer to make active afterwards.
 */
function layerOp(send, { preview, activate } = {}) {
  const step = async () => {
    if (!S.name) return null;
    const name = S.name, epoch = S.epoch;
    await flushSaves();
    if (epoch !== S.epoch || S.stroke) return null;
    const bufs = Object.values(S.layers);
    if (bufs.some((l) => l.conflict)) {
      toast('Resolve the conflict banner first', 'warn');
      return null;
    }
    if (bufs.some((l) => l.dirty || l.saving || l.queued)) {
      toast('Still saving — try again in a moment', 'warn');
      return null;
    }
    let res;
    stackOps++;
    try {
      if (preview) {
        preview();
        renderLayersPanel();
        redraw();
      }
      S.lastOwnWrite = performance.now();
      res = (await send(name)) || {};
      S.lastOwnWrite = performance.now();
    } catch (err) {
      stackOps--;
      if (epoch === S.epoch) await reloadEverything().catch(() => {});
      throw err;
    }
    stackOps--;
    if (epoch === S.epoch) await adoptStack(res, activate ? activate(res) : undefined);
    return res;
  };
  const result = stackChain.then(step);
  stackChain = result.catch(() => {});
  return track(result);
}

/** Wait until saves, layer requests, undo / redo, shifts, disk refreshes and their follow-up reloads have all come to rest. */
async function settle() {
  for (let guard = 0; guard < 40; guard++) {
    await flushSaves();
    await stackChain;
    await Promise.allSettled([...background]);
    if (!background.size && !Object.values(S.layers).some((l) => l.queued || l.saving)) return;
  }
}

// ---------------------------------------------------------------------------
// Layers panel
// ---------------------------------------------------------------------------

const EYE_ICON = ['............', '............', '....####....', '..##....##..', '.#...##...#.', '#...####...#', '.#...##...#.', '..##....##..', '....####....', '............', '............', '............'];
const EYE_OFF_ICON = ['............', '............', '............', '............', '#..........#', '.#........#.', '..##....##..', '....####....', '..#..##..#..', '.#...##...#.', '............', '............'];

/** What the list was last built from; pixel hashes are left out, so painting never rebuilds the rows. */
let panelSig = null;
/** A rename field or an opacity drag owns its row: rebuilds wait until it lets go. */
let layerUiBusy = false;
let panelStale = false;

const panelSignature = () => `${S.name || ''}\n${JSON.stringify((S.stack || []).map((l) => [l.id, l.name, l.visible, l.opacity]))}`;

const layerRowEl = (id) => [...$('layer-list').children].find((row) => row.dataset.layerId === id) || null;

/** Rebuild the layer list (top-most layer first) when the stack changed; `force` also drops a pending row edit. */
function renderLayersPanel(force = false) {
  if (force) layerUiBusy = false;
  if (layerUiBusy) {
    panelStale = true;
    syncLayerSelection();
    return;
  }
  panelStale = false;
  const sig = panelSignature();
  if (force || sig !== panelSig) {
    panelSig = sig;
    const list = clear($('layer-list'));
    for (const l of displayOrder(S.stack)) list.append(layerRow(l));
    const active = layerRowEl(S.activeLayerId);
    if (active && active.scrollIntoView) active.scrollIntoView({ block: 'nearest' });
  }
  syncLayerSelection();
}

/** A row edit ended: catch up on any rebuild that waited for it. */
function releaseLayerUi() {
  layerUiBusy = false;
  if (panelStale) renderLayersPanel();
}

function syncLayerSelection() {
  for (const row of $('layer-list').children) {
    row.setAttribute('aria-selected', row.dataset.layerId === S.activeLayerId ? 'true' : 'false');
  }
  $('layer-count').textContent = S.stack ? String(S.stack.length) : '';
  $('layer-empty').hidden = !S.name || !!S.stack;
  syncLayerButtons();
}

function syncLayerButtons() {
  const has = !!S.name, stack = S.stack, id = S.activeLayerId;
  $('btn-layer-add').disabled = !has || !canAddLayer(stack);
  $('btn-layer-dup').disabled = !has || !stack || !id || !canAddLayer(stack);
  $('btn-layer-del').disabled = !has || !canDelete(stack, id);
  $('btn-layer-up').disabled = !has || !canMoveUp(stack, id);
  $('btn-layer-down').disabled = !has || !canMoveDown(stack, id);
  $('btn-layer-merge').disabled = !has || !canMergeDown(stack, id);
  $('btn-layers-flatten').disabled = !has || !stack;
}

function layerRow(l) {
  const stop = (ev) => ev.stopPropagation();
  const eye = h('button', {
    class: 'layer-eye',
    'aria-label': `${l.visible ? 'Hide' : 'Show'} layer ${l.name}`,
    dataset: { tip: l.visible ? 'Hide this layer' : 'Show this layer' },
    onclick: (ev) => {
      ev.stopPropagation();
      run(null, () => setLayerProps(l.id, { visible: !l.visible }));
    },
  }, iconSvg(l.visible ? EYE_ICON : EYE_OFF_ICON));
  pressed(eye, l.visible);
  const name = h('span', {
    class: 'layer-name',
    dataset: { tip: `${l.name} — double-click to rename` },
    ondblclick: (ev) => {
      ev.stopPropagation();
      beginLayerRename(l.id);
    },
  }, l.name);
  const out = h('span', { class: 'layer-opacity-out', dataset: { tip: `Opacity ${l.opacity} / 255` } }, opacityLabel(l.opacity));
  // `min` / `max` come before `value`: a range input clamps its value to the bounds it has when set.
  const slider = h('input', {
    type: 'range', class: 'layer-opacity', min: 0, max: 255, step: 1, value: l.opacity,
    'aria-label': `Opacity of layer ${l.name}`,
    onclick: stop,
    ondblclick: stop,
    oninput: (ev) => previewLayerOpacity(l.id, Number(ev.target.value), out),
    onchange: (ev) => {
      const opacity = clampOpacity(Number(ev.target.value));
      releaseLayerUi();
      if (opacity !== l.opacity) run(null, () => setLayerProps(l.id, { opacity }));
    },
  });
  return h('div', {
    class: `layer-row${l.visible ? '' : ' is-hidden'}`,
    role: 'option',
    'aria-selected': l.id === S.activeLayerId ? 'true' : 'false',
    dataset: { layerId: l.id },
    onclick: () => run(null, () => setActiveLayer(l.id)),
  }, eye, name, slider, out);
}

/** Make a layer the one the Master tab paints on. Its buffer is loaded before the switch, so the canvas never blanks. */
async function setActiveLayer(id) {
  if (!S.stack || id === S.activeLayerId || !findLayer(S.stack, id) || S.stroke) return;
  selEnd(true);   // a marquee belongs to the layer it was drawn on
  const epoch = S.epoch;
  if (!S.layers[layerKind(id)]) await ensureLayer(layerKind(id));
  if (epoch !== S.epoch || !findLayer(S.stack, id)) return;
  S.activeLayerId = id;
  syncLayerSelection();
  afterLayerSwap();
}

/** Show / hide, fade or rename one layer: the panel and the canvas follow at once, the server confirms. */
function setLayerProps(id, props) {
  if (!findLayer(S.stack, id)) return null;
  return layerOp((name) => patchLayer(name, id, props), {
    preview: () => {
      S.stack = patchStack(S.stack, id, props);
      loadLayerBuffers().catch(() => {});   // a layer that just started showing needs its pixels
    },
  });
}

/** Opacity slider mid-drag: the canvas previews every step, the request waits for the release. */
function previewLayerOpacity(id, value, out) {
  if (!findLayer(S.stack, id)) return;
  layerUiBusy = true;
  const opacity = clampOpacity(value);
  S.stack = patchStack(S.stack, id, { opacity });
  out.textContent = opacityLabel(opacity);
  out.dataset.tip = `Opacity ${opacity} / 255`;
  if (!S.layers[layerKind(id)]) loadLayerBuffers().catch(() => {});
  redraw();
}

/** Inline rename: Enter (or leaving the field) saves, Esc cancels. */
function beginLayerRename(id) {
  const row = layerRowEl(id);
  const entry = findLayer(S.stack, id);
  const label = row && row.querySelector('.layer-name');
  if (!entry || !label || layerUiBusy) return;
  layerUiBusy = true;
  const input = h('input', {
    type: 'text', class: 'layer-name-input', value: entry.name, maxLength: LAYER_NAME_MAX,
    autocomplete: 'off', spellcheck: false, 'aria-label': 'Layer name',
    onclick: (ev) => ev.stopPropagation(),
    ondblclick: (ev) => ev.stopPropagation(),
  });
  let done = false;
  const finish = (save) => {
    if (done) return;
    done = true;
    const name = cleanLayerName(input.value);
    if (input.isConnected) input.replaceWith(label);
    releaseLayerUi();
    if (!save || name === entry.name) return;
    if (!name) {
      toast(`Layer names are 1–${LAYER_NAME_MAX} characters`, 'warn');
      return;
    }
    run(null, () => setLayerProps(id, { name }));
  };
  input.addEventListener('keydown', (ev) => {
    ev.stopPropagation();   // typing never reaches the tool shortcuts
    if (ev.key === 'Enter') {
      ev.preventDefault();
      finish(true);
    } else if (ev.key === 'Escape') {
      ev.preventDefault();
      finish(false);
    }
  });
  input.addEventListener('blur', () => finish(true));
  label.replaceWith(input);
  input.focus();
  input.select();
}

/** `+`: a blank layer above the active one. On a flat asset the artwork becomes the `Base` layer first. */
function addLayerAction() {
  return layerOp((name) => addLayer(name, { name: nextLayerName(S.stack), position: S.activeLayerId ? `above:${S.activeLayerId}` : undefined }),
    { activate: (res) => res.layer_id });
}

function duplicateLayerAction() {
  const id = S.activeLayerId;
  if (!S.stack || !id) return null;
  return layerOp((name) => duplicateLayer(name, id), { activate: (res) => res.layer_id });
}

function deleteLayerAction() {
  const id = S.activeLayerId;
  if (!canDelete(S.stack, id)) return null;
  const next = neighborLayerId(S.stack, id);
  return layerOp((name) => deleteLayer(name, id), { activate: () => next });
}

/** Move the active layer one row up (-1) or down (+1) in the panel. */
function moveLayerAction(rows) {
  const id = S.activeLayerId;
  const order = moveLayerOrder(S.stack, id, rows);
  if (!order) return null;
  return layerOp((name) => reorderLayers(name, order), {
    preview: () => {
      const moved = order.map((lid) => findLayer(S.stack, lid));
      if (moved.every(Boolean) && moved.length === S.stack.length) S.stack = moved;
    },
  });
}

function mergeLayerAction() {
  const id = S.activeLayerId;
  if (!canMergeDown(S.stack, id)) return null;
  return layerOp((name) => mergeLayerDown(name, id), { activate: (res) => res.layer_id });
}

async function flattenLayersAction() {
  if (!S.stack) return;
  const n = S.stack.length;
  const res = await layerOp((name) => flattenLayers(name));
  if (res) toast(`Flattened ${plural(n, 'layer')}`);
}

/** A stroke or marquee on a hidden layer would land unseen: say so instead. */
function hiddenLayerBlocks(layer) {
  if (!layer || !isLayerKind(layer.kind)) return false;
  const entry = findLayer(S.stack, layerIdOf(layer.kind));
  if (!entry || entry.visible) return false;
  toast(`Layer "${entry.name}" is hidden — show it to edit it`, 'warn');
  return true;
}

/** Modal yes / no. Resolves true only on the confirm button; Esc, Cancel or a second prompt resolve false. */
function confirmDialog({ title, message = '', ok = 'OK' }) {
  const dlg = $('dlg-confirm');
  if (dlg.open) return Promise.resolve(false);
  $('confirm-title').textContent = title;
  $('confirm-msg').textContent = message;
  $('confirm-ok').textContent = ok;
  return new Promise((resolve) => {
    dlg.returnValue = '';
    dlg.addEventListener('close', () => resolve(dlg.returnValue === 'ok'), { once: true });
    dlg.showModal();
    $('confirm-ok').focus();
  });
}

/**
 * Run a flat-master write (outline, auto-fix, accept a candidate). On a layered asset the server
 * refuses it with 409 `layered`; the user is asked once and the write is repeated with
 * `on_layers: 'flatten'`. Resolves null when they decline.
 */
async function withFlatten(send) {
  try {
    return await send(undefined);
  } catch (err) {
    if (!err || !err.layered) throw err;
    const n = err.layer_count || (S.stack ? S.stack.length : 0);
    const ok = await confirmDialog({
      title: `Flatten ${n ? plural(n, 'layer') : 'layers'}? (undoable)`,
      message: 'This edit rewrites the whole master, so its layers are merged into one image first. Undo brings the layer stack back.',
      ok: 'Flatten',
    });
    if (!ok) return null;
    return send('flatten');
  }
}

// ---------------------------------------------------------------------------
// Assets
// ---------------------------------------------------------------------------

const thumbCache = new Map(); // name -> {sha, bmp}

async function refreshAssets() {
  const res = await api('/api/assets');
  S.assets = Array.isArray(res) ? res : (res.assets || []);
  renderAssetList();
  $('empty').hidden = S.assets.length > 0 || !!S.name;
}

function renderAssetList() {
  const list = clear($('asset-list'));
  $('asset-count').textContent = S.assets.length ? String(S.assets.length) : '';
  if (!S.assets.length) {
    list.append(h('div', { class: 'asset-empty' }, 'No assets — create one to start.'));
    renderRefAssetOptions();
    return;
  }
  for (const a of S.assets) {
    const [w, hh] = parseSize(a.size);
    const thumb = h('canvas', { width: 24, height: 24 });
    const meta = [w && hh ? `${w}×${hh}` : '', a.frame_count ? `${a.frame_count}f` : '', a.palette || ''].filter(Boolean).join(' · ');
    list.append(h('button', {
      class: 'asset-item',
      'aria-current': a.name === S.name ? 'true' : 'false',
      onclick: () => run(null, () => openAsset(a.name)),
    },
      thumb,
      h('span', { class: 'col' }, h('span', { class: 'nm' }, a.name), h('span', { class: 'meta' }, meta)),
      a.stale ? h('span', { class: 'dot', dataset: { tip: 'Frames are stale' } }) : null,
    ));
    paintAssetThumb(a, thumb);
  }
  renderRefAssetOptions();
}

/** Style-reference choices: every other asset in the project. */
function renderRefAssetOptions() {
  const sel = $('ai-ref-asset');
  const keep = sel.value;
  const names = S.assets.map((a) => a.name).filter((n) => n !== S.name);
  clear(sel).append(h('option', { value: '' }, 'none'), ...names.map((n) => h('option', { value: n }, n)));
  sel.value = names.includes(keep) ? keep : '';
}

function drawFit(target, bmp) {
  const g = target.getContext('2d');
  g.imageSmoothingEnabled = false;
  g.clearRect(0, 0, target.width, target.height);
  const k = Math.min(target.width / bmp.width, target.height / bmp.height);
  const s = k >= 1 ? Math.floor(k) : k;
  const dw = Math.max(1, Math.round(bmp.width * s)), dh = Math.max(1, Math.round(bmp.height * s));
  g.drawImage(bmp, Math.floor((target.width - dw) / 2), Math.floor((target.height - dh) / 2), dw, dh);
}

async function paintAssetThumb(a, target) {
  const hit = thumbCache.get(a.name);
  if (hit && hit.sha === (a.master_sha256 || hit.sha)) {
    drawFit(target, hit.bmp);
    return;
  }
  try {
    const bmp = await apiBitmap(assetPath(a.name, '/image/master'));
    thumbCache.set(a.name, { sha: a.master_sha256 || null, bmp });
    if (target.isConnected) drawFit(target, bmp);
  } catch {
    // No master yet: leave the thumbnail blank.
  }
}

function refreshAssetThumb(name) {
  const m = S.layers.master;
  if (!m || name !== S.name) return;
  const a = S.assets.find((x) => x.name === name);
  if (a) a.master_sha256 = m.sha;
  thumbCache.set(name, { sha: m.sha, bmp: layerCanvas(m) });
  const items = $('asset-list').querySelectorAll('.asset-item');
  const idx = S.assets.findIndex((x) => x.name === name);
  if (idx >= 0 && items[idx]) drawFit(items[idx].querySelector('canvas'), layerCanvas(m));
}

async function openAsset(name) {
  await flushSaves();
  S.epoch++;
  const epoch = S.epoch;
  hideConflict();
  S.name = name;
  S.layers = {};
  S.stack = null;
  S.activeLayerId = null;
  masterKey = null;
  composite = null;
  S.frames = [];
  S.frame = null;
  S.mask = null;
  S.maskRev++;
  S.lint = null;
  S.quality = null;
  S.focusIssue = null;
  clearPeek();
  clearSwapPreview();   // a preview belongs to the asset it was switched on for
  S.playing = false;
  if (S.mode === 'frame') S.mode = 'master';
  prefSet('asset', name);
  resetAssetPanels();

  renderLayersPanel(true);
  const [detail, { stack }] = await Promise.all([api(assetPath(name)), fetchStack(name)]);
  if (epoch !== S.epoch) return;
  S.detail = detail;
  S.stack = stack;
  S.activeLayerId = resolveActiveLayerId(stack, null);
  // Seamless tiles open in the 3x3 wrap view; other assets only keep it when it was switched on by hand.
  S.tiled = detail.art_type === 'tile' || S.tiledUser;
  const kinds = new Set(['master', editKind()]);
  if (S.ghost) kinds.add('draft');
  if (S.showPins || S.tool === 'pin') kinds.add('pins');
  // The Master tab composites every showing layer live while one of them is being painted.
  for (const l of stack || []) if (layerShows(l)) kinds.add(layerKind(l.id));
  await Promise.all([...kinds].map((k) => ensureLayer(k).catch((err) => {
    if (!isLayerKind(k)) throw err;   // a layer that vanished meanwhile: the next disk sync settles it
    return null;
  })));
  if (epoch !== S.epoch) return;
  vouchMaster();
  renderLayersPanel(true);

  setLint(detail.lint || null);
  if (!detail.lint || lintIsCustom()) requestLint();
  syncFramesFromDetail(true);
  setArtType(detail.art_type || '', true);
  $('empty').hidden = true;
  fitView();
  afterLayerSwap();
  renderAssetList();
  renderRigControls();
  syncUI();
}

/** Results in the inspector belong to one asset: drop them when another asset opens. */
function resetAssetPanels() {
  clearTimeout(pollTimer);
  S.job = null;
  clearPeek();
  clear($('tray'));
  $('tray-title').hidden = true;
  // Per-asset generation choices never carry over to the next asset.
  for (const id of ['ai-ref-asset', 'ai-colors', 'ai-bg']) $(id).value = '';
  $('job-progress').hidden = true;
  clear($('export-files'));
  clear($('export-gif')).hidden = true;
  if (gifUrl) URL.revokeObjectURL(gifUrl);
  gifUrl = null;
}

/** Re-read the asset detail without touching pixel buffers. */
async function refreshDetail() {
  if (!S.name) return;
  const epoch = S.epoch;
  const detail = await api(assetPath(S.name));
  if (epoch !== S.epoch) return;
  const paletteChanged = JSON.stringify(detail.palette_colors) !== JSON.stringify(S.detail && S.detail.palette_colors);
  const legendChanged = JSON.stringify(detail.parts_legend) !== JSON.stringify(S.detail && S.detail.parts_legend);
  S.detail = detail;
  if (Object.values(S.layers).some((l) => isArtKind(l.kind) && (l.dirty || l.saving))) {
    // A save is in flight; its response carries the fresh lint.
  } else if (lintIsCustom()) requestLint();
  else if (detail.lint) setLint(detail.lint);
  if (legendChanged && S.layers.parts) S.layers.parts.rev++;
  syncFramesFromDetail(false);
  if (paletteChanged) renderPalette();
  renderContext();
  renderRigControls();
  syncUI();
  redraw();
}

/**
 * Reload detail, the layer stack and every loaded buffer (after undo/redo, accept, outline, palette
 * swap, wrap-shift...). `activeId` names the layer to activate; by default the active one is kept
 * while it still exists. Layer buffers whose hash already matches the stack are not re-read.
 */
async function reloadEverything(activeId) {
  if (!S.name) return;
  const epoch = S.epoch;
  const [detail, { stack }] = await Promise.all([api(assetPath(S.name)), fetchStack(S.name)]);
  if (epoch !== S.epoch) return;
  const active = resolveActiveLayerId(stack, activeId !== undefined && activeId !== null ? activeId : S.activeLayerId);
  const kinds = Object.keys(S.layers).filter((k) => !isLayerKind(k));
  if (!kinds.includes('master')) kinds.push('master');
  for (const l of stack || []) {
    if (!layerShows(l) && l.id !== active) continue;
    const have = S.layers[layerKind(l.id)];
    if (!(have && settled(have) && l.sha256 && have.sha === l.sha256)) kinds.push(layerKind(l.id));
  }
  const fresh = await Promise.all(kinds.map((k) => fetchLayer(k).catch((err) => {
    if (!isLayerKind(k)) throw err;
    return null;
  })));
  if (epoch !== S.epoch) return;
  S.detail = detail;
  kinds.forEach((k, i) => {
    if (fresh[i]) S.layers[k] = fresh[i];
    else delete S.layers[k];
  });
  applyStack(stack, active);   // also drops the buffers of layers that are gone
  vouchMaster();
  if (S.conflict && !(S.layers[S.conflict] && S.layers[S.conflict].conflict)) hideConflict(S.conflict);
  if (S.frame && !(detail.frames || []).some((f) => f.name === S.frame)) {
    S.frame = null;
    if (S.mode === 'frame') S.mode = 'master';
    await ensureLayer('master');
  }
  setLint(detail.lint || S.lint);
  if (!detail.lint || lintIsCustom()) requestLint();
  syncFramesFromDetail(true);
  afterLayerSwap();
  refreshAssetThumb(S.name);
  refreshAssets().catch(() => {});
  syncUI();
}

/** Recompute everything that depends on the current layer's contents or identity. */
function afterLayerSwap() {
  // A marquee belongs to one layer buffer: drop it when that buffer was replaced (undo, reload, disk sync).
  if (S.sel && S.layers[S.sel.layer.kind] !== S.sel.layer) S.sel = null;
  const L = cur();
  if (L && (S.view.forW !== L.w || S.view.forH !== L.h)) fitView();
  renderPalette();
  renderContext();
  renderLint();
  renderAiState();
  syncSwapPreview();
  syncUI();
  redraw();
}

// ---------------------------------------------------------------------------
// Frames & timeline
// ---------------------------------------------------------------------------

function frameUrl(f) {
  return f.url || assetPath(S.name, `/image/${kindSegment(`frame:${f.name}`)}`);
}

function syncFramesFromDetail(reloadBitmaps) {
  const incoming = (S.detail && S.detail.frames) || [];
  const old = new Map(S.frames.map((f) => [f.name, f]));
  const same = incoming.length === S.frames.length && incoming.every((f, i) => S.frames[i].name === f.name);
  S.frames = incoming.map((f) => {
    const prev = old.get(f.name);
    return { name: f.name, has_override: !!f.has_override, url: f.url, bmp: prev ? prev.bmp : null, _tint: prev ? prev._tint : null };
  });
  if (S.frame && !S.frames.some((f) => f.name === S.frame)) {
    S.frame = null;
    if (S.mode === 'frame') setMode('master');
  }
  renderAnimOptions();
  renderFilmstrip();
  if (reloadBitmaps || !same || S.frames.some((f) => !f.bmp)) loadFrameBitmaps(reloadBitmaps);
}

async function loadFrameBitmaps(force) {
  const epoch = S.epoch;
  await Promise.all(S.frames.map(async (f) => {
    if (f.bmp && !force) return;
    try {
      const bmp = await apiBitmap(frameUrl(f));
      if (epoch !== S.epoch) return;
      f.bmp = bmp;
      f._tint = null;
    } catch {
      // Frame image missing: the tile stays blank.
    }
  }));
  if (epoch !== S.epoch) return;
  paintFilmstrip();
  redraw();
}

function setFrameBitmapFromLayer(f, layer) {
  const c = document.createElement('canvas');
  c.width = layer.w;
  c.height = layer.h;
  c.getContext('2d').drawImage(layerCanvas(layer), 0, 0);
  f.bmp = c;
  f._tint = null;
  paintFilmstrip();
}

function playable() {
  return S.frames.filter((f) => f.bmp && (!S.anim || animationOf(f.name) === S.anim));
}

function renderAnimOptions() {
  const sel = $('tl-anim');
  const names = [...new Set(S.frames.map((f) => animationOf(f.name)))];
  if (S.anim && !names.includes(S.anim)) S.anim = '';
  clear(sel).append(h('option', { value: '' }, 'all anims'), ...names.map((n) => h('option', { value: n }, n)));
  sel.value = S.anim;
}

function renderFilmstrip() {
  const strip = clear($('filmstrip'));
  if (!S.name) return;
  if (!S.frames.length) {
    strip.append(h('div', { class: 'none' }, 'No animation frames yet — pick a rig and hit Re-Rig Frames.'));
    renderTimelineState();
    return;
  }
  for (const f of S.frames) {
    const label = String(f.name).replace(/\.png$/i, '');
    strip.append(h('button', {
      class: 'frame',
      dataset: { frame: f.name, tip: `Edit frame ${label}` },
      onclick: () => run(null, () => selectFrame(f.name)),
    },
      h('canvas', { width: 48, height: 48, style: 'width:48px;height:48px' }),
      h('span', { class: 'nm' }, label),
    ));
  }
  paintFilmstrip();
  renderTimelineState();
}

function paintFilmstrip() {
  for (const el of $('filmstrip').querySelectorAll('.frame')) {
    const f = S.frames.find((x) => x.name === el.dataset.frame);
    if (f && f.bmp) drawFit(el.querySelector('canvas'), f.bmp);
  }
}

function renderTimelineState() {
  const stale = !!(S.detail && S.detail.stale) && S.frames.length > 0;
  $('tl-stale').hidden = !stale;
  const active = S.playing ? playable()[S.playIdx] : null;
  for (const el of $('filmstrip').querySelectorAll('.frame')) {
    const f = S.frames.find((x) => x.name === el.dataset.frame);
    el.setAttribute('aria-current', f && f.name === S.frame ? 'true' : 'false');
    el.classList.toggle('stale', stale);
    el.classList.toggle('playing', !!active && f === active);
    const badge = el.querySelector('.ovr');
    if (f && f.has_override && !badge) el.append(h('span', { class: 'ovr', dataset: { tip: 'Has hand-edit override' } }, 'EDIT'));
    else if (badge && !(f && f.has_override)) badge.remove();
  }
  $('btn-play').textContent = S.playing ? '❚❚ Pause' : '▶ Play';
}

async function selectFrame(name) {
  if (!S.name) return;
  selEnd(true);
  S.frame = name;
  S.mode = 'frame';
  await ensureLayer(`frame:${name}`);
  afterLayerSwap();
  renderTimelineState();
}

function stepFrame(delta) {
  const list = S.frames;
  if (!list.length) return;
  const i = list.findIndex((f) => f.name === S.frame);
  const next = list[(i < 0 ? 0 : i + delta + list.length) % list.length];
  run(null, () => selectFrame(next.name));
}

function togglePlay() {
  if (!S.playing && !playable().length) {
    toast('No frames to play yet — Re-Rig Frames first', 'warn');
    return;
  }
  S.playing = !S.playing;
  S.playIdx = 0;
  S.playAt = performance.now();
  renderTimelineState();
  drawPreview();
}

function renderRigControls() {
  const sel = $('tl-rig');
  const rigs = (S.info.rigs && S.info.rigs.length ? S.info.rigs : DEFAULT_RIGS).map((r) => (typeof r === 'string' ? r : r.name));
  const d = S.detail || {};
  // Recorded names such as `humanoid_parts` / `proposed_parts` are provenance labels, not rigs the
  // backend accepts: strip the suffix and only ever offer names from the known rig list.
  const named = [d.frames_rig, d.parts_legend && d.parts_legend.rig, d.rig]
    .map((v) => (typeof v === 'string' ? v.replace(/_parts$/, '') : ''))
    .find((v) => rigs.includes(v));
  const base = typeof d.archetype === 'string' ? d.archetype.replace(/_(left|right)$/, '') : '';
  const guess = rigs.find((r) => base && (r === base || r === ARCHETYPE_RIGS[base]));
  // A rig.json on disk is selectable as the empty value, which makes the backend use the file.
  const custom = !!d.rig && typeof d.rig === 'object';
  const values = custom ? ['', ...rigs] : rigs;
  const fallback = custom ? '' : (named || guess || rigs[0]);
  const keep = sel.dataset.asset === S.name ? sel.value : fallback;
  clear(sel).append(...values.map((r) => h('option', { value: r }, r || 'asset rig.json')));
  sel.value = values.includes(keep) ? keep : fallback;
  if (sel.dataset.asset !== S.name) $('tl-use-parts').checked = !!(S.detail && S.detail.has_parts);
  sel.dataset.asset = S.name || '';
}

async function rerig() {
  if (!S.name) return;
  await flushSaves();
  const body = { use_parts: $('tl-use-parts').checked };
  if ($('tl-rig').value) body.rig = $('tl-rig').value;
  if ($('tl-facing').value) body.facing = $('tl-facing').value;
  const res = await api(assetPath(S.name, '/rig'), { body });
  const kinds = Object.keys(S.layers).filter((k) => k.startsWith('frame:'));
  for (const k of kinds) delete S.layers[k];
  await refreshDetail();
  await loadFrameBitmaps(true);
  if (S.frame) await ensureLayer(`frame:${S.frame}`);
  afterLayerSwap();
  const n = Array.isArray(res && res.frames) ? res.frames.length : S.frames.length;
  toast(`Rigged ${n} frame${n === 1 ? '' : 's'}`);
}

// ---------------------------------------------------------------------------
// Palette
// ---------------------------------------------------------------------------

/** [[r,g,b],...] from a list of `[r,g,b]` triples and/or `#rrggbb` strings. */
function parseColors(raw) {
  const out = [];
  for (const c of raw || []) {
    const rgb = typeof c === 'string' ? hexToRgb(c) : (Array.isArray(c) ? [c[0] | 0, c[1] | 0, c[2] | 0] : null);
    if (rgb) out.push(rgb);
  }
  return out;
}

function paletteColors() {
  return parseColors(S.detail && S.detail.palette_colors);
}

function swatchColors() {
  const cols = paletteColors();
  if (S.outlineSwatch && !cols.some((c) => c[0] === 0 && c[1] === 0 && c[2] === 0)) cols.push([0, 0, 0]);
  return cols;
}

const sameInk = (a, b) => (a === null || b === null ? a === b : a[0] === b[0] && a[1] === b[1] && a[2] === b[2]);
const inkHex = (c) => (c ? rgbToHex(c[0], c[1], c[2]) : 'transparent');

function setInk(which, color) {
  S[which] = color;
  syncSwatches();
}

function swatchEl(color, title) {
  return h('button', {
    class: `swatch${color ? '' : ' transparent'}`,
    style: color ? `background:${inkHex(color)}` : '',
    dataset: { tip: title || inkHex(color), ink: color ? color.join(',') : '' },
    onclick: (ev) => {
      // Alt+click: replace this swatch's color with the primary ink on the active layer.
      if (ev.altKey && color) replaceColor(color, S.primary);
      else setInk(ev.shiftKey ? 'secondary' : 'primary', color);
    },
    oncontextmenu: (ev) => {
      ev.preventDefault();
      setInk('secondary', color);
    },
  });
}

function renderPalette() {
  const cols = swatchColors();
  const box = clear($('swatches'));
  const pal = paletteColors();
  cols.forEach((c, i) => {
    const isOutline = i >= pal.length;
    box.append(swatchEl(c, isOutline ? '#000000 — outer outline only' : inkHex(c)));
  });
  box.append(swatchEl(null, 'Transparent'));

  // Colors present in the layer that the locked palette doesn't contain.
  const L = cur();
  const extra = [];
  if (L && L.type === 'rgba' && L.kind !== 'pins') {
    const known = new Set(cols.map((c) => c.join(',')));
    for (const c of uniqueColors(L.data, 96)) {
      if (!known.has(c.join(','))) extra.push(c);
      if (extra.length >= 16) break;
    }
  }
  const ebox = clear($('swatches-extra'));
  extra.forEach((c) => ebox.append(swatchEl(c, `${inkHex(c)} — not in palette`)));
  $('swatches-extra-wrap').hidden = extra.length === 0;

  const all = [...cols, ...extra];
  if (S.primary && !all.some((c) => sameInk(c, S.primary))) S.primary = cols[0] || [255, 255, 255];
  if (S.secondary && !all.some((c) => sameInk(c, S.secondary))) S.secondary = null;

  $('palette-name').textContent = (S.detail && S.detail.palette) || '';
  // The swap selector follows the asset's own palette when an asset opens or its palette changes;
  // in between it keeps the user's pick (a swap target, an imported palette, one being previewed).
  const sel = $('sel-palette');
  const own = (S.detail && S.detail.palette) || '';
  const key = `${S.name || ''}\n${own}`;
  if (own && key !== selPaletteFor && [...sel.options].some((o) => o.value === own)) {
    selPaletteFor = key;
    if (sel.value !== own) {
      sel.value = own;
      syncSwapPreview();
    }
  }
  syncSwatches();
}

function syncSwatches() {
  for (const el of document.querySelectorAll('#swatches .swatch, #swatches-extra .swatch')) {
    const ink = el.dataset.ink ? el.dataset.ink.split(',').map(Number) : null;
    const tags = [];
    if (sameInk(ink, S.primary)) tags.push('primary');
    if (sameInk(ink, S.secondary)) tags.push('secondary');
    if (tags.length) el.dataset.sel = tags.join(' ');
    else delete el.dataset.sel;
  }
  for (const [id, ink] of [['ink-primary', S.primary], ['ink-secondary', S.secondary],
    ['qb-ink-primary', S.primary], ['qb-ink-secondary', S.secondary]]) {
    const el = $(id);
    el.classList.toggle('transparent', !ink);
    el.style.background = ink ? inkHex(ink) : '';
  }
  $('ink-hex').textContent = S.primary ? inkHex(S.primary) : 'transparent';
  syncReplaceButton();
}

/** The layer Replace Color can act on: the active color layer (not part IDs, not pins). */
function colorLayer() {
  const L = cur();
  return L && L.type === 'rgba' && L.kind !== 'pins' ? L : null;
}

function syncReplaceButton() {
  const btn = $('btn-replace-color');
  const ok = !!colorLayer() && !!S.secondary && !sameInk(S.secondary, S.primary);
  btn.disabled = !ok;
  btn.dataset.tip = ok
    ? `Replace every ${inkHex(S.secondary)} pixel on this layer with ${S.primary ? inkHex(S.primary) : 'transparency'} (secondary → primary)`
    : 'Replace color: recolors every secondary-ink pixel on this layer to the primary ink. '
      + 'Right-click a swatch to choose the color to replace.';
}

/** Recolor every opaque `from` pixel on the active color layer to `to` (null erases); one undo step. */
function replaceColor(from, to) {
  if (!from || sameInk(from, to)) return;
  // The recolor lands on the real pixels: a palette preview over this layer steps aside first.
  if (S.swapSpec && swapPreviewLayer(cur())) clearSwapPreview('Palette preview off — recoloring the real pixels');
  selEnd(true);
  const L = colorLayer();
  if (!L) {
    toast('Replace Color works on color layers', 'warn');
    return;
  }
  if (L.conflict) {
    toast('Resolve the conflict banner first', 'warn');
    return;
  }
  const d = L.data;
  let n = 0;
  for (let i = 0; i < d.length; i += 4) {
    if (d[i + 3] === 0 || d[i] !== from[0] || d[i + 1] !== from[1] || d[i + 2] !== from[2]) continue;
    if (to) { d[i] = to[0]; d[i + 1] = to[1]; d[i + 2] = to[2]; }
    else { d[i] = 0; d[i + 1] = 0; d[i + 2] = 0; d[i + 3] = 0; }
    n++;
  }
  if (!n) {
    toast(`No ${inkHex(from)} pixels on this layer`, 'warn');
    return;
  }
  L.rev++;
  queueSave(L);
  renderPalette();
  redraw();
  toast(`Replaced ${n} px: ${inkHex(from)} → ${to ? inkHex(to) : 'transparent'}`);
}

/** Which `asset\npalette` pair the swap selector was last pointed at (see renderPalette). */
let selPaletteFor = '';

function renderPaletteOptions() {
  for (const id of ['sel-palette', 'new-palette', 'ex-palette']) {
    const sel = $(id);
    const keep = sel.value;
    clear(sel);
    if (id === 'new-palette') sel.append(h('option', { value: '' }, 'project default'));
    if (id === 'ex-palette') sel.append(h('option', { value: '' }, "asset's palette"));
    for (const p of S.palettes) {
      const n = (p.colors || p.hex || []).length;
      sel.append(h('option', { value: p.name }, n ? `${p.name} (${n})` : p.name));
    }
    // Re-reading the library keeps the current pick; a pick that vanished falls back to the asset's palette.
    if ([...sel.options].some((o) => o.value === keep)) sel.value = keep;
    else if (id === 'sel-palette') selPaletteFor = '';
  }
}

async function paletteSwap() {
  if (!S.name) return;
  const palette = $('sel-palette').value;
  if (!palette) return;
  // Swap commits the palette file on disk; the editor's unsaved working copy is not in it yet.
  if (S.palEdit && S.palEdit.dirty) {
    toast('Unsaved palette edits — use Save & Apply', 'warn');
    return;
  }
  clearSwapPreview();   // from here on the canvas shows the real, committed pixels
  await flushSaves();
  const res = await api(assetPath(S.name, '/palette-swap'), {
    body: { palette, metric: $('sel-metric').value, dither: $('opt-swap-dither').checked ? 'bayer4' : 'none' },
  });
  await reloadEverything();
  if (res && res.lint) setLint(res.lint);
  toast(`Palette → ${palette}`);
}

// ---------------------------------------------------------------------------
// Palette library: refresh & .gpl / .hex import
// ---------------------------------------------------------------------------

const PALETTE_NAME_RE = /^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$/;
const PALETTE_MAX = 256;
const PALETTE_FILE_RE = /\.(gpl|hex|txt)$/i;
const PALETTE_IMPORT_MAX_BYTES = 256 * 1024;   // the server's import cap, counted in UTF-8 bytes
const BLACK_NOTE = '#000000 is reserved for the 1px outer outline';

const isBlack = (c) => !!c && c[0] === 0 && c[1] === 0 && c[2] === 0;
const plural = (n, word) => `${n} ${word}${n === 1 ? '' : 's'}`;
/** `a, b, c and 2 more`: a list of names short enough for a note or a toast. */
const nameList = (names, max = 4) => (names.length > max
  ? `${names.slice(0, max).join(', ')} and ${names.length - max} more`
  : names.join(', '));
const paletteByName = (name) => S.palettes.find((p) => p.name === name) || null;

const colorsKey = (colors) => colors.map((c) => c.join(',')).join(' ');

/** A library palette's colors as [[r,g,b],...], parsed once per entry. */
function entryColors(entry) {
  if (!entry) return [];
  if (!entry._rgb) entry._rgb = parseColors(entry.colors && entry.colors.length ? entry.colors : entry.hex);
  return entry._rgb;
}

/** Re-read the palette library (project + bundled) and optionally point the swap selector at `select`. */
async function refreshPalettes(select) {
  S.palettes = await listPalettes();
  S.palRev++;
  renderPaletteOptions();
  if (select && paletteByName(select)) $('sel-palette').value = select;
  renderPalette();   // re-points the selector at the asset's palette if the previous pick is gone
  // An untouched editor moves to a freshly imported palette, and follows its own palette when
  // someone else (an agent, the CLI) rewrites it on disk.
  const pe = S.palEdit;
  if (pe && !pe.dirty) {
    const origin = paletteByName(pe.origin);
    if (select && paletteByName(select)) openPaletteEditor(select);
    else if (origin && colorsKey(entryColors(origin)) !== pe.seed) openPaletteEditor(pe.origin);
  }
  syncPaletteEditor();
  syncSwapPreview();
}

function uniquePaletteName(name) {
  if (!paletteByName(name)) return name;
  for (let i = 2; i < 1000; i++) {
    if (!paletteByName(`${name}_${i}`)) return `${name}_${i}`;
  }
  return `${name}_${Date.now()}`;
}

/** A clean, unused palette name from a file name: `My Palette (v2).gpl` -> `My_Palette_v2`. */
function paletteNameFromFile(filename) {
  const stem = String(filename || '').split(/[\\/]/).pop().replace(/\.[^.]*$/, '');
  const name = stem.normalize('NFKD').replace(/[^A-Za-z0-9_-]+/g, '_').replace(/^[^A-Za-z0-9]+/, '').replace(/[_-]+$/, '').slice(0, 56);
  return uniquePaletteName(name || 'imported');
}

async function importPaletteFile(file) {
  if (!file) return;
  if (!PALETTE_FILE_RE.test(file.name)) {
    toast('Import a .gpl or .hex palette file', 'warn');
    return;
  }
  if (file.size > PALETTE_IMPORT_MAX_BYTES) {
    toast(`That file is too large to be a palette (over ${PALETTE_IMPORT_MAX_BYTES / 1024} KB)`, 'warn');
    return;
  }
  const text = await file.text();
  const res = (await importPalette({ name: paletteNameFromFile(file.name), text })) || {};
  const pal = res.palette || {};
  const n = (pal.colors || pal.hex || []).length;
  const dropped = Number(res.dropped_black) || 0;
  await refreshPalettes(pal.name);
  toast(`Imported ${pal.name || 'palette'} (${plural(n, 'color')})`
    + (dropped ? ` — dropped ${dropped}× #000000, which is reserved for the outline` : ''), '', 3600);
}

function bindPaletteImport() {
  const input = $('pal-file-input');
  $('btn-pal-import').onclick = () => input.click();
  input.onchange = () => {
    const file = input.files && input.files[0];
    input.value = '';   // picking the same file again must fire `change` again
    run($('btn-pal-import'), () => importPaletteFile(file));
  };

  // Dropping a .gpl / .hex file anywhere on the Palette panel imports it.
  const panel = $('palette-panel');
  const carriesFiles = (ev) => !!ev.dataTransfer && [...(ev.dataTransfer.types || [])].includes('Files');
  let depth = 0;
  const lit = (on) => panel.classList.toggle('drop', on);
  panel.addEventListener('dragenter', (ev) => {
    if (!carriesFiles(ev)) return;
    ev.preventDefault();
    depth++;
    lit(true);
  });
  panel.addEventListener('dragover', (ev) => {
    if (!carriesFiles(ev)) return;
    ev.preventDefault();
    ev.dataTransfer.dropEffect = 'copy';
  });
  panel.addEventListener('dragleave', () => {
    depth = Math.max(0, depth - 1);
    if (!depth) lit(false);
  });
  panel.addEventListener('drop', (ev) => {
    if (!carriesFiles(ev)) return;
    ev.preventDefault();
    depth = 0;
    lit(false);
    const files = [...ev.dataTransfer.files];
    const file = files.find((f) => PALETTE_FILE_RE.test(f.name)) || files[0];
    run(null, () => importPaletteFile(file));
  });
  // A file that misses the panel must not navigate the tab away from the studio.
  window.addEventListener('dragover', (ev) => {
    if (!carriesFiles(ev)) return;
    ev.preventDefault();
    if (!panel.contains(ev.target)) ev.dataTransfer.dropEffect = 'none';
  });
  window.addEventListener('drop', (ev) => {
    if (carriesFiles(ev)) ev.preventDefault();
  });
}

// ---------------------------------------------------------------------------
// Live palette editor & ramp builder
// ---------------------------------------------------------------------------

/** `#rrggbb`, `rrggbb`, `#rgb` or `rgb` -> [r,g,b]; null when the text is not a color. */
function parseHexInput(text) {
  const t = String(text || '').trim().replace(/^#/, '');
  if (/^[0-9a-f]{3}$/i.test(t)) return hexToRgb(t.replace(/./g, '$&$&'));
  return hexToRgb(t);
}

function palEditNote(text, kind = '') {
  const el = $('pal-edit-note');
  el.textContent = text || '';
  el.hidden = !text;
  el.classList.toggle('warn', kind === 'warn');
}

/** Every working-copy state (each open, each edit) gets its own number: the swap preview caches on it. */
let palEditSeq = 0;

/** Open the editor on a working copy of `name` (default: the palette picked in the swap selector). */
function openPaletteEditor(name) {
  const entry = paletteByName(name || $('sel-palette').value) || paletteByName(S.detail && S.detail.palette);
  const seen = new Set();
  const colors = (entry ? entryColors(entry) : paletteColors()).filter((c) => {
    const key = c.join(',');
    if (isBlack(c) || seen.has(key)) return false;   // the outline ink never belongs to a palette
    seen.add(key);
    return true;
  }).slice(0, PALETTE_MAX).map((c) => c.slice());
  const free = S.primary && !isBlack(S.primary) ? S.primary.slice() : [255, 255, 255];
  S.palEdit = {
    origin: entry ? entry.name : null, source: entry ? entry.source : null,
    colors, sel: -1, free, dirty: false, rev: ++palEditSeq, armSave: '', armDelete: false,
    seed: entry ? colorsKey(entryColors(entry)) : '',   // what the library held when the copy was taken
  };
  const base = entry ? entry.name : String((S.detail && S.detail.palette) || 'custom').replace(/[^A-Za-z0-9_-]+/g, '_');
  // A bundled palette is read-only: its edits are saved as a project palette under a new name.
  $('pal-edit-name').value = (entry && entry.source === 'bundled' ? `${base.slice(0, 57)}_custom` : base).slice(0, 64);
  palEditNote('');
  renderPaletteEditor();
  syncSwapPreview();
}

function closePaletteEditor() {
  S.palEdit = null;
  renderPaletteEditor();
  syncSwapPreview();
}

function renderPaletteEditor() {
  const pe = S.palEdit;
  $('pal-editor').hidden = !pe;
  pressed($('btn-pal-edit'), !!pe);
  if (!pe) return;
  const chips = clear($('pal-edit-chips'));
  pe.colors.forEach((c, i) => chips.append(h('button', {
    class: 'swatch', type: 'button', role: 'option',
    'aria-selected': i === pe.sel ? 'true' : 'false',
    style: `background:${inkHex(c)}`,
    dataset: { tip: inkHex(c), i: String(i) },
  })));
  syncPaletteEditor();
}

/** Bring the picker, the hex field and every button in line with the editor state. */
function syncPaletteEditor() {
  const pe = S.palEdit;
  if (!pe) return;
  const n = pe.colors.length;
  $('pal-edit-count').textContent = `${plural(n, 'color')}${pe.dirty ? ' · unsaved' : ''}`;
  const hex = inkHex(pe.sel >= 0 ? pe.colors[pe.sel] : pe.free);
  if ($('pal-edit-color').value !== hex) $('pal-edit-color').value = hex;
  if (document.activeElement !== $('pal-edit-hex')) $('pal-edit-hex').value = hex;
  $('pal-edit-left').disabled = pe.sel <= 0;
  $('pal-edit-right').disabled = pe.sel < 0 || pe.sel >= n - 1;
  $('pal-edit-remove').disabled = pe.sel < 0;
  $('pal-edit-add').disabled = n >= PALETTE_MAX;
  const target = paletteByName($('pal-edit-name').value.trim());
  $('pal-edit-hint').hidden = !(pe.source === 'bundled' || (target && target.source === 'bundled'));
  const origin = paletteByName(pe.origin);
  const del = $('pal-edit-delete');
  del.disabled = !(origin && origin.source === 'project');   // bundled palettes are never deleted
  del.textContent = pe.armDelete ? 'Confirm' : 'Delete';
  del.dataset.tip = origin && origin.source === 'project'
    ? `Delete the project palette ${origin.name}`
    : 'Only saved project palettes can be deleted';
  $('pal-edit-save').disabled = !n;
  $('pal-edit-apply').disabled = !n || !S.name;
}

/** The working copy changed: mark it unsaved and refresh the live preview. */
function palEditTouch() {
  const pe = S.palEdit;
  pe.dirty = true;
  pe.rev = ++palEditSeq;
  syncPaletteEditor();
  syncSwapPreview();
}

function palEditSelect(i) {
  const pe = S.palEdit;
  if (pe.sel === i) pe.free = pe.colors[i].slice();   // deselecting leaves its color in the picker
  pe.sel = pe.sel === i ? -1 : i;
  [...$('pal-edit-chips').children].forEach((el, k) => el.setAttribute('aria-selected', k === pe.sel ? 'true' : 'false'));
  palEditNote('');
  syncPaletteEditor();
}

/** Append `rgb` and select it; returns false (with a note) when it cannot join the palette. */
function palEditAppend(rgb) {
  const pe = S.palEdit;
  if (isBlack(rgb)) {
    palEditNote(BLACK_NOTE, 'warn');
    return false;
  }
  if (pe.colors.some((c) => sameInk(c, rgb))) {
    palEditNote(`${inkHex(rgb)} is already in the palette`);
    return false;
  }
  if (pe.colors.length >= PALETTE_MAX) {
    palEditNote(`A palette holds at most ${PALETTE_MAX} colors`, 'warn');
    return false;
  }
  pe.colors.push(rgb.slice());
  pe.sel = pe.colors.length - 1;
  palEditNote('');
  renderPaletteEditor();
  const chip = $('pal-edit-chips').lastElementChild;
  if (chip && chip.scrollIntoView) chip.scrollIntoView({ block: 'nearest' });
  palEditTouch();
  return true;
}

/**
 * A color arrived from the picker or the hex field. It recolors the selected chip; with no chip
 * selected it becomes a new chip (which further picker drags then keep adjusting). `commit` marks
 * the end of a pick, when a rejected value is put back.
 */
function palEditPick(rgb, commit) {
  const pe = S.palEdit;
  if (!pe) return;
  if (!rgb) {
    palEditNote('Enter a color as #rrggbb', 'warn');
    return;
  }
  if (isBlack(rgb)) {
    palEditNote(BLACK_NOTE, 'warn');
    if (commit) syncPaletteEditor();   // put the picker back on the color it stands for
    return;
  }
  if (pe.sel < 0) {
    pe.free = rgb.slice();
    palEditAppend(rgb);
    return;
  }
  if (sameInk(pe.colors[pe.sel], rgb)) return;
  pe.colors[pe.sel] = rgb.slice();
  const chip = $('pal-edit-chips').children[pe.sel];
  if (chip) {
    chip.style.background = inkHex(rgb);
    chip.dataset.tip = inkHex(rgb);
  }
  const twin = pe.colors.some((c, i) => i !== pe.sel && sameInk(c, rgb));
  palEditNote(twin ? `${inkHex(rgb)} matches another chip — duplicates merge on save` : '');
  palEditTouch();
}

function palEditMove(delta) {
  const pe = S.palEdit;
  const i = pe.sel, j = i + delta;
  if (i < 0 || j < 0 || j >= pe.colors.length) return;
  [pe.colors[i], pe.colors[j]] = [pe.colors[j], pe.colors[i]];
  pe.sel = j;
  palEditNote('');
  renderPaletteEditor();
  palEditTouch();
}

function palEditRemove() {
  const pe = S.palEdit;
  if (pe.sel < 0) return;
  const [gone] = pe.colors.splice(pe.sel, 1);
  pe.free = gone;   // the picker keeps the color, so "+ Color" brings it straight back
  pe.sel = -1;
  palEditNote('');
  renderPaletteEditor();
  palEditTouch();
}

function palEditAddPrimary() {
  if (!S.primary) palEditNote('The primary ink is transparent — pick a color swatch first', 'warn');
  else palEditAppend(S.primary);
}

/** Ramp builder: a 4-step hue-shifted shading ramp around the picker color, minus what is already there. */
function palEditAddRamp() {
  const pe = S.palEdit;
  const base = pe.sel >= 0 ? pe.colors[pe.sel] : pe.free;
  // A step within 8/255 of an existing color on every channel is the same ink to the eye.
  const near = (p, q) => Math.max(Math.abs(p[0] - q[0]), Math.abs(p[1] - q[1]), Math.abs(p[2] - q[2])) <= 8;
  let added = 0, full = false;
  for (const c of generateHueShiftedRamp(base, 4)) {
    if (isBlack(c) || pe.colors.some((q) => near(q, c))) continue;
    if (pe.colors.length >= PALETTE_MAX) {
      full = true;
      break;
    }
    pe.colors.push(c);
    added++;
  }
  if (added) {
    renderPaletteEditor();
    const chip = $('pal-edit-chips').lastElementChild;
    if (chip && chip.scrollIntoView) chip.scrollIntoView({ block: 'nearest' });
    palEditTouch();
  }
  if (full) palEditNote(`A palette holds at most ${PALETTE_MAX} colors`, 'warn');
  else palEditNote(added ? `Added ${plural(added, 'ramp color')} around ${inkHex(base)}` : `The ramp around ${inkHex(base)} is already in the palette`);
}

async function savePaletteEdit(apply) {
  const pe = S.palEdit;
  if (!pe) return;
  const name = $('pal-edit-name').value.trim();
  if (!PALETTE_NAME_RE.test(name)) {
    palEditNote('Name the palette with letters, digits, _ or - (it is saved as palettes/<name>.gpl)', 'warn');
    $('pal-edit-name').focus();
    return;
  }
  const seen = new Set();
  const hex = [];
  for (const c of pe.colors) {
    const v = inkHex(c);
    if (isBlack(c) || seen.has(v)) continue;
    seen.add(v);
    hex.push(v);
  }
  if (!hex.length) {
    palEditNote('Add at least one color', 'warn');
    return;
  }
  // Saving over a different project palette, or under a bundled palette's name, takes a second press.
  const existing = paletteByName(name);
  if (existing && (existing.source === 'bundled' || name !== pe.origin) && pe.armSave !== name) {
    pe.armSave = name;
    palEditNote(existing.source === 'bundled'
      ? `${name} is a bundled palette — saving creates a project palette of the same name that replaces it `
        + 'for every asset in this project that uses it. Press Save again to confirm, or pick another name.'
      : `A project palette named ${name} already exists — press Save again to overwrite it`, 'warn');
    return;
  }
  const res = await savePalette(name, { colors: hex });
  const saved = (res && res.palette && res.palette.name) || name;
  closePaletteEditor();
  await refreshPalettes(saved);
  toast(`Saved palette ${saved} (${plural(hex.length, 'color')})`);
  if (apply && S.name) {
    if ($('sel-palette').value !== saved) throw new Error(`Saved ${saved}, but it is not in the palette list yet — pick it and press Swap`);
    await paletteSwap();   // remap the master and lock the asset to the saved palette
  } else if (S.detail && S.detail.palette === saved) {
    await refreshDetail();   // this asset's own swatches changed
  }
}

async function deletePaletteEdit() {
  const pe = S.palEdit;
  const origin = pe && paletteByName(pe.origin);
  if (!origin || origin.source !== 'project') return;
  if (!pe.armDelete) {
    await refreshAssets().catch(() => {});   // name the assets that use it as of right now
    if (S.palEdit !== pe) return;
    const users = S.assets.filter((a) => a.palette === origin.name).map((a) => a.name);
    const isDefault = !!S.info.config && S.info.config.default_palette === origin.name;
    const inUse = [
      users.length ? `${plural(users.length, 'asset')} still ${users.length === 1 ? 'uses' : 'use'} it (${nameList(users)})` : '',
      isDefault ? 'it is the project default palette' : '',
    ].filter(Boolean).join(' and ');
    pe.armDelete = true;
    palEditNote(inUse
      ? `Delete the project palette ${origin.name}? ${inUse[0].toUpperCase()}${inUse.slice(1)} — deleting it leaves `
        + `${users.length ? (users.length === 1 ? 'that asset' : 'those assets') : 'new assets'} without a palette file. Press Confirm to delete it anyway.`
      : `Delete the project palette ${origin.name}? No asset uses it. Press Confirm to remove its file.`, 'warn');
    return;
  }
  // The second press is the confirmation, so the server's in-use guard (409) is overridden.
  const res = (await deletePalette(origin.name, { force: true })) || {};
  const usedBy = Array.isArray(res.used_by) ? res.used_by.map(String) : [];
  closePaletteEditor();
  await refreshPalettes();
  if (usedBy.length) toast(`Deleted palette ${origin.name} — still referenced by ${nameList(usedBy)}`, 'warn', 5200);
  else toast(`Deleted palette ${origin.name}`);
  if (S.detail && S.detail.palette === origin.name) await refreshDetail();   // this asset's own swatches are gone
}

function bindPaletteEditor() {
  /** Editor actions: any action other than the one being confirmed drops a pending confirmation. */
  const act = (fn, keeps) => (ev) => {
    const pe = S.palEdit;
    if (!pe) return undefined;
    if (keeps !== 'save') pe.armSave = '';
    if (keeps !== 'delete') pe.armDelete = false;
    const out = fn(ev);
    // An async action keeps its busy button until it settles (run() re-syncs the editor then).
    if (!(out instanceof Promise)) syncPaletteEditor();
    return out;
  };
  $('btn-pal-edit').onclick = () => {
    if (S.palEdit) {
      closePaletteEditor();
      return;
    }
    openPaletteEditor();
    $('pal-editor').scrollIntoView?.({ block: 'nearest' });
  };
  $('pal-edit-cancel').onclick = closePaletteEditor;
  $('pal-edit-name').oninput = act(() => {
    S.palEdit.dirty = true;
    palEditNote('');
    syncSwapPreview();   // the preview pill carries the name
  });
  $('pal-edit-chips').addEventListener('click', act((ev) => {
    const chip = ev.target.closest ? ev.target.closest('[data-i]') : null;
    if (chip) palEditSelect(Number(chip.dataset.i));
  }));
  const picker = $('pal-edit-color');
  picker.oninput = act(() => palEditPick(hexToRgb(picker.value), false));
  picker.onchange = act(() => palEditPick(hexToRgb(picker.value), true));
  const hexField = $('pal-edit-hex');
  const commitHex = act(() => {
    palEditPick(parseHexInput(hexField.value), true);
    if (S.palEdit && parseHexInput(hexField.value)) hexField.value = inkHex(S.palEdit.sel >= 0 ? S.palEdit.colors[S.palEdit.sel] : S.palEdit.free);
  });
  hexField.onchange = commitHex;
  hexField.onkeydown = (ev) => {
    if (ev.key !== 'Enter') return;
    ev.preventDefault();
    commitHex();
  };
  $('pal-edit-left').onclick = act(() => palEditMove(-1));
  $('pal-edit-right').onclick = act(() => palEditMove(1));
  $('pal-edit-remove').onclick = act(palEditRemove);
  $('pal-edit-add').onclick = act(() => {
    // Nothing selected + the picker = a new color: the first pick adds the chip.
    const pe = S.palEdit;
    pe.sel = -1;
    renderPaletteEditor();
    palEditNote('Pick a color to add it to the palette');
    try {
      if (picker.showPicker) picker.showPicker();
      else picker.click();
    } catch {
      picker.click();
    }
  });
  $('pal-edit-add-primary').onclick = act(palEditAddPrimary);
  $('pal-edit-add-ramp').onclick = act(palEditAddRamp);
  $('pal-edit-save').onclick = act((ev) => run(ev.currentTarget, () => savePaletteEdit(false)), 'save');
  $('pal-edit-apply').onclick = act((ev) => run(ev.currentTarget, () => savePaletteEdit(true)), 'save');
  $('pal-edit-delete').onclick = act((ev) => run(ev.currentTarget, deletePaletteEdit), 'delete');
}

// ---------------------------------------------------------------------------
// Live palette-swap preview: a remapped copy for display only. Layer buffers, saves and the undo
// journal never see it — only Swap commits.
// ---------------------------------------------------------------------------

const swapCache = { layer: null, rev: -1, id: '', canvas: null };

/** Swap remaps the master; a frame shows the same remap so an animation can be judged too. */
const swapPreviewLayer = (L) => !!L && L.type === 'rgba'
  && (isArtKind(L.kind) || L.kind === 'composite' || L.kind.startsWith('frame:'));

/** Recompute what the preview should show from the Palette panel's controls. */
function syncSwapPreview() {
  let spec = null;
  if ($('opt-swap-preview').checked) {
    const metric = $('sel-metric').value === 'oklab' ? 'oklab' : 'redmean';
    const dither = $('opt-swap-dither').checked ? 'bayer4' : 'none';
    const pe = S.palEdit;
    const entry = paletteByName($('sel-palette').value);
    if (pe && pe.colors.length) {
      // While the editor is open the canvas follows its working colors, chip by chip.
      // An untouched working copy is still the library palette it was opened on, under that name.
      const name = (!pe.dirty && pe.origin) || $('pal-edit-name').value.trim() || 'palette';
      spec = { name, colors: pe.colors, metric, dither, unsaved: !!pe.dirty, id: `edit:${pe.rev}:${metric}:${dither}` };
    } else if (!pe && entryColors(entry).length) {
      spec = { name: entry.name, colors: entryColors(entry), metric, dither, unsaved: false, id: `lib:${S.palRev}:${entry.name}:${metric}:${dither}` };
    }
  }
  S.swapSpec = spec;
  if (!spec) {
    swapCache.layer = null;
    swapCache.canvas = null;
  }
  const shown = !!spec && swapPreviewLayer(cur());
  if (shown) $('swap-pill').textContent = `Previewing ${spec.name}${spec.unsaved ? ' (unsaved edits)' : ''}`;
  syncSwapPill();
  $('btn-palette-swap').classList.toggle('previewing', shown && !spec.unsaved);
  redraw();
}

/** A candidate peek is compared against the real master, so the preview and its pill step aside for it. */
const swapPreviewShown = (L) => !!S.swapSpec && !S.peek && swapPreviewLayer(L);

function syncSwapPill() {
  const pill = $('swap-pill');
  const hide = !swapPreviewShown(cur());
  if (pill.hidden !== hide) pill.hidden = hide;
}

/** Switch the preview off (Swap, a paint stroke, another asset). Nothing but the display changes. */
function clearSwapPreview(note) {
  const box = $('opt-swap-preview');
  if (!box.checked && !S.swapSpec) return;
  box.checked = false;
  syncSwapPreview();
  if (note) toast(note);
}

/** `L` remapped to the preview palette as a display canvas, or null when no preview applies to it. */
function swapPreviewCanvas(L) {
  const spec = S.swapSpec;
  if (!spec || !swapPreviewLayer(L)) return null;
  const c = swapCache;
  if (c.canvas && c.layer === L && c.rev === L.rev && c.id === spec.id) return c.canvas;
  const out = c.canvas || document.createElement('canvas');
  out.width = L.w;
  out.height = L.h;
  const g = out.getContext('2d');
  const img = g.createImageData(L.w, L.h);
  img.data.set(remapRgbaToPalette(L.data, spec.colors, spec.metric, { dither: spec.dither, width: L.w }));
  g.putImageData(img, 0, 0);
  c.layer = L;
  c.rev = L.rev;
  c.id = spec.id;
  c.canvas = out;
  return out;
}

// ---------------------------------------------------------------------------
// Mode tabs & context bar
// ---------------------------------------------------------------------------

function partColorTable() {
  const legend = (S.detail && S.detail.parts_legend) || {};
  const table = {};
  for (const [id, col] of Object.entries(legend.colors || {})) {
    if (Array.isArray(col)) table[id] = col;
  }
  return table;
}

function partsList() {
  const legend = (S.detail && S.detail.parts_legend) || {};
  const colors = partColorTable();
  let entries = Object.entries(legend.id_to_name || {}).map(([id, name]) => [parseInt(id, 10), String(name)]);
  if (!entries.length && legend.name_to_id) entries = Object.entries(legend.name_to_id).map(([name, id]) => [id | 0, name]);
  if (!entries.length) entries = [1, 2, 3, 4, 5, 6].map((id) => [id, `part ${id}`]);
  entries.sort((a, b) => a[0] - b[0]);
  return entries.map(([id, name]) => ({ id, name, color: colors[id] || partColor(id) }));
}

async function setMode(mode) {
  if (!S.name) return;
  if (mode === 'frame' && !S.frame) {
    if (!S.frames.length) {
      toast('Select a frame in the timeline first', 'warn');
      return;
    }
    S.frame = S.frames[0].name;
  }
  selEnd(true);
  S.mode = mode;
  syncUI();
  await ensureLayer(editKind());
  if (mode === 'parts' || mode === 'pins') await ensureLayer('master');
  afterLayerSwap();
  renderTimelineState();
}

function renderContext() {
  const keptArchetype = $('ctx-archetype') ? $('ctx-archetype').value : '';
  const bar = clear($('contextbar'));
  if (!S.name) return;
  const d = S.detail || {};
  const note = (...kids) => h('span', { class: 'note' }, ...kids);

  // The marquee owns the bar while it is in use: its actions must stay one tap away on touch.
  if (S.sel || S.tool === 'select') {
    renderSelectContext(bar);
    renderToolContext(bar, true);
    return;
  }

  if (S.mode === 'master') {
    const entry = findLayer(S.stack, S.activeLayerId);
    bar.append(entry
      ? note(h('b', null, `layer ${entry.name}`), entry.visible
        ? ' — you paint on this layer; master.png is the stack flattened. Hand edits are auto-pinned.'
        : ' — this layer is hidden: show it in the Layers panel to paint on it.')
      : note(h('b', null, 'master.png'), ' — hand edits are auto-pinned so they survive AI regeneration.'));
  } else if (S.mode === 'draft') {
    const sel = h('select', { id: 'ctx-archetype', 'aria-label': 'Archetype' },
      ...(S.info.archetypes || []).map((a) => h('option', { value: a }, a)));
    if ((S.info.archetypes || []).includes(d.archetype)) sel.value = d.archetype;
    if ((S.info.archetypes || []).includes(keptArchetype)) sel.value = keptArchetype;
    bar.append(
      note(h('b', null, 'draft.png'), d.has_draft || (S.layers.draft && S.layers.draft.exists)
        ? ' — the 1× pose blob that guides generation.'
        : ' — no draft yet: sketch a 4-color pose blob or start from an archetype.'),
      h('span', { class: 'spacer' }),
    );
    if ((S.info.archetypes || []).length) {
      bar.append(sel, h('button', {
        class: 'btn sm',
        dataset: { tip: 'Replace the draft with a built-in archetype pose' },
        onclick: (ev) => run(ev.currentTarget, async () => {
          await flushSaves();
          const [w, hh] = baseSize();
          const body = { archetype: sel.value, size: [w, hh] };
          if (d.palette) body.palette = d.palette;
          await api(assetPath(S.name, '/draft'), { body });
          await reloadEverything();
          toast(`Draft → ${sel.value}`);
        }),
      }, 'Make Draft'));
    }
    bar.append(h('button', {
      class: 'btn sm primary',
      onclick: () => {
        setAiMode('gen');
        setInspTab('ai');
        $('ai-prompt').focus();
      },
    }, 'Generate →'));
  } else if (S.mode === 'parts') {
    for (const p of partsList()) {
      const btn = h('button', {
        class: 'part-btn',
        dataset: { tip: `Paint part ${p.id}: ${p.name}` },
        onclick: () => {
          S.partId = p.id;
          if (['eraser', 'eyedropper', 'mask', 'pin', 'select', 'shade'].includes(S.tool)) {
            selEnd(true);
            S.tool = 'pencil';
          }
          renderContext();
          syncUI();
        },
      }, h('i', { style: `background:rgb(${p.color.join(',')})` }), `${p.id} ${p.name}`);
      pressed(btn, S.partId === p.id);
      bar.append(btn);
    }
    const partsAction = (label, mode, tip) => h('button', {
      class: 'btn sm',
      dataset: { tip },
      onclick: (ev) => run(ev.currentTarget, async () => {
        await flushSaves();
        const body = { mode };
        if ($('tl-rig').value) body.rig = $('tl-rig').value;
        if ($('tl-facing').value) body.facing = $('tl-facing').value;
        await api(assetPath(S.name, '/parts'), { body });
        await reloadEverything();
        toast(mode === 'default' ? 'Default parts applied' : 'Parts proposed from draft');
      }),
    }, label);
    bar.append(
      h('span', { class: 'spacer' }),
      partsAction('Default Parts', 'default', 'Proportional part bands for the selected rig'),
      partsAction('Auto-Propose from Draft', 'propose', 'Infer parts from the draft pose'),
    );
  } else if (S.mode === 'pins') {
    const L = S.layers.pins;
    let n = 0;
    if (L) for (let i = 3; i < L.data.length; i += 4) n += L.data[i] >= 128 ? 1 : 0;
    bar.append(
      note(h('b', null, `${n} pinned px`), ' — pinned pixels are hand-painted provenance that AI regeneration must keep. Paint to pin, erase to unpin.'),
      h('span', { class: 'spacer' }),
      h('button', {
        class: 'btn sm danger',
        disabled: n === 0,
        onclick: () => {
          if (!L) return;
          L.data.fill(0);
          L.rev++;
          queueSave(L);
          renderContext();
          redraw();
        },
      }, 'Unpin All'),
    );
  } else if (S.mode === 'frame') {
    const f = S.frames.find((x) => x.name === S.frame);
    bar.append(note(
      h('b', null, `frame ${String(S.frame || '').replace(/\.png$/i, '')}`),
      ' — edits are stored as a sparse, non-destructive override and re-applied after every Re-Rig.',
      f && f.has_override ? ' This frame has an override.' : '',
    ));
  }
  renderToolContext(bar);
}

const ctxButton = (label, tip, onclick, opts = {}) => h('button', {
  class: `btn sm${opts.cls ? ` ${opts.cls}` : ''}`,
  id: opts.id || null,
  disabled: opts.disabled === true,
  dataset: { tip },
  'aria-label': opts.aria || null,
  onclick,
}, label);

/** Context bar while the marquee tool or a selection is active. */
function renderSelectContext(bar) {
  const has = !!S.sel;
  bar.append(
    h('span', { class: 'note keep' }, h('b', null, 'Select'), ' ', h('span', { class: 'mono', id: 'ctx-sel-size' }, selNoteText())),
    // The hint doubles as the spacer and gives way (ellipsis) rather than wrapping the bar: a bar
    // that grew a line when the marquee appeared would shift the canvas under the pointer mid-drag.
    h('span', { class: 'note hint spacer' }, has
      ? '— drag inside to move · arrows nudge · Enter commits · Esc cancels'
      : '— drag a box on the canvas'),
    h('span', { class: 'ctx-group' },
      ctxButton('Copy', 'Copy the selection (Ctrl+C)', selCopy, { disabled: !has }),
      ctxButton('Paste', 'Paste the clipboard as a floating selection (Ctrl+V)', selPaste, { disabled: !S.clip }),
      ctxButton('Flip H', 'Flip the selection horizontally (Shift+H)', () => selFlip('h'), { disabled: !has }),
      ctxButton('Flip V', 'Flip the selection vertically (Shift+V)', () => selFlip('v'), { disabled: !has }),
      ctxButton('Clear', 'Erase the selected pixels (Delete)', selDelete, { disabled: !has }),
      // Touch has no Esc key. Spelled out on the roomy compact bar, a compact × beside Done on desktop.
      ctxButton(isCompact() ? 'Cancel' : '×', 'Cancel: drop the selection and put the pixels back as they were (Esc)',
        () => selEnd(false), { disabled: !has, cls: isCompact() ? '' : 'icon', aria: 'Cancel selection' }),
      ctxButton('Done', 'Commit the selection as one undo step (Enter)', () => selEnd(true), { disabled: !has, cls: 'primary' }),
    ),
  );
}

/**
 * Tool- and view-specific controls appended after the layer's own context. While the marquee owns
 * the bar (`selecting`) only the candidate compare controls join it.
 */
function renderToolContext(bar, selecting = false) {
  const groups = [];
  if (S.peekPin) {
    groups.push(h('span', { class: 'ctx-group' },
      h('label', { class: 'inline', dataset: { tip: 'Wipe: candidate on the left of the divider, current master on the right' } },
        `Candidate #${S.peekPin.index}`,
        h('input', { type: 'range', id: 'ctx-wipe', min: 0, max: 100, value: S.wipe, 'aria-label': 'Compare wipe',
          oninput: (ev) => setWipe(Number(ev.target.value)) })),
      bindHold(ctxButton('Hold', 'Hold to flash the current master (\\)', null, { cls: 'hold' })),
      ctxButton('Clear peek', 'Unpin the candidate', clearPeek),
    ));
  }
  if (S.tool === 'shade' && !selecting) {
    const dir = (label, value, tip) => {
      const b = h('button', { dataset: { tip }, onclick: () => { S.shadeDir = value; renderContext(); } }, label);
      pressed(b, S.shadeDir === value);
      return b;
    };
    groups.push(h('span', { class: 'seg ctx-group', role: 'group', 'aria-label': 'Shade direction' },
      dir('Darken', -1, 'Drag darkens one ramp step per stroke (right-drag lightens)'),
      dir('Lighten', 1, 'Drag lightens one ramp step per stroke (right-drag darkens)')));
  }
  if (S.tiled && !selecting) {
    const shift = (label, dx, dy, name) => ctxButton(label, `Wrap-shift the tile 1px ${name}`,
      (ev) => run(ev.currentTarget, () => wrapShift(dx, dy)), { cls: 'icon', aria: `Shift ${name}` });
    groups.push(h('span', { class: 'ctx-group' },
      ctxButton('Offset ½', 'Wrap-shift the tile by half its size so the seams land in the middle', (ev) => {
        const L = cur();
        if (L) run(ev.currentTarget, () => wrapShift(Math.floor(L.w / 2), Math.floor(L.h / 2)));
      }, { id: 'btn-offset-half' }),
      shift('←', -1, 0, 'left'), shift('↑', 0, -1, 'up'), shift('↓', 0, 1, 'down'), shift('→', 1, 0, 'right'),
    ));
  }
  if (!groups.length) return;
  if (!bar.querySelector('.spacer')) bar.append(h('span', { class: 'spacer' }));
  bar.append(...groups);
}

// ---------------------------------------------------------------------------
// View: zoom, pan, coordinate mapping
// ---------------------------------------------------------------------------

const nativeDpr = () => window.devicePixelRatio || 1;
/** Backing-store pixels per CSS pixel when that is not devicePixelRatio (emulated mobile previews); 0 = use it. */
let measuredDpr = 0;
const dpr = () => measuredDpr || nativeDpr();
/**
 * Device pixels per sprite pixel — a whole number so every pixel stays razor sharp. Only an
 * overview zoom below 1x (a scene larger than the stage itself) may shrink under one device pixel.
 */
function scaleFor(zoom) {
  const s = zoom * dpr();
  return zoom >= 1 || s >= 0.75 ? Math.max(1, Math.round(s)) : s;
}
const pxScale = () => scaleFor(S.view.zoom);
const zoomLabel = () => `${Number.isInteger(S.view.zoom) ? S.view.zoom : Number(S.view.zoom.toFixed(2))}x`;

/** Tablet / phone layout: side rails are drawers and the canvas is full-bleed (matches studio.css). */
const compactMQ = window.matchMedia('(max-width: 1023.98px)');
const isCompact = () => compactMQ.matches;
/** Pinch and compact auto-fit may land on any whole zoom, not just the stepped ZOOM_LEVELS. */
const ZOOM_MIN = 1, ZOOM_MAX = 32;

function resizeCanvas(w, hh) {
  if (canvas.width === w && canvas.height === hh) return;
  const dx = (w - canvas.width) / 2, dy = (hh - canvas.height) / 2;
  canvas.width = w;
  canvas.height = hh;
  // Emulated mobile viewports can report devicePixelRatio 3 while the backing store is still 1:1
  // with CSS pixels; trust the canvas itself so zoom levels mean what they say.
  const cssW = canvas.getBoundingClientRect().width;
  const measured = cssW > 0 ? w / cssW : nativeDpr();
  measuredDpr = Math.abs(measured / nativeDpr() - 1) > 0.1 ? measured : 0;
  // While the view is still auto-fitted, keep it fitted as a compact viewport changes (rotation,
  // on-screen keyboard), and re-fit when a compact-only zoom is carried over to the desktop layout.
  // A fitted scene that no longer fits (the window shrank) is re-fitted on desktop too.
  if (S.view.auto && cur() && (isCompact() || !ZOOM_LEVELS.includes(S.view.zoom) || fitZoom(cur()) < S.view.zoom)) {
    fitView();
    return;
  }
  S.view.ox = Math.round(S.view.ox + dx);
  S.view.oy = Math.round(S.view.oy + dy);
  redraw();
}

function centerView() {
  const L = cur();
  if (!L) return;
  const sc = pxScale();
  S.view.ox = Math.floor((canvas.width - Math.round(L.w * sc)) / 2);
  S.view.oy = Math.floor((canvas.height - Math.round(L.h * sc)) / 2);
  redraw();
}

/** The zoom that shows the whole layer inside the stage, whatever its size. */
function fitZoom(L) {
  // Desktop steps through ZOOM_LEVELS; compact screens take the largest whole zoom that fits.
  const compact = isCompact();
  const levels = compact ? Array.from({ length: ZOOM_MAX - ZOOM_MIN + 1 }, (_, i) => ZOOM_MIN + i) : ZOOM_LEVELS;
  const room = compact ? 0.92 : 0.86;
  // The tiled view has to show the whole 3x3 wrap preview, not just the centre tile.
  const span = S.tiled ? 3 : 1;
  const w = L.w * span, hh = L.h * span;
  const fits = (sc, r) => w * sc <= canvas.width * r && hh * sc <= canvas.height * r;
  let best = 0;
  for (const z of levels) if (fits(Math.max(1, Math.round(z * dpr())), room)) best = z;
  if (best) return best;
  // Widescreen scenes and title screens (320×180, 480×270) can be larger than the stage at the
  // smallest stepped zoom: fall back to the largest whole device-pixel scale that still fits...
  const whole = Math.floor(Math.min((canvas.width * room) / w, (canvas.height * room) / hh));
  if (whole >= 1) return whole / dpr();
  if (fits(1, 1)) return 1 / dpr();
  // ...and, on a stage smaller than the art itself, to an even 1/k overview so nothing is clipped.
  const k = Math.ceil(Math.max(w / (canvas.width * room), hh / (canvas.height * room)));
  return 1 / (k * dpr());
}

function fitView() {
  const L = cur();
  if (!L) return;
  S.view.zoom = fitZoom(L);
  S.view.auto = true;
  S.view.forW = L.w;
  S.view.forH = L.h;
  centerView();
  syncUI();
}

function setZoom(zoom, anchorX, anchorY) {
  if (zoom === S.view.zoom) return;
  const ax = anchorX === undefined ? canvas.width / 2 : anchorX;
  const ay = anchorY === undefined ? canvas.height / 2 : anchorY;
  const before = pxScale();
  const sx = (ax - S.view.ox) / before, sy = (ay - S.view.oy) / before;
  S.view.zoom = zoom;
  S.view.auto = false;
  const after = pxScale();
  S.view.ox = Math.round(ax - sx * after);
  S.view.oy = Math.round(ay - sy * after);
  syncUI();
  redraw();
}

function stepZoom(dir, ax, ay) {
  // Next stepped level above / below the current zoom (which may sit between levels after a pinch).
  const z = S.view.zoom;
  const next = dir > 0 ? ZOOM_LEVELS.find((l) => l > z) : [...ZOOM_LEVELS].reverse().find((l) => l < z);
  if (next !== undefined) setZoom(next, ax, ay);
  // Below the smallest stepped level, zooming out lands on the fitted view of a large canvas.
  else if (dir < 0 && cur() && fitZoom(cur()) < z) fitView();
}

function eventToCanvas(ev) {
  const r = canvas.getBoundingClientRect();
  return [(ev.clientX - r.left) * (canvas.width / r.width), (ev.clientY - r.top) * (canvas.height / r.height)];
}

const wrapXY = (x, y, w, hh) => [((x % w) + w) % w, ((y % hh) + hh) % hh];

/**
 * Sprite pixel under a pointer event. In the tiled view the result wraps onto the real tile, so
 * the 8 surrounding copies map back to it; `raw` keeps the unwrapped position, which strokes use to
 * stay continuous while they cross an edge (plot() wraps each pixel as it lands).
 */
function eventToPixel(ev, raw = false) {
  const [cx, cy] = eventToCanvas(ev);
  const sc = pxScale();
  const x = Math.floor((cx - S.view.ox) / sc), y = Math.floor((cy - S.view.oy) / sc);
  const L = !raw && S.tiled ? cur() : null;
  return L ? wrapXY(x, y, L.w, L.h) : [x, y];
}

const gridVisible = () => (S.gridUser === null ? S.view.zoom >= 8 : S.gridUser) && pxScale() >= 4;

// ---------------------------------------------------------------------------
// Rendering
// ---------------------------------------------------------------------------

let checker = null;
function checkerPattern() {
  if (checker) return checker;
  const c = document.createElement('canvas');
  c.width = 16;
  c.height = 16;
  const g = c.getContext('2d');
  g.fillStyle = '#12141f';
  g.fillRect(0, 0, 16, 16);
  g.fillStyle = '#1b1e2e';
  g.fillRect(0, 0, 8, 8);
  g.fillRect(8, 8, 8, 8);
  checker = ctx.createPattern(c, 'repeat');
  return checker;
}

function tinted(f, which) {
  f._tint = f._tint || {};
  if (f._tint[which]) return f._tint[which];
  const c = document.createElement('canvas');
  c.width = f.bmp.width;
  c.height = f.bmp.height;
  const g = c.getContext('2d');
  g.drawImage(f.bmp, 0, 0);
  g.globalCompositeOperation = 'source-atop';
  g.globalAlpha = 0.7;
  g.fillStyle = which === 'prev' ? '#3d7bff' : '#35d05a';
  g.fillRect(0, 0, c.width, c.height);
  f._tint[which] = c;
  return c;
}

function onionNeighbors() {
  if (!S.onion || S.mode !== 'frame' || !S.frame) return [null, null];
  const group = S.frames.filter((f) => animationOf(f.name) === animationOf(S.frame));
  const i = group.findIndex((f) => f.name === S.frame);
  if (i < 0 || group.length < 2) return [null, null];
  const prev = group[(i - 1 + group.length) % group.length];
  const next = group[(i + 1) % group.length];
  return [prev.bmp ? prev : null, next.bmp && next !== prev ? next : null];
}

function lintMarks() {
  if (!S.lint || !S.lintOverlay || S.mode !== 'master') return [];
  const marks = [];
  const add = (issue, kind) => {
    if (!issue || !Array.isArray(issue.pixels) || !issue.pixels.length) return;
    if (S.focusIssue && S.focusIssue !== issue) return;
    marks.push({ kind, pixels: issue.pixels });
  };
  (S.lint.errors || []).forEach((e) => add(e, 'err'));
  (S.lint.warnings || []).forEach((e) => add(e, 'warn'));
  ((S.quality && S.quality.issues) || []).forEach((e) => add(e, 'quality'));
  return marks;
}

const TILE_CENTER = [[0, 0]];
const TILE_3X3 = [[-1, -1], [0, -1], [1, -1], [-1, 0], [1, 0], [-1, 1], [0, 1], [1, 1], [0, 0]];

function paintBackdrop(x, y, w, hh) {
  const flat = BACKDROPS[S.bg];
  if (flat) {
    ctx.fillStyle = flat;
    ctx.fillRect(x, y, w, hh);
    return;
  }
  ctx.save();
  ctx.translate(S.view.ox, S.view.oy);   // keep the checker anchored to the sprite origin
  ctx.fillStyle = checkerPattern();
  ctx.fillRect(x - S.view.ox, y - S.view.oy, w, hh);
  ctx.restore();
}

function draw(now) {
  const cw = canvas.width, ch = canvas.height;
  ctx.setTransform(1, 0, 0, 1, 0, 0);
  ctx.imageSmoothingEnabled = false;
  ctx.globalAlpha = 1;
  ctx.fillStyle = '#0a0c14';
  ctx.fillRect(0, 0, cw, ch);
  // While the active layer's buffer is still loading, the master stands in so the canvas never blanks.
  const L = cur() || (S.mode === 'master' && S.stack ? S.layers.master : null) || null;
  syncSwapPill();   // follows candidate peeks, which come and go between palette-panel syncs
  if (!L) return;
  const V = viewLayer(L);   // a layer is shown as the whole stack it belongs to

  const sc = pxScale();
  const { ox, oy } = S.view;
  const W = Math.round(L.w * sc), H = Math.round(L.h * sc);
  // A sub-1x overview averages pixels instead of dropping whole rows and columns.
  ctx.imageSmoothingEnabled = sc < 1;
  if (sc < 1) ctx.imageSmoothingQuality = 'high';
  // Tiled view: everything is drawn at all 9 wrap offsets, the 8 outer copies slightly dimmed.
  const tiles = S.tiled ? TILE_3X3 : TILE_CENTER;
  const ring = S.tiled ? 1 : 0;
  const EX = ox - ring * W, EY = oy - ring * H, EW = W * (1 + 2 * ring), EH = H * (1 + 2 * ring);
  const blit = (img, alpha = 1) => {
    for (const [i, j] of tiles) {
      ctx.globalAlpha = alpha * (i || j ? 0.85 : 1);
      ctx.drawImage(img, ox + i * W, oy + j * H, W, H);
    }
    ctx.globalAlpha = 1;
  };

  // Backdrop
  paintBackdrop(EX, EY, EW, EH);

  // Onion skin under the frame being edited
  const [prev, next] = onionNeighbors();
  if (prev) blit(tinted(prev, 'prev'), 0.3);
  if (next) blit(tinted(next, 'next'), 0.3);

  // The layer itself
  const master = S.layers.master;
  if (S.mode === 'parts') {
    if (master) blit(layerCanvas(master), 0.55);
    blit(layerCanvas(L), 0.62);
  } else if (S.mode === 'pins') {
    if (master) blit(layerCanvas(master), 0.7);
    blit(layerCanvas(L), 0.6);
  } else {
    // A live palette-swap preview stands in for the layer — except under a candidate peek, where
    // Compare (wipe, hold) must show the real master the candidate would replace.
    blit((S.peek ? null : swapPreviewCanvas(V)) || layerCanvas(V));
  }

  // Draft ghost
  if (S.ghost && S.mode !== 'draft' && S.layers.draft && S.layers.draft.exists) blit(layerCanvas(S.layers.draft), 0.35);

  // Candidate peek: the candidate replaces the layer (on its own backdrop) left of the wipe divider.
  let wipeX = null;
  if (S.peek && !S.peekHold) {
    const cols = S.peekPin ? Math.round((L.w * S.wipe) / 100) : L.w;
    const pw = Math.round(cols * sc);
    if (pw > 0) {
      // Tiled view: the candidate takes the place of every copy, so its own seams can be inspected.
      for (const [i, j] of tiles) {
        const tx = ox + i * W, ty = oy + j * H;
        ctx.save();
        ctx.beginPath();
        ctx.rect(tx, ty, pw, H);
        ctx.clip();
        paintBackdrop(tx, ty, W, H);
        ctx.globalAlpha = i || j ? 0.85 : 1;
        ctx.drawImage(S.peek, tx, ty, W, H);
        ctx.restore();
      }
    }
    if (S.peekPin) wipeX = ox + pw;
  }

  // Pins overlay
  if ((S.showPins || S.tool === 'pin') && S.mode !== 'pins' && S.layers.pins) blit(layerCanvas(S.layers.pins), 0.42);

  // Repaint mask
  const mc = getMaskCanvas();
  if (mc && (S.tool === 'mask' || S.ai.mode === 'inpaint' || S.maskHas)) blit(mc, 0.45);

  // Lint squiggles (pulsing)
  const marks = lintMarks();
  if (marks.length) {
    const pulse = 0.5 + 0.5 * Math.sin(now / 240);
    for (const m of marks) {
      const color = { err: '255,107,94', warn: '255,184,77', quality: '92,157,255' }[m.kind];
      ctx.fillStyle = `rgba(${color},${0.16 + 0.3 * pulse})`;
      ctx.strokeStyle = `rgba(${color},${0.65 + 0.35 * pulse})`;
      ctx.lineWidth = 1;
      ctx.beginPath();
      for (const p of m.pixels) {
        const x = ox + p[0] * sc, y = oy + p[1] * sc;
        ctx.fillRect(x, y, sc, sc);
        if (sc >= 8) {
          const yb = y + sc - 1.5;
          ctx.moveTo(x, yb);
          for (let i = 0; i < sc; i += 4) {
            ctx.lineTo(x + i + 2, yb - 2);
            ctx.lineTo(Math.min(x + i + 4, x + sc), yb);
          }
        } else {
          ctx.rect(x + 0.5, y + 0.5, sc - 1, sc - 1);
        }
      }
      ctx.stroke();
    }
  }

  // Pixel grid
  if (gridVisible()) {
    ctx.fillStyle = S.bg === 'light' ? 'rgba(0,0,0,0.14)' : 'rgba(255,255,255,0.07)';
    const gw = L.w * (1 + 2 * ring), gh = L.h * (1 + 2 * ring);
    for (let x = 1; x < gw; x++) ctx.fillRect(EX + x * sc, EY, 1, EH);
    for (let y = 1; y < gh; y++) ctx.fillRect(EX, EY + y * sc, EW, 1);
  }

  // Mirror axis guide
  if (S.mirror) {
    const ax = ox + Math.floor(W / 2);
    ctx.fillStyle = '#5ee6c8';
    for (let y = oy - 8; y < oy + H + 8; y += 8) ctx.fillRect(ax, y, 1, 4);
  }

  // Sprite frame
  ctx.strokeStyle = '#323a5c';
  ctx.lineWidth = 1;
  ctx.strokeRect(EX - 0.5, EY - 0.5, EW + 1, EH + 1);
  // Hairline around the real tile in the middle of the 3x3 preview
  if (S.tiled) {
    ctx.strokeStyle = 'rgba(94,230,200,0.8)';
    ctx.strokeRect(ox - 0.5, oy - 0.5, W + 1, H + 1);
  }

  // Marching ants around the marquee
  const lw = Math.max(1, Math.round(dpr()));
  if (S.sel && S.sel.layer === L) {
    const s = S.sel;
    const x = ox + Math.round(s.x * sc) - lw / 2, y = oy + Math.round(s.y * sc) - lw / 2;
    const w = Math.round(s.w * sc) + lw, hh = Math.round(s.h * sc) + lw;
    ctx.lineWidth = lw;
    ctx.strokeStyle = 'rgba(0,0,0,0.9)';
    ctx.strokeRect(x, y, w, hh);
    ctx.setLineDash([4 * lw, 4 * lw]);
    ctx.lineDashOffset = -(Math.floor(now / 90) % 8) * lw;
    ctx.strokeStyle = s.float ? '#5ee6c8' : '#ffffff';
    ctx.strokeRect(x, y, w, hh);
    ctx.setLineDash([]);
    ctx.lineDashOffset = 0;
    ctx.lineWidth = 1;
  }

  // Compare wipe divider with its handle
  if (wipeX !== null) {
    const x0 = wipeX - Math.floor(lw / 2), top = oy - 6 * lw, tall = H + 12 * lw;
    const cy = Math.round(oy + H / 2);
    ctx.fillStyle = 'rgba(0,0,0,0.85)';
    ctx.fillRect(x0 - lw, top, 3 * lw, tall);
    ctx.fillRect(x0 - 5 * lw, cy - 5 * lw, 11 * lw, 11 * lw);
    ctx.fillStyle = '#5ee6c8';
    ctx.fillRect(x0, top, lw, tall);
    ctx.fillRect(x0 - 4 * lw, cy - 4 * lw, 9 * lw, 9 * lw);
  }

  // Brush cursor
  if (S.hover && !S.pan && !S.spaceDown) {
    const [hx, hy] = S.hover;
    const shape = ['pencil', 'eraser', 'mask', 'pin', 'line', 'shade'].includes(S.tool);
    const n = shape ? S.size : 1;
    const off = -Math.floor((n - 1) / 2);
    const outline = (px) => {
      const x = ox + (px + off) * sc, y = oy + (hy + off) * sc;
      ctx.strokeStyle = 'rgba(0,0,0,0.9)';
      ctx.strokeRect(x - 0.5, y - 0.5, n * sc + 1, n * sc + 1);
      ctx.strokeStyle = 'rgba(255,255,255,0.95)';
      ctx.strokeRect(x + 0.5, y + 0.5, n * sc - 1, n * sc - 1);
    };
    if (hx >= -n - ring * L.w && hy >= -n - ring * L.h && hx <= L.w * (1 + ring) + n && hy <= L.h * (1 + ring) + n) {
      outline(hx);
      // The mirrored cursor stays inside whichever tile copy the pointer is over.
      const tileX = S.tiled ? Math.floor(hx / L.w) * L.w : 0;
      const lx = hx - tileX;
      if (S.mirror && L.w - 1 - lx !== lx) outline(tileX + L.w - 1 - lx - (n - 1) - 2 * off);
    }
  }
}

function previewSource() {
  if (S.playing) {
    const list = playable();
    if (list.length) return [list[S.playIdx % list.length].bmp, String(list[S.playIdx % list.length].name).replace(/\.png$/i, '')];
  }
  const L = cur();
  if (!L) return [null, ''];
  if (S.mode === 'parts' || S.mode === 'pins') {
    return S.layers.master ? [layerCanvas(S.layers.master), 'master'] : [null, ''];
  }
  const label = isLayerKind(L.kind) ? 'master' : editKind().replace(/^frame:/, '').replace(/\.png$/i, '');
  const V = viewLayer(L);
  const swapped = swapPreviewCanvas(V);
  return swapped ? [swapped, `${label} · palette preview`] : [layerCanvas(V), label];
}

function drawPreview() {
  const [src, label] = previewSource();
  $('preview-label').textContent = label;
  if (!src) {
    preview.width = 1;
    preview.height = 1;
    preview.style.width = '0';
    return;
  }
  // The tiled view previews the wrap: 3x3 copies, exactly as the tile repeats in a level.
  const reps = S.tiled && !S.playing ? 3 : 1;
  const pw = src.width * reps, ph = src.height * reps;
  if (preview.width !== pw || preview.height !== ph) {
    preview.width = pw;
    preview.height = ph;
  }
  // Width only: the box caps it, and the height follows the canvas aspect (wide scenes stay undistorted).
  preview.style.width = `${pw * S.previewScale}px`;
  preview.style.height = '';
  pctx.imageSmoothingEnabled = false;
  pctx.clearRect(0, 0, pw, ph);
  for (let j = 0; j < reps; j++) for (let i = 0; i < reps; i++) pctx.drawImage(src, i * src.width, j * src.height);
}

let previewRev = '';
function tick(now) {
  if (S.playing) {
    const list = playable();
    if (!list.length) {
      S.playing = false;
      renderTimelineState();
    } else if (now - S.playAt >= 1000 / S.fps) {
      S.playAt = now;
      S.playIdx = (S.playIdx + 1) % list.length;
      renderTimelineState();
      drawPreview();
    }
  }
  const animating = lintMarks().length > 0 || !!S.sel;   // squiggles pulse, marching ants march
  if (needsDraw || animating) {
    needsDraw = false;
    draw(now);
    const L = cur();
    // `sha` tells a reloaded buffer (undo, palette swap, disk sync) from the one it replaced at the same rev.
    const m = S.layers.master;
    const V = L ? viewLayer(L) : null;
    const key = L ? `${L.kind}:${L.rev}:${L.sha || ''}:${S.mode}:${S.previewScale}:${S.tiled}:${m ? `${m.rev}:${m.sha || ''}` : 0}:${S.swapSpec ? S.swapSpec.id : ''}:${V !== L ? `${V.uid}.${V.rev}` : ''}` : '';
    if (!S.playing && key !== previewRev) {
      previewRev = key;
      drawPreview();
    }
  }
  requestAnimationFrame(tick);
}

// ---------------------------------------------------------------------------
// Painting
// ---------------------------------------------------------------------------

const TOOLS = [
  { id: 'pencil', key: 'B', tip: 'Pencil', icon: ['.........##.', '........####', '.......####.', '......####..', '.....####...', '....####....', '...####.....', '..####......', '.###........', '.##.........', '#...........', '............'] },
  { id: 'eraser', key: 'E', tip: 'Eraser — sets alpha to 0', icon: ['............', '.....#####..', '....#....#..', '...#....##..', '..#....#.#..', '.######..#..', '.#....#.#...', '.#....##....', '.######.....', '............', '############', '............'] },
  { id: 'line', key: 'L', tip: 'Line — crisp Bresenham with live preview', icon: ['............', '..........##', '.........##.', '........#...', '.......#....', '......#.....', '.....#......', '....#.......', '...#........', '.##.........', '##..........', '............'] },
  { id: 'rect', key: 'R', tip: 'Rectangle — F toggles filled', icon: ['............', '############', '#..........#', '#..........#', '#..........#', '#..........#', '#..........#', '#..........#', '#..........#', '############', '............', '............'] },
  { id: 'fill', key: 'G', tip: 'Flood fill — contiguous, 4-way', icon: ['.....#......', '....#.#.....', '...#...#....', '..#.....#...', '.#########.#', '.#.......#.#', '..#.....#.##', '...#...#..##', '....#.#...#.', '.....#......', '............', '............'] },
  { id: 'eyedropper', key: 'I', tip: 'Eyedropper — or hold Alt with any tool', icon: ['.........##.', '........####', '.......#####', '......#.###.', '.....#...#..', '....#...#...', '...#...#....', '..#...#.....', '.#...#......', '.#..#.......', '#.##........', '............'] },
  { id: 'mask', key: 'M', tip: 'Region mask brush for "Repaint This" — right-drag erases', icon: ['...##.##....', '..#.....#...', '.#.......#..', '............', '#.........#.', '#.........#.', '............', '.#.......#..', '..#.....#...', '...##.##....', '............', '............'] },
  { id: 'pin', key: 'P', tip: 'Pin brush — protect hand-painted pixels; right-drag unpins', icon: ['....####....', '....####....', '....####....', '....####....', '...######...', '..########..', '.....##.....', '.....##.....', '.....##.....', '.....##.....', '.....#......', '............'] },
  { id: 'select', key: 'Q', tip: 'Marquee select — drag a box, drag inside to move; copy, paste, flip, nudge', icon: ['##.##..##.##', '#..........#', '............', '#..........#', '#..........#', '............', '............', '#..........#', '#..........#', '............', '#..........#', '##.##..##.##'] },
  { id: 'shade', key: 'U', tip: 'Shade brush — one palette-ramp step darker per stroke; right-drag lightens', icon: ['............', '....####....', '..##.#.###..', '..#.#.####..', '.#.#.#.####.', '.##.#.#####.', '.#.#.#.####.', '.##.#.#####.', '..#.#.####..', '..##.#.###..', '....####....', '............'] },
];

function iconSvg(rows) {
  const NS = 'http://www.w3.org/2000/svg';
  const svg = document.createElementNS(NS, 'svg');
  svg.setAttribute('viewBox', '0 0 12 12');
  svg.setAttribute('shape-rendering', 'crispEdges');
  svg.setAttribute('aria-hidden', 'true');
  let d = '';
  rows.forEach((row, y) => {
    for (let x = 0; x < row.length; x++) if (row[x] === '#') d += `M${x} ${y}h1v1h-1z`;
  });
  const path = document.createElementNS(NS, 'path');
  path.setAttribute('d', d);
  path.setAttribute('fill', 'currentColor');
  svg.append(path);
  return svg;
}

function renderTools() {
  const box = clear($('tools'));
  for (const t of TOOLS) {
    box.append(h('button', {
      class: 'tool',
      dataset: { tool: t.id, tip: `${t.tip} (${t.key})` },
      'aria-label': t.tip,
      onclick: () => setTool(t.id),
    }, iconSvg(t.icon), h('kbd', null, t.key)));
  }
  // Compact quick-bar: the essentials, reachable without opening the Tools drawer.
  const quick = clear($('qb-tools'));
  for (const id of QUICK_TOOLS) {
    const t = TOOLS.find((q) => q.id === id);
    quick.append(h('button', {
      class: 'qb-btn',
      dataset: { tool: t.id },
      'aria-label': t.tip,
      onclick: () => setTool(t.id),
    }, iconSvg(t.icon)));
  }
  $('qb-undo').append(iconSvg(UNDO_ICON));
  $('qb-redo').append(iconSvg(UNDO_ICON.map((row) => [...row].reverse().join(''))));
}

const QUICK_TOOLS = ['pencil', 'eraser', 'fill', 'eyedropper', 'select'];
const UNDO_ICON = ['............', '....#.......', '...##.......', '..#######...', '...##....#..', '....#.....#.', '..........#.', '..........#.', '.........#..', '....#####...', '............', '............'];

// ---------------------------------------------------------------------------
// Compact layout: slide-over drawers
// ---------------------------------------------------------------------------

/** Open the 'left' (assets / tools / palette) or 'right' (inspector) drawer; null closes. */
function setDrawer(which) {
  const open = which && isCompact() ? which : null;
  if (open) document.body.dataset.drawer = open;
  else delete document.body.dataset.drawer;
  $('btn-drawer-left').setAttribute('aria-expanded', String(open === 'left'));
  $('btn-drawer-right').setAttribute('aria-expanded', String(open === 'right'));
}

function bindCompact() {
  const toggleDrawer = (which) => setDrawer(document.body.dataset.drawer === which ? null : which);
  $('btn-drawer-left').onclick = () => toggleDrawer('left');
  $('btn-drawer-right').onclick = () => toggleDrawer('right');
  $('scrim').addEventListener('click', () => setDrawer(null));
  // Choices that send you straight back to the canvas close their drawer.
  $('left').addEventListener('click', (ev) => {
    if (ev.target.closest('.asset-item, .tool')) setDrawer(null);
  });
  $('right').addEventListener('click', (ev) => {
    if (ev.target.closest('.lint-item')) setDrawer(null);
    // Pinning a candidate (its own click handler ran first) shows it on the canvas right away.
    const card = ev.target.closest('.cand');
    if (card && !ev.target.closest('button') && S.peekPin && S.peekPin.card === card) setDrawer(null);
  });
  compactMQ.addEventListener?.('change', () => setDrawer(null));

  $('qb-undo').onclick = (ev) => run(ev.currentTarget, () => serverUndo('undo'));
  $('qb-redo').onclick = (ev) => run(ev.currentTarget, () => serverUndo('redo'));
  $('qb-fit').onclick = fitView;
  $('qb-ink').onclick = () => {
    setDrawer('left');
    const panel = $('swatches').closest('.panel');
    $('left').scrollTop = panel ? panel.offsetTop : 0;
  };
}

function setTool(id) {
  if (S.tool === 'select' && id !== 'select') selEnd(true);   // leaving the marquee commits it
  S.tool = id;
  if (id === 'pin' && S.name) {
    ensureLayer('pins').then(() => redraw()).catch((err) => toast(errText(err), 'error'));
  }
  if (id === 'mask') ensureMask();
  renderContext();
  syncUI();
  redraw();
}

function ditherLevels() {
  if (S.bayer === 2) return [Math.max(1, Math.min(3, Math.round(S.ditherLevel / 4))), 4];
  return [S.ditherLevel, 16];
}

/**
 * Build the per-pixel writer for a stroke. Returns {layer?, data, w, h, put(i, x, y), bump()} or null.
 * The target depends on the tool (mask / pins) and otherwise on the active layer tab.
 */
function strokeTarget(tool, erase) {
  if (tool === 'mask') {
    const data = ensureMask();
    return { data, w: S.maskW, h: S.maskH, put: (i) => { data[i] = erase ? 0 : 1; }, bump: () => { S.maskRev++; } };
  }
  const layer = tool === 'pin' ? S.layers.pins : cur();
  if (!layer) return null;
  const data = layer.data;
  const base = { layer, data, w: layer.w, h: layer.h, bump: () => { layer.rev++; } };

  if (tool === 'shade') {
    if (layer.type !== 'rgba' || layer.kind === 'pins') return null;
    // Without a locked palette (auto-color art) the brush shades within the colors already in use.
    let pal = paletteColors();
    if (!pal.length) pal = uniqueColors(data, 64);
    const delta = erase ? -S.shadeDir : S.shadeDir;
    const visited = new Uint8Array(layer.w * layer.h);   // each pixel shifts once per stroke
    const steps = new Map();
    return {
      ...base,
      put: (i) => {
        if (visited[i]) return;
        visited[i] = 1;
        const o = i * 4;
        if (data[o + 3] === 0) return;
        const key = (data[o] << 16) | (data[o + 1] << 8) | data[o + 2];
        if (key === 0) return;   // the #000000 outline is never shaded
        let to = steps.get(key);
        if (!to) {
          to = stepShadeColor(pal, [data[o], data[o + 1], data[o + 2]], delta);
          steps.set(key, to);
        }
        data[o] = to[0]; data[o + 1] = to[1]; data[o + 2] = to[2];
      },
    };
  }

  if (layer.type === 'index') {
    const v = tool === 'eraser' || erase ? 0 : S.partId;
    return { ...base, put: (i) => { data[i] = v; } };
  }
  const write = (i, c) => {
    const o = i * 4;
    if (c) { data[o] = c[0]; data[o + 1] = c[1]; data[o + 2] = c[2]; data[o + 3] = 255; }
    else { data[o] = 0; data[o + 1] = 0; data[o + 2] = 0; data[o + 3] = 0; }
  };
  if (layer.kind === 'pins') {
    const c = tool === 'eraser' || erase ? null : [255, 255, 255];
    return { ...base, put: (i) => write(i, c) };
  }
  if (tool === 'eraser') return { ...base, put: (i) => write(i, null) };
  const a = erase ? S.secondary : S.primary;
  const b = erase ? S.primary : S.secondary;
  if (S.dither) {
    const [level] = ditherLevels();
    const size = S.bayer;
    return { ...base, put: (i, x, y) => write(i, ditherPick(x, y, size, level) ? a : b) };
  }
  return { ...base, put: (i) => write(i, a) };
}

function plot(st, x, y) {
  const t = st.target;
  // Tiled view: a stroke that leaves one edge carries on from the opposite one.
  if (S.tiled) [x, y] = wrapXY(x, y, t.w, t.h);
  if (y < 0 || y >= t.h) return;
  if (x >= 0 && x < t.w) t.put(y * t.w + x, x, y);
  if (S.mirror) {
    const mx = t.w - 1 - x;
    if (mx !== x && mx >= 0 && mx < t.w) t.put(y * t.w + mx, mx, y);
  }
}

function stamp(st, x, y) {
  const n = st.size;
  if (n === 1) {
    plot(st, x, y);
    return;
  }
  const off = -Math.floor((n - 1) / 2);
  for (let dy = 0; dy < n; dy++) for (let dx = 0; dx < n; dx++) plot(st, x + off + dx, y + off + dy);
}

/** Put one pixel back to how it was when the stroke began. */
function restorePixel(st, x, y) {
  const t = st.target;
  if (S.tiled) [x, y] = wrapXY(x, y, t.w, t.h);
  if (x < 0 || y < 0 || x >= t.w || y >= t.h) return;
  const bpp = t.layer && t.layer.type === 'rgba' ? 4 : 1;
  const o = (y * t.w + x) * bpp;
  for (let k = 0; k < bpp; k++) t.data[o + k] = st.snapshot[o + k];
}

const hitKey = (st, x, y) => {
  if (S.tiled) [x, y] = wrapXY(x, y, st.target.w, st.target.h);
  return `${x},${y}`;
};

/**
 * Pixel-perfect 1px stroke: plot the next path pixel, and when the last three form an "L" take the
 * elbow back out (restored from the stroke snapshot) so diagonals and curves carry no jaggy doubles.
 */
function strokePoint(st, x, y) {
  const path = st.pp;
  const n = path.length;
  if (n && path[n - 1][0] === x && path[n - 1][1] === y) return;
  if (n >= 2 && isLCorner(path[n - 2], path[n - 1], [x, y])) {
    const [bx, by] = path.pop();
    const key = hitKey(st, bx, by);
    const left = (st.ppHits.get(key) || 1) - 1;
    st.ppHits.set(key, left);
    if (left <= 0) {   // unless an earlier pass of this same stroke still owns the pixel
      const t = st.target;
      const wx = S.tiled ? wrapXY(bx, by, t.w, t.h)[0] : bx;
      const mx = t.w - 1 - wx;
      const paired = S.mirror && mx !== wx;
      // Mirror-X: a pass that still stands on the mirrored pixel owns this one too (its reflection).
      if (!(paired && st.ppHits.get(hitKey(st, mx, by)) > 0)) {
        restorePixel(st, bx, by);
        if (paired) restorePixel(st, mx, by);
      }
    }
  }
  path.push([x, y]);
  if (path.length > 2) path.shift();
  const key = hitKey(st, x, y);
  st.ppHits.set(key, (st.ppHits.get(key) || 0) + 1);
  plot(st, x, y);
}

function floodFill(st, x, y) {
  const t = st.target;
  const d = t.data;
  if (S.tiled) [x, y] = wrapXY(x, y, t.w, t.h);
  let same;
  if (t.layer && t.layer.type === 'rgba') {
    same = (i, s) => {
      const a = i * 4, b = s * 4;
      if (d[a + 3] === 0 && d[b + 3] === 0) return true;
      return d[a] === d[b] && d[a + 1] === d[b + 1] && d[a + 2] === d[b + 2] && d[a + 3] === d[b + 3];
    };
  } else {
    // Part maps only matter where the master is opaque, so the fill never leaks into the background.
    const m = t.layer && t.layer.type === 'index' ? S.layers.master : null;
    const solid = m && m.w === t.w && m.h === t.h ? m.data : null;
    same = solid
      ? (i, s) => d[i] === d[s] && (solid[i * 4 + 3] > 0) === (solid[s * 4 + 3] > 0)
      : (i, s) => d[i] === d[s];
  }
  // Tiled view: the fill follows the region across the seams, like every other tool.
  const regions = [floodRegion(t.w, t.h, x, y, same, S.tiled)];
  if (S.mirror && t.w - 1 - x !== x) regions.push(floodRegion(t.w, t.h, t.w - 1 - x, y, same, S.tiled));
  for (const region of regions) {
    for (let k = 0; k < region.length; k++) {
      const i = region[k];
      t.put(i, i % t.w, (i / t.w) | 0);
    }
  }
}

function pickAt(x, y) {
  const L = viewLayer();   // on a layered asset the eyedropper picks what is on screen, not one layer
  if (L && S.tiled) [x, y] = wrapXY(x, y, L.w, L.h);
  if (!L || x < 0 || y < 0 || x >= L.w || y >= L.h) return;
  const i = y * L.w + x;
  if (L.type === 'index') {
    if (L.data[i]) {
      S.partId = L.data[i];
      renderContext();
    }
    return;
  }
  if (L.kind === 'pins') return;
  if (L.data[i * 4 + 3] === 0) {
    setInk('primary', null);
    return;
  }
  const rgb = [L.data[i * 4], L.data[i * 4 + 1], L.data[i * 4 + 2]];
  const known = [...document.querySelectorAll('#swatches .swatch, #swatches-extra .swatch')]
    .some((el) => el.dataset.ink === rgb.join(','));
  if (known) {
    setInk('primary', rgb);
  } else {
    const cols = swatchColors();
    const n = nearestColor(cols, rgb[0], rgb[1], rgb[2]);
    setInk('primary', n >= 0 ? cols[n] : rgb);
  }
}

function beginStroke(ev) {
  if (!S.name) return;
  const [x, y] = eventToPixel(ev, true);
  const erase = ev.button === 2;
  let tool = S.tool;
  if (ev.altKey && tool !== 'mask' && tool !== 'pin') tool = 'eyedropper';
  // The eyedropper and the marquee read the real pixels: a palette preview over this layer steps aside first.
  if (tool === 'eyedropper') {
    if (S.swapSpec && swapPreviewLayer(cur())) clearSwapPreview('Palette preview off — picking from the real pixels');
    S.stroke = { tool, pick: true };
    pickAt(x, y);
    return;
  }
  if (tool === 'select') {
    if (hiddenLayerBlocks(cur())) return;
    if (S.swapSpec && swapPreviewLayer(cur())) clearSwapPreview('Palette preview off — selecting the real pixels');
    clearPeek();
    beginSelect(x, y, ev.pointerType === 'touch');
    redraw();
    return;
  }
  const target = strokeTarget(tool, erase);
  if (!target) {
    if (tool === 'pin') toast('Loading pins…');
    else if (tool === 'shade' && cur()) toast('The shade brush works on color layers', 'warn');
    return;
  }
  if (target.layer && target.layer.conflict) {
    toast('Resolve the conflict banner first', 'warn');
    return;
  }
  if (hiddenLayerBlocks(target.layer)) return;
  // Painting happens on the real pixels: a palette preview over this layer steps aside first.
  if (S.swapSpec && swapPreviewLayer(target.layer)) clearSwapPreview('Palette preview off — painting the real pixels');
  const st = {
    tool, target, erase,
    size: tool === 'rect' || tool === 'fill' ? 1 : S.size,
    x0: x, y0: y, lx: x, ly: y,
    snapshot: target.data.slice(),
  };
  if (S.perfect && st.size === 1 && (tool === 'pencil' || tool === 'eraser')) {
    st.pp = [];              // the last two path pixels
    st.ppHits = new Map();   // how many times this stroke has landed on each pixel
  }
  S.stroke = st;
  clearPeek();
  if (tool === 'fill') floodFill(st, x, y);
  else if (tool === 'rect') plot(st, x, y);
  else if (st.pp) strokePoint(st, x, y);
  else stamp(st, x, y);
  target.bump();
  redraw();
}

function moveStroke(ev) {
  const st = S.stroke;
  if (!st) return;
  const [x, y] = eventToPixel(ev, true);
  if (st.pick) {
    pickAt(x, y);
    return;
  }
  if (x === st.lx && y === st.ly) return;
  if (st.select) {
    moveSelect(st, x, y);
    st.lx = x;
    st.ly = y;
    return;
  }
  const t = st.target;
  if (st.tool === 'line') {
    t.data.set(st.snapshot);
    bresenham(st.x0, st.y0, x, y, (px, py) => stamp(st, px, py));
  } else if (st.tool === 'rect') {
    t.data.set(st.snapshot);
    rectPixels(st.x0, st.y0, x, y, S.rectFill, (px, py) => plot(st, px, py));
  } else if (st.tool !== 'fill') {
    bresenham(st.lx, st.ly, x, y, st.pp ? (px, py) => strokePoint(st, px, py) : (px, py) => stamp(st, px, py));
  }
  st.lx = x;
  st.ly = y;
  t.bump();
  redraw();
}

function endStroke(cancel) {
  const st = S.stroke;
  S.stroke = null;
  try {
    if (!st || st.pick) return;
    if (st.select) {
      endSelect(st, cancel);
      return;
    }
    const t = st.target;
    if (cancel) {
      t.data.set(st.snapshot);
      t.bump();
      redraw();
      return;
    }
    if (buffersEqual(t.data, st.snapshot)) return;
    if (st.tool === 'mask') {
      renderAiState();
    } else if (t.layer && S.layers[t.layer.kind] !== t.layer) {
      // The buffer was replaced under the brush (an undo, a reload, its layer deleted): the stroke
      // went onto pixels that are no longer shown, so it is dropped rather than saved over the disk.
    } else if (t.layer) {
      queueSave(t.layer);
      if (t.layer.kind === 'pins') renderContext();
      else if (t.layer.type === 'rgba') renderPalette();
    }
    redraw();
  } finally {
    // Every exit (no-op, cancelled, eyedropper) replays disk changes deferred during the stroke.
    replayDisk();
  }
}

/** A stroke or an uncommitted marquee edit owns the layer buffer: disk refreshes wait for it. */
const editBusy = () => !!S.stroke || !!(S.sel && S.sel.baseSnap);

function replayDisk() {
  if (!S.pendingDisk || editBusy()) return;
  S.pendingDisk = false;
  scheduleDiskRefresh({});
}

// ---------------------------------------------------------------------------
// Marquee select, transform & clipboard
// ---------------------------------------------------------------------------

const layerBpp = (L) => (L.type === 'index' ? 1 : 4);
/** A clipboard block only pastes onto the kind of layer it was copied from. */
const layerClass = (L) => (L.type === 'index' ? 'parts' : (L.kind === 'pins' ? 'pins' : 'color'));
const CLIP_NAMES = { color: 'color pixels', parts: 'part IDs', pins: 'pins' };
const selRect = (s) => ({ x: s.x, y: s.y, w: s.w, h: s.h });
const clampInt = (v, lo, hi) => Math.max(lo, Math.min(hi, v));

function newSel(layer, x, y, w, hh) {
  return { x, y, w, h: hh, float: null, origRect: null, baseSnap: null, under: null, layer };
}

function selNoteText() {
  const s = S.sel;
  return s ? `${s.w}×${s.h} at ${s.x},${s.y}${s.float ? ' · floating' : ''}` : 'none';
}

function syncSelNote() {
  const el = $('ctx-sel-size');
  if (el) el.textContent = selNoteText();
}

/** Lift the selected pixels into a floating block (once). The layer keeps showing them in place. */
function selLift() {
  const s = S.sel;
  if (!s || s.float) return;
  const L = s.layer, bpp = layerBpp(L);
  s.baseSnap = s.baseSnap || L.data.slice();
  s.origRect = selRect(s);
  s.float = extractRect(L.data, L.w, L.h, s.origRect, bpp);
  s.under = L.data.slice();
  clearRect(s.under, L.w, L.h, s.origRect, bpp);
}

/** Repaint the layer as "what lies underneath + the floating block where it currently sits". */
function selCompose() {
  const s = S.sel;
  if (!s || !s.float) return;
  const L = s.layer;
  L.data.set(s.under);
  pasteRect(L.data, L.w, L.h, s.float, selRect(s), layerBpp(L), true);
  L.rev++;
  redraw();
}

/** Send a marquee's pending pixels down the normal save path: one undo step, pins updated on master. */
function selFlush(s) {
  const L = s.layer;
  const changed = !!s.baseSnap && S.layers[L.kind] === L && !buffersEqual(L.data, s.baseSnap);
  s.baseSnap = null;
  s.under = null;
  s.float = null;
  s.origRect = null;
  if (!changed) return;
  queueSave(L);
  if (L.type === 'rgba' && L.kind !== 'pins') renderPalette();
}

/** Close the marquee: commit its pending edit, or (cancel) put the layer back exactly as it was. */
function selEnd(commit) {
  const s = S.sel;
  if (!s) return;
  S.sel = null;
  if (S.stroke && S.stroke.select) S.stroke = null;
  if (commit) {
    selFlush(s);
  } else if (s.baseSnap) {
    s.layer.data.set(s.baseSnap);
    s.layer.rev++;
  }
  renderContext();
  redraw();
  replayDisk();
}

function selCopy() {
  const s = S.sel;
  if (!s) return false;
  const L = s.layer, bpp = layerBpp(L);
  const data = s.float ? s.float.slice() : extractRect(L.data, L.w, L.h, selRect(s), bpp);
  const hadClip = !!S.clip;
  S.clip = { w: s.w, h: s.h, bpp, cls: layerClass(L), data };
  if (!hadClip) renderContext();   // Paste just became available
  toast(`Copied ${s.w}×${s.h}`);
  return true;
}

function selDelete() {
  const s = S.sel;
  if (!s) return;
  const L = s.layer;
  if (s.float) {
    // A floating block is simply dropped; one lifted from this layer leaves its cleared origin behind.
    L.data.set(s.under);
    L.rev++;
    selEnd(true);
    return;
  }
  s.baseSnap = L.data.slice();
  clearRect(L.data, L.w, L.h, selRect(s), layerBpp(L));
  L.rev++;
  selFlush(s);
  renderContext();
  redraw();
}

function selCut() {
  if (selCopy()) selDelete();
}

function selFlip(axis) {
  const s = S.sel;
  if (!s) return;
  selLift();
  s.float = (axis === 'h' ? flipRectH : flipRectV)(s.float, s.w, s.h, layerBpp(s.layer));
  selCompose();
  syncSelNote();
}

/** Move the floating block; it may hang off the canvas but always keeps one pixel in reach. */
function selMoveTo(x, y) {
  const s = S.sel;
  if (!s) return;
  const L = s.layer;
  const nx = clampInt(x, 1 - s.w, L.w - 1), ny = clampInt(y, 1 - s.h, L.h - 1);
  if (nx === s.x && ny === s.y) return;
  selLift();
  s.x = nx;
  s.y = ny;
  selCompose();
  syncSelNote();
}

function selPaste() {
  const c = S.clip;
  if (!c || !S.name || !cur() || (S.stroke && !S.stroke.select)) return;
  if (layerClass(cur()) !== c.cls) {
    toast(`The clipboard holds ${CLIP_NAMES[c.cls]} — switch to a matching layer to paste`, 'warn');
    return;
  }
  if (cur().conflict) {
    toast('Resolve the conflict banner first', 'warn');
    return;
  }
  const prev = S.sel ? { x: S.sel.x, y: S.sel.y } : null;
  selEnd(true);
  if (S.tool !== 'select') setTool('select');
  clearPeek();
  const L = cur();
  // Land on the previous selection, else under the pointer, else in the middle of the canvas.
  let x = Math.floor((L.w - c.w) / 2), y = Math.floor((L.h - c.h) / 2);
  if (prev) {
    ({ x, y } = prev);
  } else if (S.hover) {
    const [hx, hy] = S.tiled ? wrapXY(S.hover[0], S.hover[1], L.w, L.h) : S.hover;
    if (hx >= 0 && hy >= 0 && hx < L.w && hy < L.h) {
      x = hx - Math.floor(c.w / 2);
      y = hy - Math.floor(c.h / 2);
    }
  }
  const s = newSel(L, clampInt(x, Math.min(0, L.w - c.w), Math.max(0, L.w - c.w)),
    clampInt(y, Math.min(0, L.h - c.h), Math.max(0, L.h - c.h)), c.w, c.h);
  s.baseSnap = L.data.slice();
  s.under = s.baseSnap;   // nothing is cut out of the layer: the block floats above it
  s.float = c.data.slice();
  S.sel = s;
  selCompose();
  renderContext();
}

/** A touch this fresh may still turn out to be the first finger of a two-finger gesture. */
const TAP_GRACE_MS = 300;

function beginSelect(x, y, touch = false) {
  const L = cur();
  if (!L) return;
  if (L.conflict) {
    toast('Resolve the conflict banner first', 'warn');
    return;
  }
  // Tiled view: a press on a neighbour copy selects on the real tile, and the drag stays relative
  // to that copy (x0 / y0 / lx / ly keep the raw position the stroke bookkeeping compares).
  const tx = S.tiled ? Math.floor(x / L.w) * L.w : 0, ty = S.tiled ? Math.floor(y / L.h) * L.h : 0;
  const px = x - tx, py = y - ty;
  const s = S.sel;
  const inside = (qx, qy) => qx >= s.x && qy >= s.y && qx < s.x + s.w && qy < s.y + s.h;
  if (s && (inside(x, y) || inside(px, py))) {
    // Inside the marquee: drag to lift and move it.
    S.stroke = { tool: 'select', select: 'move', x0: x, y0: y, lx: x, ly: y, sx: s.x, sy: s.y };
    return;
  }
  // Outside: an existing selection is committed once this press drags a new box or lifts as a plain
  // click — not on the press itself, which a second finger may still turn into a pinch.
  S.stroke = {
    tool: 'select', select: 'new', layer: L, x0: x, y0: y, lx: x, ly: y, tx, ty,
    ax: clampInt(px, 0, L.w - 1), ay: clampInt(py, 0, L.h - 1),
    pendingCommit: !!s, touch, t0: performance.now(),
  };
}

function moveSelect(st, x, y) {
  if (st.select === 'move') {
    selMoveTo(st.sx + (x - st.x0), st.sy + (y - st.y0));
    return;
  }
  if (st.pendingCommit) {
    // A finger that jitters before its partner lands is not a drag yet: wait out the tap grace.
    if (st.touch && performance.now() - st.t0 < TAP_GRACE_MS) return;
    st.pendingCommit = false;
    selEnd(true);    // commits the previous selection (and closes the marquee stroke)...
    S.stroke = st;   // ...which this drag carries on as a new box
  }
  const L = st.layer;
  const bx = clampInt(x - st.tx, 0, L.w - 1), by = clampInt(y - st.ty, 0, L.h - 1);
  const had = !!S.sel;
  S.sel = newSel(L, Math.min(st.ax, bx), Math.min(st.ay, by), Math.abs(bx - st.ax) + 1, Math.abs(by - st.ay) + 1);
  if (had) syncSelNote();
  else renderContext();
  redraw();
}

function endSelect(st, cancel) {
  if (cancel) {
    // A cancelled press that never dragged (the first finger of a pinch) leaves the selection untouched.
    if (st.select === 'move') selMoveTo(st.sx, st.sy);
    else if (!st.pendingCommit) S.sel = null;
  } else if (st.pendingCommit) {
    selEnd(true);   // a plain click outside commits
    return;
  }
  renderContext();
  redraw();
}

/** Tiled view: shift the whole layer with wrap-around (Offset ½ brings the seams to the middle). */
function wrapShift(dx, dy) {
  return track(shiftStep(dx, dy));
}

async function shiftStep(dx, dy) {
  selEnd(true);
  const L = cur();
  if (!L || S.stroke) return;
  if (L.conflict) {
    toast('Resolve the conflict banner first', 'warn');
    return;
  }
  if (!isArtKind(L.kind)) {
    // Draft, parts, pins and frames shift on their own, through the normal save path.
    L.data.set(shiftWrap(L.data, L.w, L.h, dx, dy, layerBpp(L)));
    L.rev++;
    queueSave(L);
    if (L.kind === 'pins') renderContext();
    redraw();
    return;
  }

  // On the artwork a shift is a transform, not a hand edit. Pending edits land first (and keep their
  // auto-pins); then ONE request moves the master, every layer, the pins and the parts map together
  // as a single journal entry, so one undo puts all of them back.
  const name = S.name, epoch = S.epoch;
  await flushSaves();
  if (epoch !== S.epoch || S.stroke) return;
  const bufs = Object.values(S.layers);
  if (bufs.some((l) => l.conflict)) {
    toast('Resolve the conflict banner first', 'warn');
    return;
  }
  if (bufs.some((l) => l.dirty || l.saving || l.queued)) {
    toast('Still saving — try the shift again', 'warn');
    return;
  }
  let res;
  try {
    S.lastOwnWrite = performance.now();
    res = await postWrapShift(name, dx, dy, (S.detail && S.detail.master_sha256) || undefined);
    S.lastOwnWrite = performance.now();
  } catch (err) {
    if (err.status !== 409 || epoch !== S.epoch) throw err;
    await reloadEverything();
    toast('The asset changed on disk — reloaded it, try the shift again', 'warn', 4200);
    return;
  }
  if (epoch !== S.epoch || (res && res.noop)) return;
  await reloadEverything();
}

function updateHud(ev) {
  const L = viewLayer();
  const hud = $('hud');
  if (!L || !ev) {
    hud.textContent = '';
    return;
  }
  const [x, y] = eventToPixel(ev);
  const selTxt = S.sel ? `  sel ${S.sel.w}×${S.sel.h}` : '';
  if (x < 0 || y < 0 || x >= L.w || y >= L.h) {
    hud.textContent = `${L.w}×${L.h}${selTxt}`;
    return;
  }
  const i = y * L.w + x;
  let what;
  if (L.type === 'index') {
    const p = partsList().find((q) => q.id === L.data[i]);
    what = L.data[i] ? `part ${L.data[i]}${p ? ` ${p.name}` : ''}` : 'unassigned';
  } else if (L.kind === 'pins') {
    what = L.data[i * 4 + 3] >= 128 ? 'pinned' : 'free';
  } else {
    what = L.data[i * 4 + 3] ? rgbToHex(L.data[i * 4], L.data[i * 4 + 1], L.data[i * 4 + 2]) : 'transparent';
  }
  hud.textContent = `${String(x).padStart(3)},${String(y).padEnd(3)} ${what}${selTxt}`;
}

function bindCanvas() {
  canvas.addEventListener('contextmenu', (ev) => ev.preventDefault());

  // iOS Safari: keep its own page-zoom gesture off the canvas.
  canvas.addEventListener('gesturestart', (ev) => ev.preventDefault());

  const touches = new Map();   // touch pointerId -> [x, y] in canvas device pixels
  let active = null;           // pointerId that owns the current stroke or pan
  let gesture = null;          // two-finger pan + pinch
  let touchLock = false;       // fingers left over from a gesture must lift before drawing resumes
  let strokeAt = 0;
  let inkBefore = null;

  const capture = (id) => { try { canvas.setPointerCapture(id); } catch { /* pointer already gone */ } };
  const release = (id) => {
    try {
      if (canvas.hasPointerCapture(id)) canvas.releasePointerCapture(id);
    } catch { /* pointer already gone */ }
  };
  const clearHover = () => {
    S.hover = null;
    updateHud(null);
  };

  /**
   * Compare wipe: when the pointer is close enough to grab the divider (14 CSS px, a little more
   * for a fingertip), its offset from the divider in canvas pixels; otherwise null.
   */
  const wipeGrab = (ev) => {
    const L = cur();
    if (!L || !S.peekPin || !S.peek || S.peekHold || S.spaceDown) return null;
    const r = canvas.getBoundingClientRect();
    if (!r.width) return null;
    const perCss = canvas.width / r.width;
    const [cx, cy] = eventToCanvas(ev);
    const sc = pxScale();
    const wipeX = S.view.ox + Math.round(Math.round((L.w * S.wipe) / 100) * sc);
    const reach = (ev.pointerType === 'touch' ? 20 : 14) * perCss;
    if (Math.abs(cx - wipeX) > reach) return null;
    if (cy < S.view.oy || cy > S.view.oy + Math.round(L.h * sc)) return null;
    return cx - wipeX;
  };

  /** Start dragging the divider instead of a stroke: nothing is painted and the peek stays pinned. */
  const beginWipe = (ev) => {
    const grab = wipeGrab(ev);
    if (grab === null) return false;
    S.wipeDrag = { pointerId: ev.pointerId, grab };
    canvas.classList.add('wiping');
    S.hover = null;
    redraw();
    return true;
  };

  const moveWipe = (ev) => {
    const L = cur();
    if (!L) return;
    const [cx] = eventToCanvas(ev);
    setWipe(((cx - S.wipeDrag.grab - S.view.ox) / Math.round(L.w * pxScale())) * 100);
  };

  const endWipe = () => {
    S.wipeDrag = null;
    canvas.classList.remove('wiping');
  };

  /** A second finger landed: drop the first finger's stroke so it leaves no stray mark. */
  const yieldToGesture = (ev) => {
    endWipe();
    const st = S.stroke;
    if (st) {
      const quick = ev.timeStamp - strokeAt < TAP_GRACE_MS;
      const unmoved = !st.pick && st.lx === st.x0 && st.ly === st.y0;
      // A fresh or motionless touch was the start of the gesture, not a mark: undo it.
      // A stroke that was already under way is kept as drawn.
      const discard = quick || unmoved;
      endStroke(discard);
      if (st.pick && discard && inkBefore) {
        if (S.primary !== inkBefore.primary) setInk('primary', inkBefore.primary);
        if (S.partId !== inkBefore.partId) {
          S.partId = inkBefore.partId;
          renderContext();
        }
      }
    }
    if (active !== null) release(active);
    active = null;
    S.pan = null;
    clearHover();
  };

  const gesturePoints = () => {
    const pa = touches.get(gesture.a), pb = touches.get(gesture.b);
    if (!pa || !pb) return null;
    return { mx: (pa[0] + pb[0]) / 2, my: (pa[1] + pb[1]) / 2, dist: Math.max(1, Math.hypot(pa[0] - pb[0], pa[1] - pb[1])) };
  };

  const beginGesture = () => {
    const [a, b] = [...touches.keys()];
    gesture = { a, b };
    const g = gesturePoints();
    const sc = pxScale();
    // Remember the sprite point under the fingers; it stays glued to their midpoint.
    Object.assign(gesture, { dist: g.dist, zoom: S.view.zoom, sx: (g.mx - S.view.ox) / sc, sy: (g.my - S.view.oy) / sc });
  };

  const moveGesture = () => {
    const g = gesturePoints();
    if (!g) return;
    const want = gesture.zoom * (g.dist / gesture.dist);
    // A canvas larger than the stage may be pinched back out to its fitted (below 1x) zoom.
    const L = cur();
    const floor = L ? Math.min(ZOOM_MIN, fitZoom(L)) : ZOOM_MIN;
    const snapped = want < (ZOOM_MIN + floor) / 2 ? floor : Math.max(ZOOM_MIN, Math.min(ZOOM_MAX, Math.round(want)));
    // Snap to whole zoom levels, with a little hysteresis so a level boundary doesn't flicker.
    const zoomed = snapped !== S.view.zoom
      && Math.abs(want - S.view.zoom) > Math.min(0.62, Math.abs(snapped - S.view.zoom) * 0.62);
    if (zoomed) S.view.zoom = snapped;
    const sc = pxScale();
    S.view.ox = Math.round(g.mx - gesture.sx * sc);
    S.view.oy = Math.round(g.my - gesture.sy * sc);
    S.view.auto = false;
    if (zoomed) syncUI();
    redraw();
  };

  canvas.addEventListener('pointerdown', (ev) => {
    canvas.focus({ preventScroll: true });
    if (ev.pointerType === 'touch') {
      ev.preventDefault();
      touches.set(ev.pointerId, eventToCanvas(ev));
      capture(ev.pointerId);
      if (touchLock || gesture) return;   // extra fingers ride along
      if (touches.size === 1 && active === null) {
        // One finger draws with the current tool.
        active = ev.pointerId;
        if (beginWipe(ev)) return;
        strokeAt = ev.timeStamp;
        inkBefore = { primary: S.primary, partId: S.partId };
        S.hover = eventToPixel(ev, true);
        beginStroke(ev);
        updateHud(ev);
        redraw();
      } else if (touches.size === 2) {
        // Two fingers pan and pinch-zoom.
        yieldToGesture(ev);
        beginGesture();
        redraw();
      }
      return;
    }
    if (gesture) return;
    if (active !== null && active !== ev.pointerId) {
      // Another pointer takes over: keep what the previous one drew.
      if (S.stroke) endStroke(false);
      S.pan = null;
      canvas.classList.remove('panning');
      endWipe();
      release(active);
      active = null;
    }
    if (ev.button === 1 || (ev.button === 0 && S.spaceDown)) {
      ev.preventDefault();
      const [cx, cy] = eventToCanvas(ev);
      S.pan = { cx, cy, ox: S.view.ox, oy: S.view.oy };
      active = ev.pointerId;
      capture(ev.pointerId);
      canvas.classList.add('panning');
      return;
    }
    if (ev.button !== 0 && ev.button !== 2) return;
    ev.preventDefault();
    active = ev.pointerId;
    capture(ev.pointerId);
    if (ev.button === 0 && beginWipe(ev)) return;
    beginStroke(ev);
  });

  canvas.addEventListener('pointermove', (ev) => {
    if (ev.pointerType === 'touch') {
      if (!touches.has(ev.pointerId)) return;
      touches.set(ev.pointerId, eventToCanvas(ev));
      if (gesture) {
        if (ev.pointerId === gesture.a || ev.pointerId === gesture.b) moveGesture();
        return;
      }
      if (ev.pointerId !== active) return;
    } else if (gesture || (active !== null && ev.pointerId !== active)) {
      return;
    }
    if (S.pan) {
      const [cx, cy] = eventToCanvas(ev);
      S.view.ox = Math.round(S.pan.ox + cx - S.pan.cx);
      S.view.oy = Math.round(S.pan.oy + cy - S.pan.cy);
      S.view.auto = false;
      redraw();
      return;
    }
    if (S.wipeDrag) {
      if (S.wipeDrag.pointerId === ev.pointerId) moveWipe(ev);
      return;
    }
    // The divider of a pinned candidate invites a drag.
    canvas.classList.toggle('wipe-ready', !S.stroke && ev.pointerType !== 'touch' && wipeGrab(ev) !== null);
    S.hover = eventToPixel(ev, true);
    if (S.stroke) {
      const batch = ev.getCoalescedEvents ? ev.getCoalescedEvents() : [];
      if (batch.length > 1) batch.forEach(moveStroke);
      else moveStroke(ev);
    }
    updateHud(ev);
    redraw();
  });

  const finish = (ev) => {
    const id = ev.pointerId;
    if (touches.delete(id)) {
      if (gesture && (id === gesture.a || id === gesture.b)) {
        gesture = null;
        touchLock = true;   // the remaining finger must not start painting
      }
      if (!touches.size) touchLock = false;
    }
    if (id === active) {
      active = null;
      endWipe();
      if (S.pan) {
        S.pan = null;
        canvas.classList.remove('panning');
      }
      if (S.stroke) {
        if (ev.type === 'pointerup') moveStroke(ev);
        endStroke(ev.type === 'pointercancel');
      }
      if (ev.pointerType === 'touch') {
        // A finger has no hover: don't leave the brush cursor behind.
        clearHover();
        redraw();
      }
    }
    release(id);
  };
  canvas.addEventListener('pointerup', finish);
  canvas.addEventListener('pointercancel', finish);
  canvas.addEventListener('pointerleave', () => {
    canvas.classList.remove('wipe-ready');
    if (S.stroke || S.pan || gesture) return;
    S.hover = null;
    updateHud(null);
    redraw();
  });

  let wheelAcc = 0;
  canvas.addEventListener('wheel', (ev) => {
    ev.preventDefault();
    const delta = ev.deltaMode === 1 ? ev.deltaY * 33 : ev.deltaY;
    wheelAcc += delta;
    if (Math.abs(wheelAcc) < 50) return;
    const dir = wheelAcc < 0 ? 1 : -1;
    wheelAcc = 0;
    const [cx, cy] = eventToCanvas(ev);
    stepZoom(dir, cx, cy);
  }, { passive: false });

  const observer = new ResizeObserver((entries) => {
    const entry = entries[entries.length - 1];
    let w, hh;
    if (entry.devicePixelContentBoxSize && entry.devicePixelContentBoxSize[0]) {
      w = entry.devicePixelContentBoxSize[0].inlineSize;
      hh = entry.devicePixelContentBoxSize[0].blockSize;
    } else {
      w = Math.round(entry.contentRect.width * nativeDpr());
      hh = Math.round(entry.contentRect.height * nativeDpr());
    }
    if (w > 0 && hh > 0) resizeCanvas(w, hh);
  });
  try {
    observer.observe(canvas, { box: 'device-pixel-content-box' });
  } catch {
    observer.observe(canvas);
  }
}

// ---------------------------------------------------------------------------
// Lint
// ---------------------------------------------------------------------------

const wantsQuality = () => $('opt-quality').checked;
/** Lint options a save response does not cover: those reports come from an explicit lint request. */
const lintIsCustom = () => $('opt-interior-black').checked || wantsQuality();

/**
 * Show a lint report. `quality` (the advisory craft report) is replaced when given, kept across
 * plain contract reports while Quality checks is on, and dropped as soon as it is switched off.
 */
function setLint(report, quality) {
  S.lint = report && typeof report === 'object' ? report : null;
  if (quality !== undefined) S.quality = quality && typeof quality === 'object' ? quality : null;
  if (!wantsQuality()) S.quality = null;
  S.focusIssue = null;
  renderLint();
  redraw();
}

let lintTimer = 0;
function requestLint() {
  clearTimeout(lintTimer);
  if (!S.name) return;
  lintTimer = setTimeout(async () => {
    const name = S.name, epoch = S.epoch;
    try {
      const quality = wantsQuality();
      const res = await postLint(name, { quality, check_interior_black: $('opt-interior-black').checked });
      if (epoch === S.epoch) setLint((res && res.lint) || res, quality ? ((res && res.quality) || null) : null);
    } catch {
      // Lint is advisory; the next edit retries.
    }
  }, 180);
}

function setMeter(valId, fillId, value, threshold) {
  const has = typeof value === 'number' && Number.isFinite(value);
  $(valId).textContent = has ? value.toFixed(2) : '—';
  const fill = $(fillId);
  fill.style.width = has ? `${Math.max(0, Math.min(1, value)) * 100}%` : '0';
  fill.classList.toggle('low', has && threshold !== undefined && value < threshold);
}

function renderLint() {
  const r = S.lint;
  const badge = $('lint-badge');
  const list = clear($('lint-list'));
  if (!r) {
    badge.dataset.state = 'none';
    badge.textContent = '—';
    $('lint-colors').textContent = '';
    setMeter('iou-val', 'iou-fill');
    setMeter('miou-val', 'miou-fill');
    return;
  }
  const errors = r.errors || [], warnings = r.warnings || [];
  const pass = 'pass' in r ? !!r.pass : errors.length === 0;
  badge.dataset.state = pass ? 'pass' : 'fail';
  badge.textContent = pass ? 'PASS' : 'FAIL';
  const m = r.metrics || {};
  const bits = [];
  if (typeof m.colors === 'number') bits.push(`${m.colors} colors`);
  if (typeof m.opaque_pixels === 'number') bits.push(`${m.opaque_pixels} px`);
  $('lint-colors').textContent = bits.join(' · ');
  setMeter('iou-val', 'iou-fill', m.draft_iou, 0.6);
  setMeter('miou-val', 'miou-fill', m.draft_iou_mirrored);
  $('miou-fill').classList.toggle('low', typeof m.draft_iou === 'number' && typeof m.draft_iou_mirrored === 'number' && m.draft_iou_mirrored > m.draft_iou + 0.08);

  const item = (issue, kind) => {
    const text = typeof issue === 'string' ? { rule: kind === 'err' ? 'error' : 'warning', msg: issue } : issue;
    const n = Array.isArray(text.pixels) ? text.pixels.length : 0;
    const el = h('button', {
      class: `lint-item${kind === 'err' ? '' : ' warn'}${kind === 'quality' ? ' quality' : ''}`,
      dataset: { kind, rule: text.rule || '', ...(n ? { tip: 'Click to isolate these pixels on the canvas' } : {}) },
      onclick: () => {
        S.focusIssue = S.focusIssue === issue || !n ? null : issue;
        if (S.focusIssue) {
          S.lintOverlay = true;
          if (S.mode !== 'master') setMode('master');
        }
        for (const other of list.querySelectorAll('.lint-item')) pressed(other, false);
        pressed(el, S.focusIssue === issue);
        syncUI();
        redraw();
      },
    },
      h('span', { class: 'rule' }, `${text.rule || 'issue'}${n ? ` · ${n} px` : ''}`),
      h('span', { class: 'msg' }, text.msg || text.message || ''),
    );
    return el;
  };
  errors.forEach((e) => list.append(item(e, 'err')));
  warnings.forEach((e) => list.append(item(e, 'warn')));
  if (!errors.length && !warnings.length) list.append(h('div', { class: 'lint-ok' }, 'No lint issues — engine-ready.'));

  // Advisory quality checks: same click-to-focus overlay, never part of PASS / FAIL.
  const q = S.quality;
  if (!q) return;
  const issues = Array.isArray(q.issues) ? q.issues : [];
  list.append(h('div', { class: 'sub lint-sub', id: 'quality-head' },
    h('span', null, 'Quality'),
    h('span', { class: 'dim mono', id: 'quality-score' }, typeof q.score === 'number' ? `score ${q.score.toFixed(1)} / 10` : '')));
  issues.forEach((e) => list.append(item(e, 'quality')));
  if (!issues.length) list.append(h('div', { class: 'lint-ok', id: 'quality-ok' }, 'No quality issues.'));
}

async function autoFix() {
  if (!S.name) return;
  await flushSaves();
  const name = S.name, quality = wantsQuality();
  const res = await withFlatten((on_layers) => lintFix(name, {
    on_layers, quality, check_interior_black: $('opt-interior-black').checked,
  }));
  if (res === null) return;   // declined to flatten: nothing was touched
  await reloadEverything();
  const report = (res && res.lint) || res;
  if (report && (report.errors || 'pass' in report)) setLint(report, quality ? ((res && res.quality) || null) : undefined);
  toast('Auto-fix applied');
}

async function addOutline() {
  if (!S.name) return;
  await flushSaves();
  const name = S.name;
  const res = await withFlatten((on_layers) => postOutline(name, { on_layers }));
  if (res === null) return;
  await reloadEverything();
  if (res && res.lint) setLint(res.lint);
  toast('1px black outline added');
}

// ---------------------------------------------------------------------------
// AI: doctor, jobs, candidates
// ---------------------------------------------------------------------------

function presetOk(v) {
  if (typeof v === 'boolean') return v;
  if (!v || typeof v !== 'object') return false;
  for (const k of ['ok', 'ready', 'available']) if (k in v) return !!v[k];
  for (const k of ['missing', 'missing_models']) if (Array.isArray(v[k])) return v[k].length === 0;
  return false;
}

async function checkDoctor() {
  const pill = $('doctor-pill');
  if (!S.doctor) {
    pill.dataset.state = 'unknown';
    pill.textContent = 'Checking ComfyUI…';
  }
  try {
    S.doctor = await api('/api/doctor?preset=all');
  } catch {
    S.doctor = { reachable: false, failed: true };
  }
  renderDoctor();
  renderAiState();
}

function renderDoctor() {
  const d = S.doctor;
  const pill = $('doctor-pill');
  const detail = clear($('doctor-detail'));
  if (!d) return;
  if (!d.reachable) {
    pill.dataset.state = 'offline';
    pill.textContent = 'Offline — Pixel Editor Ready';
    detail.append(h('span', { class: 'hintline' },
      `ComfyUI isn't reachable${S.info.comfy_url ? ` at ${S.info.comfy_url}` : ''}. Painting, lint, rigging and export all work without it.`));
    return;
  }
  const presets = Object.entries(d.presets || {});
  const ok = presets.filter(([, v]) => presetOk(v)).length;
  if (!presets.length || ok === presets.length) {
    pill.dataset.state = 'ready';
    pill.textContent = 'ComfyUI Ready';
  } else {
    pill.dataset.state = 'partial';
    pill.textContent = ok ? `ComfyUI Ready — ${ok}/${presets.length} presets` : 'ComfyUI reachable — models missing';
  }
  for (const [name, v] of presets) detail.append(h('span', { class: 'chip', dataset: { ok: String(presetOk(v)) } }, name));
  const missing = d.missing_models || [];
  const names = (Array.isArray(missing) ? missing : Object.keys(missing))
    .map((m) => (typeof m === 'string' ? m : (m && (m.name || m.filename || m.path)) || ''))
    .filter(Boolean);
  if (names.length) detail.append(h('span', { class: 'hintline' }, `Missing: ${names.slice(0, 4).join(', ')}${names.length > 4 ? ` +${names.length - 4} more` : ''}`));
  for (const hint of (Array.isArray(d.hints) ? d.hints : []).slice(0, 3)) {
    detail.append(h('span', { class: 'hintline' }, typeof hint === 'string' ? hint : JSON.stringify(hint)));
  }
}

function setAiMode(mode) {
  const preset = $('ai-preset');
  // Mask repaint cannot use the text-to-image preset: remember that choice and restore it afterwards.
  if (mode === 'inpaint' && S.ai.mode === 'gen') S.ai.genPreset = preset.value === 'style' ? 'style' : null;
  S.ai.mode = mode;
  if (mode === 'inpaint') ensureMask();
  else if (S.ai.genPreset) {
    preset.value = S.ai.genPreset;
    S.ai.genPreset = null;
  }
  renderAiState();
  redraw();
}

const artTypes = () => (Array.isArray(S.info.art_types) && S.info.art_types.length ? S.info.art_types : DEFAULT_ART_TYPES)
  .filter((t) => t && typeof t.id === 'string');

const assetHasDraft = () => !!((S.detail && S.detail.has_draft) || (S.layers.draft && S.layers.draft.exists));

function renderArtTypeOptions() {
  const sel = $('ai-art-type');
  const keep = sel.value;
  clear(sel).append(
    h('option', { value: '' }, 'auto (custom)'),
    ...artTypes().map((t) => h('option', { value: t.id }, t.label || t.id)),
  );
  sel.value = [...sel.options].some((o) => o.value === keep) ? keep : '';
}

/** Apply an art type's recommended defaults to the generate controls; every control stays editable after. */
function applyArtType(id) {
  const t = artTypes().find((x) => x.id === id);
  if (!t) return;   // auto (custom): keep whatever the user has set
  const pick = (sel, value) => {
    if (typeof value === 'string' && [...sel.options].some((o) => o.value === value && !o.disabled)) sel.value = value;
  };
  const preset = $('ai-preset');
  const hasPreset = typeof t.preset === 'string' && [...preset.options].some((o) => o.value === t.preset);
  // While the mask-repaint mode is showing, the preset is applied on the way back to generate.
  if (S.ai.mode === 'gen') pick(preset, t.preset);
  else if (hasPreset) S.ai.genPreset = t.preset;
  pick($('ai-metric'), t.metric);
  pick($('ai-dither'), t.dither || 'none');
  if (typeof t.outline_black === 'boolean') $('ai-outline-black').checked = t.outline_black;
  $('ai-tile-x').checked = !!t.tile_x;
  $('ai-tile-y').checked = !!t.tile_y;
  // Text-to-image types need no draft; draft-guided types want one whenever it exists.
  if ((hasPreset ? t.preset : preset.value) !== 'style') $('ai-use-draft').checked = true;
  else if (!assetHasDraft()) $('ai-use-draft').checked = false;
}

function setArtType(id, resetWhenEmpty = false) {
  const sel = $('ai-art-type');
  sel.value = [...sel.options].some((o) => o.value === id) ? id : '';
  if (sel.value) {
    applyArtType(sel.value);
  } else if (resetWhenEmpty) {
    if (S.ai.mode === 'gen') $('ai-preset').value = 'kleinedit';
    else S.ai.genPreset = 'kleinedit';
    $('ai-metric').value = 'redmean';
    $('ai-dither').value = 'none';
    $('ai-outline-black').checked = true;
    $('ai-tile-x').checked = false;
    $('ai-tile-y').checked = false;
    $('ai-use-draft').checked = true;
  }
  renderAiState();
}

const TERMINAL = new Set(['complete', 'completed', 'done', 'succeeded', 'success', 'error', 'failed', 'cancelled', 'canceled']);
const jobRunning = () => !!S.job && !TERMINAL.has(String(S.job.status || '').toLowerCase());

function masterHasPixels() {
  const m = S.layers.master;
  if (!m || !m.exists || m.type !== 'rgba') return false;
  for (let i = 3; i < m.data.length; i += 4) if (m.data[i] >= 128) return true;
  return false;
}

function renderAiState() {
  const mode = S.ai.mode;
  const n = maskCount();
  S.maskHas = n > 0;
  $('mask-count').textContent = `${n} px`;
  $('btn-clear-mask').disabled = n === 0;
  for (const b of $('opt-ai-mode').children) pressed(b, b.dataset.ai === mode);
  for (const b of $('opt-ai-n').children) pressed(b, Number(b.dataset.n) === S.ai.n);
  // `style` is text-to-image only; it cannot repaint a masked region or use a draft silhouette.
  const presetSel = $('ai-preset');
  for (const o of presetSel.options) if (o.value === 'style') o.disabled = mode === 'inpaint';
  if (mode === 'inpaint' && presetSel.value === 'style') presetSel.value = 'kleinedit';

  // Art type, quantize and tiling options only apply to generation; mask repaint takes none of them.
  for (const id of ['wrap-outline-black', 'wrap-art-type', 'wrap-quantize']) $(id).hidden = mode !== 'gen';
  $('wrap-use-draft').hidden = mode !== 'gen' || presetSel.value === 'style';
  // Only the draft-guided edit preset can lock its look to another asset.
  $('wrap-ref-asset').hidden = mode !== 'gen' || presetSel.value !== 'kleinedit';
  const autoColors = $('ai-colors').value;
  const palText = autoColors ? `an auto ${autoColors}-color palette` : 'the asset palette';

  const hint = $('ai-hint');
  const useDraft = assetHasDraft() && $('ai-use-draft').checked;
  // Without a draft the backend derives the pose from master.png, as long as it has pixels.
  const fromMaster = !useDraft && masterHasPixels();
  const offline = !!S.doctor && !S.doctor.reachable && !S.doctor.failed;
  let block = '';
  hint.classList.remove('warn');
  if (!S.name) block = 'Open an asset first.';
  else if (mode === 'inpaint' && n === 0) block = 'Paint a region with the Mask brush (M) to choose what gets repainted.';
  else if (mode === 'gen' && !useDraft && !fromMaster && presetSel.value !== 'style') block = 'This preset needs a draft — sketch one in the Draft tab or use an archetype.';
  else if (offline) block = 'ComfyUI is offline — start it and Recheck to generate.';

  if (block) {
    hint.textContent = block;
    hint.classList.add('warn');
  } else {
    hint.textContent = mode === 'gen'
      ? (presetSel.value === 'style'
        ? `Generates text-to-image candidates in ${palText}.`
        : `Generates candidates locked to the ${fromMaster ? 'master' : 'draft'} silhouette and ${palText}.`)
      : `Repaints the ${n} masked px; everything else stays untouched.`;
  }
  $('btn-generate').disabled = !!block || jobRunning();
  $('btn-generate').textContent = mode === 'gen' ? 'Generate' : 'Repaint Mask';
  $('btn-cancel-job').disabled = !jobRunning();
}

function parseSeed() {
  const raw = $('ai-seed').value.trim();
  if (!raw) return undefined;
  const n = Number(raw);
  return Number.isInteger(n) && n >= 0 ? n : undefined;
}

async function startJob() {
  if (!S.name) return;
  await flushSaves();
  const mode = S.ai.mode;
  const body = {
    asset: S.name,
    prompt: $('ai-prompt').value.trim(),
    preset: $('ai-preset').value,
    n: S.ai.n,
  };
  const seed = parseSeed();
  if (seed !== undefined) body.seed = seed;
  if (mode === 'gen') {
    body.outline_black = $('ai-outline-black').checked;
    body.use_draft = body.preset === 'style' ? false : $('ai-use-draft').checked;
    body.art_type = $('ai-art-type').value || '';
    body.metric = $('ai-metric').value;
    body.dither = $('ai-dither').value;
    body.tile_x = $('ai-tile-x').checked;
    body.tile_y = $('ai-tile-y').checked;
    const ref = $('ai-ref-asset').value;
    if (ref && ref !== S.name && body.preset === 'kleinedit') body.ref_asset = ref;
    if ($('ai-colors').value) body.colors = Number($('ai-colors').value);
    if ($('ai-bg').value) body.bg = $('ai-bg').value;
  } else {
    const mask = ensureMask();
    const bytes = new Uint8Array(mask.length);
    for (let i = 0; i < mask.length; i++) bytes[i] = mask[i] ? 255 : 0;
    body.mask_b64 = bytesToB64(bytes);
    body.width = S.maskW;
    body.height = S.maskH;
    body.respect_pins = $('ai-respect-pins').checked;
  }
  clearPeek();
  clear($('tray'));
  $('tray-title').hidden = true;
  setJob({ status: 'queued', progress: null, message: 'Queued…' }, true);
  try {
    const job = await api(`/api/jobs/${mode}`, { body });
    setJob({ ...job, id: job.job_id || job.id, asset: S.name, mode }, true);
    pollJob();
  } catch (err) {
    setJob({ status: 'error', message: errText(err) }, true);
  }
}

function jobFraction(o) {
  let p = null;
  if (typeof o.progress === 'number') p = o.progress;
  else if (typeof o.fraction === 'number') p = o.fraction;
  else if (typeof o.percent === 'number') p = o.percent / 100;
  else if (typeof o.value === 'number' && typeof o.max === 'number' && o.max > 0) p = o.value / o.max;
  else if (typeof o.step === 'number' && typeof o.total === 'number' && o.total > 0) p = o.step / o.total;
  if (p !== null && p > 1) p /= 100;
  return p === null ? null : Math.max(0, Math.min(1, p));
}

function setJob(patch, replace) {
  S.job = replace ? { ...patch } : { ...(S.job || {}), ...patch };
  const job = S.job;
  const box = $('job-progress');
  const status = String(job.status || '').toLowerCase();
  const failed = status === 'error' || status === 'failed';
  const done = TERMINAL.has(status);
  box.hidden = false;
  box.dataset.state = failed ? 'error' : '';
  const p = jobFraction(job);
  box.dataset.indeterminate = String(!done && p === null);
  $('job-fill').style.width = done ? '100%' : `${Math.round((p || 0) * 100)}%`;
  const failure = job.failure && typeof job.failure === 'object' ? job.failure.msg : job.failure;
  const msg = job.message || job.stage || failure || status || '';
  $('job-status').textContent = failed
    ? `Failed: ${failure || job.message || 'generation error'}`
    : `${msg}${!done && p !== null ? ` · ${Math.round(p * 100)}%` : ''}`;
  renderAiState();
}

let pollTimer = 0;
function pollJob() {
  clearTimeout(pollTimer);
  if (!jobRunning() || !S.job.id) return;
  pollTimer = setTimeout(async () => {
    const id = S.job && S.job.id;
    if (!id) return;
    try {
      const job = await api(`/api/jobs/${encodeURIComponent(id)}`);
      if (!S.job || S.job.id !== id) return;
      const wasRunning = jobRunning();
      setJob(job);
      if (wasRunning && !jobRunning()) finishJob();
    } catch {
      // Transient: keep polling.
    }
    pollJob();
  }, 1500);
}

async function finishJob() {
  clearTimeout(pollTimer);
  const job = S.job;
  if (!job || !job.id) return;
  const status = String(job.status || '').toLowerCase();
  if (status === 'error' || status === 'failed') return;
  if (status === 'cancelled' || status === 'canceled') {
    setJob({ message: 'Cancelled' });
    return;
  }
  let full = job;
  try {
    full = { ...job, ...(await api(`/api/jobs/${encodeURIComponent(job.id)}`)) };
  } catch {
    // Fall back to whatever the event carried.
  }
  if (!S.job || S.job.id !== job.id) return;
  S.job = full;
  renderTray(full);
  setJob({ message: 'Done — pick a candidate' });
}

function candidateStats(c) {
  const o = c && typeof c === 'object' ? c : {};
  const lint = o.lint && typeof o.lint === 'object' ? o.lint : {};
  const metrics = o.metrics || lint.metrics || {};
  const first = (...vals) => vals.find((v) => v !== undefined && v !== null);
  return {
    iou: first(o.draft_iou, o.iou, metrics.draft_iou),
    pass: first(o.pass, lint.pass),
    score: first(o.score, o.total_score),
  };
}

/** Pixels in a candidate bitmap that differ from the current master (null when the sizes differ). */
function changedPixels(bmp) {
  const m = S.layers.master;
  if (!m || m.type !== 'rgba' || bmp.width !== m.w || bmp.height !== m.h) return null;
  const c = document.createElement('canvas');
  c.width = m.w;
  c.height = m.h;
  const g = c.getContext('2d', { willReadFrequently: true });
  g.drawImage(bmp, 0, 0);
  const a = g.getImageData(0, 0, m.w, m.h).data, b = m.data;
  let n = 0;
  for (let i = 0; i < a.length; i += 4) {
    const sa = a[i + 3] >= 128, sb = b[i + 3] >= 128;
    if (sa !== sb || (sa && (a[i] !== b[i] || a[i + 1] !== b[i + 1] || a[i + 2] !== b[i + 2]))) n++;
  }
  return n;
}

/** Pin a candidate ({bmp, index, card}) for compare, or unpin with null. */
function pinPeek(pin) {
  if (S.peekPin && S.peekPin.card) S.peekPin.card.removeAttribute('aria-current');
  S.peekPin = pin;
  S.peekHold = false;
  S.peek = pin ? pin.bmp : null;
  S.wipeDrag = null;
  if (pin) S.wipe = 100;   // a newly pinned candidate starts fully shown
  else canvas.classList.remove('wipe-ready', 'wiping');
  if (pin) pin.card.setAttribute('aria-current', 'true');
  syncCompare();
  renderContext();
  redraw();
}

function clearPeek() {
  if (S.peek || S.peekPin) pinPeek(null);
}

function syncCompare() {
  $('compare-bar').hidden = !S.peekPin;
  $('cmp-label').textContent = S.peekPin ? `#${S.peekPin.index}` : '';
  $('cmp-wipe').value = String(S.wipe);
  $('cmp-wipe-out').textContent = `${S.wipe}%`;
}

function setWipe(value) {
  S.wipe = Math.max(0, Math.min(100, Math.round(value) || 0));
  syncCompare();
  const ctxWipe = $('ctx-wipe');
  if (ctxWipe) ctxWipe.value = String(S.wipe);
  redraw();
}

function setPeekHold(on) {
  if (S.peekHold === on) return;
  S.peekHold = on;
  redraw();
}

/** Press-and-hold behaviour for a "flash the current master" button (mouse, touch and keyboard). */
function bindHold(btn) {
  btn.addEventListener('pointerdown', () => {
    setPeekHold(true);
    // Released from the window, once: the button itself may be redrawn (context bar) mid-press and
    // would then never see its own pointerup.
    const letGo = () => {
      window.removeEventListener('pointerup', letGo, true);
      window.removeEventListener('pointercancel', letGo, true);
      setPeekHold(false);
    };
    window.addEventListener('pointerup', letGo, true);
    window.addEventListener('pointercancel', letGo, true);
  });
  for (const type of ['blur', 'keyup']) {
    btn.addEventListener(type, () => setPeekHold(false));
  }
  btn.addEventListener('keydown', (ev) => {
    if (ev.key === ' ' || ev.key === 'Enter') setPeekHold(true);
  });
  btn.addEventListener('contextmenu', (ev) => ev.preventDefault());   // long-press on touch
  return btn;
}

function renderTray(job) {
  clearPeek();
  const tray = clear($('tray'));
  let cands = Array.isArray(job.candidates) ? job.candidates : null;
  if (!cands) cands = Array.from({ length: Number(job.n || job.count || S.ai.n) || 1 }, () => ({}));
  $('tray-title').hidden = cands.length === 0;
  cands.forEach((c, i) => {
    const index = c && Number.isInteger(c.index) ? c.index : i + 1; // backend candidate indices are 1-based
    const stats = candidateStats(c);
    const thumb = h('canvas', { width: 84, height: 84 });
    const delta = h('span', { class: 'delta', dataset: { tip: 'Pixels that differ from the current master' } });
    const card = h('div', {
      class: 'cand', tabIndex: 0, role: 'button',
      'aria-label': `Candidate ${index} — pin to compare with the current master`,
    },
      h('div', { class: 'thumb' }, thumb),
      h('div', { class: 'stats' },
        h('span', null, typeof stats.iou === 'number' ? `IoU ${stats.iou.toFixed(2)}` : (typeof stats.score === 'number' ? `score ${stats.score.toFixed(2)}` : `#${index}`)),
        stats.pass === undefined ? null : h('span', { class: stats.pass ? 'ok' : 'bad' }, stats.pass ? 'PASS' : 'FAIL'),
      ),
      delta,
      h('button', {
        class: 'btn sm primary',
        onclick: (ev) => run(ev.currentTarget, async () => {
          await flushSaves();
          const accepted = await withFlatten((on_layers) => acceptCandidate(job.id, {
            index,
            respect_pins: $('ai-respect-pins').checked,
            expected_sha256: (S.detail && S.detail.master_sha256) || S.layers.master?.sha || undefined,
            on_layers,
          }));
          if (accepted === null) return;   // declined to flatten: the candidate stays in the tray
          clearPeek();
          // An Auto Colors job writes palettes/<asset>_auto.gpl on accept: list it before the detail
          // reload, so the swap selector can follow the asset onto its new palette.
          await refreshPalettes().catch(() => {});
          await reloadEverything();
          if (S.mode !== 'master') await setMode('master');
          toast(`Candidate #${index} accepted`);
        }),
      }, 'Accept'),
    );
    tray.append(card);
    apiBitmap(`/api/jobs/${encodeURIComponent(job.id)}/candidate/${index}`).then((bmp) => {
      if (!card.isConnected) return;
      drawFit(thumb, bmp);
      const n = changedPixels(bmp);
      if (n !== null) delta.textContent = `Δ ${n} px`;
      // Hover peeks while nothing is pinned; a click or tap pins the candidate for compare.
      card.addEventListener('pointerenter', () => { if (!S.peekPin) { S.peek = bmp; redraw(); } });
      card.addEventListener('pointerleave', () => { if (!S.peekPin && S.peek === bmp) { S.peek = null; redraw(); } });
      const togglePin = () => pinPeek(S.peekPin && S.peekPin.bmp === bmp ? null : { bmp, index, card });
      card.addEventListener('click', (ev) => {
        if (!ev.target.closest('button')) togglePin();
      });
      card.addEventListener('keydown', (ev) => {
        if (ev.target !== card || (ev.key !== 'Enter' && ev.key !== ' ')) return;
        ev.preventDefault();
        ev.stopPropagation();
        togglePin();
      });
    }).catch(() => {});
  });
}

async function cancelJob() {
  if (!S.job || !S.job.id) return;
  await api(`/api/jobs/${encodeURIComponent(S.job.id)}/cancel`, { method: 'POST', body: {} });
  setJob({ status: 'cancelled', message: 'Cancelled' });
}

// ---------------------------------------------------------------------------
// Export
// ---------------------------------------------------------------------------

const baseName = (p) => String(p).split(/[\\/]/).pop().split('?')[0];
let gifUrl = null;

function exportEntries(res) {
  const out = [];
  const files = Array.isArray(res.files) ? res.files : Object.values(res.files || {}).flat();
  const urls = res.urls;
  if (Array.isArray(urls)) {
    urls.forEach((u, i) => {
      if (typeof u === 'string') out.push({ url: u, label: baseName(files[i] || u) });
      else if (u && u.url) out.push({ url: u.url, label: u.name || baseName(u.path || u.url) });
    });
  } else if (urls && typeof urls === 'object') {
    for (const [key, val] of Object.entries(urls)) {
      for (const u of Array.isArray(val) ? val : [val]) {
        if (typeof u === 'string') out.push({ url: u, label: /[./]/.test(key) ? baseName(key) : baseName(u) });
      }
    }
  }
  if (!out.length) files.forEach((f) => out.push({ url: null, label: String(f) }));
  return out;
}

async function download(entry) {
  const blob = await apiBlob(entry.url);
  const url = URL.createObjectURL(blob);
  const a = h('a', { href: url, download: entry.label });
  document.body.append(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 4000);
}

/** The emission-map glow spec: a preset, or the custom comma-separated tokens ('' while those are empty). */
function emissiveChoice() {
  const preset = $('ex-emissive').value || 'auto';
  if (preset !== 'custom') return preset;
  return $('ex-emissive-custom').value.split(',').map((t) => t.trim()).filter(Boolean).join(',');
}

function syncEmissive() {
  $('ex-emissive-custom').hidden = $('ex-emissive').value !== 'custom';
}

const PPU_MIN = 1;
const PPU_MAX = 4096;   // mode8.engines.unity.MAX_PIXELS_PER_UNIT

/**
 * `/api/info` `engine_formats` as `[{id, stability}]`. Accepts the documented list of objects, a plain
 * list of ids, or an `{id: stability}` map; an older server without the key yields [] (sections hidden).
 */
function engineFormats() {
  const raw = S.info && S.info.engine_formats;
  const ok = (id) => typeof id === 'string' && /^[a-z0-9_]{1,32}$/.test(id);
  let list = [];
  if (Array.isArray(raw)) {
    list = raw.map((f) => (typeof f === 'string' ? { id: f } : f && { id: f.id || f.name, stability: f.stability }));
  } else if (raw && typeof raw === 'object') {
    list = Object.entries(raw).map(([id, stability]) => ({ id, stability }));
  }
  return list.filter((f) => f && ok(f.id)).map((f) => ({ id: f.id, stability: f.stability === 'experimental' ? 'experimental' : 'stable' }));
}

/** The format checkboxes the user can currently see (an unlisted engine format is never sent). */
const visibleFormatBoxes = () => [...document.querySelectorAll('#pane-export [data-format]')].filter((c) => !c.closest('[hidden]'));

/** Show the Web / Other groups for the engine formats this server lists, tagging experimental ones. */
function renderEngineFormats() {
  const listed = new Map(engineFormats().map((f) => [f.id, f.stability]));
  for (const f of listed.keys()) {
    if (document.querySelector(`#pane-export [data-format="${f}"]`)) continue;
    // A format newer than this page: still offered, under Other, with its id as the label.
    $('ex-group-other').querySelector('.checks').append(
      h('label', { class: 'check' }, h('input', { type: 'checkbox', dataset: { format: f, engine: '' } }), ` ${f}`));
  }
  for (const box of document.querySelectorAll('#pane-export [data-engine]')) {
    const label = box.closest('label');
    const fmt = box.dataset.format;
    label.hidden = !listed.has(fmt);
    if (label.hidden) box.checked = false;
    const tag = label.querySelector('.exp-tag');
    const experimental = listed.get(fmt) === 'experimental';
    if (experimental && !tag) {
      label.append(h('span', { class: 'chip warn exp-tag', 'data-tip': 'Experimental: the output layout may still change' }, 'experimental'));
    } else if (!experimental && tag) tag.remove();
    label.dataset.stability = listed.get(fmt) || '';
  }
  for (const id of ['ex-group-web', 'ex-group-other']) {
    const group = $(id);
    group.hidden = ![...group.querySelectorAll('label.check')].some((l) => !l.hidden);
  }
  syncEngineOpts();
}

/** Engine options appear only while a format that reads them is ticked: palette for indexed, PPU for unity. */
function syncEngineOpts() {
  const on = new Set(visibleFormatBoxes().filter((c) => c.checked).map((c) => c.dataset.format));
  $('ex-palette-field').hidden = !on.has('indexed');
  $('ex-ppu-field').hidden = !on.has('unity');
  $('ex-engine-opts').hidden = $('ex-palette-field').hidden && $('ex-ppu-field').hidden;
}

async function runExport() {
  if (!S.name) return;
  await flushSaves();
  const formats = visibleFormatBoxes().filter((c) => c.checked).map((c) => c.dataset.format);
  if (!formats.length) {
    toast('Pick at least one format', 'warn');
    return;
  }
  const emissive = emissiveChoice();
  if (!emissive && formats.includes('emission')) {
    toast('Enter the custom glow tokens, e.g. neon,#ffcc00', 'warn');
    $('ex-emissive-custom').focus();
    return;
  }
  const opts = {
    formats, fps: Number($('ex-fps').value) || 8, gif_scale: Number($('ex-scale').value) || 4, emissive,
  };
  const engine = new Set([...document.querySelectorAll('#pane-export [data-engine]')].map((c) => c.dataset.format));
  let res;
  if (formats.some((f) => engine.has(f))) {
    // Engine formats carry options the `exportAsset` helper does not forward, so post the body directly.
    const body = { ...opts, emissive: emissive || undefined };
    if (formats.includes('indexed') && $('ex-palette').value) body.palette = $('ex-palette').value;
    if (formats.includes('unity')) {
      const ppu = Number($('ex-ppu').value);
      if (!Number.isInteger(ppu) || ppu < PPU_MIN || ppu > PPU_MAX) {
        toast(`Pixels per unit must be a whole number ${PPU_MIN}–${PPU_MAX}`, 'warn');
        $('ex-ppu').focus();
        return;
      }
      body.pixels_per_unit = ppu;
    }
    res = await api(assetPath(S.name, '/export'), { method: 'POST', body });
  } else {
    res = await exportAsset(S.name, opts);
  }
  const entries = exportEntries(res || {});
  const box = clear($('export-files'));
  for (const e of entries) {
    box.append(e.url
      ? h('a', {
        href: e.url,
        download: e.label,
        onclick: (ev) => {
          ev.preventDefault();
          run(null, () => download(e));
        },
      }, e.label)
      : h('div', { class: 'file' }, e.label));
  }
  const gifBox = clear($('export-gif'));
  gifBox.hidden = true;
  if (gifUrl) URL.revokeObjectURL(gifUrl);
  gifUrl = null;
  const gif = entries.find((e) => e.url && /\.gif$/i.test(e.label));
  if (gif) {
    try {
      gifUrl = URL.createObjectURL(await apiBlob(gif.url));
      gifBox.append(h('img', { src: gifUrl, alt: 'Animated GIF preview' }));
      gifBox.hidden = false;
    } catch {
      // Preview is optional; the download link still works.
    }
  }
  toast(`Exported ${entries.length} file${entries.length === 1 ? '' : 's'}`);
}

// ---------------------------------------------------------------------------
// Live co-editing: WebSocket events
// ---------------------------------------------------------------------------

let diskTimer = 0;
let diskEvent = {};
let diskDone = null;   // resolves the tracked promise of the refresh that is waiting out its debounce
function scheduleDiskRefresh(ev) {
  diskEvent = { ...diskEvent, ...ev, paths: [...(diskEvent.paths || []), ...(ev.paths || [])], _n: (diskEvent._n || 0) + 1 };
  clearTimeout(diskTimer);
  if (!diskDone) track(new Promise((resolve) => { diskDone = resolve; }));
  diskTimer = setTimeout(() => {
    const merged = diskEvent;
    const done = diskDone;
    diskEvent = {};
    diskDone = null;
    onDiskChange(merged).catch(() => {}).then(done);
  }, 220);
}

async function onDiskChange(ev) {
  refreshAssets().catch(() => {});
  if (!S.name) return;
  const paths = (ev.paths || []).map((p) => String(p).replace(/\\/g, '/'));
  if (ev._n === 1) {
    const target = ev.asset || ev.name || null;
    if (target && target !== S.name) return;
    const mine = `assets/${S.name}/`;
    if (paths.length && paths.every((p) => /(^|\/)assets\//.test(p)) && !paths.some((p) => p.includes(mine))) return;
  }
  if (editBusy()) {
    S.pendingDisk = true;
    return;
  }
  const epoch = S.epoch;
  const ownEcho = performance.now() - S.lastOwnWrite < 900;
  let changed = false;
  let news = false;   // something this tab did not already know about: worth a toast
  // The stack first: layers added, removed, reordered, hidden or repainted somewhere else. A layer
  // request of our own that is still in flight will settle the stack itself.
  let stackChanged = false;
  if (stackOps === 0 && !layerUiBusy) {
    try {
      const { stack } = await fetchStack(S.name);
      if (epoch !== S.epoch) return;
      if (editBusy()) {
        S.pendingDisk = true;
        return;
      }
      if (stackOps === 0 && !layerUiBusy && stackSignature(stack) !== stackSignature(S.stack)) stackChanged = applyStack(stack);
    } catch {
      // Keep the stack we have; the next event retries.
    }
  }
  for (const kind of Object.keys(S.layers)) {
    const layer = S.layers[kind];
    if (!layer || layer.dirty || layer.saving || layer.queued || layer.conflict) continue;
    if (isLayerKind(kind)) {
      // The stack lists every layer's hash: only a layer that really changed is read again.
      const entry = findLayer(S.stack, layerIdOf(kind));
      if (!entry || !entry.sha256 || entry.sha256 === layer.sha) continue;
    }
    let fresh;
    try {
      fresh = await fetchLayer(kind);
    } catch {
      continue;
    }
    if (epoch !== S.epoch) return;
    if (editBusy()) {
      S.pendingDisk = true;
      return;
    }
    const live = S.layers[kind];
    if (live !== layer || live.dirty || live.saving || live.queued) continue;
    if (fresh.sha !== live.sha || fresh.exists !== live.exists) {
      S.layers[kind] = fresh;
      changed = true;
      // The master of a layered asset trails our own layer saves by one read: catching up on a
      // flattening this tab asked for is not news.
      if (!(kind === 'master' && S.stack && fresh.sha === (S.detail && S.detail.master_sha256))) news = true;
    }
  }
  if (epoch !== S.epoch) return;
  // Layers that started showing (or became the active one) need their pixels too.
  if (S.stack && (await loadLayerBuffers())) {
    changed = true;
    news = true;
  }
  if (epoch !== S.epoch) return;
  const before = JSON.stringify((S.detail && S.detail.frames) || []);
  await refreshDetail();
  if (epoch !== S.epoch) return;
  if (S.stack) vouchMaster();   // after the detail: it carries the master hash the buffers must match
  const framesChanged = before !== JSON.stringify((S.detail && S.detail.frames) || []);
  const path = paths.join(' ') || String(ev.path || ev.file || ev.kind || '');
  if (framesChanged || changed || (!ownEcho && (!path || /frames|overrides|frame:/.test(path)))) {
    await loadFrameBitmaps(true);
  }
  if (changed || stackChanged) {
    afterLayerSwap();
    refreshAssetThumb(S.name);
    // Our own layer requests echo back as stack and master changes: only real news is announced.
    if (news || (stackChanged && !ownEcho)) toast('Updated on disk');
  } else if (framesChanged) {
    toast('Updated on disk');
  }
}

let paletteTimer = 0;
const paletteEvents = new Set();
/** A palette file changed (the editor, an import, an agent, the CLI): re-read the library once things settle. */
function schedulePaletteRefresh(name) {
  paletteEvents.add(name || '');
  clearTimeout(paletteTimer);
  paletteTimer = setTimeout(() => {
    const names = new Set(paletteEvents);
    paletteEvents.clear();
    refreshPalettes().then(() => {
      // The open asset's own palette was rewritten: its swatches and lint follow.
      const own = S.detail && S.detail.palette;
      if (S.name && (names.has('') || names.has(own))) return refreshDetail();
      return undefined;
    }).catch(() => {});
  }, 160);
}

function onServerEvent(ev) {
  const type = ev.type || ev.event;
  if (type === 'palette_changed') {
    schedulePaletteRefresh(ev.name);
    return;
  }
  if (type === 'file_changed') {
    // A palette file written outside the studio (an agent, the CLI, a text editor) carries no
    // `palette_changed` event of its own: the library is re-read here, stroke or no stroke.
    if ((ev.paths || []).some((p) => /(^|\/)palettes\/[^/]+\.gpl$/i.test(String(p).replace(/\\/g, '/')))) schedulePaletteRefresh();
    // Mid-stroke the refresh is deferred; endStroke replays it.
    if (editBusy()) S.pendingDisk = true;
    else scheduleDiskRefresh(ev);
    return;
  }
  const id = ev.job_id || ev.id || (ev.job && (ev.job.job_id || ev.job.id));
  if (!S.job || !S.job.id || id !== S.job.id) return;
  const src = { ...ev, ...(ev.job && typeof ev.job === 'object' ? ev.job : {}) };
  delete src.type;
  delete src.job;
  delete src.id;
  if (type === 'job_progress') {
    const wasRunning = jobRunning();
    setJob({ status: 'running', ...src, progress: jobFraction(src) });
    if (wasRunning && !jobRunning()) finishJob();
  } else if (type === 'job_complete') {
    setJob({ ...src, status: 'completed' });
    finishJob();
  } else if (type === 'job_error') {
    clearTimeout(pollTimer);
    setJob({ ...src, status: 'failed', failure: src.failure || { type: 'JobError', msg: src.message || 'generation failed' } });
  }
}

// ---------------------------------------------------------------------------
// UI sync & wiring
// ---------------------------------------------------------------------------

function setInspTab(tab) {
  S.inspTab = tab;
  for (const b of $('insp-tabs').children) b.setAttribute('aria-selected', b.dataset.tab === tab ? 'true' : 'false');
  for (const t of ['lint', 'ai', 'export']) $(`pane-${t}`).hidden = t !== tab;
  if (tab === 'ai') checkDoctor();
  if (tab === 'export') syncEngineOpts();   // the browser may have restored ticked indexed / unity boxes
  redraw();
}

function syncUI() {
  const has = !!S.name;
  const d = S.detail || {};
  const [w, hh] = has ? baseSize() : [0, 0];
  $('asset-title').textContent = has ? S.name : 'No asset';
  $('asset-size').textContent = has ? `${w}×${hh}` : '';
  $('btn-undo').disabled = !has || (d.can_undo === false && !(S.sel && S.sel.baseSnap));
  $('btn-redo').disabled = !has || d.can_redo === false;
  for (const id of ['btn-outline', 'btn-autofix', 'btn-autofix2', 'btn-relint', 'btn-palette-swap', 'btn-export', 'btn-rerig', 'btn-play']) {
    $(id).disabled = !has;
  }
  $('btn-zoom-fit').textContent = zoomLabel();
  $('qb-fit').textContent = zoomLabel();
  $('qb-undo').disabled = $('btn-undo').disabled;
  $('qb-redo').disabled = $('btn-redo').disabled;
  for (const b of $('qb-tools').children) pressed(b, b.dataset.tool === S.tool);

  for (const b of $('mode-tabs').children) {
    b.setAttribute('aria-selected', b.dataset.mode === S.mode ? 'true' : 'false');
    b.disabled = !has || (b.dataset.mode === 'frame' && !S.frames.length);
  }
  for (const b of $('tools').children) pressed(b, b.dataset.tool === S.tool);
  for (const b of $('opt-size').children) pressed(b, Number(b.dataset.size) === S.size);
  for (const b of $('opt-bayer').children) pressed(b, Number(b.dataset.bayer) === S.bayer);
  for (const b of $('opt-preview-scale').children) pressed(b, Number(b.dataset.scale) === S.previewScale);
  pressed($('tg-fill'), S.rectFill);
  pressed($('tg-mirror'), S.mirror);
  pressed($('tg-dither'), S.dither);
  pressed($('tg-perfect'), S.perfect);
  $('dither-opts').hidden = !S.dither;
  const [level, of] = ditherLevels();
  $('dither-level-out').textContent = `${Math.round((level / of) * 100)}%`;
  pressed($('tg-grid'), gridVisible());
  pressed($('tg-bg'), S.bg === 'sky');
  $('tg-bg').textContent = BACKDROP_LABELS[S.bg];
  $('preview-box').dataset.bg = S.bg;
  pressed($('tg-tiled'), S.tiled);
  pressed($('tg-ghost'), S.ghost);
  pressed($('tg-lint'), S.lintOverlay);
  pressed($('tg-onion'), S.onion);
  pressed($('tg-pins'), S.showPins);
  $('tl-onion').checked = S.onion;
  canvas.classList.toggle('pan-ready', S.spaceDown && !S.pan);
  syncPaletteEditor();
  syncLayerButtons();
  syncSaveState();
}

const SHORTCUTS = [
  ['Tools', null],
  ['Pencil', 'B'], ['Eraser', 'E'], ['Line', 'L'], ['Rectangle', 'R'], ['Flood fill', 'G'], ['Eyedropper', 'I / Alt'],
  ['Mask brush', 'M'], ['Pin brush', 'P'], ['Marquee select', 'Q'], ['Shade brush (right-drag lightens)', 'U'],
  ['Brush size', '[ ]'], ['Rect filled', 'F'], ['Dither', 'D'], ['Mirror-X', 'X'],
  ['Swap primary / secondary', 'S'], ['Secondary ink / erase', 'Right-drag'], ['Replace swatch color with primary', 'Alt+Click'],
  ['Selection', null],
  ['Move', 'Drag inside'], ['Nudge 1px / 8px', 'Arrows / Shift+Arrows'], ['Copy / cut / paste', 'Ctrl+C / X / V'],
  ['Flip horizontal / vertical', 'Shift+H / Shift+V'], ['Clear', 'Delete'], ['Commit', 'Enter / click outside'], ['Cancel', 'Esc'],
  ['View', null],
  ['Pan', 'Space+drag / Middle'], ['Zoom', 'Wheel, + −'], ['Fit', '0'], ['Grid', 'H'], ['Backdrop cycle', 'K'],
  ['Tiled 3×3 wrap view', 'T'], ['Compare wipe (pinned candidate)', 'Drag the divider'], ['Flash master under a pinned candidate', 'Hold \\'],
  ['Draft ghost', 'V'], ['Lint squiggles', 'N'], ['Onion skin', 'O'],
  ['Layers', null],
  ['Paint on a layer', 'Click its row'], ['Rename a layer', 'Double-click its name'],
  ['Edit', null],
  ['Undo', 'Ctrl+Z'], ['Redo', 'Ctrl+Y'], ['Cancel stroke', 'Esc'],
  ['Master / Draft / Parts / Pins / Frame', '1–5'], ['Prev / next frame', ', .'], ['Play / pause', 'Enter'],
];

function toggle(key) {
  if (key === 'grid') S.gridUser = !gridVisible();
  else if (key === 'bg') {
    S.bg = BACKDROP_ORDER[(BACKDROP_ORDER.indexOf(S.bg) + 1) % BACKDROP_ORDER.length];
    prefSet('bg', S.bg);
  } else if (key === 'tiled') {
    S.tiled = !S.tiled;
    S.tiledUser = S.tiled;
    const L = cur();
    // Keep a fitted view fitted, and never leave the outer copies off-screen when switching on.
    if (L && (S.view.auto || (S.tiled && fitZoom(L) < S.view.zoom))) fitView();
    renderContext();
  } else if (key === 'perfect') {
    S.perfect = !S.perfect;
  } else if (key === 'ghost') {
    S.ghost = !S.ghost;
    if (S.ghost && S.name) {
      ensureLayer('draft').then((l) => {
        if (l && !l.exists) toast('No draft yet — sketch one in the Draft tab', 'warn');
      }).catch(() => {});
    }
  } else if (key === 'lint') {
    S.lintOverlay = !S.lintOverlay;
    if (!S.lintOverlay) S.focusIssue = null;
  } else if (key === 'onion') {
    S.onion = !S.onion;
    if (S.onion && S.mode !== 'frame') toast('Onion skin shows while editing a frame');
  } else if (key === 'pins') {
    S.showPins = !S.showPins;
    if (S.showPins && S.name) ensureLayer('pins').catch(() => {});
  } else if (key === 'fill') S.rectFill = !S.rectFill;
  else if (key === 'mirror') S.mirror = !S.mirror;
  else if (key === 'dither') S.dither = !S.dither;
  syncUI();
  redraw();
}

function isTyping(target) {
  if (!target || !target.tagName) return false;
  const tag = target.tagName;
  if (tag === 'TEXTAREA' || tag === 'SELECT') return true;
  if (tag === 'INPUT') return !['checkbox', 'range', 'button'].includes(target.type);
  return target.isContentEditable;
}

function onKeyDown(ev) {
  if (document.querySelector('dialog[open]')) return;
  if (isTyping(ev.target)) {
    if (ev.key === 'Escape') ev.target.blur();
    return;
  }
  const key = ev.key.length === 1 ? ev.key.toLowerCase() : ev.key;
  // While a new marquee box is being dragged the selection is in flux: its edit keys wait.
  const boxing = !!S.stroke && S.stroke.select === 'new';
  if (ev.ctrlKey || ev.metaKey) {
    if (key === 'z') {
      ev.preventDefault();
      run(null, () => serverUndo(ev.shiftKey ? 'redo' : 'undo'));
    } else if (key === 'y') {
      ev.preventDefault();
      run(null, () => serverUndo('redo'));
    } else if ((key === 'c' || key === 'x') && S.sel) {
      ev.preventDefault();
      if (boxing) return;
      if (key === 'c') selCopy();
      else selCut();
    } else if (key === 'v' && S.clip && S.name) {
      ev.preventDefault();
      selPaste();
    }
    return;
  }
  if (ev.altKey) return;
  if (ev.key === 'Escape' && document.body.dataset.drawer) {
    setDrawer(null);
    return;
  }
  if (key === ' ') {
    ev.preventDefault();
    if (!S.spaceDown) {
      S.spaceDown = true;
      syncUI();
      redraw();
    }
    return;
  }
  // Marquee keys come first so Shift+H / Shift+V flip instead of toggling the grid and the ghost.
  if (S.sel && !(S.stroke && !S.stroke.select)) {
    const far = ev.shiftKey ? 8 : 1;
    const nudge = { ArrowLeft: [-far, 0], ArrowRight: [far, 0], ArrowUp: [0, -far], ArrowDown: [0, far] }[ev.key];
    const onControl = !!ev.target && ev.target !== canvas && ev.target !== document.body;
    if (nudge && !(ev.target && ev.target.tagName === 'INPUT')) {
      ev.preventDefault();
      if (!boxing) selMoveTo(S.sel.x + nudge[0], S.sel.y + nudge[1]);
      return;
    }
    if (ev.key === 'Delete' || ev.key === 'Backspace') {
      ev.preventDefault();
      if (!boxing) selDelete();
      return;
    }
    if (ev.key === 'Enter' && !onControl) {
      ev.preventDefault();
      selEnd(true);
      return;
    }
    if (ev.shiftKey && (key === 'h' || key === 'v')) {
      if (!boxing) selFlip(key);
      return;
    }
  }
  if (key === '\\') {
    if (S.peek) setPeekHold(true);
    return;
  }
  const tool = TOOLS.find((t) => t.key.toLowerCase() === key);
  if (tool) {
    setTool(tool.id);
    return;
  }
  const modes = { 1: 'master', 2: 'draft', 3: 'parts', 4: 'pins', 5: 'frame' };
  if (modes[key]) {
    run(null, () => setMode(modes[key]));
    return;
  }
  switch (key) {
    case 'd': toggle('dither'); break;
    case 'x': toggle('mirror'); break;
    case 'f': toggle('fill'); break;
    case 'h': toggle('grid'); break;
    case 'k': toggle('bg'); break;
    case 't': toggle('tiled'); break;
    case 'v': toggle('ghost'); break;
    case 'n': toggle('lint'); break;
    case 'o': toggle('onion'); break;
    case 's': {
      const p = S.primary;
      S.primary = S.secondary;
      S.secondary = p;
      syncSwatches();
      break;
    }
    case '[': S.size = Math.max(1, S.size - 1); syncUI(); redraw(); break;
    case ']': S.size = Math.min(4, S.size + 1); syncUI(); redraw(); break;
    case '+': case '=': stepZoom(1); break;
    case '-': case '_': stepZoom(-1); break;
    case '0': fitView(); break;
    case ',': stepFrame(-1); break;
    case '.': stepFrame(1); break;
    case 'Enter':
      if (ev.target === document.body || ev.target === canvas) {
        ev.preventDefault();
        togglePlay();
      }
      break;
    case '?': openHelp(); break;
    case 'Escape':
      if (S.stroke) {
        const marquee = !!S.stroke.select;
        endStroke(true);
        if (marquee) selEnd(false);
      } else if (S.sel) selEnd(false);   // restores the layer exactly as it was
      else if (S.peekPin) clearPeek();
      else if (S.focusIssue) { S.focusIssue = null; renderLint(); redraw(); }
      break;
    default:
  }
}

function openHelp() {
  const body = clear($('help-body'));
  for (const [label, keys] of SHORTCUTS) {
    if (keys === null) body.append(h('div', { class: 'hd' }, label));
    else body.append(h('div', null, h('span', null, label), h('kbd', null, keys)));
  }
  $('dlg-help').showModal();
}

/** The starter chip whose values currently fill the New Asset form, if any. */
let starter = null;
/** True while the New Asset form makes a UI-kit piece (`{ui_kind, style}`) instead of a canvas. */
let uiKitMode = false;

const uiKinds = () => (Array.isArray(S.info.ui_kinds) ? S.info.ui_kinds.filter((k) => typeof k === 'string' && k) : []);
const uiStyles = () => (Array.isArray(S.info.ui_styles) ? S.info.ui_styles.filter((k) => typeof k === 'string' && k) : []);
const uiLabel = (id) => id.replace(/_/g, ' ');

/** Fill the UI-kit kind / style pickers from /api/info; without `ui_kinds` the UI Kit option stays hidden. */
function renderUiKitOptions() {
  const kinds = uiKinds();
  const styles = uiStyles().length ? uiStyles() : ['bevel'];
  for (const [id, values, fallback] of [['new-ui-kind', kinds, kinds[0]], ['new-ui-style', styles, styles.includes('bevel') ? 'bevel' : styles[0]]]) {
    const sel = $(id);
    const keep = sel.value;
    clear(sel);
    for (const v of values) sel.append(h('option', { value: v }, uiLabel(v)));
    sel.value = values.includes(keep) ? keep : (fallback || '');
  }
  $('new-ui-toggle').hidden = !kinds.length;
  if (!kinds.length) setUiKitMode(false);
}

function setUiKitMode(on) {
  uiKitMode = !!on && uiKinds().length > 0;
  pressed($('new-ui-toggle'), uiKitMode);
  $('new-ui-fields').hidden = !uiKitMode;
  $('new-canvas-fields').hidden = uiKitMode;
  // Hidden canvas inputs must not block submit: a disabled control is skipped by constraint validation.
  for (const id of ['new-w', 'new-h']) $(id).disabled = uiKitMode;
  syncStarter();
}

const newFormValues = () => [$('new-w').value, $('new-h').value, $('new-archetype').value, $('new-palette').value].join('|');

/** Highlight the active starter; any manual edit away from its values simply drops the highlight. */
function syncStarter() {
  if (starter && starter.values !== newFormValues()) starter = null;
  for (const b of $('new-starters').querySelectorAll('[data-starter]')) {
    pressed(b, !uiKitMode && !!starter && b.dataset.starter === starter.id);
  }
}

function applyStarter(btn) {
  const d = btn.dataset;
  if (uiKitMode) setUiKitMode(false);
  const has = (sel, value) => [...sel.options].some((o) => o.value === value);
  [$('new-w').value, $('new-h').value] = d.wh.split(',');
  // An archetype or palette this server does not ship falls back to a blank canvas / the project default.
  $('new-archetype').value = has($('new-archetype'), d.archetype) ? d.archetype : '';
  $('new-palette').value = has($('new-palette'), d.palette) ? d.palette : '';
  starter = { id: d.starter, values: newFormValues() };
  syncStarter();
}

function openNewDialog() {
  const sel = clear($('new-archetype'));
  sel.append(h('option', { value: '' }, 'none — blank canvas'));
  for (const a of S.info.archetypes || []) sel.append(h('option', { value: a }, a));
  $('new-error').hidden = true;
  $('new-name').value = '';
  if (S.detail && S.detail.palette) $('new-palette').value = S.detail.palette;
  syncStarter();   // the chip stays lit only while the form still holds its values
  $('dlg-new').showModal();
  $('new-name').focus();
}

async function createAsset(ev) {
  ev.preventDefault();
  const name = $('new-name').value.trim();
  const ui = uiKitMode;
  // A UI-kit piece takes its kind's default size and never starts from an archetype draft.
  const body = ui
    ? { name, ui_kind: $('new-ui-kind').value, style: $('new-ui-style').value }
    : { name, size: [Number($('new-w').value) || 32, Number($('new-h').value) || 32] };
  if ($('new-palette').value) body.palette = $('new-palette').value;
  if (!ui && $('new-archetype').value) body.archetype = $('new-archetype').value;
  const btn = $('new-create');
  const artType = !ui && starter && starter.values === newFormValues() ? starter.id : '';
  if (artType) body.art_type = artType;
  btn.disabled = true;
  try {
    const created = await api('/api/assets', { body });
    $('dlg-new').close();
    await refreshAssets();
    await openAsset((created && created.name) || name);
    // A starter also lines the AI pane up with its art type, ready to generate.
    if (artType) setArtType(artType);
    if (body.archetype) await setMode('draft');
    toast(ui ? `Created ${name} (${uiLabel(body.ui_kind)}, ${body.style})` : `Created ${name}`);
  } catch (err) {
    const box = $('new-error');
    box.textContent = errText(err);
    box.hidden = false;
  } finally {
    btn.disabled = false;
  }
}

function bindTooltips() {
  const tip = $('tooltip');
  let timer = 0;
  let owner = null;
  const hide = () => {
    clearTimeout(timer);
    owner = null;
    tip.hidden = true;
  };
  document.addEventListener('pointerover', (ev) => {
    const el = ev.target.closest ? ev.target.closest('[data-tip]') : null;
    if (el === owner) return;
    hide();
    if (!el) return;
    owner = el;
    timer = setTimeout(() => {
      if (!el.isConnected) return;
      tip.textContent = el.dataset.tip;
      tip.hidden = false;
      const r = el.getBoundingClientRect();
      const t = tip.getBoundingClientRect();
      let x = r.left + r.width / 2 - t.width / 2;
      let y = r.bottom + 6;
      if (y + t.height > window.innerHeight - 4) y = r.top - t.height - 6;
      x = Math.max(4, Math.min(window.innerWidth - t.width - 4, x));
      tip.style.left = `${Math.round(x)}px`;
      tip.style.top = `${Math.round(y)}px`;
    }, 380);
  });
  document.addEventListener('pointerdown', hide, true);
  window.addEventListener('blur', hide);
}

function bindUI() {
  renderTools();
  bindCanvas();
  bindCompact();
  bindTooltips();
  bindPaletteImport();
  bindPaletteEditor();

  // Keep keyboard focus off toolbar buttons after a mouse click so Space pans instead of re-clicking.
  document.addEventListener('click', (ev) => {
    const btn = ev.target.closest ? ev.target.closest('button') : null;
    if (btn && ev.detail > 0 && !btn.closest('dialog')) btn.blur();
  });
  window.addEventListener('keydown', onKeyDown);
  window.addEventListener('keyup', (ev) => {
    if (ev.key === '\\') setPeekHold(false);
    if (ev.key !== ' ') return;
    if (!isTyping(ev.target)) ev.preventDefault();
    S.spaceDown = false;
    syncUI();
    redraw();
  });
  window.addEventListener('blur', () => {
    S.spaceDown = false;
    setPeekHold(false);
    syncUI();
  });
  window.addEventListener('beforeunload', (ev) => {
    if (Object.values(S.layers).some((l) => l.dirty || l.saving) || editBusy()) ev.preventDefault();
  });

  $('btn-new').onclick = openNewDialog;
  $('btn-empty-new').onclick = openNewDialog;
  $('new-cancel').onclick = () => $('dlg-new').close();
  $('form-new').addEventListener('submit', createAsset);
  $('new-ui-toggle').onclick = () => setUiKitMode(!uiKitMode);
  $('new-sizes').addEventListener('click', (ev) => {
    const wh = ev.target.dataset && ev.target.dataset.wh;
    if (!wh) return;
    [$('new-w').value, $('new-h').value] = wh.split(',');
    syncStarter();
  });
  $('new-starters').addEventListener('click', (ev) => {
    const btn = ev.target.closest ? ev.target.closest('[data-starter]') : null;
    if (btn) applyStarter(btn);
  });
  for (const id of ['new-w', 'new-h', 'new-archetype', 'new-palette']) $(id).addEventListener('input', syncStarter);
  $('btn-help').onclick = openHelp;
  $('help-close').onclick = () => $('dlg-help').close();

  $('btn-undo').onclick = (ev) => run(ev.currentTarget, () => serverUndo('undo'));
  $('btn-redo').onclick = (ev) => run(ev.currentTarget, () => serverUndo('redo'));
  $('btn-outline').onclick = (ev) => run(ev.currentTarget, addOutline);
  $('btn-autofix').onclick = (ev) => run(ev.currentTarget, autoFix);
  $('btn-autofix2').onclick = (ev) => run(ev.currentTarget, autoFix);
  $('btn-relint').onclick = () => requestLint();
  $('opt-interior-black').onchange = () => requestLint();
  $('opt-quality').onchange = () => {
    // Off: the quality issues leave the list at once. On: the next report brings them.
    if (!wantsQuality()) setLint(S.lint);
    requestLint();
  };

  $('btn-layer-add').onclick = (ev) => run(ev.currentTarget, addLayerAction);
  $('btn-layer-dup').onclick = (ev) => run(ev.currentTarget, duplicateLayerAction);
  $('btn-layer-del').onclick = (ev) => run(ev.currentTarget, deleteLayerAction);
  $('btn-layer-up').onclick = (ev) => run(ev.currentTarget, () => moveLayerAction(-1));
  $('btn-layer-down').onclick = (ev) => run(ev.currentTarget, () => moveLayerAction(1));
  $('btn-layer-merge').onclick = (ev) => run(ev.currentTarget, mergeLayerAction);
  $('btn-layers-flatten').onclick = (ev) => run(ev.currentTarget, flattenLayersAction);
  $('confirm-ok').onclick = () => $('dlg-confirm').close('ok');
  $('confirm-cancel').onclick = () => $('dlg-confirm').close('cancel');
  $('pane-export').addEventListener('change', (ev) => {
    if (ev.target.matches && ev.target.matches('[data-format]')) syncEngineOpts();
  });
  // Form restore (reload / back-forward cache) re-ticks checkboxes without firing `change`.
  window.addEventListener('pageshow', () => syncEngineOpts());
  $('ex-emissive').onchange = () => {
    syncEmissive();
    if ($('ex-emissive').value === 'custom') $('ex-emissive-custom').focus();
  };
  syncEmissive();

  $('btn-zoom-in').onclick = () => stepZoom(1);
  $('btn-zoom-out').onclick = () => stepZoom(-1);
  $('btn-zoom-fit').onclick = fitView;
  $('tg-grid').onclick = () => toggle('grid');
  $('tg-bg').onclick = () => toggle('bg');
  $('tg-ghost').onclick = () => toggle('ghost');
  $('tg-lint').onclick = () => toggle('lint');
  $('tg-onion').onclick = () => toggle('onion');
  $('tg-pins').onclick = () => toggle('pins');
  $('tg-fill').onclick = () => toggle('fill');
  $('tg-mirror').onclick = () => toggle('mirror');
  $('tg-dither').onclick = () => toggle('dither');
  $('tg-perfect').onclick = () => toggle('perfect');
  $('tg-tiled').onclick = () => toggle('tiled');
  $('btn-replace-color').onclick = () => replaceColor(S.secondary, S.primary);

  $('opt-size').addEventListener('click', (ev) => {
    if (!ev.target.dataset.size) return;
    S.size = Number(ev.target.dataset.size);
    syncUI();
  });
  $('opt-bayer').addEventListener('click', (ev) => {
    if (!ev.target.dataset.bayer) return;
    S.bayer = Number(ev.target.dataset.bayer);
    syncUI();
  });
  $('opt-dither-level').oninput = (ev) => {
    S.ditherLevel = Number(ev.target.value);
    syncUI();
  };
  $('btn-clear-mask').onclick = () => {
    if (!S.mask) return;
    S.mask.fill(0);
    S.maskRev++;
    renderAiState();
    redraw();
  };
  $('opt-outline-swatch').onchange = (ev) => {
    S.outlineSwatch = ev.target.checked;
    renderPalette();
  };
  $('btn-palette-swap').onclick = (ev) => run(ev.currentTarget, paletteSwap);
  $('sel-palette').onchange = () => {
    // An untouched editor follows the selector; one with unsaved edits keeps its working copy.
    if (S.palEdit && !S.palEdit.dirty) openPaletteEditor();
    else syncSwapPreview();
  };
  $('sel-metric').onchange = syncSwapPreview;
  $('opt-swap-dither').onchange = syncSwapPreview;
  $('opt-swap-preview').onchange = () => {
    syncSwapPreview();
    if ($('opt-swap-preview').checked && !S.swapSpec) toast('Pick a palette to preview', 'warn');
  };

  $('mode-tabs').addEventListener('click', (ev) => {
    const mode = ev.target.dataset && ev.target.dataset.mode;
    if (mode) run(null, () => setMode(mode));
  });
  $('insp-tabs').addEventListener('click', (ev) => {
    const tab = ev.target.dataset && ev.target.dataset.tab;
    if (tab) setInspTab(tab);
  });
  $('opt-preview-scale').addEventListener('click', (ev) => {
    if (!ev.target.dataset.scale) return;
    S.previewScale = Number(ev.target.dataset.scale);
    prefSet('previewScale', S.previewScale);
    syncUI();
    drawPreview();
  });

  $('btn-doctor').onclick = (ev) => run(ev.currentTarget, checkDoctor);
  $('opt-ai-mode').addEventListener('click', (ev) => {
    if (ev.target.dataset.ai) setAiMode(ev.target.dataset.ai);
  });
  $('opt-ai-n').addEventListener('click', (ev) => {
    if (!ev.target.dataset.n) return;
    S.ai.n = Number(ev.target.dataset.n);
    renderAiState();
  });
  $('ai-art-type').onchange = (ev) => setArtType(ev.target.value);
  $('ai-preset').onchange = renderAiState;
  $('ai-colors').onchange = renderAiState;
  $('cmp-wipe').oninput = (ev) => setWipe(Number(ev.target.value));
  bindHold($('cmp-hold'));
  $('cmp-clear').onclick = clearPeek;
  $('ai-use-draft').onchange = renderAiState;
  $('btn-generate').onclick = () => run(null, startJob);
  $('btn-cancel-job').onclick = () => run(null, cancelJob);
  $('btn-export').onclick = (ev) => run(ev.currentTarget, runExport);

  $('btn-play').onclick = togglePlay;
  $('tl-fps').oninput = (ev) => {
    S.fps = Number(ev.target.value);
    $('tl-fps-out').textContent = String(S.fps);
    $('ex-fps').value = String(S.fps);
  };
  $('tl-anim').onchange = (ev) => {
    S.anim = ev.target.value;
    S.playIdx = 0;
  };
  $('tl-onion').onchange = () => toggle('onion');
  $('btn-rerig').onclick = (ev) => run(ev.currentTarget, rerig);

  window.matchMedia('(resolution: 1dppx)').addEventListener?.('change', () => { centerView(); });
}

async function boot() {
  bindUI();
  setInspTab('lint');
  syncUI();
  requestAnimationFrame(tick);

  connectEvents(onServerEvent, (state, info) => {
    const el = $('foot-ws');
    el.dataset.state = state;
    el.lastElementChild.textContent = state === 'open' ? 'live' : 'offline';
    if (state === 'open' && info && info.reconnect) {
      // Events sent while the socket was down are gone: resync from disk and the job endpoint.
      if (editBusy()) S.pendingDisk = true;
      else scheduleDiskRefresh({});
      schedulePaletteRefresh();
      pollJob();
    }
  });

  try {
    S.info = (await api('/api/info')) || {};
  } catch (err) {
    toast(err.status === 401 || err.status === 403
      ? 'Not authorized — open the URL printed by `mode8 studio` (it carries the session token).'
      : `Studio server: ${errText(err)}`, 'error', 9000);
    S.info = {};
  }
  $('foot-version').textContent = S.info.mode8_version ? `v${S.info.mode8_version}` : '';
  const proj = S.info.config;
  const projName = (typeof proj === 'string' ? proj : proj && (proj.name || proj.title))
    || String(S.info.project_root || '').split(/[\\/]/).filter(Boolean).pop() || '';
  $('foot-project').textContent = projName;
  if (projName) document.title = `${projName} — Mode 8 Studio`;
  if (S.info.source_url) $('foot-source').dataset.tip = S.info.source_url;

  try {
    S.palettes = await listPalettes();
  } catch {
    S.palettes = [];
  }
  S.palRev++;
  renderPaletteOptions();
  renderArtTypeOptions();
  renderEngineFormats();
  renderUiKitOptions();
  renderRigControls();
  checkDoctor();

  try {
    await refreshAssets();
  } catch (err) {
    toast(`Could not list assets: ${errText(err)}`, 'error', 6000);
  }
  const wanted = new URLSearchParams(window.location.search).get('asset') || prefGet('asset', null);
  const first = S.assets.find((a) => a.name === wanted) || S.assets[0];
  if (first) await run(null, () => openAsset(first.name));
  $('empty').hidden = !!S.name;
  syncUI();
}

/** Client coordinates of the middle of sprite pixel (x, y) on the canvas, for scripted pointer input. */
function pixelToClient(x, y) {
  const r = canvas.getBoundingClientRect();
  const sc = pxScale();
  return [
    r.left + ((S.view.ox + (x + 0.5) * sc) * r.width) / canvas.width,
    r.top + ((S.view.oy + (y + 0.5) * sc) * r.height) / canvas.height,
  ];
}

const booted = boot();

// `?selftest=1` exposes the editor's internals so an automated browser test can read state directly
// instead of scraping the DOM. Nothing is exposed without the flag.
if (new URLSearchParams(window.location.search).get('selftest') === '1') {
  window.__mode8 = {
    S, api, ready: booted,
    editKind, cur, viewLayer, pixelToClient,
    openAsset, reloadAsset: reloadEverything, setMode, setTool, setActiveLayer,
    renderLayersPanel, renderLint, requestLint, renderEngineFormats, renderUiKitOptions,
    wrapShift, serverUndo, flushSaves, settle,
  };
}
