// Mode 8 Studio — the candidate tray. AI candidates dock across the bottom of the stage at the largest
// whole zoom that fits (3x or more whenever the window allows), beside the draft and the current art.
// Vanilla ES module, no build step.
//
// Rendering is keyed by candidate index and synchronous: the streamed updates of a running job and its
// final report update the same cards in place, so two renders racing each other can never duplicate a
// card (round 1's renderTray awaited between clearing the tray and filling it).

/** Candidates are shown at least this large whenever the window has the room. */
export const TRAY_MIN_ZOOM = 3;
const MAX_ZOOM = 8;
// Tile chrome in unscaled CSS px (multiplied by the interface size when planning).
const TILE_PAD = 14;     // 6 px padding and a 1 px border on each side
const TILE_ROW = 30;     // gap + the name, verdict and Use row
const REF_ROW = 24;      // gap + the label of a reference tile
const GAP = 10;
const REF_GAP = 8;
const SECTION_GAP = 14;

/**
 * Plan the tray: visual px per sprite pixel for the candidates (`zoom`) and for the reference tiles
 * (`refZoom`, 0 = hidden), and whether the references stack in a column (`stack`).
 *
 * Preference: everything side by side at one zoom of at least `minZoom`; else candidates at `minZoom` or
 * more with the references stacked smaller beside them (hidden only when even 1x does not fit); else
 * (a small window or a large scene) the largest zoom whose candidates fit, which may scroll (`fits` false).
 * `width`/`height` are the room in visual px; `scale` is the interface size the tile chrome is drawn at.
 */
export function planTray({ width, height, n, refs = 2, sw, sh, scale = 1, minZoom = TRAY_MIN_ZOOM, maxZoom = MAX_ZOOM }) {
  const pad = TILE_PAD * scale, row = TILE_ROW * scale, refRow = REF_ROW * scale;
  const gap = GAP * scale, rgap = REF_GAP * scale, sgap = SECTION_GAP * scale;
  n = Math.max(1, n | 0);
  const candW = (z) => n * (sw * z + pad) + (n - 1) * gap;
  const tileH = (z) => sh * z + pad + row;
  const refTileH = (z) => sh * z + pad + refRow;
  const refsSide = (z) => (refs ? refs * (sw * z + pad) + (refs - 1) * rgap + sgap : 0);
  const fitsH = (z) => tileH(z) <= height;
  for (let z = maxZoom; z >= minZoom; z--) {
    if (fitsH(z) && candW(z) + refsSide(z) <= width) return { zoom: z, refZoom: refs ? z : 0, stack: false, fits: true };
  }
  for (let z = maxZoom; z >= minZoom; z--) {
    if (!fitsH(z) || candW(z) > width) continue;
    const room = width - candW(z) - sgap;
    for (let r = z - 1; r >= 1 && refs; r--) {
      if (sw * r + pad <= room && refs * refTileH(r) + (refs - 1) * rgap <= tileH(z)) {
        return { zoom: z, refZoom: r, stack: refs > 1, fits: true };
      }
    }
    return { zoom: z, refZoom: 0, stack: false, fits: true };
  }
  for (let z = Math.min(maxZoom, minZoom - 1); z >= 1; z--) {
    if (fitsH(z) && candW(z) <= width) {
      return { zoom: z, refZoom: refs ? z : 0, stack: false, fits: candW(z) + refsSide(z) <= width };
    }
  }
  return { zoom: 1, refZoom: refs ? 1 : 0, stack: false, fits: false };
}

