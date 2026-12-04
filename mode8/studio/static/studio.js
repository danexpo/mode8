// Mode 8 Studio — interactive pixel-art editor & AI workbench.
// Vanilla ES modules, no build step, no external resources: ships as-is in the wheel.

import {
  ZOOM_LEVELS, partColor, ditherPick, bresenham, rectPixels, floodRegion,
  bytesToB64, b64ToBytes, rgbToHex, hexToRgb, nearestColor, uniqueColors,
  buffersEqual, animationOf,
  extractRect, pasteRect, clearRect, flipRectH, flipRectV, shiftWrap, shiftClear, ellipsePixels, isLCorner, stepShadeColor,
  generateHueShiftedRamp, remapRgbaToPalette,
} from './pixels.js';
import {
  api, apiBlob, apiBitmap, assetPath, kindSegment, connectEvents,
  listPalettes, savePalette, importPalette, deletePalette,
  listLayers, addLayer, patchLayer, deleteLayer, reorderLayers, duplicateLayer, mergeLayerDown, flattenLayers,
  wrapShift as postWrapShift, lint as postLint, lintFix, outline as postOutline, acceptCandidate, exportAsset,
  zipStore,
} from './api.js';
import {
  LAYER_NAME_MAX, layerKind, isLayerKind, layerIdOf, normalizeStack, findLayer, stackSignature,
  displayOrder, canMoveUp, canMoveDown, moveLayerOrder, canMergeDown, canDelete, canAddLayer,
  resolveActiveLayerId, neighborLayerId, patchStack, cleanLayerName, nextLayerName, opacityLabel,
  clampOpacity, layerShows, missingLayerBuffers, compositeVisibleLayers,
} from './layers.js';
import { icon, cursorFor, hydrateIcons } from './icons.js';
import { createTray, plainWarning } from './tray.js';
import { createTimeline } from './timeline.js';
import { createHistory } from './history.js';
import { createBoxes } from './boxes.js';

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

/**
 * A transient notice at the top centre of the stage. Identical notices coalesce into one with a
 * count instead of stacking; `action` ({label, run}) adds one button (e.g. Redo). Returns the element.
 */
function toast(message, kind = '', ms = 2600, action = null) {
  const box = $('toasts');
  const key = `${kind}|${message}`;
  let el = [...box.children].find((t) => t.dataset.key === key && !t.classList.contains('out'));
  if (el) {
    el.dataset.count = String((Number(el.dataset.count) || 1) + 1);
    clearTimeout(el._timer);
  } else {
    el = h('div', { class: `toast ${kind}`, role: kind === 'error' ? 'alert' : 'status', dataset: { key } },
      h('span', { class: 'toast-msg' }, message));
    if (action) {
      el.append(h('button', {
        class: 'btn sm',
        onclick: () => {
          dismiss(el);
          action.run();
        },
      }, action.label));
    }
    box.append(el);
    while (box.children.length > 3) box.firstElementChild.remove();
  }
  el._timer = setTimeout(() => dismiss(el), ms);
  return el;
}

function dismiss(el) {
  if (!el || el.classList.contains('out')) return;
  clearTimeout(el._timer);
  el.classList.add('out');
  setTimeout(() => el.remove(), 260);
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
  { id: 'sprite', label: 'Sprite', preset: 'kleinedit', default_size: [64, 72], transparent: true, outline_black: true, metric: 'oklab', dither: 'none', tile_x: false, tile_y: false },
  { id: 'portrait', label: 'Portrait / Bust', preset: 'style', default_size: [96, 96], transparent: false, outline_black: false, metric: 'oklab', dither: 'none', tile_x: false, tile_y: false },
  { id: 'isometric', label: 'Isometric Asset', preset: 'style', default_size: [96, 96], transparent: true, outline_black: true, metric: 'oklab', dither: 'none', tile_x: false, tile_y: false },
  { id: 'topdown', label: 'Top-Down RPG', preset: 'kleinedit', default_size: [48, 48], transparent: true, outline_black: true, metric: 'oklab', dither: 'none', tile_x: false, tile_y: false },
  { id: 'scene', label: 'Scene / Cutscene / Title', preset: 'style', default_size: [240, 135], transparent: false, outline_black: false, metric: 'oklab', dither: 'none', tile_x: false, tile_y: false },
  { id: 'icon', label: 'Inventory Icon', preset: 'style', default_size: [32, 32], transparent: true, outline_black: true, metric: 'oklab', dither: 'none', tile_x: false, tile_y: false },
  { id: 'tile', label: 'Seamless Tile / Texture', preset: 'style', default_size: [64, 64], transparent: false, outline_black: false, metric: 'oklab', dither: 'none', tile_x: true, tile_y: true },
];
/**
 * Canvas backdrops, cycled with K; `null` paints the transparency checker. The default checker is
 * a mid grey so that both dark and light ink read against it (3:1 or better) and an erased pixel
 * is obviously see-through.
 */
const CHECKER_TONES = ['#8a8f9c', '#6b707e'];
const BACKDROPS = { checker: null, sky: '#080818', charcoal: '#1f222b', light: '#d8dde8' };
const BACKDROP_ORDER = ['checker', 'sky', 'charcoal', 'light'];
const BACKDROP_LABELS = { checker: 'Checker', sky: 'Night sky', charcoal: 'Charcoal', light: 'Light' };
const savedBackdrop = prefGet('bg', 'checker');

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
  bg: BACKDROP_ORDER.includes(savedBackdrop) ? savedBackdrop : 'checker',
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

  inspTab: 'ai',
  ai: { mode: 'gen', n: 1, genPreset: null },
  doctor: null,
  job: null,
  undoOp: null,        // journal op the next Undo would revert (null = unknown); 'create_asset' is never undone here
  redoOp: null,
  history: null,       // last /history report shown in the History tab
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

/** Interface size from the Display menu (shell.js sets --ui-scale on the root). */
const uiScaleNow = () => Number(getComputedStyle(document.documentElement).getPropertyValue('--ui-scale')) || 1;

/** Canvas colors follow the theme tokens (--canvas-bg, --canvas-frame); re-read on mode8:display. */
const CANVAS_COLORS = { bg: '#0a0c14', frame: '#3a4259' };
function readCanvasColors() {
  const cs = getComputedStyle(document.documentElement);
  CANVAS_COLORS.bg = cs.getPropertyValue('--canvas-bg').trim() || '#0a0c14';
  CANVAS_COLORS.frame = cs.getPropertyValue('--canvas-frame').trim() || '#3a4259';
}
readCanvasColors();

/** The candidate tray under the stage (tray.js). */
const tray = createTray({
  S, $, h, clear, icon, apiBitmap,
  uiScale: uiScaleNow,
  spriteSize: () => (S.name ? baseSize() : [64, 64]),
  referenceTiles: () => trayReferences(),
  togglePin,
  clearPeek: () => clearPeek(),
  peek: (bmp, on) => hoverPeek(bmp, on),
  accept: (job, index, btn) => useCandidate(job, index, btn),
  candidateNote: (c) => candidateNote(c),
  pinsLine: () => pinsLine(),
  adviceAction: (a, job) => adviceAction(a, job),
  stageText: (job) => `${jobStageText(job)} · ${fmtElapsed(jobElapsed(job))}`,
  candidateLoaded: () => {},
  onToggle: () => renderJob(),
  acceptAnimation: (job, btn) => acceptAnimation(job, btn),
});

/** The gameplay-box editor (boxes.js), the Boxes tab. */
const boxes = createBoxes({
  S, $, h, clear, api, assetPath,
  run: (btn, fn) => run(btn, fn),
  toast: (...a) => toast(...a),
  redraw: () => redraw(),
  renderContext: () => renderContext(),
  flushSaves: () => flushSaves(),
  adoptUndo: (res) => {
    adoptUndoState(res);
    if (S.detail && res && typeof res === 'object') {
      for (const k of ['can_undo', 'can_redo']) if (k in res) S.detail[k] = res[k];
    }
    if (S.inspTab === 'history') scheduleHistory();
    syncUI();
  },
  frameName: () => S.frame || null,
  size: () => baseSize(),
  dpr: () => dpr(),
  scale: () => pxScale(),
});

/** The History panel (history.js): named steps, click one to undo or redo to it. */
const historyPanel = createHistory({
  S, $, h, clear, icon,
  run: (btn, fn) => run(btn, fn),
  toast: (...a) => toast(...a),
  replayJournal: (entries) => replayJournal(entries),
  undo: (which) => serverUndo(which),
});

/** The filmstrip and frame management (timeline.js). */
const timeline = createTimeline({
  S, $, h, clear, icon, api, assetPath,
  run: (btn, fn) => run(btn, fn),
  toast: (...a) => toast(...a),
  flushSaves: () => flushSaves(),
  animations: () => animations(),
  selectFrame: (name) => selectFrame(name),
  drawFit: (c, b) => drawFit(c, b),
  adoptDetail: (res) => adoptDetail(res),
  leaveFrame: async () => {
    S.frame = null;
    if (S.mode === 'frame') await setMode('master');
  },
  showMenu: (items, x, y) => showMenu(items, x, y),
  closeMenu: () => closeMenu(),
});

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
  if (S.mode === 'frame' || S.mode === 'boxes') return S.frame ? `frame:${S.frame}` : masterKind();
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
    syncTrayPins();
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
  // The newest journal entry is this save, so the next Undo reverts it (never the asset's creation).
  if (!adoptUndoState(res)) {
    S.undoOp = (res && res.op) || 'save_pixels';
    S.redoOp = null;
  }
  if (S.inspTab === 'history') scheduleHistory();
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
    syncTrayPins();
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

/** The journal op that created an asset: undoing it would delete the asset, so Undo stops before it. */
const CREATE_OP = 'create_asset';

/** Undo / redo requests run strictly one after another: five fast Ctrl+Z are five steps, never a race. */
let undoChain = Promise.resolve();

/** Undo / redo one journal entry on the server, then follow it. */
function serverUndo(which) {
  const step = undoChain.then(() => undoStep(which));
  undoChain = step.catch(() => {});
  return track(step);
}

/**
 * The ops the next Undo and Redo would revert / re-apply, from the asset detail (`next_undo_op`,
 * `next_redo_op`) or, on a server without them, by replaying the journal the way the server does.
 */
async function fetchUndoOps(name, fresh = false) {
  const d = S.detail;
  if (!fresh && d && d.name === name && 'next_undo_op' in d) return { undo: d.next_undo_op || null, redo: d.next_redo_op || null };
  const r = await api(assetPath(name, '/history?limit=500'));
  if (r && 'next_undo_op' in r) return { undo: r.next_undo_op || null, redo: r.next_redo_op || null };
  return replayJournal((r && r.entries) || []);
}

/** Adopt the undo state a write response reports (T8: every response with can_undo carries it). */
function adoptUndoState(res) {
  if (!res || typeof res !== 'object') return false;
  const d = S.detail;
  if (d) {
    for (const k of ['next_undo_op', 'next_redo_op', 'next_undo_label', 'next_redo_label', 'undo_deletes_asset']) if (k in res) d[k] = res[k];
  }
  if (!('next_undo_op' in res)) return false;
  S.undoOp = res.next_undo_op || null;
  S.redoOp = res.next_redo_op || null;
  return true;
}

/** `{undo, redo, done, undone}` from compact journal entries (oldest first), as `Mode8Project._undo_state`. */
function replayJournal(entries) {
  const done = [], redo = [], byId = new Map();
  for (const e of entries) {
    if (!e || !e.id) continue;
    byId.set(e.id, e);
    const m = e.meta || {};
    if (e.op === 'undo') {
      if (done.length && done[done.length - 1] === m.undoes) redo.push(done.pop());
    } else if (e.op === 'redo') {
      if (redo.length && redo[redo.length - 1] === m.redoes) done.push(redo.pop());
    } else {
      done.push(e.id);
      redo.length = 0;
    }
  }
  const op = (id) => (id && byId.get(id) ? byId.get(id).op : null);
  return {
    undo: op(done[done.length - 1]), redo: op(redo[redo.length - 1]), done: new Set(done), undone: new Set(redo),
    doneStack: done, redoStack: redo,
  };
}

let undoOpsSeq = 0;
/** Refresh S.undoOp / S.redoOp for the open asset (after it opens, after every save, undo and redo). */
function refreshUndoOps() {
  const name = S.name, seq = ++undoOpsSeq;
  if (!name) return Promise.resolve();
  return track(fetchUndoOps(name).then((ops) => {
    if (seq !== undoOpsSeq || name !== S.name) return;
    S.undoOp = ops.undo;
    S.redoOp = ops.redo;
    syncUI();
  }).catch(() => {}));
}

const undoBlocked = () => S.undoOp === CREATE_OP;

async function undoStep(which) {
  await assetOpening;   // a Ctrl+Z pressed while an asset loads applies to it once it is open
  if (!S.name) return;
  // An uncommitted marquee edit is the newest change: undo simply drops it (button, quick bar or Ctrl+Z).
  if (which === 'undo' && S.sel && S.sel.baseSnap) {
    selEnd(false);
    return;
  }
  await flushSaves();
  const name = S.name;
  if (Object.values(S.layers).some((l) => l.conflict)) {
    toast('Resolve the conflict banner first', 'warn');
    return;
  }
  if (which === 'undo') {
    // The first entry of every asset is its creation: undoing that would delete the asset from disk.
    let ops = null;
    try {
      ops = await fetchUndoOps(name, true);
    } catch {
      // History unreadable: fall through and let the server answer.
    }
    if (name !== S.name) return;
    if (ops) {
      S.undoOp = ops.undo;
      S.redoOp = ops.redo;
    }
    if (ops && ops.undo === CREATE_OP) {
      atUndoFloor(name);
      return;
    }
  } else if (S.detail && S.detail.can_redo === false) {
    return;
  }
  let res;
  try {
    // `keep_asset`: the server refuses (instead of deleting the asset) if its creation is next after all.
    res = await api(assetPath(name, `/${which}`), { method: 'POST', body: which === 'undo' ? { keep_asset: true } : {} });
  } catch (err) {
    if (err.error && err.error.guarded) {
      S.undoOp = CREATE_OP;
      atUndoFloor(name);
      return;
    }
    // Nothing (left) to undo / redo, e.g. an agent got there first: just follow the disk.
    if (err.status === 409 || err.type === 'NothingToUndoError' || err.type === 'NothingToRedoError') {
      await reloadEverything().catch(() => {});
      return;
    }
    throw err;
  }
  adoptUndoState(res);
  if (name !== S.name) return;
  // A rename undone (or redone) moves the asset: follow it to the name it lives under now.
  if (res && typeof res.switch_to === 'string' && res.switch_to && res.switch_to !== name) {
    await refreshAssets().catch(() => {});
    await openAsset(res.switch_to);
    toast(which === 'undo' ? `Back to ${res.switch_to}` : `Renamed to ${res.switch_to} again`);
    return;
  }
  if (res && res.exists === false) {
    closeRemovedAsset(name);
    return;
  }
  await reloadEverything();
  flashHistory();
}

/**
 * Undo reached the asset's creation: Undo disables. One quiet notice per asset says why; pressing
 * Ctrl+Z again does nothing more.
 */
const floorNoticed = new Set();
function atUndoFloor(name) {
  syncUI();
  if (floorNoticed.has(name)) return;
  floorNoticed.add(name);
  toast(`Nothing earlier to undo: this is ${name} as it was created`, '', 3200);
}

/**
 * The open asset no longer exists (an undo elsewhere removed its creation): leave it cleanly and
 * offer the one action that brings it back.
 */
function closeRemovedAsset(name, notice = null) {
  S.epoch++;
  S.name = null;
  S.detail = null;
  S.layers = {};
  S.stack = null;
  S.activeLayerId = null;
  S.frames = [];
  S.frame = null;
  S.undoOp = S.redoOp = null;
  clearPeek();
  resetAssetPanels();
  renderLayersPanel(true);
  renderFilmstrip();
  refreshAssets().catch(() => {});
  $('empty').hidden = false;
  syncUI();
  redraw();
  if (notice) {
    toast(notice.text, notice.kind || '', 12000, notice.action || null);
    return;
  }
  toast(`${name} was removed by an undo`, 'warn', 12000, {
    label: 'Redo',
    run: () => run(null, async () => {
      await api(assetPath(name, '/redo'), { method: 'POST', body: {} });
      await refreshAssets();
      await openAsset(name);
    }),
  });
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
  if (!adoptUndoState(res)) {
    S.undoOp = res.op || 'layers';   // a layer request is the newest journal entry
    S.redoOp = null;
  }
  if (S.inspTab === 'history') scheduleHistory();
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
  paintLayerThumbs();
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
  }, icon(l.visible ? 'eye' : 'eye-off', 16));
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
  const px = Math.round(24 * (window.devicePixelRatio || 1));
  return h('div', {
    class: `layer-row${l.visible ? '' : ' is-hidden'}`,
    role: 'option',
    'aria-selected': l.id === S.activeLayerId ? 'true' : 'false',
    dataset: { layerId: l.id },
    onclick: () => run(null, () => setActiveLayer(l.id)),
  }, eye, h('canvas', { class: 'layer-thumb', width: px, height: px, 'aria-hidden': 'true' }), name, slider, out);
}

