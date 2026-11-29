// Mode 8 Studio — backend client: token auth, JSON/blob fetch, and a self-healing WebSocket.

export const TOKEN = new URLSearchParams(window.location.search).get('token') || '';

/**
 * A failed request. `data` is the server's whole JSON error body `{ ok: false, error: { type, msg, ...extras } }`;
 * `error` is its error object, so callers can tell the two kinds of HTTP 409 apart: a flat write refused
 * on a layered asset (`error.layered`, with `layer_count`) from an ordinary stale-hash conflict
 * (`error.conflict`, with `expected_sha256` / `actual_sha256`).
 */
export class ApiError extends Error {
  constructor(status, message, data) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.data = data && typeof data === 'object' ? data : null;
    this.error = this.data && this.data.error && typeof this.data.error === 'object' ? this.data.error : null;
    this.type = this.error && typeof this.error.type === 'string' ? this.error.type : null;
    this.layered = status === 409 && !!this.error && this.error.layered === true;
    this.layer_count = this.layered && Number.isInteger(this.error.layer_count) ? this.error.layer_count : 0;
    this.conflict = status === 409 && !this.layered;
  }
}

function headers(extra) {
  const h = { ...(extra || {}) };
  if (TOKEN) h['X-Mode8-Token'] = TOKEN;
  return h;
}

async function fail(res) {
  let data = null;
  let message = `${res.status} ${res.statusText}`;
  try {
    data = await res.json();
    const err = data && data.error;
    const detail = err && typeof err === 'object' ? err.msg : (err || (data && (data.detail || data.message)));
    if (detail) message = typeof detail === 'string' ? detail : JSON.stringify(detail);
  } catch {
    // Non-JSON error body: keep the status line.
  }
  throw new ApiError(res.status, message, data);
}

/** JSON request. `body` (if given) is sent as JSON; the method defaults to POST when a body is present. */
export async function api(path, { method, body, signal } = {}) {
  const init = { method: method || (body === undefined ? 'GET' : 'POST'), headers: headers(), signal };
  if (body !== undefined) {
    init.headers['Content-Type'] = 'application/json';
    init.body = JSON.stringify(body);
  }
  let res;
  try {
    res = await fetch(path, init);
  } catch (err) {
    if (err && err.name === 'AbortError') throw err;
    throw new ApiError(0, 'Studio server unreachable', null);
  }
  if (!res.ok) await fail(res);
  if (res.status === 204) return null;
  const type = res.headers.get('content-type') || '';
  return type.includes('json') ? res.json() : res.text();
}

/** Binary GET (images, exports) with the auth header, so no token ever lands in an <img src>. */
export async function apiBlob(path) {
  let res;
  try {
    res = await fetch(path, { headers: headers() });
  } catch {
    throw new ApiError(0, 'Studio server unreachable', null);
  }
  if (!res.ok) await fail(res);
  return res.blob();
}

export async function apiBitmap(path) {
  return createImageBitmap(await apiBlob(path));
}

export const assetPath = (name, rest = '') => `/api/assets/${encodeURIComponent(name)}${rest}`;

export const palettePath = (name) => `/api/palettes/${encodeURIComponent(name)}`;

/** Every palette the project can use: `[{ name, path, source: 'project' | 'bundled', colors, hex }]`. */
export async function listPalettes() {
  const res = await api('/api/palettes');
  return (res && res.palettes) || [];
}

/** Write a project palette. `body` is `{ colors: ['#rrggbb', ...], title? }`; pure #000000 is rejected. */
export const savePalette = (name, body) => api(palettePath(name), { method: 'PUT', body });

/** Import raw `.gpl` / `.hex` text as a project palette. `body` is `{ name, text }`. */
export const importPalette = (body) => api('/api/palettes/import', { method: 'POST', body });

