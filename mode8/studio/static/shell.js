// Mode 8 Studio — window shell: icons in the static markup, collapsible and resizable docks, collapsible
// panel sections, the timeline drawer and the floating preview. Layout state persists per browser.
//
// The editor (studio.js) never touches dock geometry; it only sets `#timeline[data-frames]` and reads
// nothing back. Both modules talk to the DOM hooks in index.html, so either can load first.

import { hydrateIcons } from './icons.js';

const KEY = 'mode8.studio.shell';
const LIMITS = { left: [200, 420], right: [272, 520] };
const DEFAULTS = { leftW: 248, rightW: 304 };
/** Below this window width the Assets dock starts closed, so the canvas keeps most of the window. */
const ASSETS_OPEN_MIN_WIDTH = 1680;

const $ = (id) => document.getElementById(id);
const app = $('app');

function load() {
  try {
    const raw = window.localStorage.getItem(KEY);
    const v = raw ? JSON.parse(raw) : {};
    return v && typeof v === 'object' ? v : {};
  } catch {
    return {};
  }
}

const state = load();

function save() {
  try {
    window.localStorage.setItem(KEY, JSON.stringify(state));
  } catch {
    // Private window: the layout simply resets next time.
  }
}

const clamp = (v, [lo, hi]) => Math.max(lo, Math.min(hi, Math.round(v)));
const compact = window.matchMedia('(max-width: 1023.98px)');

// ---------------------------------------------------------------------------- docks

function applyWidths() {
  app.style.setProperty('--left-w', `${clamp(state.leftW || DEFAULTS.leftW, LIMITS.left)}px`);
  app.style.setProperty('--right-w', `${clamp(state.rightW || DEFAULTS.rightW, LIMITS.right)}px`);
}

function dockOpen(which) {
  if (which === 'left') {
    if (state.left === 'open' || state.left === 'closed') return state.left === 'open';
    return window.innerWidth >= ASSETS_OPEN_MIN_WIDTH;
  }
  return state.right !== 'closed';
}

function syncDocks() {
  const left = dockOpen('left'), right = dockOpen('right');
  app.dataset.left = left ? 'open' : 'closed';
  app.dataset.right = right ? 'open' : 'closed';
  const pressed = (id, on) => { const el = $(id); if (el) el.setAttribute('aria-pressed', on ? 'true' : 'false'); };
  pressed('btn-dock-left', left);
  pressed('btn-dock-right', right);
  for (const id of ['asset-switch', 'btn-rail-assets']) {
    const el = $(id);
    if (el) el.setAttribute('aria-expanded', String(compact.matches ? document.body.dataset.drawer === 'left' : left));
  }
}

/** Open or close a dock; `null` toggles. The choice is remembered. */
export function setDock(which, open = null) {
  const now = dockOpen(which);
  const next = open === null ? !now : !!open;
  state[which] = next ? 'open' : 'closed';
  save();
  syncDocks();
  if (which === 'left' && next) {
    const search = $('asset-search');
    if (search && !compact.matches) search.focus({ preventScroll: true });
  }
}

function bindResizer(handle) {
  const which = handle.dataset.dock;
  const key = which === 'left' ? 'leftW' : 'rightW';
  const current = () => clamp(state[key] || DEFAULTS[key], LIMITS[which]);
  handle.addEventListener('pointerdown', (ev) => {
    if (ev.button !== 0) return;
    ev.preventDefault();
    const x0 = ev.clientX, w0 = current();
    handle.setPointerCapture(ev.pointerId);
    handle.classList.add('dragging');
    document.body.classList.add('resizing');
    const move = (e) => {
      const dx = e.clientX - x0;
      state[key] = clamp(which === 'left' ? w0 + dx : w0 - dx, LIMITS[which]);
      applyWidths();
    };
    const up = () => {
      handle.removeEventListener('pointermove', move);
      handle.classList.remove('dragging');
      document.body.classList.remove('resizing');
      save();
    };
    handle.addEventListener('pointermove', move);
    handle.addEventListener('pointerup', up, { once: true });
    handle.addEventListener('pointercancel', up, { once: true });
  });
  handle.addEventListener('dblclick', () => {
    delete state[key];
    applyWidths();
    save();
  });
  handle.addEventListener('keydown', (ev) => {
    const step = ev.shiftKey ? 48 : 16;
    const grow = which === 'left' ? 1 : -1;
    let w = current();
    if (ev.key === 'ArrowLeft') w -= step * grow;
    else if (ev.key === 'ArrowRight') w += step * grow;
    else return;
    ev.preventDefault();
    ev.stopPropagation();
    state[key] = clamp(w, LIMITS[which]);
    applyWidths();
    save();
  });
}

// ---------------------------------------------------------------------------- sections