/** Redraw each row's thumbnail from its loaded buffer (cheap: only rows whose buffer changed). */
function paintLayerThumbs() {
  for (const row of $('layer-list').children) {
    const c = row.querySelector('.layer-thumb');
    const buf = S.layers[layerKind(row.dataset.layerId)];
    if (!c || !buf) continue;
    const key = `${buf.uid}.${buf.rev}`;
    if (c.dataset.key === key) continue;
    c.dataset.key = key;
    drawFit(c, layerCanvas(buf));
  }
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

// ---------------------------------------------------------------------------
// Asset management: rename, duplicate, delete (each one undoable step), canvas size
// ---------------------------------------------------------------------------

const NAME_RE = /^[A-Za-z0-9][A-Za-z0-9_-]*$/;

/**
 * Ask for an asset name in the prompt dialog. `submit(name)` runs the request; its error message stays in
 * the dialog so the name can be fixed. Resolves with submit's result, or null when cancelled.
 */
function promptName({ title, value = '', ok = 'OK', submit }) {
  const dlg = $('dlg-prompt');
  const input = $('prompt-input');
  const err = $('prompt-error');
  $('prompt-title').textContent = title;
  $('prompt-ok').textContent = ok;
  input.value = value;
  err.hidden = true;
  return new Promise((resolve) => {
    let settled = false;
    const finish = (v) => {
      if (settled) return;
      settled = true;
      $('form-prompt').onsubmit = null;
      $('prompt-cancel').onclick = null;
      dlg.removeEventListener('close', onClose);
      if (dlg.open) dlg.close();
      resolve(v);
    };
    const onClose = () => finish(null);
    dlg.addEventListener('close', onClose);
    $('prompt-cancel').onclick = () => finish(null);
    $('form-prompt').onsubmit = async (ev) => {
      ev.preventDefault();
      const name = input.value.trim();
      if (!NAME_RE.test(name)) {
        err.textContent = 'Use letters, digits, _ and -, starting with a letter or digit.';
        err.hidden = false;
        return;
      }
      $('prompt-ok').disabled = true;
      try {
        finish(await submit(name));
      } catch (e) {
        err.textContent = errText(e);
        err.hidden = false;
      } finally {
        $('prompt-ok').disabled = false;
      }
    };
    dlg.showModal();
    input.focus();
    input.select();
  });
}

function assetMenu(name, x, y) {
  const open = name === S.name;
  showMenu([
    ...(open ? [] : [{ label: 'Open', icon: 'image', run: () => run(null, () => openAsset(name)) }]),
    { label: 'Rename…', icon: 'edit', run: () => run(null, () => renameAssetAction(name)) },
    { label: 'Duplicate…', icon: 'duplicate', run: () => run(null, () => duplicateAssetAction(name)) },
    ...(open ? [{ label: 'Canvas size…', icon: 'resize', run: () => openResizeDialog() }] : []),
    { sep: true },
    { label: 'Delete', icon: 'trash', danger: true, run: () => run(null, () => deleteAssetAction(name)) },
  ], x, y);
}

async function renameAssetAction(name) {
  if (name === S.name) await flushSaves();
  const res = await promptName({
    title: `Rename ${name}`, value: name, ok: 'Rename',
    submit: (newName) => (newName === name ? null : api(assetPath(name, '/rename'), { body: { new_name: newName } })),
  });
  if (!res) return;
  const to = res.name || res.new_name;
  await refreshAssets();
  if (S.name === name) await openAsset(to);
  toast(`Renamed to ${to}. Undo renames it back.`);
}

async function duplicateAssetAction(name) {
  if (name === S.name) await flushSaves();
  const taken = new Set(S.assets.map((a) => a.name));
  let guess = `${name}_copy`;
  for (let i = 2; taken.has(guess); i++) guess = `${name}_copy${i}`;
  const res = await promptName({
    title: `Duplicate ${name}`, value: guess, ok: 'Duplicate',
    submit: (newName) => api(assetPath(name, '/duplicate'), { body: { new_name: newName } }),
  });
  if (!res) return;
  const to = res.name || guess;
  await refreshAssets();
  await openAsset(to);
  toast(`${to} is a copy of ${name}`);
}

async function deleteAssetAction(name) {
  const ok = await confirmDialog({
    title: `Delete ${name}?`,
    message: 'Its artwork, draft, frames and layers go with it. Undo in the notice (or the asset history) brings it back.',
    ok: 'Delete',
  });
  if (!ok) return;
  if (name === S.name) await flushSaves();
  const res = await api(assetPath(name), { method: 'DELETE', body: {} });
  const undo = res && res.restore ? {
    label: 'Undo',
    run: () => run(null, async () => {
      const back = await api('/api/assets/restore', { body: { token: res.restore } });
      await refreshAssets();
      await openAsset((back && back.name) || name);
      toast(`${name} is back`);
    }),
  } : null;
  if (name === S.name) {
    const next = S.assets.find((a) => a.name !== name);
    if (next) {
      toast(`Deleted ${name}`, '', 12000, undo);
      await refreshAssets();
      await openAsset(next.name);
    } else {
      closeRemovedAsset(name, { text: `Deleted ${name}`, action: undo });
    }
  } else {
    await refreshAssets();
    toast(`Deleted ${name}`, '', 12000, undo);
  }
}

/** Canvas size: width, height and the anchor the art keeps its place against. */
function openResizeDialog() {
  if (!S.name) return;
  const [w, hh] = baseSize();
  const dlg = $('dlg-resize');
  $('resize-w').value = String(w);
  $('resize-h').value = String(hh);
  $('resize-error').hidden = true;
  let anchor = 'c';
  const grid = $('resize-anchor');
  const sync = () => {
    for (const b of grid.children) b.setAttribute('aria-checked', String(b.dataset.anchor === anchor));
    const nw = Number($('resize-w').value), nh = Number($('resize-h').value);
    const note = [];
    if (nw && nh) {
      if (nw < w || nh < hh) note.push('Smaller: pixels outside the new size are cropped.');
      if (nw > w || nh > hh) note.push('Larger: the new area is transparent.');
    }
    $('resize-note').textContent = `${w}×${hh} now. ${note.join(' ')}`;
  };
  for (const b of grid.children) {
    b.setAttribute('role', 'radio');
    b.onclick = () => {
      anchor = b.dataset.anchor;
      sync();
    };
  }
  $('resize-w').oninput = sync;
  $('resize-h').oninput = sync;
  sync();
  $('resize-cancel').onclick = () => dlg.close();
  $('form-resize').onsubmit = (ev) => {
    ev.preventDefault();
    const nw = Math.round(Number($('resize-w').value)), nh = Math.round(Number($('resize-h').value));
    if (!(nw >= 1 && nw <= 512 && nh >= 1 && nh <= 512)) {
      $('resize-error').textContent = 'Width and height are 1 to 512 pixels.';
      $('resize-error').hidden = false;
      return;
    }
    if (nw === w && nh === hh) {
      dlg.close();
      return;
    }
    $('resize-ok').disabled = true;
    run(null, async () => {
      try {
        await flushSaves();
        await api(assetPath(S.name, '/resize'), {
          body: { width: nw, height: nh, anchor, expected_sha256: (S.detail && S.detail.master_sha256) || undefined },
        });
        dlg.close();
        clearPeek();
        tray.reset();
        await reloadEverything();
        fitView();
        toast(`Canvas is now ${nw}×${nh}. Undo puts it back.`);
      } catch (e) {
        $('resize-error').textContent = errText(e);
        $('resize-error').hidden = false;
      } finally {
        $('resize-ok').disabled = false;
      }
    });
  };
  dlg.showModal();
  $('resize-w').focus();
  $('resize-w').select();
}

async function refreshAssets() {
  const res = await api('/api/assets');
  S.assets = Array.isArray(res) ? res : (res.assets || []);
  renderAssetList();
  $('empty').hidden = S.assets.length > 0 || !!S.name;
}

const THUMB_CSS = 44;

function renderAssetList() {
  const list = clear($('asset-list'));
  $('asset-count').textContent = S.assets.length ? String(S.assets.length) : '';
  if (!S.assets.length) {
    list.append(h('div', { class: 'asset-empty' }, 'No assets yet. Press + to create one.'));
    renderRefAssetOptions();
    return;
  }
  const q = ($('asset-search').value || '').trim().toLowerCase();
  const shown = q ? S.assets.filter((a) => a.name.toLowerCase().includes(q) || String(a.palette || '').toLowerCase().includes(q)) : S.assets;
  if (!shown.length) list.append(h('div', { class: 'asset-empty' }, `No asset matches "${q}".`));
  const px = Math.round(THUMB_CSS * (window.devicePixelRatio || 1));
  for (const a of shown) {
    const [w, hh] = parseSize(a.size);
    const thumb = h('canvas', { width: px, height: px });
    const frames = a.frame_count ? plural(a.frame_count, 'frame') : '';
    const meta = [w && hh ? `${w}×${hh}` : '', frames].filter(Boolean).join(' · ');
    list.append(h('button', {
      class: 'asset-item',
      role: 'option',
      'aria-current': a.name === S.name ? 'true' : 'false',
      'aria-selected': a.name === S.name ? 'true' : 'false',
      dataset: { asset: a.name, tip: a.palette ? `${a.name} · ${a.palette}` : a.name },
      onclick: () => run(null, () => openAsset(a.name)),
      oncontextmenu: (ev) => {
        ev.preventDefault();
        assetMenu(a.name, ev.clientX, ev.clientY);
      },
    },
      thumb,
      h('span', { class: 'col' }, h('span', { class: 'nm' }, a.name), h('span', { class: 'meta' }, meta)),
      a.stale ? h('span', { class: 'dot', 'aria-label': 'Frames out of date', dataset: { tip: 'The artwork changed after its frames were built' } }) : null,
      h('span', {
        class: 'asset-more', role: 'button', tabIndex: -1, 'aria-label': `${a.name} actions`, dataset: { tip: 'Rename, duplicate, delete' },
        onclick: (ev) => {
          ev.stopPropagation();
          const r = ev.currentTarget.getBoundingClientRect();
          assetMenu(a.name, r.left, r.bottom + 2);
        },
      }, icon('more', 16)),
    ));
    paintAssetThumb(a, thumb);
  }
  const current = list.querySelector('[aria-current="true"]');
  if (current && current.scrollIntoView) current.scrollIntoView({ block: 'nearest' });
  renderRefAssetOptions();
}

/** Style-reference choices: every other asset in the project. */
function renderRefAssetOptions() {
  const sel = $('ai-ref-asset');
  const keep = sel.value;
  const names = S.assets.map((a) => a.name).filter((n) => n !== S.name);
  clear(sel).append(h('option', { value: '' }, 'None'), ...names.map((n) => h('option', { value: n }, n)));
  sel.value = names.includes(keep) ? keep : '';
}

/**
 * Draw `bmp` centred in `target`: at the largest whole-number scale when it fits (crisp pixels), or
 * area-averaged when it has to shrink (a scene thumbnail stays legible instead of dropping rows).
 */
function drawFit(target, bmp) {
  const g = target.getContext('2d');
  g.clearRect(0, 0, target.width, target.height);
  const k = Math.min(target.width / bmp.width, target.height / bmp.height);
  const s = k >= 1 ? Math.floor(k) : k;
  g.imageSmoothingEnabled = s < 1;
  if (s < 1) g.imageSmoothingQuality = 'high';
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
  const item = [...$('asset-list').querySelectorAll('.asset-item')].find((el) => el.dataset.asset === name);
  if (item) drawFit(item.querySelector('canvas'), layerCanvas(m));
}

/** The asset being opened; Undo / Redo pressed meanwhile wait for it instead of racing the load. */
let assetOpening = Promise.resolve();

function openAsset(name) {
  const p = openAssetNow(name);
  assetOpening = p.catch(() => {});
  return p;
}

async function openAssetNow(name) {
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
  S.anim = '';
  S.undoOp = S.redoOp = null;
  S.history = null;
  if (S.mode === 'frame' || S.mode === 'boxes') S.mode = 'master';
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
  S.anim = defaultAnimation(detail);
  syncFramesFromDetail(true);
  adoptAnimationFps();
  setArtType(detail.art_type || '', true);
  $('empty').hidden = true;
  fitView();
  afterLayerSwap();
  renderAssetList();
  renderRigControls();
  refreshUndoOps();
  if (S.inspTab === 'history') scheduleHistory();
  syncUI();
}

/** Results in the inspector belong to one asset: drop them when another asset opens. */
function resetAssetPanels() {
  clearTimeout(pollTimer);
  clearInterval(jobTimer);
  S.job = null;
  clearPeek();
  tray.reset();
  boxes.reset();
  // Per-asset generation choices never carry over to the next asset.
  for (const id of ['ai-ref-asset', 'ai-colors', 'ai-bg']) $(id).value = '';
  renderJob();
  clear($('export-files'));
  clear($('export-out')).hidden = true;
  clear($('export-gif')).hidden = true;
  $('export-result').hidden = true;
  lastExport = null;
  if (gifUrl) URL.revokeObjectURL(gifUrl);
  gifUrl = null;
}

/**
 * Take an asset detail a write answered with (frames, boxes, resize ... return the whole detail) without
 * re-reading pixel buffers: frames, undo state, rig controls.
 */
function adoptDetail(res) {
  if (!res || typeof res !== 'object' || !S.name) return;
  if (res.name && res.name !== S.name) return;
  S.detail = { ...(S.detail || {}), ...res };
  adoptUndoState(res);
  if (S.anim && !animations()[S.anim]) S.anim = defaultAnimation(S.detail);
  syncFramesFromDetail(false);
  renderRigControls();
  if (S.inspTab === 'history') scheduleHistory();
  syncUI();
  redraw();
}

// ---------------------------------------------------------------------------
// Context menus (assets, frames): one floating menu at a time
// ---------------------------------------------------------------------------

let menuEl = null;

function closeMenu() {
  if (!menuEl) return;
  const el = menuEl;
  menuEl = null;
  el.remove();
  document.removeEventListener('pointerdown', menuOutside, true);
  document.removeEventListener('keydown', menuKeys, true);
}

function menuOutside(ev) {
  if (menuEl && !menuEl.contains(ev.target)) closeMenu();
}

function menuKeys(ev) {
  if (!menuEl) return;
  if (ev.key === 'Escape') {
    ev.preventDefault();
    ev.stopPropagation();
    closeMenu();
    return;
  }
  if (ev.key !== 'ArrowDown' && ev.key !== 'ArrowUp') return;
  const items = [...menuEl.querySelectorAll('.menu-item:not(:disabled)')];
  if (!items.length) return;
  ev.preventDefault();
  const i = items.indexOf(document.activeElement);
  const next = ev.key === 'ArrowDown' ? (i + 1) % items.length : (i - 1 + items.length) % items.length;
  items[next].focus();
}

/**
 * Show a menu at viewport point (x, y): items `{label, icon?, run, disabled?, danger?}`, `{sep: true}`, or
 * `{node}` (a custom form). Closes on a choice, Esc or a click outside.
 */
function showMenu(items, x, y) {
  closeMenu();
  const el = h('div', { class: 'menu', id: 'ctx-menu', role: 'menu' });
  for (const it of items) {
    if (it.sep) el.append(h('div', { class: 'menu-sep', role: 'separator' }));
    else if (it.node) el.append(it.node);
    else {
      el.append(h('button', {
        class: `menu-item${it.danger ? ' danger' : ''}`, role: 'menuitem', disabled: !!it.disabled,
        onclick: () => {
          closeMenu();
          it.run();
        },
      }, it.icon ? icon(it.icon, 16) : h('span', { class: 'menu-gap' }), h('span', null, it.label)));
    }
  }
  document.body.append(el);
  menuEl = el;
  const z = uiScaleNow();
  const r = el.getBoundingClientRect();
  const left = Math.max(4, Math.min(window.innerWidth - r.width - 4, x));
  const top = y + r.height > window.innerHeight - 4 ? Math.max(4, y - r.height) : y;
  el.style.left = `${Math.round(left / z)}px`;
  el.style.top = `${Math.round(top / z)}px`;
  document.addEventListener('pointerdown', menuOutside, true);
  document.addEventListener('keydown', menuKeys, true);
  const first = el.querySelector('.menu-item:not(:disabled)');
  if (first && !el.querySelector('input')) first.focus({ preventScroll: true });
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
  if (S.mode === 'boxes') boxes.load(true).catch(() => {});
  refreshAssetThumb(S.name);
  refreshAssets().catch(() => {});
  refreshUndoOps();
  if (S.inspTab === 'history') scheduleHistory();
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
  paintLayerThumbs();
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
    return {
      name: f.name, has_override: !!f.has_override, url: f.url, bmp: prev ? prev.bmp : null, _tint: prev ? prev._tint : null,
      duration_ms: f.duration_ms ?? null, animations: Array.isArray(f.animations) ? f.animations : [], custom: !!f.custom,
    };
  });
  if (S.frame && !S.frames.some((f) => f.name === S.frame)) {
    S.frame = null;
    if (S.mode === 'frame') setMode('master');
  }
  renderAnimOptions();
  renderFilmstrip();
  // Tracked, so settle() (and the tests that wait on it) also waits for the frame images.
  if (reloadBitmaps || !same || S.frames.some((f) => !f.bmp)) track(loadFrameBitmaps(reloadBitmaps));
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

/** The asset's named animations `{name: {frames: [...], fps}}` from its detail, or {}. */
function animations(detail = S.detail) {
  const a = detail && detail.animations;
  return a && typeof a === 'object' && !Array.isArray(a) ? a : {};
}

/** Animation names in a stable order: the sidecar's, then any frame prefix it does not list. */
function animationNames() {
  const named = Object.keys(animations());
  const seen = new Set(named);
  for (const f of S.frames) {
    const n = animationOf(f.name);
    if (!seen.has(n)) { seen.add(n); named.push(n); }
  }
  return named;
}

/** What Play loops when an asset opens: a walk cycle when there is one, else the longest animation. */
function defaultAnimation(detail) {
  const a = animations(detail);
  const names = Object.keys(a);
  if (!names.length) return '';
  if (a.walk && (a.walk.frames || []).length > 1) return 'walk';
  return names.reduce((best, n) => ((a[n].frames || []).length > ((a[best] && a[best].frames) || []).length ? n : best), names[0]);
}

/** The frames Play cycles through, in animation order. */
function playable() {
  const byName = new Map(S.frames.filter((f) => f.bmp).map((f) => [String(f.name).replace(/\.png$/i, ''), f]));
  const anim = S.anim && animations()[S.anim];
  if (anim && Array.isArray(anim.frames) && anim.frames.length) {
    return anim.frames.map((n) => byName.get(String(n).replace(/\.png$/i, ''))).filter(Boolean);
  }
  return S.frames.filter((f) => f.bmp && (!S.anim || animationOf(f.name) === S.anim));
}

function renderAnimOptions() {
  const sel = $('tl-anim');
  const names = animationNames();
  if (S.anim && !names.includes(S.anim)) S.anim = '';
  const a = animations();
  clear(sel).append(h('option', { value: '' }, 'All frames'),
    ...names.map((n) => h('option', { value: n }, a[n] && a[n].frames ? `${n} (${a[n].frames.length})` : n)));
  sel.value = S.anim;
}

/** Play an animation at its own speed (when the sidecar records one). */
function adoptAnimationFps() {
  const a = S.anim && animations()[S.anim];
  const fps = a && Number(a.fps);
  if (fps && fps >= 1 && fps <= 24) setFps(fps);
}