/**
 * Delete a project-local palette (bundled palettes cannot be deleted). While an asset or the
 * project default still uses it the server answers 409 with `{ error: { type, msg, used_by: [...] } }`;
 * `force` deletes it anyway and reports the same `used_by` list in the response.
 */
export const deletePalette = (name, { force = false } = {}) =>
  api(palettePath(name), { method: 'DELETE', body: force ? { force: true } : {} });

/** Path segment for a layer kind such as `master` or `frame:walk_0` (the colon stays literal). */
export function kindSegment(kind) {
  const i = kind.indexOf(':');
  if (i < 0) return encodeURIComponent(kind);
  return `${kind.slice(0, i)}:${encodeURIComponent(kind.slice(i + 1))}`;
}

/** Drop `undefined` / `null` fields so optional arguments never reach the server as nulls. */
function compact(body) {
  const out = {};
  for (const [k, v] of Object.entries(body || {})) if (v !== undefined && v !== null) out[k] = v;
  return out;
}

const ACTOR = 'human';

// ---------------------------------------------------------------------------
// Layers. A stack is `null` (flat asset) or `[{id, name, visible, opacity, file, sha256}]` stored
// bottom -> top. Every mutation is one undoable journal entry and answers with the new `layers`,
// the flattened master's `sha256`, `can_undo` / `can_redo` and a fresh `lint`.
// ---------------------------------------------------------------------------

const layersPath = (asset, rest = '') => assetPath(asset, `/layers${rest}`);
const layerPath = (asset, id, rest = '') => layersPath(asset, `/${encodeURIComponent(id)}${rest}`);

/** `{ asset, layered, layer_count, layers: [...] | null, master_sha256, can_undo, can_redo }`. */
export const listLayers = (asset) => api(layersPath(asset));

/**
 * Add a blank layer at `position` (`'top'` (default), `'bottom'`, `'above:<id>'` or `'below:<id>'`). A flat
 * asset is promoted to a stack in the same entry. `opts`: `{ name, position, visible, opacity, expected_sha256 }`.
 */
export const addLayer = (asset, opts = {}) =>
  api(layersPath(asset), { method: 'POST', body: compact({ actor: ACTOR, ...opts }) });

/** Rename, show / hide or change the opacity (0..255) of one layer: `props` is `{ name, visible, opacity }`. */
export const patchLayer = (asset, id, props = {}, expectedSha) =>
  api(layerPath(asset, id), { method: 'PATCH', body: compact({ actor: ACTOR, ...props, expected_sha256: expectedSha }) });

export const deleteLayer = (asset, id, expectedSha) =>
  api(layerPath(asset, id), { method: 'DELETE', body: compact({ actor: ACTOR, expected_sha256: expectedSha }) });

/** `order` lists every layer id bottom -> top. */
export const reorderLayers = (asset, order, expectedSha) =>
  api(layersPath(asset, '/reorder'), { method: 'POST', body: compact({ actor: ACTOR, order, expected_sha256: expectedSha }) });

/** Copy a layer to just above itself; the response carries the copy's `layer_id`. */
export const duplicateLayer = (asset, id, expectedSha) =>
  api(layerPath(asset, id, '/duplicate'), { method: 'POST', body: compact({ actor: ACTOR, expected_sha256: expectedSha }) });

/** Merge a layer into the one below it; the response carries the surviving `layer_id`. */
export const mergeLayerDown = (asset, id, expectedSha) =>
  api(layerPath(asset, id, '/merge-down'), { method: 'POST', body: compact({ actor: ACTOR, expected_sha256: expectedSha }) });

/** Drop the stack and keep the flattened master (`layers` comes back `null`). */
export const flattenLayers = (asset, expectedSha) =>
  api(layersPath(asset, '/flatten'), { method: 'POST', body: compact({ actor: ACTOR, expected_sha256: expectedSha }) });

/**
 * Toroidal shift of the master, every layer, the pins and the parts map as ONE undoable entry.
 * Answers `{ noop, sha256, master_sha256, pins_sha256, layers, shifted, ... }`.
 */
