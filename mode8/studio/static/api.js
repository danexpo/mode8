// Mode 8 Studio — backend client: token auth, JSON/blob fetch, and a self-healing WebSocket.

export const TOKEN = new URLSearchParams(window.location.search).get('token') || '';

export class ApiError extends Error {
  constructor(status, message, data) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.data = data;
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
    const detail = data && (data.error || data.detail || data.message);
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
  return Array.isArray(res) ? res : ((res && res.palettes) || []);
}

/** Write a project palette. `body` is `{ colors: ['#rrggbb', ...], title? }`; pure #000000 is rejected. */
export const savePalette = (name, body) => api(palettePath(name), { method: 'PUT', body });

/** Import raw `.gpl` / `.hex` text as a project palette. `body` is `{ name, text }`. */
export const importPalette = (body) => api('/api/palettes/import', { method: 'POST', body });

/**
 * Delete a project-local palette (bundled palettes cannot be deleted). While an asset or the
 * project default still uses it the server answers 409 with `{ error, used_by: [...] }`;
 * `force` deletes it anyway and reports the same `used_by` list in the response.
 */
export const deletePalette = (name, { force = false } = {}) =>
  api(`${palettePath(name)}${force ? '?force=1' : ''}`, { method: 'DELETE' });

/** Path segment for a layer kind such as `master` or `frame:walk_0` (the colon stays literal). */
export function kindSegment(kind) {
  const i = kind.indexOf(':');
  if (i < 0) return encodeURIComponent(kind);
  return `${kind.slice(0, i)}:${encodeURIComponent(kind.slice(i + 1))}`;
}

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
