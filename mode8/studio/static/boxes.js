// Mode 8 Studio — the gameplay-box editor (the Boxes tab): hurtbox and hitbox per frame, one body shape
// per sprite, over the frame they belong to. Drag to draw a box, drag inside to move it, drag an edge or
// a corner to resize it; each change is one undoable step (PUT /api/assets/{name}/boxes). What is saved
// is what `export --formats godot_scene` writes into the scene (boxes.json beside the art).
// Vanilla ES module, no build step.

export const BOX_KINDS = ['hurtbox', 'hitbox', 'body'];
export const BOX_LABELS = { hurtbox: 'Hurt', hitbox: 'Hit', body: 'Body' };
const BOX_TIPS = {
  hurtbox: 'Hurtbox: where this frame can be hit',
  hitbox: 'Hitbox: where this frame deals damage (attack frames)',
  body: 'Body: the collision shape, one for every frame',
};
const COLORS = { hurtbox: [77, 163, 255], hitbox: [255, 90, 90], body: [89, 217, 142] };

/** A box clamped to the canvas with at least 1 px each way, or null. */
export function clampBox(b, w, h) {
  if (!b) return null;
  let x = Math.round(b.x), y = Math.round(b.y), bw = Math.round(b.w), bh = Math.round(b.h);
  if (bw < 0) { x += bw; bw = -bw; }
  if (bh < 0) { y += bh; bh = -bh; }
  x = Math.max(0, Math.min(w - 1, x));
  y = Math.max(0, Math.min(h - 1, y));
  bw = Math.max(1, Math.min(w - x, bw));
  bh = Math.max(1, Math.min(h - y, bh));
  return { x, y, w: bw, h: bh };
}

/** Which part of box `b` sprite point (fx, fy) grabs: 'move', an edge set like 'nw' / 'e', or null. */
export function grabOf(b, fx, fy, tol) {
  if (!b) return null;
  const l = b.x, t = b.y, r = b.x + b.w, btm = b.y + b.h;
  if (fx < l - tol || fx > r + tol || fy < t - tol || fy > btm + tol) return null;
  let edge = '';
  if (Math.abs(fy - t) <= tol) edge += 'n';
  else if (Math.abs(fy - btm) <= tol) edge += 's';
  if (Math.abs(fx - l) <= tol) edge += 'w';
  else if (Math.abs(fx - r) <= tol) edge += 'e';
  if (edge) return edge;
  return fx > l && fx < r && fy > t && fy < btm ? 'move' : null;
}

/**
 * The box editor. `ctx`: S, $, h, clear, api, assetPath, run, toast, redraw, renderContext, flushSaves,
 * adoptUndo(res), frameName() (the frame the Boxes tab shows), size() ([w, h]), dpr().
 */