function bindSections() {
  state.sections = state.sections && typeof state.sections === 'object' ? state.sections : {};
  for (const panel of document.querySelectorAll('.panel[data-collapsed]')) {
    const btn = panel.querySelector('.panel-toggle');
    if (!btn) continue;
    const id = panel.id;
    const set = (collapsed) => {
      panel.dataset.collapsed = collapsed ? 'true' : 'false';
      btn.setAttribute('aria-expanded', String(!collapsed));
    };
    set(state.sections[id] === 'collapsed');
    btn.addEventListener('click', () => {
      const collapsed = panel.dataset.collapsed !== 'true';
      set(collapsed);
      state.sections[id] = collapsed ? 'collapsed' : 'open';
      save();
    });
  }
}

// ---------------------------------------------------------------------------- timeline

/**
 * The timeline is a 32 px bar when the asset has no frames, and opens to show them when it does,
 * unless the user closed it by hand (remembered).
 */
function syncTimeline() {
  const tl = $('timeline');
  const frames = Number(tl.dataset.frames) || 0;
  const open = frames > 0 && state.timeline !== 'closed';
  tl.dataset.collapsed = open ? 'false' : 'true';
  $('timeline-toggle').setAttribute('aria-expanded', String(open));
}

function bindTimeline() {
  const tl = $('timeline');
  $('timeline-toggle').addEventListener('click', () => {
    const open = tl.dataset.collapsed === 'true';
    state.timeline = open ? 'open' : 'closed';
    save();
    syncTimeline();
  });
  new MutationObserver(syncTimeline).observe(tl, { attributes: true, attributeFilter: ['data-frames'] });
  syncTimeline();
}

// ---------------------------------------------------------------------------- preview

function bindPreview() {
  const card = $('stage-preview');
  const btn = $('btn-preview-toggle');
  const set = (collapsed) => {
    card.dataset.collapsed = collapsed ? 'true' : 'false';
    btn.setAttribute('aria-expanded', String(!collapsed));
  };
  set(state.preview === 'collapsed');
  btn.addEventListener('click', () => {
    const collapsed = card.dataset.collapsed !== 'true';
    set(collapsed);
    state.preview = collapsed ? 'collapsed' : 'open';
    save();
  });
}

// ---------------------------------------------------------------------------- popovers

/**
 * `<details>` popovers in clipped bars (the timeline's rig options): the panel is fixed-positioned
 * next to its button, opens upward when there is no room below, and closes on Esc or an outside click.
 */
function bindPopovers() {
  const place = (d) => {
    const pop = d.querySelector('.popover');
    const btn = d.querySelector('summary');
    if (!pop || !btn) return;
    const r = btn.getBoundingClientRect();
    const w = pop.offsetWidth || 200, hgt = pop.offsetHeight || 120;
    const left = Math.max(8, Math.min(window.innerWidth - w - 8, r.right - w));
    const below = r.bottom + 6 + hgt < window.innerHeight;
    pop.style.left = `${Math.round(left)}px`;
    pop.style.top = `${Math.round(below ? r.bottom + 6 : r.top - hgt - 6)}px`;
  };
  for (const d of document.querySelectorAll('details.tl-more')) {
    d.addEventListener('toggle', () => { if (d.open) place(d); });
  }
  document.addEventListener('pointerdown', (ev) => {
    for (const d of document.querySelectorAll('details.tl-more[open]')) if (!d.contains(ev.target)) d.open = false;
  }, true);
  document.addEventListener('keydown', (ev) => {
    if (ev.key !== 'Escape') return;
    for (const d of document.querySelectorAll('details.tl-more[open]')) {
      d.open = false;
      d.querySelector('summary').focus();
    }
  });
  window.addEventListener('resize', () => {
    for (const d of document.querySelectorAll('details.tl-more[open]')) place(d);
  });
}

// ---------------------------------------------------------------------------- wiring

function bindDocks() {
  $('btn-dock-left').addEventListener('click', () => setDock('left'));
  $('btn-dock-right').addEventListener('click', () => setDock('right'));
  const assets = () => {
    if (compact.matches) return;   // compact: the drawer buttons own this (studio.js)
    setDock('left');
  };
  $('asset-switch').addEventListener('click', assets);
  $('btn-rail-assets').addEventListener('click', assets);
  $('btn-asset-close').addEventListener('click', () => setDock('left', false));
  for (const handle of document.querySelectorAll('.dock-resizer')) bindResizer(handle);
  // An automatic (never chosen) Assets dock follows the window across the threshold.
  window.addEventListener('resize', () => {
    if (state.left !== 'open' && state.left !== 'closed') syncDocks();
  });
  compact.addEventListener?.('change', syncDocks);
  new MutationObserver(syncDocks).observe(document.body, { attributes: true, attributeFilter: ['data-drawer'] });
}

hydrateIcons();
applyWidths();
syncDocks();
bindDocks();
bindSections();
bindTimeline();
bindPreview();
bindPopovers();

window.__mode8shell = { state, setDock, syncTimeline, hydrateIcons };
