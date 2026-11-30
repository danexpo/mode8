// Mode 8 Studio — the History panel: every change to the asset as a named step (what changed, where, who,
// when), newest first, with the undo position marked. Clicking a step undoes or redoes to it.
// Vanilla ES module, no build step.

/** Journal op -> plain step name. Ops not listed read as their name in words. */
export const OP_LABELS = {
  create_asset: 'Created', starter_reset: 'Reset to the starter',
  save_master: 'Painted', studio_edit: 'Painted', paint: 'Painted', save_pixels: 'Painted',
  studio_layer_edit: 'Painted on a layer', layer_edit: 'Painted on a layer',
  make_draft: 'New pose draft', draft: 'Edited the draft', save_draft: 'Edited the draft',
  make_parts: 'Set the parts', parts: 'Edited the parts', pins: 'Edited the pins',
  rig: 'Built frames', save_rig: 'Built frames', save_override: 'Edited a frame',
  outline: 'Added an outline', lint_fix: 'Auto-fix', palette_swap: 'Swapped the palette',
  accept_gen: 'Used a generated candidate', accept_inpaint: 'Used a repainted region', wrap_shift: 'Shifted the tile',
  layers_init: 'Started layers', layer_add: 'Added a layer', layer_delete: 'Deleted a layer', layer_props: 'Changed a layer',
  layer_reorder: 'Reordered layers', layer_duplicate: 'Duplicated a layer', layer_merge: 'Merged layers',
  layers_flatten: 'Flattened the layers', save_layer_stack: 'Changed the layers',
  rename_asset: 'Renamed the asset', duplicate_asset: 'Duplicated from another asset', delete_asset: 'Deleted the asset',
  restore_asset: 'Restored the asset', resize_canvas: 'Resized the canvas',
  frame_add: 'Added a frame', frame_duplicate: 'Duplicated a frame', frame_delete: 'Deleted a frame',
  frame_move: 'Moved a frame', frame_duration: 'Changed a frame duration', anim_timing: 'Changed the animation speed',
  boxes_edit: 'Edited the gameplay boxes', accept_animate: 'Used an AI animation',
};

export const opLabel = (op) => OP_LABELS[op] || (op ? op.replace(/_/g, ' ').replace(/^./, (c) => c.toUpperCase()) : 'Change');

/** Which part of the asset a journal entry touched, in words (from its target file). */
export function entryTarget(entry) {
  const path = String((entry && entry.target_file) || '').replace(/\\/g, '/');
  const file = path.split('/').pop() || '';
  const stem = file.replace(/\.[a-z0-9]+$/i, '');
  if (/\/frames\//.test(path) || /\/overrides\//.test(path)) return stem ? `frame ${stem}` : 'a frame';
  if (/\/layers\//.test(path)) return 'a layer';
  if (stem === 'master') return 'the artwork';
  if (stem === 'draft') return 'the draft';
  if (stem === 'pins') return 'the pins';
  if (stem === 'parts') return 'the parts';
  return '';
}

/** A step's name: the op, plus what it touched when the op alone does not say. */
export function describeEntry(entry) {
  const op = entry && entry.op;
  const base = opLabel(op);
  const target = entryTarget(entry);
  if (['save_master', 'studio_edit', 'paint', 'save_pixels', 'save_override'].includes(op) && target) return `Painted ${target}`;
  if (op && op.startsWith('frame_') && target.startsWith('frame ')) return `${base}: ${target.slice(6)}`;
  return base;
}

const ICONS = {
  paint: 'pencil', frame: 'film', layer: 'layers', ai: 'sparkles', asset: 'file-plus', palette: 'palette', boxes: 'boxes',
  resize: 'resize', other: 'history',
};

function category(op) {
  if (!op) return 'other';
  if (/^accept_/.test(op)) return 'ai';
  if (/^frame_|^anim_|rig/.test(op)) return 'frame';
  if (/^layer/.test(op)) return 'layer';
  if (/asset|starter/.test(op)) return 'asset';
  if (/palette/.test(op)) return 'palette';
  if (/boxes/.test(op)) return 'boxes';
  if (/resize|wrap_shift/.test(op)) return 'resize';
  if (/paint|edit|save|draft|parts|pins|outline|lint_fix/.test(op)) return 'paint';
  return 'other';
}

/**
 * The History panel. `ctx`: S, $, h, clear, icon, run, toast, replayJournal(entries) ->
 * {done, undone, doneStack, redoStack}, undo(which) (one server undo/redo step, awaited).
 */
export function createHistory(ctx) {
  const { S, $, h, clear } = ctx;
  let chain = Promise.resolve();

  function render() {
    const list = clear($('history-list'));
    const entries = (S.history && S.history.entries) || [];
    const { done, undone, doneStack, redoStack } = ctx.replayJournal(entries);
    const rows = entries.filter((e) => e.op !== 'undo' && e.op !== 'redo').reverse();
    $('history-count').textContent = rows.length ? `${rows.length} ${rows.length === 1 ? 'step' : 'steps'}` : '';
    if (!rows.length) {
      list.append(h('div', { class: 'history-empty' }, 'No changes yet.'));
      return;
    }
    let current = false;
    for (const e of rows) {
      const isUndone = undone.has(e.id);
      const state = isUndone ? 'undone' : (!current && done.has(e.id) ? 'current' : (done.has(e.id) ? 'done' : 'lost'));
      if (state === 'current') current = true;
      const when = e.ts ? new Date(e.ts) : null;
      const time = when && !Number.isNaN(when.getTime()) ? when.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) : '';
      const agent = e.actor && e.actor !== 'human';
      // A click undoes or redoes to this step (only along the live undo / redo stacks).
      const undos = state === 'done' ? doneStack.length - 1 - doneStack.indexOf(e.id) : 0;
      const redos = state === 'undone' && redoStack.includes(e.id) ? redoStack.length - redoStack.indexOf(e.id) : 0;
      const reachable = undos > 0 || redos > 0;
      const tip = state === 'current' ? 'The asset is at this step'
        : undos ? `Undo ${undos} ${undos === 1 ? 'step' : 'steps'} back to here`
          : redos ? `Redo ${redos} ${redos === 1 ? 'step' : 'steps'} up to here`
            : state === 'lost' ? 'Replaced by a later change; it can no longer be redone' : '';
      list.append(h('button', {
        class: 'hist-row', role: 'listitem', disabled: !reachable && state !== 'current',
        dataset: { op: e.op || '', state, id: e.id || '', tip },
        onclick: () => { if (reachable) jump(undos ? 'undo' : 'redo', undos || redos); },
      },
        ctx.icon(ICONS[category(e.op)] || 'history', 16),
        h('span', { class: 'op' }, describeEntry(e)),
        agent ? h('span', { class: 'who', dataset: { tip: `Made by ${e.actor}` } }, e.actor) : null,
        h('span', { class: 'meta' }, time)));
    }
  }

  /** Undo or redo `steps` times; a click while a jump runs waits its turn (never dropped). */
  function jump(which, steps) {
    if (steps < 1) return chain;
    chain = chain.then(async () => {
      await ctx.run(null, async () => {
        for (let i = 0; i < steps; i++) await ctx.undo(which);
      });
      if (steps > 1) ctx.toast(`${which === 'undo' ? 'Undid' : 'Redid'} ${steps} steps`);
    }).catch(() => {});
    return chain;
  }

  return { render, jump };
}