export function createBoxes(ctx) {
  const { S, h } = ctx;
  let data = null;          // GET /boxes answer for S.name
  let forAsset = null;
  let kind = 'hurtbox';
  let pending = null;       // a load in flight
  let preview = null;       // {kind, frame, box} while a drag is in progress

  async function load(force = false) {
    if (!S.name) return null;
    if (!force && data && forAsset === S.name) return data;
    const name = S.name;
    pending = ctx.api(ctx.assetPath(name, '/boxes'));
    try {
      const res = await pending;
      if (name !== S.name) return null;
      data = res;
      forAsset = name;
      ctx.redraw();
      ctx.renderContext();
      return data;
    } finally {
      pending = null;
    }
  }

  function reset() {
    data = null;
    forAsset = null;
    preview = null;
  }

  /** The effective box of `k` on frame `f` (body is per sprite), and whether it is the automatic one. */
  function boxOf(k, f) {
    if (!data) return { box: null, auto: true };
    if (k === 'body') return { box: data.body || null, auto: !!data.body_auto };
    const fr = (data.frames || {})[f];
    if (!fr) return { box: null, auto: true };
    return { box: fr[k] || null, auto: !!(fr.auto && fr.auto[k]) };
  }

  /** Overlay for the canvas: body, hurtbox, hitbox and the feet pivot; automatic boxes are dashed. */
  function draw(g, ox, oy, sc, lw) {
    if (!data || forAsset !== S.name) return;
    const f = ctx.frameName();
    for (const k of ['body', 'hurtbox', 'hitbox']) {
      let { box, auto } = boxOf(k, f);
      if (preview && preview.kind === k && (k === 'body' || preview.frame === f)) {
        box = preview.box;
        auto = false;
      }
      if (!box) continue;
      const [r, gg, b] = COLORS[k];
      const x = ox + box.x * sc, y = oy + box.y * sc, w = box.w * sc, hh = box.h * sc;
      const active = k === kind;
      g.fillStyle = `rgba(${r},${gg},${b},${active ? 0.22 : 0.1})`;
      g.fillRect(x, y, w, hh);
      g.lineWidth = active ? 2 * lw : lw;
      g.strokeStyle = `rgba(${r},${gg},${b},${active ? 1 : 0.75})`;
      if (auto) g.setLineDash([4 * lw, 3 * lw]);
      g.strokeRect(x + g.lineWidth / 2, y + g.lineWidth / 2, w - g.lineWidth, hh - g.lineWidth);
      g.setLineDash([]);
      if (active) {
        // Corner handles on the box being edited.
        const s = 5 * lw;
        g.fillStyle = `rgb(${r},${gg},${b})`;
        for (const [hx, hy] of [[x, y], [x + w, y], [x, y + hh], [x + w, y + hh]]) g.fillRect(hx - s / 2, hy - s / 2, s, s);
      }
    }
    // Feet pivot: where the engine's origin sits on every frame.
    if (Array.isArray(data.pivot)) {
      const px = ox + data.pivot[0] * sc, py = oy + data.pivot[1] * sc;
      g.strokeStyle = '#ffc066';
      g.lineWidth = lw;
      g.beginPath();
      g.moveTo(px - 6 * lw, py);
      g.lineTo(px + 6 * lw, py);
      g.moveTo(px, py - 6 * lw);
      g.lineTo(px, py + 6 * lw);
      g.stroke();
    }
  }

  /** Start a drag at sprite point (fx, fy): grab the box being edited, or draw a new one. */
  function begin(fx, fy, ev) {
    if (!data) {
      load().catch(() => {});
      ctx.toast('Loading the boxes…');
      return null;
    }
    const f = ctx.frameName();
    if (kind !== 'body' && !f) {
      ctx.toast('This asset has no frames yet: build them in the timeline first', 'warn');
      return null;
    }
    const [w, hh] = ctx.size();
    const { box } = boxOf(kind, f);
    const tol = Math.max(0.4, (7 * ctx.dpr()) / Math.max(1, ctx.scale()));
    const grab = ev.shiftKey ? null : grabOf(box, fx, fy, tol);
    const st = { boxes: true, kind, frame: f, grab, from: [fx, fy], start: box ? { ...box } : null, w, h: hh };
    if (!grab) {
      st.grab = 'new';
      st.start = { x: Math.floor(fx), y: Math.floor(fy), w: 1, h: 1 };
    }
    preview = { kind, frame: f, box: clampBox(st.start, w, hh) };
    ctx.redraw();
    return st;
  }

  function move(st, fx, fy) {
    const dx = Math.round(fx - st.from[0]), dy = Math.round(fy - st.from[1]);
    const s = st.start;
    let b;
    if (st.grab === 'new') {
      const x0 = s.x, y0 = s.y, x1 = Math.floor(fx), y1 = Math.floor(fy);
      b = { x: Math.min(x0, x1), y: Math.min(y0, y1), w: Math.abs(x1 - x0) + 1, h: Math.abs(y1 - y0) + 1 };
    } else if (st.grab === 'move') {
      b = { x: Math.max(0, Math.min(st.w - s.w, s.x + dx)), y: Math.max(0, Math.min(st.h - s.h, s.y + dy)), w: s.w, h: s.h };
    } else {
      let { x, y } = s;
      let r = s.x + s.w, btm = s.y + s.h;
      if (st.grab.includes('w')) x = Math.min(r - 1, s.x + dx);
      if (st.grab.includes('e')) r = Math.max(x + 1, s.x + s.w + dx);
      if (st.grab.includes('n')) y = Math.min(btm - 1, s.y + dy);
      if (st.grab.includes('s')) btm = Math.max(y + 1, s.y + s.h + dy);
      b = { x, y, w: r - x, h: btm - y };
    }
    preview = { kind: st.kind, frame: st.frame, box: clampBox(b, st.w, st.h) };
    ctx.redraw();
  }

  async function end(st, cancel) {
    const box = preview && preview.box;
    preview = null;
    ctx.redraw();
    if (cancel || !box) return;
    const same = st.start && st.grab !== 'new' && box.x === st.start.x && box.y === st.start.y && box.w === st.start.w && box.h === st.start.h;
    if (same) return;
    await save(st.kind, st.frame, box);
  }

  /** Save one box (`value`: a box, 'auto' for the computed one, or null for none). */
  async function save(k, f, value) {
    if (!S.name) return;
    const body = k === 'body' ? { body: value } : { frames: { [f]: { [k]: value } } };
    const name = S.name;
    const res = await ctx.api(ctx.assetPath(name, '/boxes'), { method: 'PUT', body });
    if (name !== S.name) return;
    data = res;
    forAsset = name;
    ctx.adoptUndo(res);
    ctx.redraw();
    ctx.renderContext();
  }

  /** Arrow keys move the box being edited by 1 px (8 with Shift). */
  function nudge(dx, dy) {
    const f = ctx.frameName();
    const { box } = boxOf(kind, f);
    if (!box) return false;
    const [w, hh] = ctx.size();
    const b = clampBox({ ...box, x: Math.max(0, Math.min(w - box.w, box.x + dx)), y: Math.max(0, Math.min(hh - box.h, box.y + dy)) }, w, hh);
    ctx.run(null, () => save(kind, f, b));
    return true;
  }

  /** The Boxes tab's context bar: which box, Auto / None, and what the export does with them. */
  function renderContext(bar) {
    const f = ctx.frameName();
    const seg = h('span', { class: 'seg ctx-group box-kinds', role: 'group', 'aria-label': 'Box to edit' });
    for (const k of BOX_KINDS) {
      const [r, g, b] = COLORS[k];
      const btn = h('button', {
        dataset: { box: k, tip: BOX_TIPS[k] },
        onclick: () => { kind = k; ctx.renderContext(); ctx.redraw(); },
      }, h('i', { class: 'box-dot', style: `background:rgb(${r},${g},${b})` }), BOX_LABELS[k]);
      btn.setAttribute('aria-pressed', String(kind === k));
      seg.append(btn);
    }
    const { box, auto } = boxOf(kind, f);
    const where = kind === 'body' ? 'every frame' : (f ? `frame ${f}` : 'no frame');
    const note = !data ? 'Loading the boxes…'
      : (box ? `${BOX_LABELS[kind]} on ${where}: ${box.w}×${box.h} at ${box.x},${box.y}${auto ? ' (automatic)' : ''}`
        : `No ${BOX_LABELS[kind].toLowerCase()} box on ${where}. Drag on the art to draw one.`);
    bar.append(
      seg,
      h('span', { class: 'note hint spacer' }, note),
      h('span', { class: 'ctx-group' },
        h('button', {
          class: 'btn sm', disabled: !data || auto, dataset: { tip: 'Back to the box Mode 8 works out from the art' },
          onclick: (ev) => ctx.run(ev.currentTarget, () => save(kind, f, 'auto')),
        }, 'Automatic'),
        h('button', {
          class: 'btn sm', disabled: !data || !box, dataset: { tip: kind === 'hitbox' ? 'This frame deals no damage' : 'No box here' },
          onclick: (ev) => ctx.run(ev.currentTarget, () => save(kind, f, null)),
        }, 'None')),
    );
    if (data && data.export_applies === false) {
      bar.append(h('span', { class: 'chip warn', dataset: { tip: 'This version exports the automatic boxes; your edits are kept for when it reads them' } }, 'Export uses automatic boxes'));
    }
  }

  return {
    load, reset, draw, begin, move, end, save, nudge, renderContext,
    get kind() { return kind; },
    set kind(k) { if (BOX_KINDS.includes(k)) kind = k; },
    get data() { return data; },
    loading: () => !!pending,
  };
}