export const wrapShift = (asset, dx, dy, expectedSha) =>
  api(assetPath(asset, '/wrap-shift'), { method: 'POST', body: compact({ actor: ACTOR, dx, dy, expected_sha256: expectedSha }) });

// ---------------------------------------------------------------------------
// Master operations. The flat writes (`outline`, `lintFix`, `acceptCandidate`) are refused on a
// layered asset with HTTP 409 `{ error: { layered: true, layer_count } }` unless `on_layers: 'flatten'` is sent.
// ---------------------------------------------------------------------------

/** Lint report; `quality: true` adds the advisory `quality` block (orphans, jaggies, ramps). */
export const lint = (asset, { quality, check_interior_black } = {}) =>
  api(assetPath(asset, '/lint'), { method: 'POST', body: compact({ quality: quality ? true : undefined, check_interior_black }) });

/** Auto-fix lint errors on the master. */
export const lintFix = (asset, { on_layers, quality, check_interior_black, expected_sha256 } = {}) =>
  api(assetPath(asset, '/lint'), {
    method: 'POST',
    body: compact({ fix: true, actor: ACTOR, on_layers, quality: quality ? true : undefined, check_interior_black, expected_sha256 }),
  });

/** Add the 1px #000000 outer outline to the master. */
export const outline = (asset, { on_layers, expected_sha256 } = {}) =>
  api(assetPath(asset, '/outline'), { method: 'POST', body: compact({ actor: ACTOR, on_layers, expected_sha256 }) });

/** Accept candidate `index` (1-based) of a finished job as the new master. */
export const acceptCandidate = (jobId, { index, respect_pins, expected_sha256, on_layers } = {}) =>
  api(`/api/jobs/${encodeURIComponent(jobId)}/accept`, {
    method: 'POST',
    body: compact({ actor: ACTOR, index, respect_pins, expected_sha256, on_layers }),
  });

/**
 * Export. `emissive` picks what glows on the emission map: `auto`, `neon`, `flame`, `none`, or
 * custom comma-separated tokens (presets and / or `#rrggbb` colors).
 */
export const exportAsset = (asset, { formats, fps, gif_scale, emissive } = {}) =>
  api(assetPath(asset, '/export'), { method: 'POST', body: compact({ formats, fps, gif_scale, emissive: emissive || undefined }) });

/**
 * Reconnecting WebSocket. `onEvent(obj)` receives parsed JSON events,
 * `onStatus('open' | 'closed', { reconnect })` tracks connectivity for the footer indicator;
 * `reconnect` is true for every `open` after the first, so callers can resync missed events.
 */
export function connectEvents(onEvent, onStatus) {
  let delay = 500;
  let closed = false;
  let ws = null;
  let everOpen = false;

  const open = () => {
    if (closed) return;
    const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
    const url = `${proto}//${window.location.host}/ws${TOKEN ? `?token=${encodeURIComponent(TOKEN)}` : ''}`;
    try {
      ws = new WebSocket(url);
    } catch {
      retry();
      return;
    }
    ws.onopen = () => {
      delay = 500;
      const reconnect = everOpen;
      everOpen = true;
      onStatus('open', { reconnect });
    };
    ws.onmessage = (ev) => {
      let msg;
      try {
        msg = JSON.parse(ev.data);
      } catch {
        return;
      }
      if (msg && typeof msg === 'object') onEvent(msg);
    };
    ws.onclose = () => {
      onStatus('closed', { reconnect: false });
      retry();
    };
    ws.onerror = () => {
      try { ws.close(); } catch { /* already closed */ }
    };
  };

  const retry = () => {
    if (closed) return;
    setTimeout(open, delay);
    delay = Math.min(delay * 2, 8000);
  };

  open();
  return () => {
    closed = true;
    if (ws) ws.close();
  };
}