function setFps(fps) {
  S.fps = fps;
  $('tl-fps').value = String(fps);
  $('tl-fps-out').textContent = String(fps);
  $('ex-fps').value = String(fps);
}

function renderFilmstrip() {
  timeline.render();
  renderTimelineState();
}

function paintFilmstrip() {
  timeline.paint();
}

function renderTimelineState() {
  const stale = !!(S.detail && S.detail.stale) && S.frames.length > 0;
  $('tl-stale').hidden = !stale;
  const list = S.playing ? playable() : [];
  const at = list.length ? S.playIdx % list.length : -1;
  const active = at >= 0 ? list[at] : null;
  const byIndex = !!(S.anim && animations()[S.anim]);
  for (const el of $('filmstrip').querySelectorAll('.frame')) {
    const f = S.frames.find((x) => x.name === el.dataset.frame);
    el.setAttribute('aria-current', f && f.name === S.frame && !S.playing ? 'true' : 'false');
    el.classList.toggle('stale', stale);
    // A frame can repeat inside an animation: the playing card is the one at the playing position.
    el.classList.toggle('playing', !!active && (byIndex ? Number(el.dataset.index) === at : f === active));
    const badge = el.querySelector('.ovr');
    if (f && f.has_override && !badge) el.append(h('span', { class: 'ovr', 'aria-label': 'Edited by hand', dataset: { tip: 'This frame has hand edits' } }));
    else if (badge && !(f && f.has_override)) badge.remove();
  }
  setButton($('btn-play'), S.playing ? 'pause' : 'play', S.playing ? 'Pause' : 'Play');
  $('btn-play').setAttribute('aria-pressed', S.playing ? 'true' : 'false');
  $('btn-play').disabled = !S.name || !S.frames.length;
  setButton($('btn-rerig'), 'rig', S.frames.length ? 'Rebuild frames' : 'Build frames');
  syncPlayPill(active);
}

/** Replace a button's icon and label in place (keeps listeners and attributes). */
function setButton(btn, iconName, label) {
  if (btn.dataset.iconDone !== iconName) {
    const old = btn.querySelector(':scope > svg.icon');
    const svg = icon(iconName, 16);
    if (old) old.replaceWith(svg);
    else btn.prepend(svg);
    btn.dataset.icon = iconName;
    btn.dataset.iconDone = iconName;
  }
  let span = btn.querySelector(':scope > .btn-text');
  if (!span) {
    for (const n of [...btn.childNodes]) if (n.nodeType === 3) n.remove();
    span = h('span', { class: 'btn-text' });
    btn.append(span);
  }
  if (span.textContent !== label) span.textContent = label;
}

/** The on-canvas "Playing" pill: what plays, at what speed, and that editing is paused. */
function syncPlayPill(active) {
  let pill = $('play-pill');
  if (!S.playing) {
    if (pill) pill.remove();
    canvas.classList.remove('playing');
    return;
  }
  canvas.classList.add('playing');
  const label = `Playing ${S.anim || 'all frames'} at ${S.fps} fps${active ? ` · ${String(active.name).replace(/\.png$/i, '')}` : ''} · editing paused`;
  if (!pill) {
    pill = h('div', { class: 'pill play-pill', id: 'play-pill', role: 'status' },
      h('span', { class: 'pp-text' }), h('button', { class: 'btn sm', onclick: () => togglePlay() }, 'Stop'));
    $('stage-status').prepend(pill);
  }
  const text = pill.querySelector('.pp-text');
  if (text.textContent !== label) text.textContent = label;
}

/** Ask the shell to open (for this session) or leave the timeline strip; see shell.js. */
const openTimeline = () => document.dispatchEvent(new CustomEvent('mode8:timeline', { detail: { open: true } }));

async function selectFrame(name) {
  if (!S.name) return;
  selEnd(true);
  S.frame = name;
  if (S.mode !== 'boxes') S.mode = 'frame';
  openTimeline();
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

/** Play animates the main canvas (and the preview); a stroke or Esc stops it. */
function togglePlay() {
  if (!S.playing && !playable().length) {
    toast(S.frames.length ? 'These frames are still loading' : 'No frames yet. Press Build frames in the timeline first.', 'warn');
    return;
  }
  if (!S.playing) {
    if (S.stroke) endStroke(false);
    selEnd(true);
  }
  S.playing = !S.playing;
  S.playIdx = 0;
  S.playAt = performance.now();
  if (S.playing) openTimeline();
  renderTimelineState();
  drawPreview();
  redraw();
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
  clear(sel).append(...values.map((r) => h('option', { value: r }, r || "The asset's rig.json")));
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
  if (!S.anim) {
    S.anim = defaultAnimation(S.detail);
    adoptAnimationFps();
  }
  renderAnimOptions();
  toast(`Built ${plural(n, 'frame')}`);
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

/** WCAG relative luminance and contrast ratio of two [r,g,b] colors. */
function luminance(c) {
  const f = (v) => {
    const x = v / 255;
    return x <= 0.04045 ? x / 12.92 : ((x + 0.055) / 1.055) ** 2.4;
  };
  return 0.2126 * f(c[0]) + 0.7152 * f(c[1]) + 0.0722 * f(c[2]);
}
const contrastRatio = (a, b) => {
  const la = luminance(a), lb = luminance(b);
  return (Math.max(la, lb) + 0.05) / (Math.min(la, lb) + 0.05);
};
const backdropTones = () => (S.bg === 'checker' ? CHECKER_TONES : [BACKDROPS[S.bg]]).map((x) => hexToRgb(x));

/** The color that stands out most against the current backdrop: the first stroke must be visible. */
function bestInk(colors) {
  const tones = backdropTones();
  let best = null, score = -1;
  for (const c of colors) {
    const v = Math.min(...tones.map((t) => contrastRatio(c, t)));
    if (v > score) {
      score = v;
      best = c;
    }
  }
  return best;
}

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
    box.append(swatchEl(c, isOutline ? '#000000: black, for the 1 px outline' : inkHex(c)));
  });
  box.append(swatchEl(null, 'Transparent'));

  // Colors on screen that the locked palette doesn't contain. The whole image, not the active layer:
  // switching layers never reshuffles the panel (and moves the Layers list under the pointer).
  const L = viewLayer();
  const extra = [];
  if (L && L.type === 'rgba' && L.kind !== 'pins') {
    const known = new Set(cols.map((c) => c.join(',')));
    for (const c of uniqueColors(L.data, 96)) {
      if (!known.has(c.join(','))) extra.push(c);
      if (extra.length >= 16) break;
    }
  }
  const ebox = clear($('swatches-extra'));
  extra.forEach((c) => ebox.append(swatchEl(c, `${inkHex(c)}: not in the palette`)));
  $('swatches-extra-wrap').hidden = extra.length === 0;

  const all = [...cols, ...extra];
  // A new asset (or a palette without the current ink) starts on the palette color with the most
  // contrast against the backdrop, never on whatever happens to be first.
  if (S.primary && !all.some((c) => sameInk(c, S.primary))) S.primary = bestInk(pal.length ? pal : cols) || cols[0] || [255, 255, 255];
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
  const chip = $('ink-chip');
  chip.classList.toggle('transparent', !S.primary);
  chip.style.background = S.primary ? inkHex(S.primary) : '';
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
    ? `Replace every ${inkHex(S.secondary)} pixel on this layer with ${S.primary ? inkHex(S.primary) : 'transparency'}`
    : 'Replace color: pick the color to replace with a right-click on its swatch, and the new color with a left-click.';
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
    if (id === 'new-palette') sel.append(h('option', { value: '' }, 'Project default'));
    if (id === 'ex-palette') sel.append(h('option', { value: '' }, "The asset's palette"));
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
  toast(`Palette swapped to ${palette}`);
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