/** Removes CLI wording (flags, `mode8 ...` commands, parenthesised hints) from a backend sentence. */
function stripCli(text) {
  return String(text)
    .replace(/`[^`]*`/g, '')
    .replace(/\s*\([^()]*(?:mode8 |--)[^()]*\)/g, '')
    .replace(/[;,]?\s*(?:or )?(?:use|try|run|pass)\s+[^.;]*(?:mode8 |--)[^.;]*/gi, '')
    .replace(/\s*--[a-z][\w-]*(?:\s+\S+)?/g, '')
    .replace(/\s{2,}/g, ' ')
    .replace(/\s+([.;,])/g, '$1')
    .trim();
}

const sentence = (t) => {
  const s = String(t).trim().replace(/[;,:]\s*$/, '');
  if (!s) return '';
  return s.charAt(0).toUpperCase() + s.slice(1) + (/[.!?]$/.test(s) ? '' : '.');
};

/**
 * A backend warning as one plain sentence and the action that answers it, if any:
 * `{code, text, action}` with action `'sharper' | 'colors' | null`. Never returns CLI flag text.
 */
export function plainWarning(raw) {
  const text = String(raw || '').trim();
  if (!text) return null;
  let m = /finer than (\d+)\s*x\s*(\d+).*?reduced\s+([\d.]+)\s*:\s*1/i.exec(text);
  if (m) {
    return {
      code: 'soft',
      text: `Came out soft: the AI drew finer detail than ${m[1]}×${m[2]} holds, and shrinking it ${Number(m[3]).toFixed(1)} to 1 blurred the small shapes.`,
      action: 'sharper',
    };
  }
  if (/detail[_ ]loss|sharpness|came out soft|too soft|blurr/i.test(text)) {
    return { code: 'soft', text: sentence(stripCli(text)), action: 'sharper' };
  }
  if (/palette cannot hold|palette_fit/i.test(text)) {
    return { code: 'palette', text: 'Some colors did not fit the palette and were swapped for the nearest ones.', action: 'colors' };
  }
  if (/seamless tiling on a transparent/i.test(text)) {
    return { code: 'tile_alpha', text: 'Only the opaque pixels of a transparent tile wrap seamlessly.', action: null };
  }
  if (/art[- ]type tile is experimental|sheet of small tiles/i.test(text)) {
    return { code: 'tile_experimental', text: 'Seamless tiles from the AI are experimental: it tends to paint a sheet of small tiles.', action: null };
  }
  if (/no \{\{seed\}\} slot/i.test(text)) return { code: 'seed', text: 'This workflow has no seed, so every candidate will look the same.', action: null };
  if (/no \{\{draft_image\}\} slot/i.test(text)) return { code: 'draft', text: 'This workflow ignores the pose draft.', action: null };
  const plain = sentence(stripCli(text));
  return plain ? { code: 'other', text: plain, action: null } : null;
}

const isAnimate = (job) => !!job && (job.kind === 'animate' || job.mode === 'animate');

const TERMINAL = new Set(['complete', 'completed', 'done', 'succeeded', 'success', 'error', 'failed', 'cancelled', 'canceled']);
const jobState = (job) => {
  const st = String((job && job.status) || '').toLowerCase();
  if (st === 'error' || st === 'failed') return 'failed';
  if (st.startsWith('cancel')) return 'cancelled';
  return TERMINAL.has(st) ? 'done' : 'running';
};

/**
 * The tray controller. `ctx` hands in the editor's state and actions (dependency injection keeps this
 * module free of studio.js internals): S, $, h, clear, icon, apiBitmap, uiScale, spriteSize,
 * referenceTiles, togglePin, isPinned, clearPeek, accept, regenerate, candidateNote, pinsLine, onToggle.
 */
export function createTray(ctx) {
  const { $, h, clear } = ctx;
  const dock = $('tray-dock');
  let jobId = null;
  let job = null;
  const cards = new Map();   // candidate index -> {el, img, canvas, note, accept, pins, bmp, loading, data}
  let closedFor = null;      // the job the user hid the tray for (it stays hidden for that job)
  let size = null;           // [w, h] of the candidates (the first bitmap wins)
  let plan = null;
  let used = null;           // index of the candidate accepted from this tray

  const isOpen = () => !dock.hidden;

  function setOpen(on) {
    if (isOpen() === on) return;
    dock.hidden = !on;
    if (!on) ctx.clearPeek();
    if (on) requestAnimationFrame(layout);
    ctx.onToggle(on);
  }

  function reset() {
    clearTimeout(playTimer);
    playAt = 0;
    jobId = null;
    job = null;
    cards.clear();
    size = null;
    used = null;
    clear($('tray'));
    clear($('tray-pending'));
    clear($('tray-refs'));
    clear($('tray-advice')).hidden = true;
    $('tray-status').textContent = '';
    setOpen(false);
  }

  function cardFor(index) {
    let c = cards.get(index);
    if (c) return c;
    const canvas = h('canvas', { width: 1, height: 1 });
    const label = h('span', { class: 'pend-label' });
    const img = h('div', { class: 'tile-img', dataset: { bg: ctx.S.bg } }, canvas, label);
    const note = h('span', { class: 'tile-note' });
    const name = h('span', { class: 'tile-name' }, `#${index}`);
    const accept = h('button', {
      class: 'btn sm primary cand-accept',
      dataset: { tip: 'Replace the artwork with this candidate (undoable)' },
      onclick: (ev) => {
        ev.stopPropagation();
        const btn = ev.currentTarget;
        ctx.accept(job, index, btn).then((ok) => { if (ok) markUsed(index); });
      },
    }, 'Use this');
    const pins = h('div', { class: 'cand-pins' });
    const el = h('div', {
      class: 'tile cand pending', tabIndex: 0, role: 'listitem',
      dataset: { index: String(index) },
      'aria-label': `Candidate ${index}`,
    }, img, h('div', { class: 'tile-row' }, name, note, accept), pins);
    c = { el, img, canvas, label, note, accept, pins, name, bmp: null, loading: false, data: null, index };
    const toggle = () => { if (c.bmp) ctx.togglePin({ bmp: c.bmp, index, card: el }); };
    el.addEventListener('click', (ev) => { if (!ev.target.closest('button')) toggle(); });
    el.addEventListener('keydown', (ev) => {
      if (ev.target !== el || (ev.key !== 'Enter' && ev.key !== ' ')) return;
      ev.preventDefault();
      ev.stopPropagation();
      toggle();
    });
    // Hover peeks the candidate on the canvas while nothing is pinned for compare.
    el.addEventListener('pointerenter', () => { if (c.bmp) ctx.peek(c.bmp, true); });
    el.addEventListener('pointerleave', () => { if (c.bmp) ctx.peek(c.bmp, false); });
    cards.set(index, c);
    return c;
  }

  function markUsed(index) {
    used = index;
    for (const [i, c] of cards) c.el.dataset.used = String(i === index);
  }

  function loadBitmap(c, url) {
    if (c.bmp || c.loading || !url) return;
    c.loading = true;
    const forJob = jobId;
    ctx.apiBitmap(url).then((bmp) => {
      c.loading = false;
      if (forJob !== jobId || !c.el.isConnected) return;
      c.bmp = bmp;
      if (!size) size = [bmp.width, bmp.height];
      c.el.classList.remove('pending', 'failed');
      c.label.textContent = '';
      layout();
      ctx.candidateLoaded(c.index, bmp);
    }).catch(() => {
      c.loading = false;
    });
  }

  /** Render (or update) the tray for `next`; opens it unless the user hid it for this job. */
  function render(next) {
    if (!next) return;
    const id = next.id || next.job_id || null;
    if (id !== jobId || !jobId) {
      reset();
      jobId = id;
    }
    job = next;
    const state = jobState(next);
    // An AI animation job streams frames (one tile per frame) instead of alternative candidates.
    const anim = isAnimate(next);
    dock.dataset.kind = anim ? 'animate' : 'gen';
    const byIndex = new Map();
    if (anim) {
      (Array.isArray(next.frames) ? next.frames : []).forEach((f, i) => {
        if (f && f.status === 'done' && f.url) byIndex.set(Number.isInteger(f.index) ? f.index : i + 1, f);
      });
    } else {
      const cands = Array.isArray(next.candidates) ? next.candidates : [];
      cands.forEach((c, i) => byIndex.set(c && Number.isInteger(c.index) ? c.index : i + 1, c || {}));
    }
    const total = Math.max(byIndex.size, Number(anim ? (next.frames_total || (next.frames || []).length)
      : (next.candidates_total || next.n || (next.params && next.params.n))) || 1);
    const current = Number(anim ? next.frame : next.candidate) || null;
    if ((state === 'failed' || state === 'cancelled') && !byIndex.size) {
      setOpen(false);
      return;
    }
    const indices = state === 'running' ? Array.from({ length: total }, (_, i) => i + 1) : [...byIndex.keys()];
    if (state === 'done') {
      for (let i = 1; i <= total; i++) if (!byIndex.has(i) && !indices.includes(i)) indices.push(i);
      indices.sort((a, b) => a - b);
    }
    // Finished candidates live in #tray (index order); tiles still being drawn wait in #tray-pending
    // beside it, so "#tray .cand" always means a candidate that exists.
    const tray = $('tray');
    const pending = $('tray-pending');
    let prev = null;
    let prevPending = null;
    for (const index of indices) {
      const c = cardFor(index);
      const data = byIndex.get(index) || null;
      c.data = data;
      if (anim) {
        const f = (next.frames || []).find((x, i) => (Number.isInteger(x.index) ? x.index : i + 1) === index);
        c.name.textContent = f && f.name ? String(f.name) : `Frame ${index}`;
        c.el.setAttribute('aria-label', `Frame ${index}`);
      }
      if (data) {
        loadBitmap(c, data.url || `/api/jobs/${encodeURIComponent(jobId)}/candidate/${index}`);
        const note = anim ? { text: data.duration_ms ? `${Math.round(data.duration_ms)} ms` : '', kind: '' } : ctx.candidateNote(data);
        c.note.textContent = note.text;
        c.note.className = `tile-note ${note.kind || ''}`;
        c.note.dataset.tip = note.tip || '';
        if (!c.bmp) c.label.textContent = 'Loading…';
      } else if (state === 'running') {
        const stage = String(next.stage || '');
        let label = 'Waiting';
        if (current === index && stage === 'rendering') label = 'Drawing…';
        else if (current === index && stage === 'processing') label = 'Cleaning up…';
        else if (current && index < current && stage !== 'waiting' && stage !== 'queued') label = 'Finishing…';
        c.label.textContent = label;
        c.note.textContent = '';
      } else {
        c.el.classList.remove('pending');
        c.el.classList.add('failed');
        c.label.textContent = 'Failed';
        c.note.textContent = '';
      }
      c.accept.disabled = !data || state === 'running';
      // A tile still being drawn keeps the row's height but shows no button yet; an animation is used whole.
      c.accept.style.visibility = data && !anim ? '' : 'hidden';
      c.accept.hidden = anim;
      // Move a card only when it is out of order (moving a focused card would drop its focus).
      const home = data ? tray : pending;
      const before = data ? prev : prevPending;
      if (c.el.parentNode !== home || c.el.previousElementSibling !== before) {
        if (before) before.after(c.el);
        else home.prepend(c.el);
      }
      if (data) prev = c.el;
      else prevPending = c.el;
    }
    for (const [index, c] of cards) {
      if (!indices.includes(index)) {
        c.el.remove();
        cards.delete(index);
      }
    }
    renderRefs();
    renderStatus();
    renderAdvice();
    syncPins();
    if (closedFor !== jobId) setOpen(true);
    layout();
  }

  /** The playing preview of an animation job: cycles the frames that have arrived. */
  let playTimer = 0;
  let playAt = 0;
  function playPreview() {
    clearTimeout(playTimer);
    const tile = $('tray-refs').querySelector('[data-ref="play"]');
    if (!tile || !isOpen()) return;
    const frames = [...cards.values()].filter((c) => c.bmp).sort((a, b) => a.index - b.index);
    if (frames.length) {
      const c = frames[playAt % frames.length];
      playAt++;
      tile._src = c.bmp;
      const canvas = tile.querySelector('canvas');
      const g = canvas.getContext('2d');
      g.imageSmoothingEnabled = false;
      g.clearRect(0, 0, canvas.width, canvas.height);
      g.drawImage(c.bmp, 0, 0, canvas.width, canvas.height);
      const ms = (c.data && Number(c.data.duration_ms)) || 1000 / 8;
      playTimer = setTimeout(playPreview, Math.max(40, ms));
      return;
    }
    playTimer = setTimeout(playPreview, 250);
  }

  function renderRefs() {
    const box = $('tray-refs');
    const want = isAnimate(job)
      ? [{ key: 'play', label: 'Plays', canvas: null, rev: '' }, ...ctx.referenceTiles().filter((r) => r.key === 'now')]
      : ctx.referenceTiles();   // [{key, label, canvas}]
    const key = want.map((r) => `${r.key}:${r.rev}`).join('|');
    if (want.some((r) => r.key === 'play')) requestAnimationFrame(playPreview);
    if (box.dataset.key === key && box.childElementCount === want.length) {
      for (const r of want) paintRef(box.querySelector(`[data-ref="${r.key}"]`), r);
      return;
    }
    box.dataset.key = key;
    clear(box);
    for (const r of want) {
      const canvas = h('canvas', { width: 1, height: 1 });
      const tile = h('div', { class: 'tile ref', dataset: { ref: r.key } },
        h('div', { class: 'tile-img', dataset: { bg: ctx.S.bg } }, canvas),
        h('div', { class: 'tile-row' }, h('span', { class: 'tile-name' }, r.label)));
      box.append(tile);
      paintRef(tile, r);
    }
  }

  function paintRef(tile, r) {
    if (!tile) return;
    tile._src = r.canvas;
  }

  function renderStatus() {
    const el = $('tray-status');
    if (!job) {
      el.textContent = '';
      return;
    }
    const state = jobState(job);
    const n = [...cards.values()].filter((c) => c.data).length;
    const anim = isAnimate(job);
    let text;
    if (state === 'running') text = ctx.stageText(job);
    else if (anim) text = state === 'done' ? `${n} ${n === 1 ? 'frame' : 'frames'} of ${job.animation || 'the animation'}. Use them to replace the frames in the timeline.` : 'Cancelled.';
    else if (state === 'cancelled') text = n ? `Cancelled. ${n} finished ${n === 1 ? 'candidate' : 'candidates'}.` : 'Cancelled.';
    else text = n === 1 ? 'Click it to compare with the current art on the canvas.' : 'Click one to compare it with the current art on the canvas.';
    if (el.textContent !== text) el.textContent = text;
    $('tray-title').textContent = anim ? `AI ${job.animation || 'animation'}` : 'Candidates';
    $('btn-tray-again').disabled = state === 'running';
    const use = $('btn-tray-use');
    use.hidden = !anim;
    use.disabled = state !== 'done' || !n || used !== null;
    use.textContent = used !== null && anim ? 'In use' : 'Use these frames';
  }

  /** The job's advice: `job.advice` entries from the server, else its warnings in plain words. */
  function adviceItems() {
    if (!job || jobState(job) === 'running') return [];
    const out = [];
    const seen = new Set();
    const push = (a) => {
      if (!a || !a.text || seen.has(a.text)) return;
      seen.add(a.text);
      out.push(a);
    };
    const codes = new Set();
    if (Array.isArray(job.advice)) {
      for (const a of job.advice) {
        if (!a || typeof a !== 'object') continue;
        const p = plainWarning(a.text || '');
        const code = a.code || (p && p.code) || 'other';
        codes.add(code);
        push({ code, text: p ? p.text : '', action: code === 'soft' ? 'sharper' : (p && p.action), params: a.params });
      }
    }
    for (const w of Array.isArray(job.warnings) ? job.warnings : []) {
      if (typeof w !== 'string' || /^Candidate \d+ failed/i.test(w)) continue;
      const p = plainWarning(w);
      if (p && !codes.has(p.code)) push(p);
    }
    return out.slice(0, 2);
  }

  function renderAdvice() {
    const box = clear($('tray-advice'));
    const items = adviceItems();
    box.hidden = !items.length;
    for (const a of items) {
      const row = h('div', { class: 'adv-row', dataset: { code: a.code || '' } }, ctx.icon('alert', 16), h('span', { class: 'msg' }, a.text));
      const act = ctx.adviceAction(a, job);
      if (act) {
        row.append(h('button', {
          class: `btn sm${act.primary ? ' primary' : ''} adv-action`,
          dataset: { tip: act.tip || '', action: a.action || '' },
          onclick: (ev) => act.run(ev.currentTarget),
        }, act.label));
      }
      box.append(row);
    }
  }

  /** Pinned-pixel line on each candidate: how many hand-painted pixels Use this keeps. */
  function syncPins() {
    for (const c of cards.values()) {
      const line = c.pins;
      clear(line);
      if (!c.data) continue;
      const kids = ctx.pinsLine();
      if (kids) line.append(...kids);
    }
  }

  /** Size every tile for the room the tray has now. */
  function layout() {
    if (!isOpen()) return;
    const s = ctx.uiScale();
    const dpr = window.devicePixelRatio || 1;
    const body = $('tray-body');
    const center = $('center').getBoundingClientRect();
    const width = body.getBoundingClientRect().width - 24 * s;
    const chrome = (36 + ($('tray-advice').hidden ? 0 : 42) + 12 + 2) * s;
    const height = center.height * 0.6 - chrome;
    const [sw, sh] = size || ctx.spriteSize();
    const refTiles = [...$('tray-refs').children];
    plan = planTray({ width, height, n: Math.max(1, cards.size), refs: refTiles.length, sw, sh, scale: s });
    const sizeCanvas = (canvas, src, z) => {
      const k = Math.max(1, Math.round(z * dpr));
      const w = sw * k, hh = sh * k;
      if (canvas.width !== w || canvas.height !== hh) {
        canvas.width = w;
        canvas.height = hh;
      }
      canvas.style.width = `${(sw * z) / s}px`;
      canvas.style.height = `${(sh * z) / s}px`;
      const g = canvas.getContext('2d');
      g.imageSmoothingEnabled = false;
      g.clearRect(0, 0, w, hh);
      if (src) g.drawImage(src, 0, 0, w, hh);
    };
    for (const c of cards.values()) sizeCanvas(c.canvas, c.bmp, plan.zoom);
    const refs = $('tray-refs');
    refs.dataset.stack = String(!!plan.stack);
    refs.hidden = !plan.refZoom;
    for (const t of refTiles) sizeCanvas(t.querySelector('canvas'), t._src, Math.max(1, plan.refZoom));
    dock.dataset.zoom = String(plan.zoom);
    for (const el of dock.querySelectorAll('.tile-img')) el.dataset.bg = ctx.S.bg;
  }

  $('btn-tray-use').addEventListener('click', (ev) => {
    const btn = ev.currentTarget;
    ctx.acceptAnimation(job, btn).then((ok) => {
      if (ok) {
        used = 0;
        renderStatus();
      }
    });
  });

  $('btn-tray-close').addEventListener('click', () => {
    closedFor = jobId;
    setOpen(false);
  });
  // The room changes with the window, the docks and the timeline: re-plan the zoom.
  if (typeof ResizeObserver === 'function') {
    let raf = 0;
    new ResizeObserver(() => {
      cancelAnimationFrame(raf);
      raf = requestAnimationFrame(layout);
    }).observe($('center'));
  }

  return {
    render,
    reset,
    layout,
    status: renderStatus,
    /** Repaint the reference tiles (the art changed) and re-plan the sizes. */
    refresh() {
      if (!jobId) return;
      renderRefs();
      layout();
    },
    syncPins,
    isOpen,
    /** Show the tray again (the Generate pane's Show candidates). */
    show() {
      closedFor = null;
      if (job) render(job);
    },
    hide: () => setOpen(false),
    /** Current plan (zoom per sprite pixel), for tests and the selftest hook. */
    get plan() { return plan; },
    get jobId() { return jobId; },
    get count() { return cards.size; },
    cardEl: (index) => (cards.get(index) || {}).el || null,
    markUsed,
    get used() { return used; },
  };
}
