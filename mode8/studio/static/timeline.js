// Mode 8 Studio — the timeline's filmstrip and frame management: add, duplicate, delete, reorder (drag or
// menu) and per-frame duration, each one undoable step on the server (POST /api/assets/{name}/frames).
// Vanilla ES module, no build step. studio.js keeps playback and the rig controls.

/**
 * Frame timing is in ticks of the animation's fps (T2): a frame with 2 ticks is held twice as long.
 * `animations[anim].durations` holds one tick count per frame (1 when absent).
 */
export const MAX_TICKS = 64;
const ticksOf = (entry) => {
  const d = Math.round(Number(entry));
  return Number.isFinite(d) && d >= 1 ? d : 1;
};

/** Milliseconds a frame with `entry` ticks is held at `fps`. */
export function frameMs(entry, fps) {
  return (ticksOf(entry) * 1000) / Math.max(1, Number(fps) || 8);
}

/** The label under a frame: its hold when it is longer than one tick ("2×"). */
export function durationLabel(entry) {
  const t = ticksOf(entry);
  return t === 1 ? '' : `${t}×`;
}

export function createTimeline(ctx) {
  const { S, $, h, clear, icon } = ctx;
  let drag = null;   // {index, name} while a frame card is dragged

  const anim = () => (S.anim && ctx.animations()[S.anim]) || null;

  /** What the strip shows: the selected animation in order (repeats included), else every frame once. */
  function sequence() {
    const a = anim();
    const byName = new Map(S.frames.map((f) => [String(f.name).replace(/\.png$/i, ''), f]));
    if (a && Array.isArray(a.frames)) {
      const durations = Array.isArray(a.durations) ? a.durations : [];
      return a.frames.map((n, i) => ({ name: String(n), index: i, frame: byName.get(String(n).replace(/\.png$/i, '')) || null, duration: durations[i] ?? null }));
    }
    return S.frames.map((f, i) => ({ name: f.name, index: i, frame: f, duration: f.duration_ms ?? null }));
  }

  /** Milliseconds frame `i` of the playing list is held (the animation's own timing when it has one). */
  function delayAt(i) {
    const a = anim();
    if (!a || !Array.isArray(a.durations)) return 1000 / S.fps;
    const n = a.frames ? a.frames.length : 0;
    if (!n) return 1000 / S.fps;
    // Playback runs at the speed slider; a per-frame hold scales with it.
    const entry = a.durations[i % n];
    return frameMs(entry, S.fps);
  }

  async function op(body, done) {
    if (!S.name) return;
    await ctx.flushSaves();
    const res = await ctx.api(ctx.assetPath(S.name, '/frames'), { body });
    ctx.adoptDetail(res);
    if (done) ctx.toast(typeof done === 'function' ? done(res) : done);
    return res;
  }

  const needAnim = () => {
    if (S.anim) return true;
    ctx.toast('Pick an animation in the timeline first (the list next to FPS)', 'warn');
    return false;
  };

  const actions = {
    add: (source) => needAnim() && op({ op: 'add', animation: S.anim, source }, (r) => `Frame ${r.frame || ''} added to ${S.anim}`),
    duplicate: (item) => op({ op: 'duplicate', frame: item.name, animation: S.anim || undefined, to: S.anim ? item.index + 1 : undefined },
      (r) => `Frame ${r.frame || item.name} added`),
    remove: async (item) => {
      const where = S.anim ? ` from ${S.anim}` : '';
      const res = await op({ op: 'delete', frame: item.name, animation: S.anim || undefined, index: S.anim ? item.index : undefined },
        `Frame ${item.name} deleted${where}. Undo brings it back.`);
      if (res && S.frame === item.name && !(res.frames || []).some((f) => f.name === item.name)) await ctx.leaveFrame();
      return res;
    },
    move: (item, to) => needAnim() && op({ op: 'move', animation: S.anim, index: item.index, to }),
    duration: (item, ticks) => needAnim() && op({ op: 'duration', animation: S.anim, index: item.index, ticks },
      ticks && ticks > 1 ? `Frame ${item.index + 1} is held ${ticks} beats` : `Frame ${item.index + 1} is held one beat`),
  };

  function menuFor(item, x, y) {
    const seq = sequence();
    const items = [
      { label: 'Duplicate', icon: 'duplicate', run: () => ctx.run(null, () => actions.duplicate(item)) },
      { label: 'Move left', icon: 'chevron-left', disabled: !S.anim || item.index === 0, run: () => ctx.run(null, () => actions.move(item, item.index - 1)) },
      { label: 'Move right', icon: 'chevron-right', disabled: !S.anim || item.index >= seq.length - 1, run: () => ctx.run(null, () => actions.move(item, item.index + 1)) },
      { label: 'Duration…', icon: 'history', disabled: !S.anim, run: () => editDuration(item, x, y) },
      { sep: true },
      { label: S.anim ? `Delete from ${S.anim}` : 'Delete frame', icon: 'trash', danger: true, run: () => ctx.run(null, () => actions.remove(item)) },
    ];
    ctx.showMenu(items, x, y);
  }

  /** A small popover with the hold in beats (ticks of the animation's speed) and what that is in ms. */
  function editDuration(item, x, y) {
    const a = anim();
    const fps = a ? Number(a.fps) || S.fps : S.fps;
    const input = h('input', {
      type: 'number', min: 1, max: MAX_TICKS, step: 1, class: 'mono', 'aria-label': 'Frame hold in beats',
      value: String(ticksOf(item.duration)),
    });
    const ms = h('span', { class: 'dim mono' });
    const sync = () => { ms.textContent = `= ${Math.round(frameMs(input.value, fps))} ms at ${fps} fps`; };
    input.addEventListener('input', sync);
    sync();
    const set = (ticks) => {
      ctx.closeMenu();
      ctx.run(null, () => actions.duration(item, ticks));
    };
    const form = h('form', {
      class: 'dur-form',
      onsubmit: (ev) => {
        ev.preventDefault();
        const v = Math.round(Number(input.value));
        if (!Number.isFinite(v) || v < 1 || v > MAX_TICKS) {
          ctx.toast(`A frame is held 1 to ${MAX_TICKS} beats`, 'warn');
          return;
        }
        set(v);
      },
    },
      h('div', { class: 'sub' }, `Frame ${item.index + 1} of ${S.anim}`),
      h('label', { class: 'field' }, h('span', null, 'Held for (beats of the animation speed)'), input, ms),
      h('div', { class: 'row end' },
        h('button', { type: 'button', class: 'btn sm', onclick: () => set(1) }, 'One beat'),
        h('button', { type: 'submit', class: 'btn sm primary' }, 'Set')));
    ctx.showMenu([{ node: form }], x, y);
    requestAnimationFrame(() => { input.focus(); input.select(); });
  }

  function card(item) {
    const label = String(item.name).replace(/\.png$/i, '');
    const a = anim();
    const dur = durationLabel(item.duration);
    const el = h('button', {
      class: 'frame',
      draggable: S.anim ? 'true' : 'false',
      dataset: { frame: item.name, index: String(item.index), tip: S.anim ? `Edit frame ${label}. Drag to reorder, right-click for more.` : `Edit frame ${label}` },
      onclick: () => ctx.run(null, () => ctx.selectFrame(item.name)),
      oncontextmenu: (ev) => {
        ev.preventDefault();
        menuFor(item, ev.clientX, ev.clientY);
      },
      onkeydown: (ev) => {
        if (ev.key === 'Delete' || ev.key === 'Backspace') {
          ev.preventDefault();
          ev.stopPropagation();
          ctx.run(null, () => actions.remove(item));
        } else if (ev.key === 'ContextMenu' || (ev.shiftKey && ev.key === 'F10')) {
          ev.preventDefault();
          const r = el.getBoundingClientRect();
          menuFor(item, r.left, r.bottom);
        }
      },
    },
      h('canvas', { width: 48, height: 48, style: 'width:48px;height:48px' }),
      h('span', { class: 'nm' }, label),
      dur ? h('span', { class: 'dur', dataset: { tip: `Held ${durationLabel(item.duration).replace('×', '')} beats: ${Math.round(frameMs(item.duration, a ? a.fps : S.fps))} ms at ${a ? a.fps : S.fps} fps` } }, dur) : null,
      h('span', {
        class: 'frame-more', role: 'button', tabIndex: -1, 'aria-label': `Frame ${label} actions`,
        onclick: (ev) => {
          ev.stopPropagation();
          const r = ev.currentTarget.getBoundingClientRect();
          menuFor(item, r.left, r.bottom + 2);
        },
      }, icon('more', 14)),
    );
    el._item = item;
    if (item.frame && item.frame.custom) el.classList.add('custom');
    if (S.anim) bindDrag(el, item);
    return el;
  }

  function bindDrag(el, item) {
    el.addEventListener('dragstart', (ev) => {
      drag = { index: item.index, name: item.name };
      el.classList.add('dragging');
      ev.dataTransfer.effectAllowed = 'move';
      try { ev.dataTransfer.setData('text/plain', item.name); } catch { /* some browsers refuse */ }
    });
    el.addEventListener('dragend', () => {
      drag = null;
      el.classList.remove('dragging');
      for (const x of $('filmstrip').querySelectorAll('.drop-before, .drop-after')) x.classList.remove('drop-before', 'drop-after');
    });
    el.addEventListener('dragover', (ev) => {
      if (!drag) return;
      ev.preventDefault();
      const r = el.getBoundingClientRect();
      const after = ev.clientX > r.left + r.width / 2;
      el.classList.toggle('drop-after', after);
      el.classList.toggle('drop-before', !after);
    });
    el.addEventListener('dragleave', () => el.classList.remove('drop-before', 'drop-after'));
    el.addEventListener('drop', (ev) => {
      if (!drag) return;
      ev.preventDefault();
      const r = el.getBoundingClientRect();
      const after = ev.clientX > r.left + r.width / 2;
      let to = item.index + (after ? 1 : 0);
      if (drag.index < to) to -= 1;
      const from = { index: drag.index, name: drag.name };
      drag = null;
      el.classList.remove('drop-before', 'drop-after');
      if (to !== from.index) ctx.run(null, () => actions.move(from, to));
    });
  }

  /** Rebuild the strip (frames, durations, the add tile). */
  function render() {
    const strip = clear($('filmstrip'));
    const tl = $('timeline');
    tl.dataset.frames = String(S.name ? S.frames.length : 0);
    $('tl-count').textContent = S.frames.length ? String(S.frames.length) : '';
    if (!S.name) return;
    if (!S.frames.length) {
      strip.append(h('div', { class: 'none' }, 'No animation yet. Pick a rig and press Build frames.'));
      return;
    }
    for (const item of sequence()) strip.append(card(item));
    if (S.anim) {
      strip.append(h('button', {
        class: 'frame-add', 'aria-label': `Add a frame to ${S.anim}`,
        dataset: { tip: `Add a frame to ${S.anim}: a copy of the artwork (right-click for a blank one)` },
        onclick: () => ctx.run(null, () => actions.add('master')),
        oncontextmenu: (ev) => {
          ev.preventDefault();
          ctx.showMenu([
            { label: 'Copy of the artwork', icon: 'image', run: () => ctx.run(null, () => actions.add('master')) },
            { label: 'Blank frame', icon: 'plus', run: () => ctx.run(null, () => actions.add('blank')) },
          ], ev.clientX, ev.clientY);
        },
      }, icon('plus', 18)));
    }
    paint();
  }

  function paint() {
    for (const el of $('filmstrip').querySelectorAll('.frame')) {
      const f = el._item && el._item.frame;
      if (f && f.bmp) ctx.drawFit(el.querySelector('canvas'), f.bmp);
    }
  }

  return { render, paint, sequence, delayAt, actions };
}