/** Cancel / Edit toggle: unsaved palette edits are only thrown away after a yes. */
async function requestClosePaletteEditor() {
  const pe = S.palEdit;
  if (!pe) return;
  if (pe.dirty) {
    const ok = await confirmDialog({
      title: 'Discard your palette changes?',
      message: `The edits to ${$('pal-edit-name').value.trim() || 'this palette'} have not been saved.`,
      ok: 'Discard',
    });
    if (!ok || S.palEdit !== pe) return;
  }
  closePaletteEditor();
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
      requestClosePaletteEditor();
      return;
    }
    openPaletteEditor();
    $('pal-editor').scrollIntoView?.({ block: 'nearest' });
  };
  $('pal-edit-cancel').onclick = () => requestClosePaletteEditor();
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
  if ((mode === 'frame' || mode === 'boxes') && !S.frame) {
    if (!S.frames.length) {
      toast(mode === 'boxes' ? 'Boxes belong to animation frames: press Build frames in the timeline first' : 'Select a frame in the timeline first', 'warn');
      return;
    }
    const a = S.anim && animations()[S.anim];
    S.frame = (a && a.frames && a.frames[0]) || S.frames[0].name;
  }
  if (mode === 'boxes') {
    if (S.playing) togglePlay();
    boxes.load().catch((err) => toast(errText(err), 'error'));
  }
  selEnd(true);
  S.mode = mode;
  if (mode === 'frame' || mode === 'boxes') openTimeline();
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

  if (S.mode === 'master' && S.peekPin) {
    // Comparing a candidate: the compare controls need the room more than the reminder does.
  } else if (S.mode === 'master') {
    const entry = findLayer(S.stack, S.activeLayerId);
    bar.append(entry
      ? note(h('b', null, `Layer ${entry.name}`), entry.visible
        ? '. Hand edits are pinned so AI keeps them.'
        : ' is hidden. Show it in Layers to paint on it.')
      : note(h('b', null, 'Artwork'), '. Hand edits are pinned so AI keeps them.'));
  } else if (S.mode === 'draft') {
    const sel = h('select', { id: 'ctx-archetype', 'aria-label': 'Archetype' },
      ...(S.info.archetypes || []).map((a) => h('option', { value: a }, a)));
    if ((S.info.archetypes || []).includes(d.archetype)) sel.value = d.archetype;
    if ((S.info.archetypes || []).includes(keptArchetype)) sel.value = keptArchetype;
    const hasDraft = !!(d.has_draft || (S.layers.draft && S.layers.draft.exists));
    bar.append(
      note(h('b', null, 'Pose draft'), hasDraft ? '. Guides generation.' : '. None yet: sketch one or pick a pose.'),
      h('span', { class: 'spacer' }),
    );
    if ((S.info.archetypes || []).length) {
      bar.append(sel, h('button', {
        class: 'btn sm',
        dataset: { tip: 'Replace the draft with a built-in pose' },
        onclick: (ev) => run(ev.currentTarget, async () => {
          // A draft someone drew is work: replacing it asks first (Undo also brings it back).
          if (hasDraft) {
            const ok = await confirmDialog({
              title: 'Replace the current draft?',
              message: `The draft is replaced with the built-in ${sel.value} pose. Undo brings yours back.`,
              ok: 'Replace',
            });
            if (!ok) return;
          }
          await flushSaves();
          const [w, hh] = baseSize();
          const body = { archetype: sel.value, size: [w, hh] };
          if (d.palette) body.palette = d.palette;
          await api(assetPath(S.name, '/draft'), { body });
          await reloadEverything();
          toast(`Draft set to ${sel.value}`);
        }),
      }, hasDraft ? 'Replace draft' : 'Use pose'));
    }
    bar.append(h('button', {
      class: 'btn sm primary',
      onclick: () => {
        setAiMode('gen');
        setInspTab('ai');
        $('ai-prompt').focus();
      },
    }, 'Generate'));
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
      }, h('i', { style: `background:rgb(${p.color.join(',')})` }), p.name);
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
        toast(mode === 'default' ? 'Default parts applied' : 'Parts proposed from the draft');
      }),
    }, label);
    bar.append(
      h('span', { class: 'spacer' }),
      partsAction('Default parts', 'default', 'Even body-part bands for the selected rig'),
      partsAction('From draft', 'propose', 'Work out the parts from the draft pose'),
    );
  } else if (S.mode === 'pins') {
    const L = S.layers.pins;
    let n = 0;
    if (L) for (let i = 3; i < L.data.length; i += 4) n += L.data[i] >= 128 ? 1 : 0;
    bar.append(
      note(h('b', null, `${n} pinned px`), '. AI regeneration keeps these. Paint to pin, erase to unpin.'),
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
      }, 'Unpin all'),
    );
  } else if (S.mode === 'boxes') {
    boxes.renderContext(bar);
    return;
  } else if (S.mode === 'frame') {
    const f = S.frames.find((x) => x.name === S.frame);
    bar.append(note(
      h('b', null, `Frame ${String(S.frame || '').replace(/\.png$/i, '')}`),
      '. Your edits are kept and re-applied when frames are rebuilt.',
      f && f.has_override ? ' This frame has edits.' : '',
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
}, opts.icon ? icon(opts.icon, 16) : null, label || null);

/** Context bar while the marquee tool or a selection is active. */
function renderSelectContext(bar) {
  const has = !!S.sel;
  bar.append(
    h('span', { class: 'note keep' }, h('b', null, 'Selection'), ' ', h('span', { class: 'mono', id: 'ctx-sel-size' }, selNoteText())),
    // The hint doubles as the spacer and gives way (ellipsis) rather than wrapping the bar: a bar
    // that grew a line when the marquee appeared would shift the canvas under the pointer mid-drag.
    h('span', { class: 'note hint spacer' }, has
      ? 'Drag inside to move. Arrows nudge, Enter keeps, Esc cancels.'
      : 'Drag a box on the canvas, or Ctrl+A for everything.'),
    h('span', { class: 'ctx-group' },
      ctxButton('Copy', 'Copy the selection (Ctrl+C)', selCopy, { disabled: !has, icon: 'copy' }),
      ctxButton('Paste', 'Paste as a floating selection (Ctrl+V)', selPaste, { disabled: !S.clip }),
      ctxButton('', 'Flip horizontally (Shift+H)', () => selFlip('h'), { disabled: !has, cls: 'icon', icon: 'flip-h', aria: 'Flip horizontally' }),
      ctxButton('', 'Flip vertically (Shift+V)', () => selFlip('v'), { disabled: !has, cls: 'icon', icon: 'flip-v', aria: 'Flip vertically' }),
      ctxButton('', 'Erase the selected pixels (Delete)', selDelete, { disabled: !has, cls: 'icon', icon: 'trash', aria: 'Erase selection' }),
      ctxButton('Cancel', 'Drop the selection and put the pixels back (Esc)', () => selEnd(false), { disabled: !has }),
      ctxButton('Done', 'Keep the change as one undo step (Enter)', () => selEnd(true), { disabled: !has, cls: 'primary' }),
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
        `Candidate ${S.peekPin.index}`,
        h('input', { type: 'range', id: 'ctx-wipe', min: 0, max: 100, value: S.wipe, 'aria-label': 'Compare wipe',
          oninput: (ev) => setWipe(Number(ev.target.value)) })),
      bindHold(ctxButton('Hold', 'Hold to see the current art (\\)', null, { cls: 'hold' })),
      ctxButton('Done', 'Stop comparing (Esc)', clearPeek),
    ));
  }
  if (S.tool === 'shade' && !selecting) {
    const dir = (label, value, tip) => {
      const b = h('button', { dataset: { tip }, onclick: () => { S.shadeDir = value; renderContext(); } }, label);
      pressed(b, S.shadeDir === value);
      return b;
    };
    groups.push(h('span', { class: 'seg ctx-group', role: 'group', 'aria-label': 'Shade direction' },
      dir('Darken', -1, 'Each stroke darkens one step along the color ramp (right-drag lightens)'),
      dir('Lighten', 1, 'Each stroke lightens one step along the color ramp (right-drag darkens)')));
  }
  if (S.tiled && !selecting) {
    const shift = (label, dx, dy, name) => ctxButton(label, `Wrap-shift the tile 1px ${name}`,
      (ev) => run(ev.currentTarget, () => wrapShift(dx, dy)), { cls: 'icon', aria: `Shift ${name}` });
    groups.push(h('span', { class: 'ctx-group' },
      ctxButton('Offset ½', 'Shift the tile by half its size so the seams land in the middle', (ev) => {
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
const ZOOM_MIN = 1, ZOOM_MAX = 64;
/** However far it is panned, this much of the sprite (CSS px) stays on screen. */
const PAN_KEEP = 32;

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
  // A fitted view stays fitted, growing and shrinking with the stage (window resize, docks opening
  // and closing, the timeline folding). A view the user zoomed keeps its zoom and its centre.
  // (While a frame's buffer is still loading the master stands in: same size, same fit.)
  if (S.view.auto && (cur() || S.layers.master)) {
    fitView();
    return;
  }
  S.view.ox = Math.round(S.view.ox + dx);
  S.view.oy = Math.round(S.view.oy + dy);
  clampView();
  redraw();
}

/** Keep at least PAN_KEEP CSS px of the sprite (or of the 3x3 tiled view) inside the stage. */
function clampView() {
  const L = cur();
  if (!L || !canvas.width) return;
  const sc = pxScale();
  const span = S.tiled ? 3 : 1;
  const ring = S.tiled ? 1 : 0;
  const W = Math.round(L.w * sc), H = Math.round(L.h * sc);
  const keep = PAN_KEEP * dpr();
  const kx = Math.min(keep, W * span), ky = Math.min(keep, H * span);
  // Extent of what is drawn: [ox - ring*W, ox + (1+ring)*W]
  const minOx = kx - (1 + ring) * W, maxOx = canvas.width - kx + ring * W;
  const minOy = ky - (1 + ring) * H, maxOy = canvas.height - ky + ring * H;
  S.view.ox = Math.round(Math.max(minOx, Math.min(maxOx, S.view.ox)));
  S.view.oy = Math.round(Math.max(minOy, Math.min(maxOy, S.view.oy)));
}

function centerView() {
  const L = cur() || S.layers.master;
  if (!L) return;
  const sc = pxScale();
  S.view.ox = Math.floor((canvas.width - Math.round(L.w * sc)) / 2);
  S.view.oy = Math.floor((canvas.height - Math.round(L.h * sc)) / 2);
  redraw();
}

/** The zoom that shows the whole layer inside the stage, whatever its size. */
function fitZoom(L) {
  // The largest whole zoom that fits (5x, 7x, ... too, not only the stepped ZOOM_LEVELS of + and -):
  // every sprite pixel stays a crisp square and the art fills as much of the stage as it can.
  const compact = isCompact();
  const levels = Array.from({ length: ZOOM_MAX - ZOOM_MIN + 1 }, (_, i) => ZOOM_MIN + i);
  const room = compact ? 0.92 : 0.9;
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
  const L = cur() || S.layers.master;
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
  clampView();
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

/**
 * Checker cell in device px, sized in sprite pixels: one check per sprite pixel, so the checker
 * lines up with the art and every erased pixel shows the backdrop; never finer than 4 device px.
 */
function checkerCell(sc) {
  if (sc >= 4) return Math.round(sc);
  return Math.max(4, Math.round(sc * Math.ceil(4 / Math.max(sc, 0.25))));
}

const checkers = new Map();   // cell size -> CanvasPattern
function checkerPattern(cell) {
  if (checkers.has(cell)) return checkers.get(cell);
  const c = document.createElement('canvas');
  c.width = cell * 2;
  c.height = cell * 2;
  const g = c.getContext('2d');
  g.fillStyle = CHECKER_TONES[0];
  g.fillRect(0, 0, cell * 2, cell * 2);
  g.fillStyle = CHECKER_TONES[1];
  g.fillRect(cell, 0, cell, cell);
  g.fillRect(0, cell, cell, cell);
  const pattern = ctx.createPattern(c, 'repeat');
  checkers.set(cell, pattern);
  return pattern;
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
    if (!issue || issue.rule === 'empty' || !Array.isArray(issue.pixels) || !issue.pixels.length) return;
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
  ctx.fillStyle = checkerPattern(checkerCell(pxScale()));
  ctx.fillRect(x - S.view.ox, y - S.view.oy, w, hh);
  ctx.restore();
}

/** Play: the current animation frame fills the canvas; nothing else is drawn while it plays. */
function drawPlayback(L) {
  const list = playable();
  if (!list.length) return false;
  const f = list[S.playIdx % list.length];
  const sc = pxScale();
  const { ox, oy } = S.view;
  const W = Math.round(f.bmp.width * sc), H = Math.round(f.bmp.height * sc);
  ctx.imageSmoothingEnabled = sc < 1;
  paintBackdrop(ox, oy, Math.round(L.w * sc), Math.round(L.h * sc));
  ctx.drawImage(f.bmp, ox, oy, W, H);
  ctx.strokeStyle = 'rgba(94,230,200,0.7)';
  ctx.lineWidth = 1;
  ctx.strokeRect(ox - 0.5, oy - 0.5, Math.round(L.w * sc) + 1, Math.round(L.h * sc) + 1);
  return true;
}

function draw(now) {
  const cw = canvas.width, ch = canvas.height;
  ctx.setTransform(1, 0, 0, 1, 0, 0);
  ctx.imageSmoothingEnabled = false;
  ctx.globalAlpha = 1;
  ctx.fillStyle = CANVAS_COLORS.bg;
  ctx.fillRect(0, 0, cw, ch);
  // While the active layer's buffer is still loading, the master stands in so the canvas never blanks.
  const L = cur() || (S.mode === 'master' && S.stack ? S.layers.master : null) || null;
  syncSwapPill();   // follows candidate peeks, which come and go between palette-panel syncs
  if (!L) return;
  if (S.playing && drawPlayback(L)) return;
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

  // Gameplay boxes (Boxes tab)
  if (S.mode === 'boxes') boxes.draw(ctx, ox, oy, sc, Math.max(1, Math.round(dpr())));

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
    ctx.fillStyle = S.bg === 'light' || S.bg === 'checker' ? 'rgba(0,0,0,0.13)' : 'rgba(255,255,255,0.07)';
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
  ctx.strokeStyle = CANVAS_COLORS.frame;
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

  // Compare wipe: the divider, its grab handle and a label on each side, so it reads as a comparison
  // (candidate | now) and never as a stray line on the art.
  if (wipeX !== null) {
    const x0 = wipeX - Math.floor(lw / 2), top = oy - 6 * lw, tall = H + 12 * lw;
    const cy = Math.round(oy + H / 2);
    ctx.fillStyle = 'rgba(0,0,0,0.85)';
    ctx.fillRect(x0 - lw, top, 3 * lw, tall);
    ctx.fillRect(x0 - 7 * lw, cy - 9 * lw, 15 * lw, 18 * lw);
    ctx.fillStyle = '#5ee6c8';
    ctx.fillRect(x0, top, lw, tall);
    ctx.fillRect(x0 - 6 * lw, cy - 8 * lw, 13 * lw, 16 * lw);
    ctx.fillStyle = '#05241e';
    for (const dx of [-3, 2]) ctx.fillRect(x0 + dx * lw, cy - 4 * lw, lw, 8 * lw);
    const label = (text, right) => {
      ctx.font = `600 ${11 * lw}px ${getComputedStyle(document.body).fontFamily}`;
      const tw = Math.ceil(ctx.measureText(text).width) + 12 * lw, th = 18 * lw;
      const lx = right ? x0 + 6 * lw : x0 - 6 * lw - tw;
      // Above the art when there is room, else just inside its top edge.
      const ly = top - th - 4 * lw >= 2 * lw ? top - th - 4 * lw : Math.max(2 * lw, oy + 4 * lw);
      ctx.fillStyle = right ? 'rgba(15,17,23,0.9)' : '#5ee6c8';
      ctx.fillRect(lx, ly, tw, th);
      ctx.fillStyle = right ? '#e8ebf3' : '#05241e';
      ctx.textBaseline = 'middle';
      ctx.fillText(text, lx + 6 * lw, ly + th / 2 + lw);
    };
    label(`Candidate ${S.peekPin.index}`, false);
    label('Now', true);
  }

  // Brush cursor
  if (S.hover && !S.pan && !S.spaceDown && S.mode !== 'boxes') {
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
  $('preview-box').dataset.bg = S.bg;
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
  // The chosen scale, or the largest whole scale that still fits the floating card; a scene larger
  // than the card at 1x shrinks to fit (it is an overview).
  const stage = $('stage');
  const maxW = Math.max(64, Math.min(360, stage.clientWidth * 0.45) - 28);
  const maxH = Math.max(48, stage.clientHeight * 0.44 - 48);
  let k = Math.min(S.previewScale, Math.floor(maxW / pw), Math.floor(maxH / ph));
  if (k < 1) k = Math.min(maxW / pw, maxH / ph);
  preview.style.width = `${Math.max(1, Math.round(pw * k))}px`;
  preview.style.height = `${Math.max(1, Math.round(ph * k))}px`;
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
    } else if (now - S.playAt >= timeline.delayAt(S.playIdx % list.length)) {
      S.playAt = now;
      S.playIdx = (S.playIdx + 1) % list.length;
      renderTimelineState();
      drawPreview();
      needsDraw = true;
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

/** Drawing tools in rail order; `group` separators split draw / shape / select / AI. */
const TOOLS = [
  { id: 'pencil', key: 'B', group: 'draw', label: 'Pencil', tip: 'Pencil' },
  { id: 'eraser', key: 'E', group: 'draw', label: 'Eraser', tip: 'Eraser: makes pixels transparent' },
  { id: 'fill', key: 'G', group: 'draw', label: 'Fill', tip: 'Fill: a connected area of one color' },
  { id: 'shade', key: 'U', group: 'draw', label: 'Shade', tip: 'Shade: one ramp step darker per stroke; right-drag lightens' },
  { id: 'line', key: 'L', group: 'shape', label: 'Line', tip: 'Line' },
  { id: 'rect', key: 'R', group: 'shape', label: 'Rectangle', tip: 'Rectangle: F toggles filled, Shift for a square' },
  { id: 'ellipse', key: 'C', group: 'shape', label: 'Ellipse', tip: 'Ellipse: F toggles filled, Shift for a circle' },
  { id: 'select', key: 'Q', group: 'select', label: 'Select', tip: 'Select: drag a box, drag inside to move; copy, paste, flip' },
  { id: 'move', key: 'W', group: 'select', label: 'Move', tip: 'Move: drag the whole layer; arrows nudge 1 px, Shift+arrows 8 px' },
  { id: 'eyedropper', key: 'I', group: 'select', label: 'Eyedropper', tip: 'Eyedropper: or hold Alt with any tool' },
  { id: 'mask', key: 'M', group: 'ai', label: 'Mask', tip: 'Mask: paint the region Repaint region regenerates; right-drag erases' },
  { id: 'pin', key: 'P', group: 'ai', label: 'Pin', tip: 'Pin: protect pixels from AI regeneration; right-drag unpins' },
];

/** Which tool options apply: brush size, pixel-perfect, mirror, filled, dither. */
const TOOL_OPTIONS = {
  pencil: ['size', 'perfect', 'mirror', 'dither'],
  eraser: ['size', 'perfect', 'mirror'],
  fill: ['mirror', 'dither'],
  shade: ['size', 'mirror'],
  line: ['size', 'mirror', 'dither'],
  rect: ['mirror', 'filled', 'dither'],
  ellipse: ['mirror', 'filled', 'dither'],
  move: [],
  select: [],
  eyedropper: [],
  mask: ['size', 'mirror', 'mask'],
  pin: ['size', 'mirror'],
};

function renderTools() {
  const box = clear($('tools'));
  let group = null;
  for (const t of TOOLS) {
    if (group && t.group !== group) box.append(h('span', { class: 'tool-sep', 'aria-hidden': 'true' }));
    group = t.group;
    box.append(h('button', {
      class: 'tool',
      dataset: { tool: t.id, tip: `${t.tip} (${t.key})` },
      'aria-label': `${t.label} (${t.key})`,
      onclick: () => setTool(t.id),
    }, icon(t.id, 20), h('kbd', null, t.key)));
  }
  // Compact quick-bar: the essentials, reachable without opening the Tools drawer.
  const quick = clear($('qb-tools'));
  for (const id of QUICK_TOOLS) {
    const t = TOOLS.find((q) => q.id === id);
    quick.append(h('button', {
      class: 'qb-btn',
      dataset: { tool: t.id },
      'aria-label': t.label,
      onclick: () => setTool(t.id),
    }, icon(t.id, 20)));
  }
  clear($('qb-undo')).append(icon('undo', 20));
  clear($('qb-redo')).append(icon('redo', 20));
}

const QUICK_TOOLS = ['pencil', 'eraser', 'fill', 'eyedropper', 'select'];

/** Show the active tool's own options in the options bar; every other control steps aside. */
function syncToolOptions() {
  const t = TOOLS.find((x) => x.id === S.tool);
  $('opt-tool-name').textContent = t ? t.label : '';
  const opts = new Set(TOOL_OPTIONS[S.tool] || []);
  $('opt-size-group').hidden = !opts.has('size');
  $('tg-perfect').hidden = !opts.has('perfect');
  $('tg-mirror').hidden = !opts.has('mirror');
  $('tg-fill').hidden = !opts.has('filled');
  $('tg-dither').hidden = !opts.has('dither');
  $('dither-opts').hidden = !(opts.has('dither') && S.dither);
  $('mask-opts').hidden = !(opts.has('mask') || S.ai.mode === 'inpaint') || !S.name;
  // The Boxes tab edits boxes, not pixels: the painting tools and their options step aside.
  $('tool-options').hidden = S.mode === 'boxes';
  $('app').dataset.mode = S.mode;
  canvas.style.cursor = S.mode === 'boxes' ? 'crosshair' : cursorFor(S.tool);
}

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
  for (const id of ['left', 'toolrail']) {
    $(id).addEventListener('click', (ev) => {
      if (ev.target.closest('.asset-item, .tool')) setDrawer(null);
    });
  }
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
    setDrawer('right');
    $('palette-panel').scrollIntoView?.({ block: 'start' });
  };
}

function setTool(id) {
  if (S.tool === 'select' && id !== 'select') selEnd(true);   // leaving the marquee commits it
  if (S.playing && id !== S.tool) togglePlay();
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

/** Sprite coordinates (fractional) under a pointer event: the box editor grabs edges between pixels. */
function eventToSprite(ev) {
  const [cx, cy] = eventToCanvas(ev);
  const sc = pxScale();
  return [(cx - S.view.ox) / sc, (cy - S.view.oy) / sc];
}

function beginStroke(ev) {
  if (!S.name) return;
  if (S.mode === 'boxes') {
    if (ev.button !== 0) return;
    const [fx, fy] = eventToSprite(ev);
    const st = boxes.begin(fx, fy, ev);
    if (st) S.stroke = st;
    return;
  }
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
    size: tool === 'rect' || tool === 'ellipse' || tool === 'fill' || tool === 'move' ? 1 : S.size,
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
  else if (tool === 'move') st.move = true;
  else if (tool === 'rect' || tool === 'ellipse') plot(st, x, y);
  else if (st.pp) strokePoint(st, x, y);
  else stamp(st, x, y);
  target.bump();
  redraw();
}

function moveStroke(ev) {
  const st = S.stroke;
  if (!st) return;
  if (st.boxes) {
    const [fx, fy] = eventToSprite(ev);
    boxes.move(st, fx, fy);
    return;
  }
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
  } else if (st.tool === 'rect' || st.tool === 'ellipse') {
    t.data.set(st.snapshot);
    // Shift keeps the box square: a square or a circle.
    let [ex, ey] = [x, y];
    if (ev.shiftKey) {
      const d = Math.max(Math.abs(x - st.x0), Math.abs(y - st.y0));
      ex = st.x0 + Math.sign(x - st.x0 || 1) * d;
      ey = st.y0 + Math.sign(y - st.y0 || 1) * d;
    }
    (st.tool === 'rect' ? rectPixels : ellipsePixels)(st.x0, st.y0, ex, ey, S.rectFill, (px, py) => plot(st, px, py));
  } else if (st.move) {
    const L = t.layer;
    const bpp = L && L.type === 'index' ? 1 : 4;
    const dx = x - st.x0, dy = y - st.y0;
    t.data.set((S.tiled ? shiftWrap : shiftClear)(st.snapshot, t.w, t.h, dx, dy, bpp));
    st.moved = [dx, dy];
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
    if (st.boxes) {
      run(null, () => boxes.end(st, cancel));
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

/** Move the whole edited layer by (dx, dy): what leaves the canvas is dropped (wrapped in the tiled view). */
function nudgeLayer(dx, dy) {
  const target = strokeTarget('move', false);
  if (!target || !target.layer) return;
  const L = target.layer;
  if (L.conflict) {
    toast('Resolve the conflict banner first', 'warn');
    return;
  }
  if (hiddenLayerBlocks(L)) return;
  const bpp = L.type === 'index' ? 1 : 4;
  const next = (S.tiled ? shiftWrap : shiftClear)(L.data.slice(), L.w, L.h, dx, dy, bpp);
  if (buffersEqual(next, L.data)) return;
  L.data.set(next);
  target.bump();
  queueSave(L);
  redraw();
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

/** Status bar: the pixel under the pointer, its color (or part / pin state), and the selection size. */
function updateHud(ev) {
  const L = viewLayer();
  const hud = $('hud');
  const swatch = $('sb-color').querySelector('i');
  const setColor = (rgb, text) => {
    hud.textContent = text;
    swatch.classList.toggle('transparent', !rgb);
    swatch.style.background = rgb ? inkHex(rgb) : '';
    swatch.hidden = text === '';
  };
  $('sb-size').textContent = S.sel ? `Selection ${S.sel.w}×${S.sel.h}` : (L ? `${L.w}×${L.h}` : '');
  if (!L || !ev) {
    $('sb-cursor').textContent = '–';
    setColor(null, '');
    return;
  }
  const [x, y] = eventToPixel(ev);
  if (x < 0 || y < 0 || x >= L.w || y >= L.h) {
    $('sb-cursor').textContent = '–';
    setColor(null, '');
    return;
  }
  $('sb-cursor').textContent = `${x}, ${y}`;
  const i = y * L.w + x;
  if (L.type === 'index') {
    const p = partsList().find((q) => q.id === L.data[i]);
    setColor(L.data[i] ? (p ? p.color : partColor(L.data[i])) : null, L.data[i] ? `part ${L.data[i]}${p ? ` ${p.name}` : ''}` : 'no part');
  } else if (L.kind === 'pins') {
    setColor(null, L.data[i * 4 + 3] >= 128 ? 'pinned' : 'not pinned');
  } else if (L.data[i * 4 + 3]) {
    const rgb = [L.data[i * 4], L.data[i * 4 + 1], L.data[i * 4 + 2]];
    setColor(rgb, inkHex(rgb));
  } else {
    setColor(null, 'transparent');
  }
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
    clampView();
    if (zoomed) syncUI();
    redraw();
  };

  canvas.addEventListener('pointerdown', (ev) => {
    canvas.focus({ preventScroll: true });
    // A press on a playing canvas stops playback; it never paints onto the frame being shown.
    if (S.playing && ev.button !== 1 && !S.spaceDown) {
      ev.preventDefault();
      togglePlay();
      return;
    }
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
      clampView();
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

  // Ctrl / Cmd + wheel (and a trackpad pinch, which arrives as one) zooms around the pointer; a plain
  // wheel or a two-finger trackpad swipe pans, Shift + wheel pans sideways.
  let wheelAcc = 0;
  canvas.addEventListener('wheel', (ev) => {
    ev.preventDefault();
    const unit = ev.deltaMode === 1 ? 33 : ev.deltaMode === 2 ? canvas.clientHeight : 1;
    if (ev.ctrlKey || ev.metaKey || ev.altKey) {
      wheelAcc += ev.deltaY * unit;
      if (Math.abs(wheelAcc) < 40) return;
      const dir = wheelAcc < 0 ? 1 : -1;
      wheelAcc = 0;
      const [cx, cy] = eventToCanvas(ev);
      stepZoom(dir, cx, cy);
      return;
    }
    if (!cur()) return;
    const r = canvas.getBoundingClientRect();
    const k = r.width ? canvas.width / r.width : 1;
    let dx = ev.deltaX * unit, dy = ev.deltaY * unit;
    if (ev.shiftKey && !dx) [dx, dy] = [dy, 0];
    S.view.ox = Math.round(S.view.ox - dx * k);
    S.view.oy = Math.round(S.view.oy - dy * k);
    S.view.auto = false;
    clampView();
    redraw();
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

/** Lint rule ids in plain words (the id stays on the item as `data-rule`). */
const RULE_NAMES = {
  empty: 'Nothing painted yet',
  alpha: 'Half-transparent pixels',
  draft: 'Shape differs from the draft',
  pose_match: 'Pose differs from the draft',
  silhouette: 'Shape differs from the draft',
  jaggies: 'Uneven line steps',
  key_fringe: 'Background color left on the edges',
  key_residue: 'Background color left in the sprite',
  max_colors: 'Too many colors',
  color_budget: 'Too many colors',
  orphan_pixels: 'Stray single pixels (orphans)',
  orphan_ratio: 'Looks noisy',
  noise: 'Looks noisy',
  palette: 'Colors outside the palette',
  palette_fit: 'The palette cannot hold this art',
  ramp_harmony: 'Muddy shading ramps',
  size: 'Unexpected canvas size',
  stray: 'Stray pixels away from the sprite',
  interior_black: 'Black pixels inside the sprite',
  frame_border: 'A frame or border around the art',
  ground_shadow: 'Shadow baked in under the feet',
  double_outline: 'Doubled outline',
  fidelity: 'Lost detail from the render',
  dither: 'Dither pattern',
  dither_pattern: 'Dither pattern',
  subject_fill: 'Too much empty space around the art',
  value_structure: 'Flat or crushed shading',
  value_steps: 'Flat shading',
  detail_loss: 'Too much detail was squeezed out',
  sharpness: 'Soft or smeared compared to the render',
  bg_shape: 'Kept a backdrop shape behind the subject',
};
/** Rules that describe drift from the pose draft: advice, never a reason to call the art broken. */
const ADVISORY_RULES = new Set(['draft', 'pose_match', 'silhouette']);
const ruleName = (rule) => RULE_NAMES[rule] || (rule ? rule.replace(/_/g, ' ').replace(/^./, (c) => c.toUpperCase()) : 'Issue');

/** Presentation state of a lint report: none / empty / attention / ready. */
function lintState(r) {
  if (!r) return { state: 'none', blocking: [], advisory: [] };
  const errors = (r.errors || []).map((e) => (typeof e === 'string' ? { rule: 'error', msg: e } : e));
  const m = r.metrics || {};
  const empty = m.opaque_pixels === 0 || errors.some((e) => e.rule === 'empty');
  const blocking = errors.filter((e) => e.rule !== 'empty' && !ADVISORY_RULES.has(e.rule));
  const advisory = errors.filter((e) => ADVISORY_RULES.has(e.rule));
  if (empty || r.state === 'empty') return { state: 'empty', blocking: [], advisory: [] };
  // The server's own verdict when it gives one; drift from the pose draft alone is never "attention".
  if (r.state === 'ready' || r.state === 'attention') {
    const state = r.state === 'attention' && !blocking.length && advisory.length ? 'ready' : r.state;
    return { state, blocking, advisory };
  }
  return { state: blocking.length ? 'attention' : 'ready', blocking, advisory };
}

function renderLint() {
  const r = S.lint;
  const badge = $('lint-badge');
  const list = clear($('lint-list'));
  const showMeters = r && typeof r.has_draft === 'boolean' ? r.has_draft : assetHasDraft();
  $('meter-iou').hidden = !showMeters;
  $('meter-miou').hidden = !showMeters;
  const { state, blocking, advisory } = lintState(r);
  badge.dataset.state = state;
  if (state === 'none') {
    badge.textContent = '—';
    $('lint-colors').textContent = '';
    setMeter('iou-val', 'iou-fill');
    setMeter('miou-val', 'miou-fill');
    return;
  }
  const m = r.metrics || {};
  const bits = [];
  if (typeof m.colors === 'number') bits.push(plural(m.colors, 'color'));
  if (typeof m.opaque_pixels === 'number') bits.push(`${m.opaque_pixels} px`);
  badge.textContent = { empty: 'Empty', attention: 'Needs attention', ready: 'Ready' }[state];
  $('lint-colors').textContent = state === 'attention' ? plural(blocking.length, 'problem') : bits.join(' · ');
  setMeter('iou-val', 'iou-fill', m.draft_iou, 0.6);
  setMeter('miou-val', 'miou-fill', m.draft_iou_mirrored);
  $('miou-fill').classList.toggle('low', typeof m.draft_iou === 'number' && typeof m.draft_iou_mirrored === 'number' && m.draft_iou_mirrored > m.draft_iou + 0.08);

  if (state === 'empty') {
    list.append(h('div', { class: 'lint-ok' }, 'Nothing to check yet. Paint, pick a pose in the Draft tab, or generate.'));
    return;
  }

  const item = (issue, kind) => {
    const text = typeof issue === 'string' ? { rule: kind === 'err' ? 'error' : 'warning', msg: issue } : issue;
    const n = Array.isArray(text.pixels) ? text.pixels.length : 0;
    const el = h('button', {
      class: `lint-item${kind === 'err' ? '' : ' warn'}${kind === 'quality' ? ' quality' : ''}`,
      dataset: { kind, rule: text.rule || '', ...(n ? { tip: 'Click to show these pixels on the canvas' } : {}) },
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
      h('span', { class: 'rule' }, `${ruleName(text.rule)}${n ? ` · ${n} px` : ''}`),
      h('span', { class: 'msg' }, text.msg || text.message || ''),
    );
    return el;
  };
  blocking.forEach((e) => list.append(item(e, 'err')));
  advisory.forEach((e) => list.append(item(e, 'warn')));
  (r.warnings || []).forEach((e) => list.append(item(e, 'warn')));
  if (!blocking.length && !advisory.length && !(r.warnings || []).length) list.append(h('div', { class: 'lint-ok' }, 'No problems found. Ready to export.'));

  // Advisory craft checks: same click-to-focus overlay, never part of the state above.
  const q = S.quality;
  if (!q) return;
  const issues = Array.isArray(q.issues) ? q.issues : [];
  list.append(h('div', { class: 'sub lint-sub', id: 'quality-head' },
    h('span', null, 'Craft checks'),
    h('span', { class: 'mono', id: 'quality-score' }, typeof q.score === 'number' ? `${q.score.toFixed(1)} / 10` : '')));
  issues.forEach((e) => list.append(item(e, 'quality')));
  if (!issues.length) list.append(h('div', { class: 'lint-ok', id: 'quality-ok' }, 'No craft issues.'));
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
  toast('Auto-fix done');
}

async function addOutline() {
  if (!S.name) return;
  await flushSaves();
  const name = S.name;
  const res = await withFlatten((on_layers) => postOutline(name, { on_layers }));
  if (res === null) return;
  await reloadEverything();
  if (res && res.lint) setLint(res.lint);
  toast('Outline added');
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

let doctorSeq = 0;
async function checkDoctor() {
  const pill = $('doctor-pill');
  const seq = ++doctorSeq;
  if (!S.doctor) {
    pill.dataset.state = 'unknown';
    pill.textContent = 'Checking ComfyUI…';
  }
  $('btn-doctor').disabled = true;
  try {
    const d = await api('/api/doctor?preset=all');
    if (seq === doctorSeq) S.doctor = d;
  } catch {
    if (seq === doctorSeq) S.doctor = { reachable: false, failed: true };
  } finally {
    if (seq === doctorSeq) $('btn-doctor').disabled = false;
  }
  renderDoctor();
  renderAiState();
  return S.doctor;
}

/** Plain-language state of the AI backend for the pill, the status bar and the error card. */
function doctorState(d = S.doctor) {
  if (!d) return { state: 'unknown', label: 'Checking ComfyUI…' };
  if (!d.reachable) return { state: 'offline', label: d.failed ? 'Studio server did not answer' : 'ComfyUI is not running' };
  const presets = Object.entries(d.presets || {});
  const ok = presets.filter(([, v]) => presetOk(v)).length;
  if (!presets.length || ok === presets.length) return { state: 'ready', label: 'ComfyUI ready' };
  return { state: 'partial', label: ok ? `ComfyUI ready, ${ok} of ${presets.length} presets` : 'ComfyUI is missing models' };
}

/** The doctor's own start / install advice, without code fences. */
const doctorHints = (d = S.doctor) => (d && Array.isArray(d.hints) ? d.hints : [])
  .map((x) => (typeof x === 'string' ? x : '')).filter(Boolean);

function renderDoctor() {
  const d = S.doctor;
  const pill = $('doctor-pill');
  const detail = clear($('doctor-detail'));
  const st = doctorState(d);
  pill.dataset.state = st.state;
  pill.textContent = st.label;
  const sb = $('sb-comfy');
  sb.dataset.state = st.state;
  sb.lastElementChild.textContent = st.state === 'ready' ? 'ComfyUI ready' : st.state === 'offline' ? 'ComfyUI offline' : st.state === 'partial' ? 'ComfyUI partial' : 'ComfyUI';
  renderPresetOptions();
  if (!d) return;
  if (!d.reachable) {
    const hint = doctorHints(d)[0];
    const cmd = hint && /`([^`]+)`/.exec(hint);
    const url = d.comfy_url || S.info.comfy_url;
    // Compact, so the prompt and Generate still fit a 657 px window: what to run, and a copy button.
    const card = h('div', { class: 'offline-card', dataset: { tip: 'Painting, checks, animation and export work without ComfyUI' } },
      h('span', null, cmd ? 'Start it, then press Recheck:' : 'Start ComfyUI, then press Recheck.'),
      cmd ? h('span', { class: 'cmd-row' }, h('code', null, cmd[1]), h('button', {
        class: 'btn icon sm', 'aria-label': 'Copy the command', dataset: { tip: 'Copy the command' },
        onclick: async () => {
          try {
            await navigator.clipboard.writeText(cmd[1]);
            toast('Command copied');
          } catch {
            toast('Copy is not available here; select the command instead', 'warn');
          }
        },
      }, icon('copy', 16))) : null);
    pill.dataset.tip = `${url ? `Looking for ComfyUI at ${url}. ` : ''}Painting, checks, animation and export work without it.`;
    detail.append(card);
    return;
  }
  const presets = Object.entries(d.presets || {});
  if (presets.some(([, v]) => !presetOk(v))) {
    detail.append(h('div', { class: 'chips' }, ...presets.map(([name, v]) => h('span', { class: 'chip', dataset: { ok: String(presetOk(v)), tip: presetOk(v) ? `${name}: ready` : `${name}: not ready` } }, name))));
    const missing = d.missing_models || [];
    const names = (Array.isArray(missing) ? missing : Object.keys(missing))
      .map((m) => (typeof m === 'string' ? m : (m && (m.name || m.filename || m.path)) || ''))
      .filter(Boolean);
    if (names.length) detail.append(h('span', { class: 'hintline' }, `Missing: ${nameList(names, 3)}`));
    const cmds = Array.isArray(d.setup_commands) ? d.setup_commands.filter(Boolean) : [];
    if (cmds.length) {
      for (const setupCmd of cmds.slice(0, 2)) {
        detail.append(h('div', { class: 'offline-card' },
          h('span', null, 'Download missing models, then press Recheck:'),
          h('span', { class: 'cmd-row' }, h('code', null, setupCmd), h('button', {
            class: 'btn icon sm', 'aria-label': 'Copy the setup command', dataset: { tip: 'Copy the setup command' },
            onclick: async () => {
              try {
                await navigator.clipboard.writeText(setupCmd);
                toast('Setup command copied');
              } catch {
                toast('Copy is not available here; select the command instead', 'warn');
              }
            },
          }, icon('copy', 16)))));
      }
    } else {
      for (const hint of doctorHints(d).slice(0, 2)) detail.append(h('span', { class: 'hintline' }, hint.replace(/`/g, '')));
    }
  }
}

/** Offer only the presets this server knows (a removed preset is never sent). */
function renderPresetOptions() {
  const sel = $('ai-preset');
  const known = S.doctor && S.doctor.presets && typeof S.doctor.presets === 'object' ? Object.keys(S.doctor.presets) : null;
  if (!known || !known.length) return;
  const have = [...sel.options].map((o) => o.value);
  if (have.join() === known.join()) return;
  const keep = sel.value;
  clear(sel).append(...known.map((p) => h('option', { value: p }, p)));
  sel.value = known.includes(keep) ? keep : (known.includes('kleinedit') ? 'kleinedit' : known[0]);
}

function setAiMode(mode) {
  const preset = $('ai-preset');
  // Mask repaint cannot use the text-to-image preset: remember that choice and restore it afterwards.
  if (mode === 'inpaint' && S.ai.mode === 'gen') S.ai.genPreset = preset.value === 'style' ? 'style' : null;
  S.ai.mode = mode;
  if (mode === 'inpaint') {
    ensureMask();
    if (S.name && S.tool !== 'mask') setTool('mask');   // repainting starts with painting the region
  } else if (S.ai.genPreset) {
    preset.value = S.ai.genPreset;
    S.ai.genPreset = null;
  }
  renderAiState();
  syncToolOptions();
  redraw();
}

const artTypes = () => (Array.isArray(S.info.art_types) && S.info.art_types.length ? S.info.art_types : DEFAULT_ART_TYPES)
  .filter((t) => t && typeof t.id === 'string');

const assetHasDraft = () => !!((S.detail && S.detail.has_draft) || (S.layers.draft && S.layers.draft.exists));

function renderArtTypeOptions() {
  const sel = $('ai-art-type');
  const keep = sel.value;
  clear(sel).append(
    h('option', { value: '' }, 'Custom'),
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
    $('ai-metric').value = 'oklab';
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
  // When ComfyUI is ready the status bar says so: the pane keeps its room for the prompt.
  $('ai-status-row').hidden = doctorState().state === 'ready' && !$('doctor-detail').childElementCount;
  $('wrap-use-draft').hidden = mode !== 'gen' || presetSel.value === 'style';
  // Only the draft-guided edit preset can lock its look to another asset.
  $('wrap-ref-asset').hidden = mode !== 'gen' || presetSel.value !== 'kleinedit';
  const autoColors = $('ai-colors').value;
  const palText = autoColors ? `an automatic ${autoColors}-color palette` : "the asset's palette";

  const hint = $('ai-hint');
  const useDraft = assetHasDraft() && $('ai-use-draft').checked;
  // Without a draft the backend derives the pose from master.png, as long as it has pixels.
  const fromMaster = !useDraft && masterHasPixels();
  const offline = !!S.doctor && !S.doctor.reachable && !S.doctor.failed;
  let block = '';
  hint.classList.remove('warn');
  if (!S.name) block = 'Open an asset first.';
  else if (mode === 'inpaint' && n === 0) block = 'Paint the region to repaint with the Mask tool (M).';
  else if (mode === 'gen' && !useDraft && !fromMaster && presetSel.value !== 'style') block = 'This preset follows a pose. Pick one in the Draft tab, or paint something first.';
  else if (offline) block = 'ComfyUI is not running. Start it, then press Recheck.';

  if (block) {
    hint.textContent = offline && !n && mode === 'gen' && S.name ? '' : block;   // the offline card already says it
    hint.classList.add('warn');
  } else {
    hint.textContent = mode === 'gen'
      ? (presetSel.value === 'style'
        ? `Makes new art from your prompt, in ${palText}.`
        : `Makes new art in the ${fromMaster ? "artwork's" : "draft's"} pose, in ${palText}.`)
      : `Repaints the ${n} masked pixels; everything else stays as it is.`;
  }
  $('btn-generate').disabled = !!block || jobRunning();
  setButton($('btn-generate'), 'sparkles', jobRunning() ? 'Working…' : (mode === 'gen' ? 'Generate' : 'Repaint region'));
  $('btn-cancel-job').disabled = !jobRunning();
  $('mask-opts').hidden = !(S.tool === 'mask' || mode === 'inpaint') || !S.name;
}

function parseSeed() {
  const raw = $('ai-seed').value.trim();
  if (!raw) return undefined;
  const n = Number(raw);
  return Number.isInteger(n) && n >= 0 ? n : undefined;
}

/**
 * Generate (or repaint) from the form. `opts`: `n` overrides the candidate count, `extra` adds job
 * parameters (the tray's Regenerate sharper), `freshSeed` ignores a fixed seed (Try 4 more).
 */
async function startJob(opts = {}) {
  if (!S.name || jobRunning()) return;
  await flushSaves();
  const mode = S.ai.mode;
  const body = {
    asset: S.name,
    prompt: $('ai-prompt').value.trim(),
    preset: $('ai-preset').value,
    n: Math.max(1, Math.min(4, Number(opts.n) || S.ai.n)),
  };
  const seed = opts.freshSeed ? undefined : parseSeed();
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
    // The second clean-up pass is automatic where it helps (the server's default); the tray offers
    // Regenerate sharper when a run still came out soft.
    if (opts.extra) Object.assign(body, opts.extra);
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
  tray.reset();
  const asset = S.name;
  // The tray compares against the draft and shows how many pinned pixels a candidate keeps: load both.
  Promise.all([assetHasDraft() ? ensureLayer('draft') : null, ensureLayer('pins')].map((p) => Promise.resolve(p).catch(() => null)))
    .then(() => { if (asset === S.name) { tray.refresh(); tray.syncPins(); } });
  setJob({ status: 'queued', stage_label: 'Checking ComfyUI', progress: null, asset, mode, t0: performance.now() }, true);
  // The backend may have gone away since the AI tab opened: ask again before queueing anything.
  const doctor = await checkDoctor();
  if (asset !== S.name) return;
  if (!doctor || !doctor.reachable) {
    setJob({ status: 'failed', failure: { type: 'BackendUnavailable', code: 'backend_unreachable', msg: (doctor && doctor.failure && doctor.failure.msg) || 'ComfyUI is not reachable' } });
    return;
  }
  setJob({ stage_label: 'Queued' });
  try {
    const job = await api(`/api/jobs/${mode}`, { body });
    setJob({ ...job, id: job.job_id || job.id, asset, mode });
    pollJob();
  } catch (err) {
    setJob({ status: 'failed', failure: { type: err.type || 'RequestError', msg: errText(err), hint: err.error && err.error.hint } });
  }
}

/**
 * Try again: the same request once more. A job the server ran (and failed) is retried by the server
 * with the same parameters and mask; a request that never reached it is sent again from the form.
 */
async function retryJob(params = {}) {
  const job = S.job;
  if (!job || !job.id || !S.name || job.asset !== S.name) return startJob({ extra: params.passes ? { passes: params.passes } : undefined });
  const asset = S.name;
  const doctor = await checkDoctor();
  if (asset !== S.name) return undefined;
  if (!doctor || !doctor.reachable) {
    setJob({ status: 'failed', failure: { type: 'BackendUnavailable', code: 'backend_unreachable', msg: (doctor && doctor.failure && doctor.failure.msg) || 'ComfyUI is not reachable' } });
    return undefined;
  }
  clearPeek();
  tray.reset();
  try {
    const next = await api(`/api/jobs/${encodeURIComponent(job.id)}/retry`, { method: 'POST', body: params && typeof params === 'object' ? params : {} });
    setJob({ ...next, id: next.job_id || next.id, asset, mode: job.mode, t0: performance.now() }, true);
    pollJob();
  } catch (err) {
    if (err.status === 404 || err.status === 405) return startJob();   // a server without /retry
    setJob({ status: 'failed', failure: { type: err.type || 'RequestError', msg: errText(err), hint: err.error && err.error.hint } });
  }
  return undefined;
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

/** A job's stage in words: the server's `stage_label` when it sends one, else read from its stage / message. */
function jobStageText(job) {
  if (typeof job.stage_label === 'string' && job.stage_label.trim()) return job.stage_label.trim();
  const n = Number(job.n || (job.params && job.params.n) || S.ai.n) || 1;
  const of = n > 1 ? ` of ${n}` : '';
  const raw = String(job.stage || job.message || job.status || '').trim();
  const m = /^(\w+)(?:\s+candidate\s+(\d+))?/i.exec(raw);
  const word = m ? m[1].toLowerCase() : '';
  const idx = m && m[2] ? ` ${m[2]}${of}` : '';
  const words = {
    queued: 'Waiting for the GPU', starting: 'Starting', submitted: `Rendering candidate${idx}`, sampling: `Rendering candidate${idx}`,
    rendering: `Rendering candidate${idx}`, rendered: `Cleaning up candidate${idx}`, decoding: `Decoding candidate${idx}`,
    pixelize: `Pixelizing candidate${idx}`, pixelizing: `Pixelizing candidate${idx}`, lint: `Checking candidate${idx}`,
    checking: `Checking candidate${idx}`, completed: 'Done', complete: 'Done', done: 'Done', failed: 'Failed', cancelled: 'Cancelled',
    canceled: 'Cancelled', running: 'Working',
  };
  if (words[word]) return words[word];
  return raw ? raw.charAt(0).toUpperCase() + raw.slice(1) : 'Working';
}

const fmtElapsed = (sec) => {
  const t = Math.max(0, Math.floor(sec));
  return `${Math.floor(t / 60)}:${String(t % 60).padStart(2, '0')}`;
};

/** Seconds the job has been running: the server's `elapsed_s` plus what passed since it said so. */
function jobElapsed(job) {
  if (typeof job.elapsed_s === 'number' && job._elapsedAt) return job.elapsed_s + (performance.now() - job._elapsedAt) / 1000;
  return job.t0 ? (performance.now() - job.t0) / 1000 : 0;
}

/**
 * A failure as one plain sentence plus what to do next. Raw exception text never shows here; it
 * stays in the Details disclosure.
 */
function failureCopy(f) {
  const type = String((f && f.type) || '');
  const msg = String((f && (f.msg || f.message)) || '');
  const hint = f && typeof f.hint === 'string' ? f.hint.replace(/`/g, '') : '';
  const doctorHint = doctorHints()[0];
  const cmd = doctorHint && /`([^`]+)`/.exec(doctorHint);
  const startHint = hint || (cmd ? `Start it with ${cmd[1]}, then press Recheck.` : 'Start ComfyUI, then press Recheck.');
  const code = String((f && f.code) || '');
  const started = f && typeof f.start_command === 'string' && f.start_command ? `Start it with ${f.start_command}, then press Recheck.` : '';
  if (f && typeof f.title === 'string' && f.title.trim() && !/Errno|Traceback|urlopen|<[a-z]/i.test(f.title)) {
    return { text: f.title.trim(), hint: hint || started };
  }
  if (code === 'backend_unreachable' || code === 'timeout') {
    return { text: 'ComfyUI is not responding, so nothing was generated.', hint: hint || started || 'Start ComfyUI, then press Recheck.' };
  }
  if (code === 'out_of_memory') return { text: 'The GPU ran out of memory.', hint: hint || 'Try fewer candidates or a smaller size, then try again.' };
  if (code === 'missing_model') return { text: 'A model this preset needs is missing.', hint: hint || 'Run mode8 setup for this preset, then press Recheck.' };
  if (/BackendUnavailable|BackendError|URLError|ConnectionError|ComfyUnavailable/i.test(type)
    || /not reachable|connection refused|urlopen|errno 111|econnrefused|timed out|timeout|unreachable/i.test(msg)) {
    return { text: 'ComfyUI is not responding, so nothing was generated.', hint: startHint };
  }
  if (/out of memory|memory fault|oom|hip error|cuda error/i.test(msg)) {
    return { text: 'The GPU ran out of memory.', hint: hint || 'Try fewer candidates or a smaller size, then try again.' };
  }
  if (/missing.*model|model.*missing|missing_models|checkpoint/i.test(msg) || /Model/i.test(type)) {
    return { text: 'A model this preset needs is missing.', hint: hint || (doctorHint || 'Run mode8 setup for this preset, then press Recheck.').replace(/`/g, '') };
  }
  if (/cancel/i.test(type) || /cancel/i.test(msg)) return { text: 'Cancelled.', hint: '' };
  if (/InputError|ValidationError/.test(type) && msg && !/[<>]|Errno|Traceback|File "/.test(msg)) {
    return { text: msg.charAt(0).toUpperCase() + msg.slice(1).replace(/\.?$/, '.'), hint };
  }
  return { text: 'Generation failed.', hint: hint || 'Press Try again. If it keeps failing, press Recheck to test ComfyUI.' };
}

let jobTimer = 0;

function setJob(patch, replace) {
  const prev = S.job || {};
  S.job = replace ? { ...patch } : { ...prev, ...patch };
  const job = S.job;
  if (!job.t0) job.t0 = prev.t0 || performance.now();
  if (typeof patch.elapsed_s === 'number') job._elapsedAt = performance.now();
  if (typeof job.step === 'number' && typeof job.total_steps === 'number' && !('progress' in patch)) {
    job.total = job.total_steps;
  }
  // The tray opens with one placeholder per candidate as soon as the job exists, and fills as each
  // candidate is scored (rendering is keyed by index, so streamed and final updates never duplicate).
  if (job.id && job.asset === S.name) tray.render(job);
  renderJob();
  renderAiState();
  clearInterval(jobTimer);
  if (jobRunning()) jobTimer = setInterval(renderJob, 500);   // the elapsed clock ticks between server events
}

/** The job card: stage, step, elapsed time and progress while it runs; a plain error card when it fails. */
function renderJob() {
  const job = S.job;
  const card = $('job-card');
  if (!job) {
    card.hidden = true;
    delete $('pane-ai').dataset.job;
    return;
  }
  card.hidden = false;
  const status = String(job.status || '').toLowerCase();
  const failed = status === 'error' || status === 'failed';
  const done = TERMINAL.has(status);
  const box = $('job-progress');
  const errBox = $('job-error');
  box.hidden = failed;
  errBox.hidden = !failed;
  $('pane-ai').dataset.job = failed ? 'failed' : (done ? 'done' : 'running');
  if (failed) {
    const f = job.failure && typeof job.failure === 'object' ? job.failure : { msg: job.failure || job.message || '' };
    const copy = failureCopy(f);
    $('job-error-msg').textContent = copy.text;
    $('job-error-hint').textContent = copy.hint;
    const raw = [[f.type, f.msg || f.message].filter(Boolean).join(': '), f.log_path ? `Log: ${f.log_path}` : ''].filter(Boolean).join('\n');
    $('job-error-raw').textContent = raw;
    $('job-error-details').hidden = !raw;
    $('btn-job-recheck').hidden = f.recheck === false;
    $('btn-job-retry').hidden = f.retryable === false;
    return;
  }
  const p = jobFraction(job);
  box.dataset.state = done ? (status.startsWith('cancel') ? 'cancelled' : 'done') : '';
  box.dataset.indeterminate = String(!done && p === null);
  $('job-fill').style.width = done ? '100%' : `${Math.round((p || 0) * 100)}%`;
  const stage = done ? (status.startsWith('cancel') ? 'Cancelled' : 'Done') : jobStageText(job);
  $('job-stage').textContent = stage;
  $('job-elapsed').textContent = fmtElapsed(done && job._final ? job._final : jobElapsed(job));
  const bits = [];
  const steps = typeof job.steps === 'number' ? job.steps : job.total_steps;
  const labelled = typeof job.stage_label === 'string' && /step/i.test(job.stage_label);
  if (!done && !labelled && typeof job.step === 'number' && typeof steps === 'number' && steps > 0) bits.push(`Step ${job.step} of ${steps}`);
  if (!done && p !== null) bits.push(`${Math.round(p * 100)}%`);
  if (!done && typeof job.eta_s === 'number' && job.eta_s > 0) bits.push(`about ${fmtElapsed(job.eta_s)} left`);
  const n = Array.isArray(job.candidates) ? job.candidates.length : 0;
  if (done && !status.startsWith('cancel') && n) {
    bits.push(tray.isOpen() ? `${plural(n, 'candidate')} under the canvas` : `${plural(n, 'candidate')} ready`);
  }
  // Warnings in plain words (no CLI flags); the tray shows them with the action that answers them.
  const warnings = (Array.isArray(job.warnings) ? job.warnings : [])
    .map((w) => (typeof w === 'string' ? plainWarning(w) : null)).filter(Boolean).map((w) => w.text);
  const text = [bits.join(' · '), ...(tray.isOpen() ? [] : warnings)].filter(Boolean).join('\n');
  const el = $('job-status');
  if (el.textContent !== text) el.textContent = text;
  el.classList.toggle('warn', !tray.isOpen() && warnings.length > 0);
  $('btn-show-tray').hidden = !(done && n && !tray.isOpen() && job.asset === S.name);
  tray.status();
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
  }, 1000);
}

async function finishJob() {
  clearTimeout(pollTimer);
  const job = S.job;
  if (!job || !job.id) return;
  job._final = jobElapsed(job);
  const status = String(job.status || '').toLowerCase();
  if (status === 'error' || status === 'failed') return;
  if (status === 'cancelled' || status === 'canceled') {
    setJob({ status: 'cancelled' });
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
  setJob({});
}

function candidateStats(c) {
  const o = c && typeof c === 'object' ? c : {};
  const lint = o.lint && typeof o.lint === 'object' ? o.lint : {};
  const metrics = o.metrics || lint.metrics || {};
  const first = (...vals) => vals.find((v) => v !== undefined && v !== null);
  return {
    iou: first(o.pose_match, o.draft_iou, o.iou, metrics.pose_match, metrics.draft_iou),
    pass: first(o.pass, lint.pass),
    score: first(o.score, o.total_score),
    rules: Array.isArray(o.failed_rules) ? o.failed_rules
      : (Array.isArray(lint.errors) ? lint.errors.map((e) => (typeof e === 'string' ? e : e && e.rule)).filter(Boolean) : []),
  };
}

/** The verdict line of a candidate tile in plain words, with the details in its tooltip. */
function candidateNote(c) {
  const st = candidateStats(c);
  const tip = [];
  if (typeof st.iou === 'number') tip.push(`Follows the pose ${Math.round(st.iou * 100)}%`);
  if (st.rules.length) tip.push(`Check: ${[...new Set(st.rules.map(ruleName))].join(', ')}`);
  if (st.pass === true) return { text: 'Passes checks', kind: 'ok', tip: tip.join('. ') };
  if (st.pass === false) return { text: 'Needs a look', kind: 'bad', tip: tip.join('. ') || 'Some checks did not pass' };
  return { text: '', kind: '', tip: tip.join('. ') };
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

/**
 * Pin a candidate ({bmp, index, card}) for compare, or unpin with null. Compare is a wipe on the
 * canvas: the candidate left of the divider, the current art right of it, starting half and half.
 */
function pinPeek(pin) {
  if (S.peekPin && S.peekPin.card) S.peekPin.card.removeAttribute('aria-current');
  S.peekPin = pin;
  S.peekHold = false;
  S.peek = pin ? pin.bmp : null;
  S.wipeDrag = null;
  if (pin) S.wipe = 50;
  else canvas.classList.remove('wipe-ready', 'wiping');
  if (pin) pin.card.setAttribute('aria-current', 'true');
  renderContext();
  redraw();
}

function clearPeek() {
  if (S.peek || S.peekPin) pinPeek(null);
}

/** Click on a candidate: compare it on the canvas, or stop comparing when it already is. */
function togglePin(pin) {
  const on = !(S.peekPin && S.peekPin.bmp === pin.bmp);
  // Compare is against the artwork: the Master tab shows what the candidate would replace.
  if (on && S.mode !== 'master') run(null, () => setMode('master'));
  pinPeek(on ? pin : null);
}

/** Hover peek: the whole candidate on the canvas while nothing is pinned for compare. */
function hoverPeek(bmp, on) {
  if (S.peekPin) return;
  if (on) S.peek = bmp;
  else if (S.peek === bmp) S.peek = null;
  redraw();
}

function setWipe(value) {
  S.wipe = Math.max(0, Math.min(100, Math.round(value) || 0));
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

/** Pinned pixels on the current asset (hand-painted pixels an accept keeps), or 0 when none are loaded. */
function pinCount() {
  const L = S.layers.pins;
  if (!L) return Number(S.detail && S.detail.pins_count) || 0;
  if (!L.exists && !L.dirty) return 0;
  let n = 0;
  for (let i = 3; i < L.data.length; i += 4) n += L.data[i] >= 128 ? 1 : 0;
  return n;
}

/** The pin line of a candidate tile: how many hand-painted pixels Use this keeps, with Clear pins. */
function pinsLine() {
  const n = pinCount();
  if (!n) return null;
  const keep = $('ai-respect-pins').checked;
  const kids = [h('span', null, keep ? `Keeps ${n} pinned px` : `Replaces ${n} pinned px`)];
  if (keep) {
    kids.push(h('button', {
      class: 'btn sm cand-clear-pins',
      dataset: { tip: 'Unpin every pixel so the candidate is used as it is (undoable)' },
      onclick: (ev) => {
        ev.stopPropagation();
        clearAllPins();
      },
    }, 'Clear pins'));
  }
  return kids;
}

function syncTrayPins() {
  tray.syncPins();
}

/** Unpin everything (one undoable save of the pins layer). */
function clearAllPins() {
  const L = S.layers.pins;
  if (!L) return;
  L.data.fill(0);
  L.rev++;
  queueSave(L);
  syncTrayPins();
  if (S.mode === 'pins') renderContext();
  redraw();
  toast('Pins cleared. Undo brings them back.');
}

/** Use this: the candidate becomes the artwork (one undoable step). Resolves true when it was used. */
async function useCandidate(job, index, button) {
  let ok = false;
  await run(button, async () => {
    if (!job || !job.id) return;
    await flushSaves();
    const accepted = await withFlatten((on_layers) => acceptCandidate(job.id, {
      index,
      respect_pins: $('ai-respect-pins').checked,
      expected_sha256: (S.detail && S.detail.master_sha256) || S.layers.master?.sha || undefined,
      on_layers,
    }));
    if (accepted === null) return;   // declined to flatten: the candidate stays in the tray
    ok = true;
    clearPeek();
    // An Auto Colors job writes palettes/<asset>_auto.gpl on accept: list it before the detail
    // reload, so the swap selector can follow the asset onto its new palette.
    await refreshPalettes().catch(() => {});
    await reloadEverything();
    if (S.mode !== 'master') await setMode('master');
    const others = (job.candidates || []).length > 1;
    tray.markUsed(index);
    tray.hide();
    renderJob();
    toast(`Candidate ${index} is now the artwork`, '', 4200, others ? { label: 'Show the others', run: () => tray.show() } : null);
  });
  return ok;
}

/** The reference tiles of the tray: the pose draft (when there is one) and the art as it is now. */
function trayReferences() {
  const out = [];
  const d = S.layers.draft;
  if (d && d.exists && $('ai-use-draft').checked) out.push({ key: 'draft', label: 'Draft', canvas: layerCanvas(d), rev: `${d.rev}:${d.sha || ''}` });
  const m = S.layers.master;
  if (m && m.exists && masterHasPixels()) {
    const V = viewLayer(m);
    out.push({ key: 'now', label: 'Now', canvas: layerCanvas(V), rev: `${V.rev}:${V.sha || ''}` });
  }
  return out;
}

/**
 * What the tray offers for a piece of advice: the server's own retry parameters (`advice[].params`, sent
 * to POST /api/jobs/{id}/retry: `{passes: 2}` = Regenerate sharper, `{seed: null}` = Try again), else
 * a sharper run from the form, automatic colors, or four new tries.
 */
function adviceAction(a, job) {
  const fields = genFields();
  const params = a.params && typeof a.params === 'object' ? a.params : null;
  const sharper = a.action === 'sharper' || a.code === 'soft';
  if (params && job && job.id) {
    const isSharper = Number(params.passes) === 2;
    return {
      label: isSharper ? 'Regenerate sharper' : 'Try again', primary: true,
      tip: isSharper ? 'Run again with the second clean-up pass on the pixel grid: crisper edges, face and highlights restored'
        : 'Run again with a new seed',
      run: (btn) => run(btn, () => retryJob(params)),
    };
  }
  if (sharper) {
    const sharp = sharperParams(fields);
    const used = job && job.params && Number(job.params.passes) === 2;
    if (sharp && !used) {
      return {
        label: 'Regenerate sharper', primary: true,
        tip: 'Run again with the second clean-up pass on the pixel grid: crisper edges, face and highlights restored',
        run: (btn) => run(btn, () => startJob({ extra: sharp, n: (job && job.candidates_total) || S.ai.n })),
      };
    }
    return {
      label: 'Try 4 more', primary: true,
      tip: 'Four new candidates with new seeds: each one comes out differently',
      run: (btn) => run(btn, () => startJob({ n: 4, freshSeed: true })),
    };
  }
  if (a.action === 'colors' && (!fields || fields.includes('colors'))) {
    return {
      label: 'Use automatic colors',
      tip: 'Run again with a 16-color palette built from the art (Advanced, Colors)',
      run: (btn) => {
        $('ai-colors').value = '16';
        renderAiState();
        return run(btn, () => startJob());
      },
    };
  }
  return null;
}

/**
 * Gen job body keys: `/api/info` fields.gen when the server lists them, else the keys of the server this
 * page ships with (GEN_JOB_FIELDS in mode8/studio/app.py; the static files and the server are one package).
 */
const GEN_FIELDS_SHIPPED = ['asset', 'prompt', 'preset', 'n', 'seed', 'outline_black', 'use_draft', 'ref_asset', 'art_type',
  'colors', 'metric', 'dither', 'tile_x', 'tile_y', 'bg', 'prompt_mode', 'min_pose_match', 'passes'];
function genFields() {
  const f = S.info && S.info.fields;
  return f && Array.isArray(f.gen) ? f.gen : GEN_FIELDS_SHIPPED;
}

/** The job parameters of the second (grid-locked) pass, "Extra sharp" in the form; null when not accepted. */
function sharperParams(fields = genFields()) {
  if (!fields) return null;
  const r = S.info && S.info.routes;
  if (r && typeof r === 'object' && 'gen_passes' in r && !r.gen_passes) return null;
  if (fields.includes('passes')) return { passes: 2 };
  return null;
}

// ---------------------------------------------------------------------------
// Animate with AI: a keyframe-guided animation job (frames stream into the tray)
// ---------------------------------------------------------------------------

/** Animations the AI can pose (T2's keyframe pose sets), plus the asset's own. */
const ANIMATE_POSES = ['walk', 'run', 'idle', 'attack', 'hurt', 'jump'];
let animateAvailable = false;

/**
 * `/api/info` routes.jobs_animate says whether the keyframe engine is in; an older server without the
 * routes report is probed once (the route answers `unavailable` until the engine lands).
 */
async function probeAnimate() {
  const r = S.info && S.info.routes;
  if (r && typeof r === 'object' && 'jobs_animate' in r) {
    animateAvailable = !!r.jobs_animate;
  } else {
    try {
      await api('/api/jobs/animate', { body: {} });
      animateAvailable = true;
    } catch (err) {
      animateAvailable = err.status === 400 && !(err.error && err.error.unavailable);
    }
  }
  syncAnimateButton();
}

function syncAnimateButton() {
  const el = $('anim-ai');
  el.hidden = !animateAvailable || !S.name;
  $('btn-anim-ai').classList.toggle('disabled', jobRunning());
}

function renderAnimateOptions() {
  const prompt = $('anim-ai-prompt');
  if (!prompt.value.trim()) {
    const sc = (S.detail && S.detail.sidecar) || {};
    prompt.value = (typeof sc.prompt === 'string' && sc.prompt.trim()) || $('ai-prompt').value.trim();
  }
  const sel = $('anim-ai-name');
  const names = [...new Set([...ANIMATE_POSES, ...Object.keys(animations())])];
  const keep = sel.value || (S.anim && names.includes(S.anim) ? S.anim : 'walk');
  clear(sel).append(...names.map((n) => h('option', { value: n }, n)));
  sel.value = names.includes(keep) ? keep : names[0];
}

async function startAnimate(animation) {
  if (!S.name || jobRunning() || !animation) return;
  await flushSaves();
  const asset = S.name;
  clearPeek();
  tray.reset();
  const body = { asset, animation };
  const note = $('anim-ai-prompt').value.trim();
  if (note) body.prompt = note;
  setJob({ status: 'queued', stage_label: 'Checking ComfyUI', progress: null, asset, mode: 'animate', kind: 'animate', animation, t0: performance.now() }, true);
  const doctor = await checkDoctor();
  if (asset !== S.name) return;
  if (!doctor || !doctor.reachable) {
    setJob({ status: 'failed', failure: { type: 'BackendUnavailable', code: 'backend_unreachable', msg: (doctor && doctor.failure && doctor.failure.msg) || 'ComfyUI is not reachable' } });
    return;
  }
  try {
    const job = await api('/api/jobs/animate', { body });
    setJob({ ...job, id: job.job_id || job.id, asset, mode: 'animate', kind: 'animate', animation });
    pollJob();
  } catch (err) {
    setJob({ status: 'failed', failure: { type: err.type || 'RequestError', msg: errText(err), hint: err.error && err.error.hint } });
  }
}

/** Use these frames: the animation's frames are replaced by the AI's (one undoable step). */
async function acceptAnimation(job, button) {
  let ok = false;
  await run(button, async () => {
    if (!job || !job.id) return;
    await flushSaves();
    const res = await api(`/api/jobs/${encodeURIComponent(job.id)}/accept`, { body: {} });
    ok = true;
    if (job.animation) S.anim = job.animation;
    adoptDetail(res);
    syncFramesFromDetail(true);
    adoptAnimationFps();
    openTimeline();
    const n = (res && res.frames_written) || (job.frames || []).length;
    toast(`${job.animation || 'The animation'} now has ${plural(Number(n) || 0, 'AI frame')}. Undo brings the old ones back.`, '', 6000,
      { label: 'Play', run: () => { if (!S.playing) togglePlay(); } });
  });
  return ok;
}

async function cancelJob() {
  if (!S.job || !S.job.id) return;
  await api(`/api/jobs/${encodeURIComponent(S.job.id)}/cancel`, { method: 'POST', body: {} });
  setJob({ status: 'cancelled' });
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

/** Accepted export body keys when the server lists them (`/api/info` fields.export), else null. */
function exportFields() {
  const f = S.info && S.info.fields;
  return f && Array.isArray(f.export) ? f.export : null;
}
/** Export body keys of the server this page ships with (EXPORT_FIELDS in mode8/studio/app.py). */
const EXPORT_BASE_FIELDS = ['formats', 'fps', 'gif_scale', 'emissive', 'palette', 'pixels_per_unit', 'bevel', 'strength', 'levels',
  'relief', 'scene_kind', 'gif_transparent'];
const exportAccepts = (key) => (exportFields() || EXPORT_BASE_FIELDS).includes(key);

/**
 * Options appear only while a format that reads them is ticked (and the server takes them): palette for
 * indexed, PPU for unity, bevel and relief for the normal map, the scene type for the Godot scene, and the
 * transparent background for GIFs.
 */
function syncEngineOpts() {
  const on = new Set(visibleFormatBoxes().filter((c) => c.checked).map((c) => c.dataset.format));
  $('ex-palette-field').hidden = !on.has('indexed');
  $('ex-ppu-field').hidden = !on.has('unity');
  $('ex-engine-opts').hidden = $('ex-palette-field').hidden && $('ex-ppu-field').hidden;
  $('ex-bevel-field').hidden = !on.has('normal') || !exportAccepts('bevel');
  $('ex-relief-field').hidden = !on.has('normal') || !exportAccepts('relief');
  $('ex-scene-field').hidden = !on.has('godot_scene') || !exportAccepts('scene_kind');
  $('ex-gif-transparent').closest('label').hidden = !on.has('gif') || !exportAccepts('gif_transparent');
  const any = ['ex-bevel-field', 'ex-relief-field', 'ex-scene-field'].some((id) => !$(id).hidden)
    || !$('ex-gif-transparent').closest('label').hidden;
  $('ex-advanced').hidden = !any;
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
  const body = {
    formats, fps: Number($('ex-fps').value) || 8, gif_scale: Number($('ex-scale').value) || 4, emissive: emissive || undefined,
  };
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
  // More options: sent only when changed from the default, and only to a server that takes them.
  if (formats.includes('normal')) {
    const bevel = $('ex-bevel').value;
    if (bevel !== 'auto' && exportAccepts('bevel')) body.bevel = Number(bevel);
    const relief = Number($('ex-relief').value);
    if (relief !== 2 && exportAccepts('relief')) body.relief = relief;
  }
  if (formats.includes('godot_scene') && $('ex-scene-kind').value !== 'auto' && exportAccepts('scene_kind')) body.scene_kind = $('ex-scene-kind').value;
  if (formats.includes('gif') && $('ex-gif-transparent').checked && exportAccepts('gif_transparent')) body.gif_transparent = true;
  const res = (await api(assetPath(S.name, '/export'), { method: 'POST', body })) || {};
  await renderExportResult(res);
}

/** Size in words for the file list (exports report `bytes` per file when the server measures them). */
const fmtBytes = (n) => (n >= 1048576 ? `${(n / 1048576).toFixed(1)} MB` : n >= 1024 ? `${Math.round(n / 1024)} KB` : `${n} B`);

let lastExport = null;   // {asset, entries, dir, abs}

/**
 * The export result card above the Export button: how many files, the folder (Copy, Open folder when the
 * server can open it), Download zip, the file list and the GIF.
 */
async function renderExportResult(res, { quiet = false } = {}) {
  // `file_list` ({name, path, bytes, url, kind}) when the server sends it, else the older files / urls.
  const list = Array.isArray(res.file_list) ? res.file_list.filter((f) => f && f.name) : null;
  const entries = list ? list.map((f) => ({ url: f.url || null, label: f.name, path: f.path })) : exportEntries(res);
  const sizes = {};
  if (list) {
    for (const f of list) if (Number.isFinite(f.bytes)) sizes[f.name] = f.bytes;
  } else if (res.bytes && typeof res.bytes === 'object') {
    Object.assign(sizes, res.bytes);
  }
  const files = Array.isArray(res.files) ? res.files : Object.values(res.files || {}).flat();
  let dir = typeof res.out_dir === 'string' ? res.out_dir : '';
  if (!dir && files.length && typeof files[0] === 'string' && /[\\/]/.test(files[0])) dir = String(files[0]).replace(/[\\/][^\\/]*$/, '');
  if (!dir && S.name) dir = `exports/${S.name}`;
  const abs = typeof res.out_dir_abs === 'string' && res.out_dir_abs ? res.out_dir_abs : dir;
  lastExport = { asset: S.name, entries, dir, abs, zipUrl: typeof res.zip_url === 'string' ? res.zip_url : null,
    openUrl: typeof res.open_url === 'string' ? res.open_url : null };

  $('export-result').hidden = false;
  const total = Number(res.total_bytes);
  $('export-title').textContent = `Exported ${plural(entries.length, 'file')}${Number.isFinite(total) && total > 0 ? ` · ${fmtBytes(total)}` : ''}`;
  const warns = (Array.isArray(res.warnings) ? res.warnings : []).filter((w) => typeof w === 'string' && w.trim());
  const wbox = $('export-warnings');
  wbox.textContent = warns.map((w) => (plainWarning(w) || { text: w }).text).join('\n');
  wbox.hidden = !warns.length;
  renderExportOut(dir, abs);
  const box = clear($('export-files'));
  for (const e of entries) {
    const size = sizes[e.label] || sizes[e.path] || null;
    const label = [e.label, size ? h('span', { class: 'dim' }, fmtBytes(size)) : null];
    box.append(e.url
      ? h('a', {
        href: e.url,
        download: e.label,
        onclick: (ev) => {
          ev.preventDefault();
          run(null, () => download(e));
        },
      }, ...label)
      : h('div', { class: 'file' }, ...label));
  }
  $('export-files-sum').textContent = `Files (${entries.length})`;
  $('btn-export-zip').hidden = !entries.some((e) => e.url);
  $('btn-export-open').hidden = !serverRoute('export_open');

  const gifBox = clear($('export-gif'));
  gifBox.hidden = true;
  if (gifUrl) URL.revokeObjectURL(gifUrl);
  gifUrl = null;
  const gif = entries.find((e) => e.url && /\.gif$/i.test(e.label));
  if (gif) {
    try {
      gifUrl = URL.createObjectURL(await apiBlob(gif.url));
      const img = h('img', { src: gifUrl, alt: 'Animated GIF preview' });
      img.addEventListener('load', () => {
        // A thumbnail at a whole scale no taller than 48 px (the GIF is already scaled up).
        const k = Math.max(1, Math.floor(48 / img.naturalHeight)) || 1;
        const fit = img.naturalHeight > 48 ? 48 / img.naturalHeight : k;
        img.style.width = `${Math.round(img.naturalWidth * fit)}px`;
        img.style.height = `${Math.round(img.naturalHeight * fit)}px`;
      });
      gifBox.append(img);
      gifBox.dataset.bg = S.bg;
      gifBox.hidden = false;
    } catch {
      // Preview is optional; the download link still works.
    }
  }
  $('export-result').scrollIntoView({ block: 'nearest' });
  if (!quiet) toast(`Exported ${plural(entries.length, 'file')} to ${dir}`);
}

/** The Export tab shows what is already on disk for this asset (the card survives a reload). */
async function loadExportListing() {
  const name = S.name;
  if (!name || (lastExport && lastExport.asset === name) || !serverRoute('export_list')) return;
  try {
    const res = await api(`/api/exports/${encodeURIComponent(name)}`);
    if (name !== S.name || !res || res.exists === false || !Array.isArray(res.file_list) || !res.file_list.length) return;
    await renderExportResult(res, { quiet: true });
    const when = res.updated_at ? new Date(res.updated_at) : null;
    if (when && !Number.isNaN(when.getTime())) {
      $('export-title').textContent = `Last export · ${plural(res.file_list.length, 'file')} · ${when.toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' })}`;
    }
  } catch {
    // Nothing exported yet, or an older server: the card stays hidden.
  }
}

/** Where the files went: the export folder (project-relative) with a button that copies its full path. */
function renderExportOut(dir, abs = dir) {
  const box = clear($('export-out'));
  box.hidden = !dir;
  if (!dir) return;
  box.append(
    h('span', { class: 'lbl' }, 'Folder'),
    h('span', { class: 'path mono', dataset: { tip: abs } }, dir),
    h('button', {
      class: 'btn icon sm', 'aria-label': 'Copy the folder path', dataset: { tip: 'Copy the full folder path' },
      onclick: async () => {
        try {
          await navigator.clipboard.writeText(abs);
          toast('Folder path copied');
        } catch {
          toast('Copy is not available here; select the path instead', 'warn');
        }
      },
    }, icon('copy', 16)),
  );
}

/** Routes of the server this page ships with; `/api/info` `routes` (when listed) narrows them. */
const SHIPPED_ROUTES = ['asset_rename', 'asset_duplicate', 'asset_delete', 'resize', 'frames', 'boxes', 'export_zip', 'export_open'];
function serverRoute(name) {
  const r = S.info && S.info.routes;
  if (Array.isArray(r)) return r.includes(name);
  if (r && typeof r === 'object') return !!r[name];
  return SHIPPED_ROUTES.includes(name);
}

/** Download zip: the server's zip when it has one, else a zip built here from the listed files. */
async function downloadExportZip() {
  const ex = lastExport;
  if (!ex || ex.asset !== S.name) return;
  const zipName = `${ex.asset}_export.zip`;
  let blob = null;
  if (serverRoute('export_zip')) {
    try {
      blob = await apiBlob(ex.zipUrl || `/api/exports/${encodeURIComponent(ex.asset)}.zip`);
    } catch {
      blob = null;
    }
  }
  if (!blob) {
    const files = [];
    for (const e of ex.entries) {
      if (!e.url) continue;
      files.push({ name: e.label, bytes: new Uint8Array(await (await apiBlob(e.url)).arrayBuffer()) });
    }
    blob = zipStore(files);
  }
  const url = URL.createObjectURL(blob);
  const a = h('a', { href: url, download: zipName });
  document.body.append(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 4000);
  toast(`Downloading ${zipName}`);
}

/** Open folder: the Studio server opens the export folder in the file manager of its machine. */
async function openExportFolder() {
  const ex = lastExport;
  if (!ex) return;
  const res = await api(ex.openUrl || `/api/exports/${encodeURIComponent(ex.asset)}/open`, { method: 'POST', body: {} });
  if (res && res.opened === false) toast(res.reason || 'This Studio cannot open folders here. Copy the path instead.', 'warn');
  else toast('Opened the export folder');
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
  // Our own saves come back as file events a moment later; they are not news.
  const ownEcho = performance.now() - S.lastOwnWrite < 2500;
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
    if ((news && !ownEcho) || (stackChanged && !ownEcho)) toast('Updated on disk by another tool');
  } else if (framesChanged && !ownEcho) {
    toast('Frames updated on disk by another tool');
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
  if (type === 'asset_list_changed') {
    refreshAssets().catch(() => {});
    // Someone else renamed the asset open here: follow it (a delete arrives as a file change).
    if (ev.action === 'renamed' && ev.name === S.name && ev.new_name && !editBusy()) {
      run(null, () => openAsset(ev.new_name));
      toast(`${ev.name} was renamed to ${ev.new_name}`);
    }
    return;
  }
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

const INSP_TABS = ['ai', 'lint', 'export', 'history'];

function setInspTab(tab) {
  if (!INSP_TABS.includes(tab)) tab = 'ai';
  S.inspTab = tab;
  prefSet('inspTab', tab);
  for (const b of $('insp-tabs').children) b.setAttribute('aria-selected', b.dataset.tab === tab ? 'true' : 'false');
  for (const t of INSP_TABS) $(`pane-${t}`).hidden = t !== tab;
  if (tab === 'ai') checkDoctor();
  if (tab === 'export') {
    syncEngineOpts();   // the browser may have restored ticked indexed / unity boxes
    loadExportListing();
  }
  if (tab === 'history') scheduleHistory();
  redraw();
}

// ---------------------------------------------------------------------------
// History: the asset's journal, newest first, with the undo position marked
// ---------------------------------------------------------------------------

let historyTimer = 0;
function scheduleHistory() {
  clearTimeout(historyTimer);
  historyTimer = setTimeout(() => { loadHistory().catch(() => {}); }, 120);
}

async function loadHistory() {
  const name = S.name;
  const list = $('history-list');
  if (!name) {
    clear(list).append(h('div', { class: 'history-empty' }, 'Open an asset to see its history.'));
    return;
  }
  const r = await api(assetPath(name, '/history?limit=200'));
  if (name !== S.name) return;
  S.history = r;
  renderHistory();
}

function renderHistory() {
  historyPanel.render();
}

/** Undo / redo give no toast: the History row that moved flashes instead (when the tab is open). */
function flashHistory() {
  if (S.inspTab !== 'history') return;
  loadHistory().then(() => {
    const row = $('history-list').querySelector('[data-state="current"]') || $('history-list').firstElementChild;
    if (row) {
      row.classList.remove('flash');
      void row.offsetWidth;
      row.classList.add('flash');
    }
  }).catch(() => {});
}

function syncUI() {
  const has = !!S.name;
  const d = S.detail || {};
  const [w, hh] = has ? baseSize() : [0, 0];
  $('asset-title').textContent = has ? S.name : 'No asset';
  $('asset-size').textContent = has ? `${w}×${hh}` : '';
  const pendingSel = !!(S.sel && S.sel.baseSnap);
  $('btn-undo').disabled = !has || ((d.can_undo === false || undoBlocked()) && !pendingSel);
  $('btn-redo').disabled = !has || d.can_redo === false;
  const undoLabel = d.next_undo_label && !undoBlocked() ? `Undo ${String(d.next_undo_label).toLowerCase()} (Ctrl+Z)` : 'Undo (Ctrl+Z)';
  const redoLabel = d.next_redo_label ? `Redo ${String(d.next_redo_label).toLowerCase()} (Ctrl+Y)` : 'Redo (Ctrl+Y)';
  $('btn-undo').dataset.tip = undoBlocked() && !pendingSel ? 'Nothing to undo: this is the asset as it was created' : undoLabel;
  $('btn-redo').dataset.tip = redoLabel;
  for (const id of ['btn-outline', 'btn-autofix', 'btn-autofix2', 'btn-relint', 'btn-palette-swap', 'btn-export', 'btn-rerig']) {
    $(id).disabled = !has;
  }
  $('btn-play').disabled = !has || !S.frames.length;
  $('btn-asset-menu').disabled = !has;
  syncAnimateButton();
  $('asset-size').disabled = !has;
  $('btn-zoom-fit').textContent = zoomLabel();
  $('qb-fit').textContent = zoomLabel();
  $('sb-zoom').textContent = has ? zoomLabel() : '';
  if (!S.hover) $('sb-size').textContent = S.sel ? `Selection ${S.sel.w}×${S.sel.h}` : (has ? `${w}×${hh}` : '');
  $('qb-undo').disabled = $('btn-undo').disabled;
  $('qb-redo').disabled = $('btn-redo').disabled;
  for (const b of $('qb-tools').children) pressed(b, b.dataset.tool === S.tool);

  for (const b of $('mode-tabs').children) {
    b.setAttribute('aria-selected', b.dataset.mode === S.mode ? 'true' : 'false');
    b.disabled = !has || ((b.dataset.mode === 'frame' || b.dataset.mode === 'boxes') && !S.frames.length);
    if (b.dataset.mode === 'boxes') b.hidden = !has || !S.frames.length;
  }
  for (const b of $('tools').children) pressed(b, b.dataset.tool === S.tool);
  if ($('opt-size-select').value !== String(S.size)) $('opt-size-select').value = String(S.size);
  $('btn-size-down').disabled = S.size <= BRUSH_SIZES[0];
  $('btn-size-up').disabled = S.size >= BRUSH_SIZES[BRUSH_SIZES.length - 1];
  for (const b of $('opt-bayer').children) pressed(b, Number(b.dataset.bayer) === S.bayer);
  for (const b of $('opt-preview-scale').children) pressed(b, Number(b.dataset.scale) === S.previewScale);
  pressed($('tg-fill'), S.rectFill);
  pressed($('tg-mirror'), S.mirror);
  pressed($('tg-dither'), S.dither);
  pressed($('tg-perfect'), S.perfect);
  syncToolOptions();
  const [level, of] = ditherLevels();
  $('dither-level-out').textContent = `${Math.round((level / of) * 100)}%`;
  pressed($('tg-grid'), gridVisible());
  $('tg-bg').dataset.bg = S.bg;
  $('tg-bg').querySelector('.bg-label').textContent = BACKDROP_LABELS[S.bg];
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
  ['Pencil', 'B'], ['Eraser', 'E'], ['Fill', 'G'], ['Shade (right-drag lightens)', 'U'], ['Line', 'L'], ['Rectangle', 'R'],
  ['Ellipse', 'C'], ['Square or circle', 'Shift+drag'], ['Move the layer', 'W, then drag or arrows'],
  ['Select', 'Q'], ['Eyedropper', 'I or hold Alt'], ['Mask (for Repaint region)', 'M'], ['Pin', 'P'],
  ['Brush size', '[ and ]'], ['Rectangle or ellipse filled', 'F'], ['Dither', 'D'], ['Mirror', 'X'],
  ['Swap primary and secondary', 'S'], ['Paint with the secondary color', 'Right-drag'], ['Recolor a swatch to the primary', 'Alt+click'],
  ['Selection', null],
  ['Select all', 'Ctrl+A'], ['Deselect', 'Ctrl+D'], ['Move', 'Drag inside'], ['Nudge 1 px / 8 px', 'Arrows / Shift+arrows'],
  ['Copy / cut / paste', 'Ctrl+C / X / V'], ['Flip horizontal / vertical', 'Shift+H / Shift+V'], ['Erase selection', 'Delete'],
  ['Keep', 'Enter'], ['Cancel', 'Esc'],
  ['View', null],
  ['Pan', 'Wheel, Space+drag or middle drag'], ['Zoom', 'Ctrl+wheel, pinch, + and -'], ['Fit', '0'], ['Grid', 'H'], ['Backdrop', 'K'],
  ['Tiled 3×3 view', 'T'], ['Draft ghost', 'V'], ['Check marks', 'N'], ['Onion skin', 'O'],
  ['Compare a candidate', 'Drag the divider'], ['See the current art under a candidate', 'Hold \\'],
  ['Animation', null],
  ['Play / pause on the canvas', 'Enter'], ['Previous / next frame', ', and .'],
  ['Edit', null],
  ['Undo', 'Ctrl+Z'], ['Redo', 'Ctrl+Y or Ctrl+Shift+Z'], ['Cancel a stroke', 'Esc'],
  ['Master / Draft / Parts / Pins / Frame', '1 to 5'], ['Paint on a layer', 'Click its row'], ['Rename a layer', 'Double-click its name'],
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

/** A focused control that Space and Enter must activate (not pan or play). */
function isControl(target) {
  if (!target || target === document.body || target === canvas || !target.closest) return false;
  return !!target.closest('button, a[href], input, select, textarea, summary, [role="button"], [role="tab"], [role="option"], [contenteditable="true"]');
}

const BRUSH_SIZES = [1, 2, 3, 4, 6, 8, 12, 16];
function stepBrush(dir) {
  const i = BRUSH_SIZES.findIndex((v) => v >= S.size);
  const at = i < 0 ? BRUSH_SIZES.length - 1 : i;
  S.size = BRUSH_SIZES[Math.max(0, Math.min(BRUSH_SIZES.length - 1, at + dir))];
  syncUI();
  redraw();
}

/** Ctrl+A: a marquee around the whole layer (the canvas, never the page). */
function selectAll() {
  const L = cur();
  if (!S.name || !L || hiddenLayerBlocks(L)) return;
  if (S.playing) togglePlay();
  if (L.conflict) {
    toast('Resolve the conflict banner first', 'warn');
    return;
  }
  if (S.tool !== 'select') setTool('select');
  selEnd(true);
  clearPeek();
  S.sel = newSel(L, 0, 0, L.w, L.h);
  renderContext();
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
    if (key === 'a') {
      ev.preventDefault();
      if (!boxing) selectAll();
      return;
    }
    if (key === 'd') {
      ev.preventDefault();
      if (!boxing) selEnd(true);
      return;
    }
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
    // Space on a focused button, toggle or checkbox activates it; only over the canvas does it pan.
    if (isControl(ev.target)) return;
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
  // Move tool: the arrows nudge the whole layer (1 px, 8 with Shift), one undo step each.
  const nudge = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] }[ev.key];
  if (nudge && S.mode === 'boxes' && !S.stroke && !isControl(ev.target)) {
    ev.preventDefault();
    const far = ev.shiftKey ? 8 : 1;
    boxes.nudge(nudge[0] * far, nudge[1] * far);
    return;
  }
  if (nudge && S.tool === 'move' && !S.sel && !S.stroke && !isControl(ev.target)) {
    ev.preventDefault();
    const far = ev.shiftKey ? 8 : 1;
    nudgeLayer(nudge[0] * far, nudge[1] * far);
    return;
  }
  const tool = TOOLS.find((t) => t.key.toLowerCase() === key);
  if (tool) {
    setTool(tool.id);
    return;
  }
  const modes = { 1: 'master', 2: 'draft', 3: 'parts', 4: 'pins', 5: 'frame', 6: 'boxes' };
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
    case '[': stepBrush(-1); break;
    case ']': stepBrush(1); break;
    case '+': case '=': stepZoom(1); break;
    case '-': case '_': stepZoom(-1); break;
    case '0': fitView(); break;
    case ',': stepFrame(-1); break;
    case '.': stepFrame(1); break;
    case 'Enter':
      if (!isControl(ev.target)) {
        ev.preventDefault();
        togglePlay();
      }
      break;
    case '?': openHelp(); break;
    case 'Escape':
      if (S.playing) togglePlay();
      else if (S.stroke) {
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
  $('help-close').focus();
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

/** Starter sizes follow the server's art-type catalog (default canvases change with the pipeline). */
function syncStarterSizes() {
  for (const b of $('new-starters').querySelectorAll('[data-starter]')) {
    const t = artTypes().find((x) => x.id === b.dataset.starter);
    const size = t && Array.isArray(t.default_size) ? t.default_size : null;
    if (!size || size.length < 2) continue;
    b.dataset.wh = `${size[0]},${size[1]}`;
    const small = b.querySelector('small');
    if (small) small.textContent = `${size[0]}×${size[1]}`;
    b.dataset.tip = `${t.label || b.dataset.starter}, ${size[0]}×${size[1]}`;
  }
}

function openNewDialog() {
  syncStarterSizes();
  const sel = clear($('new-archetype'));
  sel.append(h('option', { value: '' }, 'None, blank canvas'));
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
      // The tooltip is zoomed with the interface size: its left/top are in its own (zoomed) px.
      const z = uiScaleNow();
      tip.style.left = `${Math.round(x / z)}px`;
      tip.style.top = `${Math.round(y / z)}px`;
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
    if (!isTyping(ev.target) && !isControl(ev.target)) ev.preventDefault();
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
  $('asset-size').onclick = () => openResizeDialog();
  $('btn-asset-menu').onclick = (ev) => {
    if (!S.name) return;
    const r = ev.currentTarget.getBoundingClientRect();
    assetMenu(S.name, r.left, r.bottom + 4);
  };
  $('asset-switch').addEventListener('contextmenu', (ev) => {
    if (!S.name) return;
    ev.preventDefault();
    assetMenu(S.name, ev.clientX, ev.clientY);
  });
  $('btn-empty-new').onclick = openNewDialog;
  $('btn-asset-new').onclick = openNewDialog;
  const readFileBase64 = (file) => new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => {
      const s = String(reader.result || '');
      resolve(s.includes(',') ? s.split(',', 2)[1] : s);
    };
    reader.onerror = () => reject(reader.error || new Error('Could not read file'));
    reader.readAsDataURL(file);
  });
  const importDroppedFile = async (file) => {
    if (!file) return;
    if (!/\.(png|aseprite|ase)$/i.test(file.name)) {
      toast('Drop a .png or .aseprite file to import it', 'warn');
      return;
    }
    const data_b64 = await readFileBase64(file);
    const res = await api('/api/assets/import', {
      method: 'POST',
      body: { filename: file.name, data_b64, layers: 'keep' },
    });
    await refreshPalettes();
    await refreshAssets();
    if (res.name) await openAsset(res.name);
    toast(`Imported ${res.name}`);
  };
  if ($('btn-empty-import') && $('file-import')) {
    $('btn-empty-import').onclick = () => $('file-import').click();
    $('file-import').addEventListener('change', (ev) => {
      const file = ev.target.files && ev.target.files[0];
      ev.target.value = '';
      if (file) run($('btn-empty-import'), () => importDroppedFile(file));
    });
  }
  if ($('empty-starters')) {
    $('empty-starters').querySelectorAll('[data-starter]').forEach((btn) => {
      btn.onclick = () => run(btn, async () => {
        const template = btn.dataset.starter;
        toast(`Building ${template} starter…`);
        const res = await api('/api/project/starter', { method: 'POST', body: { template } });
        await refreshPalettes();
        await refreshAssets();
        if (res.default_asset) await openAsset(res.default_asset);
        toast(`Loaded ${template} starter (${res.asset_count} assets)`);
      });
    });
  }
  const stageEl = $('stage');
  const dropEl = $('drop-overlay');
  if (stageEl && dropEl) {
    let dragDepth = 0;
    const hasFiles = (ev) => ev.dataTransfer && Array.from(ev.dataTransfer.types || []).includes('Files');
    stageEl.addEventListener('dragenter', (ev) => {
      if (!hasFiles(ev)) return;
      ev.preventDefault();
      dragDepth += 1;
      dropEl.hidden = false;
    });
    stageEl.addEventListener('dragover', (ev) => {
      if (!hasFiles(ev)) return;
      ev.preventDefault();
      ev.dataTransfer.dropEffect = 'copy';
    });
    stageEl.addEventListener('dragleave', (ev) => {
      if (!hasFiles(ev)) return;
      dragDepth = Math.max(0, dragDepth - 1);
      if (dragDepth === 0) dropEl.hidden = true;
    });
    stageEl.addEventListener('drop', (ev) => {
      if (!hasFiles(ev)) return;
      ev.preventDefault();
      dragDepth = 0;
      dropEl.hidden = true;
      const file = ev.dataTransfer.files && ev.dataTransfer.files[0];
      if (file) run(null, () => importDroppedFile(file));
    });
  }
  $('btn-ink-swap').onclick = () => {
    const p = S.primary;
    S.primary = S.secondary;
    S.secondary = p;
    syncSwatches();
  };
  $('asset-search').addEventListener('input', () => renderAssetList());
  // The options bar never wraps: a vertical wheel over it scrolls the overflowing actions sideways.
  $('contextbar').addEventListener('wheel', (ev) => {
    const bar = ev.currentTarget;
    if (bar.scrollWidth <= bar.clientWidth || Math.abs(ev.deltaX) > Math.abs(ev.deltaY)) return;
    bar.scrollLeft += ev.deltaY;
    ev.preventDefault();
  }, { passive: false });
  $('asset-search').addEventListener('keydown', (ev) => {
    if (ev.key === 'Enter') {
      const first = $('asset-list').querySelector('.asset-item');
      if (first) first.click();
    }
  });
  $('btn-job-recheck').onclick = (ev) => run(ev.currentTarget, async () => {
    const d = await checkDoctor();
    if (d && d.reachable) toast('ComfyUI is running. Press Try again.');
  });
  $('btn-job-retry').onclick = (ev) => run(ev.currentTarget, () => retryJob());
  $('ai-respect-pins').addEventListener('change', syncTrayPins);
  $('sb-comfy').onclick = () => {
    if (isCompact()) setDrawer('right');
    else if ($('app').dataset.right === 'closed') $('btn-dock-right').click();
    setInspTab('ai');
  };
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

  $('opt-size-select').onchange = (ev) => {
    S.size = Number(ev.target.value) || 1;
    syncUI();
    redraw();
  };
  $('btn-size-down').onclick = () => stepBrush(-1);
  $('btn-size-up').onclick = () => stepBrush(1);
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
    const btn = ev.target.closest ? ev.target.closest('[data-mode]') : null;
    if (btn && !btn.disabled) run(null, () => setMode(btn.dataset.mode));
  });
  $('insp-tabs').addEventListener('click', (ev) => {
    // The tab's icon is a child of the button: a click on it still means the tab.
    const btn = ev.target.closest ? ev.target.closest('[data-tab]') : null;
    if (btn) setInspTab(btn.dataset.tab);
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
  $('btn-tray-again').onclick = (ev) => run(ev.currentTarget, () => (S.job && S.job.kind === 'animate' ? startAnimate(S.job.animation) : startJob()));
  $('btn-anim-ai-go').onclick = (ev) => {
    $('anim-ai').open = false;
    run(ev.currentTarget, () => startAnimate($('anim-ai-name').value));
  };
  $('anim-ai').addEventListener('toggle', () => { if ($('anim-ai').open) renderAnimateOptions(); });
  $('btn-show-tray').onclick = () => {
    tray.show();
    renderJob();
  };
  $('ai-use-draft').onchange = renderAiState;
  $('btn-generate').onclick = () => run(null, startJob);
  $('btn-cancel-job').onclick = () => run(null, cancelJob);
  $('btn-export').onclick = (ev) => run(ev.currentTarget, runExport);
  $('btn-export-zip').onclick = (ev) => run(ev.currentTarget, downloadExportZip);
  $('btn-export-open').onclick = (ev) => run(ev.currentTarget, openExportFolder);
  $('ex-relief').oninput = () => { $('ex-relief-out').textContent = Number($('ex-relief').value).toFixed(1); };

  $('btn-play').onclick = togglePlay;
  $('tl-fps').oninput = (ev) => setFps(Number(ev.target.value));
  $('tl-anim').onchange = (ev) => {
    S.anim = ev.target.value;
    S.playIdx = 0;
    adoptAnimationFps();
    renderTimelineState();
  };
  $('tl-onion').onchange = () => toggle('onion');
  $('btn-rerig').onclick = (ev) => run(ev.currentTarget, rerig);

  window.matchMedia('(resolution: 1dppx)').addEventListener?.('change', () => { centerView(); });
  document.addEventListener('mode8:display', () => {
    readCanvasColors();
    redraw();
    requestAnimationFrame(() => tray.layout());
  });
}

async function boot() {
  bindUI();
  setInspTab(prefGet('inspTab', 'ai'));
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
  renderLayersPanel(true);
  renderFilmstrip();
  checkDoctor();
  probeAnimate();

  try {
    await refreshAssets();
  } catch (err) {
    toast(`Could not list assets: ${errText(err)}`, 'error', 6000);
  }
  // The asset in the URL, else the last one open, else the first character (it has frames or a pose).
  const wanted = new URLSearchParams(window.location.search).get('asset') || prefGet('asset', null);
  const first = S.assets.find((a) => a.name === wanted)
    || S.assets.find((a) => a.frame_count > 0) || S.assets.find((a) => a.has_draft) || S.assets[0];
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
    wrapShift, serverUndo, flushSaves, settle, togglePlay, setZoom, fitView, setInspTab, setJob, toggle,
    refreshUndoOps, bestInk, contrastRatio, backdropTones, lintState, tray, pinCount, checkDoctor, renderAiState,
    timeline, renameAsset: renameAssetAction, duplicateAsset: duplicateAssetAction, deleteAsset: deleteAssetAction,
    openResizeDialog, showMenu, adoptDetail, boxes, historyPanel, selectFrame,
  };
}
