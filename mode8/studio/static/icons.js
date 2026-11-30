// Mode 8 Studio — icon set and tool cursors. Vanilla ES module, no build step, no external assets.
//
// Every icon is drawn on a 20 x 20 grid with a 1.5 px round stroke in `currentColor`, so it follows the
// text color of its button and stays crisp at 16 and 20 px. `icon(name, size)` returns a fresh <svg>;
// `iconMarkup(name)` the inner SVG source (used for cursors). Unknown names render an empty box, never throw.

const NS = 'http://www.w3.org/2000/svg';

/**
 * name -> list of shapes. A shape is a path string (stroked), or an object:
 *   { d, fill: true }            filled path (no stroke)
 *   { d, dash: '2 2' }           dashed stroke
 *   { circle: [cx, cy, r], fill }
 *   { rect: [x, y, w, h, rx], fill, dash }
 */
export const ICONS = {
  // ---- tools
  pencil: ['M4.2 15.8l.9-3.6 8.3-8.3a1.6 1.6 0 0 1 2.3 0l.4.4a1.6 1.6 0 0 1 0 2.3l-8.3 8.3z', 'M12 5.3l2.7 2.7', 'M5.1 12.2l2.7 2.7'],
  eraser: ['M3.9 12.1l6.8-6.8a1.6 1.6 0 0 1 2.3 0l3.2 3.2a1.6 1.6 0 0 1 0 2.3L11 16H7.8z', 'M7.4 8.6l5.4 5.4', 'M8 16h8.5'],
  line: ['M5 15L15 5', { circle: [4.5, 15.5, 1.8], fill: true }, { circle: [15.5, 4.5, 1.8], fill: true }],
  rect: [{ rect: [3.5, 5, 13, 10, 1] }],
  fill: ['M4.3 9.3l5-5 6.4 6.4-5 5a1.5 1.5 0 0 1-2.1 0l-4.3-4.3a1.5 1.5 0 0 1 0-2.1z', 'M3.8 10.2h11.6',
    { d: 'M16.9 12.6c.9 1.3 1.4 2.2 1.4 2.9a1.4 1.4 0 0 1-2.8 0c0-.7.5-1.6 1.4-2.9z', fill: true }],
  eyedropper: ['M13.1 3.9a1.9 1.9 0 0 1 2.7 0l.3.3a1.9 1.9 0 0 1 0 2.7l-1.8 1.8-3-3z', 'M10.3 4.7l5 5', 'M11.8 8.2l-6.6 6.6-1.4 1.5.3-2.2 6.6-6.6'],
  select: [{ rect: [3.5, 4.5, 13, 11, 0.5], dash: '2.4 2.2' }],
  shade: [{ circle: [10, 10, 6.3] }, { d: 'M10 3.7a6.3 6.3 0 0 1 0 12.6z', fill: true }],
  mask: [{ rect: [3.5, 3.5, 13, 13, 2], dash: '2.4 2.2' }, { d: 'M7 12.8c0-2 1.3-3.4 3-3.4s3 1.4 3 3.4z', fill: true }, { circle: [10, 7.3, 1.6], fill: true }],
  pin: ['M7.3 3.5h5.4', 'M8.4 3.5v4.2L6 10.9h8l-2.4-3.2V3.5', 'M10 10.9v5.6'],
  move: ['M10 3v14', 'M3 10h14', 'M8 5l2-2 2 2', 'M8 15l2 2 2-2', 'M5 8l-2 2 2 2', 'M15 8l2 2-2 2'],
  ellipse: [{ d: 'M10 4.5c3.6 0 6.5 2.5 6.5 5.5s-2.9 5.5-6.5 5.5S3.5 13 3.5 10 6.4 4.5 10 4.5z' }],

  // ---- edit
  undo: ['M7.5 5.3L4.3 8.5l3.2 3.2', 'M4.5 8.5h7.2a4 4 0 0 1 0 8H8.8'],
  redo: ['M12.5 5.3l3.2 3.2-3.2 3.2', 'M15.5 8.5H8.3a4 4 0 0 0 0 8h2.9'],
  plus: ['M10 4.5v11', 'M4.5 10h11'],
  minus: ['M4.5 10h11'],
  close: ['M5.5 5.5l9 9', 'M14.5 5.5l-9 9'],
  check: ['M4.5 10.5l3.5 3.5 7.5-8'],
  'chevron-down': ['M6 8l4 4 4-4'],
  'chevron-right': ['M8 6l4 4-4 4'],
  'chevron-left': ['M12 6l-4 4 4 4'],
  'chevron-up': ['M6 12l4-4 4 4'],
  more: [{ circle: [5, 10, 1.3], fill: true }, { circle: [10, 10, 1.3], fill: true }, { circle: [15, 10, 1.3], fill: true }],
  search: [{ circle: [8.8, 8.8, 4.8] }, 'M12.4 12.4l3.8 3.8'],
  trash: ['M4.5 6h11', 'M8 6V4.5h4V6', 'M6 6l.7 9.5h6.6L14 6', 'M8.6 8.6v4.6', 'M11.4 8.6v4.6'],
  duplicate: [{ rect: [7, 7, 9, 9, 1.5] }, 'M13 7V5.5A1.5 1.5 0 0 0 11.5 4h-6A1.5 1.5 0 0 0 4 5.5v6A1.5 1.5 0 0 0 5.5 13H7'],
  copy: [{ rect: [7, 7, 9, 9, 1.5] }, 'M13 7V5.5A1.5 1.5 0 0 0 11.5 4h-6A1.5 1.5 0 0 0 4 5.5v6A1.5 1.5 0 0 0 5.5 13H7'],
  'arrow-up': ['M10 15.5v-11', 'M5.5 9L10 4.5 14.5 9'],
  'arrow-down': ['M10 4.5v11', 'M5.5 11l4.5 4.5 4.5-4.5'],
  merge: ['M6 4v3.5l4 4 4-4V4', 'M10 11.5V16', 'M6.5 16h7'],
  flatten: ['M10 3.5l6.5 3.3L10 10 3.5 6.8z', 'M3.5 10.2L10 13.4l6.5-3.2', 'M3.5 13.4L10 16.6l6.5-3.2'],
  layers: ['M10 3.5l6.5 3.3L10 10 3.5 6.8z', 'M3.5 10.2L10 13.4l6.5-3.2'],
  eye: ['M2.8 10S5.5 4.8 10 4.8 17.2 10 17.2 10 14.5 15.2 10 15.2 2.8 10 2.8 10z', { circle: [10, 10, 2.4] }],
  'eye-off': ['M2.8 10S5.5 4.8 10 4.8c1.4 0 2.6.5 3.7 1.1M17.2 10s-2.7 5.2-7.2 5.2c-1.4 0-2.6-.5-3.7-1.1', 'M4 16L16 4'],
  lock: [{ rect: [5, 9, 10, 7.5, 1.5] }, 'M7 9V7a3 3 0 0 1 6 0v2'],
  swap: ['M5 7.5h10l-3-3', 'M15 12.5H5l3 3'],
  refresh: ['M15.5 9.5a5.5 5.5 0 1 1-1.7-4', 'M14.5 3.5v2.8h-2.8'],
  download: ['M10 3.5v9', 'M6.3 9l3.7 3.7L13.7 9', 'M4.5 16h11'],
  upload: ['M10 13V4', 'M6.3 7.5L10 3.8l3.7 3.7', 'M4.5 16h11'],
  folder: ['M3.5 6A1.5 1.5 0 0 1 5 4.5h3l1.5 1.8H15A1.5 1.5 0 0 1 16.5 7.8v6.7A1.5 1.5 0 0 1 15 16H5a1.5 1.5 0 0 1-1.5-1.5z'],
  image: [{ rect: [3.5, 4.5, 13, 11, 1.5] }, { circle: [7.5, 8.3, 1.3], fill: true }, 'M3.8 13.8l3.7-3.2 2.8 2.3 2.4-2 3.5 3'],
  'file-plus': ['M11.5 3.5H6A1.5 1.5 0 0 0 4.5 5v10A1.5 1.5 0 0 0 6 16.5h8a1.5 1.5 0 0 0 1.5-1.5V7.5z', 'M11.5 3.5v4h4', 'M10 9.5v4.5', 'M7.8 11.8h4.4'],
  palette: ['M10 3.5a6.5 6.5 0 0 0 0 13c1 0 1.5-.6 1.5-1.3 0-1.2-1-1.4-1-2.4 0-.8.6-1.3 1.4-1.3h1.6a3 3 0 0 0 3-3C16.5 6 13.6 3.5 10 3.5z',
    { circle: [6.8, 9.3, 1.1], fill: true }, { circle: [9, 6.6, 1.1], fill: true }, { circle: [12.4, 6.9, 1.1], fill: true }],
  edit: ['M4.5 15.5l.8-3.2 7.6-7.6a1.5 1.5 0 0 1 2.1 0l.3.3a1.5 1.5 0 0 1 0 2.1l-7.6 7.6z', 'M11.8 5.8l2.4 2.4'],
  replace: ['M4 7.5h9l-2.7-2.7', 'M16 12.5H7l2.7 2.7', { circle: [16, 7.5, 1.4], fill: true }, { circle: [4, 12.5, 1.4], fill: true }],

  // ---- view
  grid: ['M3.5 7.8h13', 'M3.5 12.2h13', 'M7.8 3.5v13', 'M12.2 3.5v13', { rect: [3.5, 3.5, 13, 13, 1] }],
  backdrop: [{ rect: [3.5, 3.5, 13, 13, 1] }, { d: 'M3.5 3.5H10V10H3.5zM10 10h6.5v6.5H10z', fill: true }],
  tiled: [{ rect: [3.5, 3.5, 13, 13, 1] }, 'M7.8 3.5v13', 'M12.2 3.5v13', 'M3.5 7.8h13', 'M3.5 12.2h13',
    { d: 'M7.8 7.8h4.4v4.4H7.8z', fill: true }],
  ghost: ['M5 16.5V9a5 5 0 0 1 10 0v7.5l-1.7-1.3-1.6 1.3-1.7-1.3-1.7 1.3-1.6-1.3z', { circle: [8.2, 9.2, 0.9], fill: true }, { circle: [11.8, 9.2, 0.9], fill: true }],
  lint: ['M10 3.8l7 12.2H3z', 'M10 8.5v3.4', { circle: [10, 13.9, 0.9], fill: true }],
  onion: [{ circle: [7.7, 10, 4.3], dash: '2 1.8' }, { circle: [12.3, 10, 4.3] }],
  pins: ['M7.3 3.5h5.4', 'M8.4 3.5v4.2L6 10.9h8l-2.4-3.2V3.5', 'M10 10.9v5.6'],
  'zoom-in': [{ circle: [8.8, 8.8, 4.8] }, 'M12.4 12.4l3.8 3.8', 'M8.8 6.6v4.4', 'M6.6 8.8h4.4'],
  'zoom-out': [{ circle: [8.8, 8.8, 4.8] }, 'M12.4 12.4l3.8 3.8', 'M6.6 8.8h4.4'],
  fit: ['M4 7.5V4h3.5', 'M12.5 4H16v3.5', 'M16 12.5V16h-3.5', 'M7.5 16H4v-3.5'],
  'panel-left': [{ rect: [3.5, 4, 13, 12, 1.5] }, 'M8 4v12'],
  'panel-right': [{ rect: [3.5, 4, 13, 12, 1.5] }, 'M12 4v12'],
  'panel-bottom': [{ rect: [3.5, 4, 13, 12, 1.5] }, 'M3.5 12h13'],
  mirror: ['M10 3v14', { d: 'M8 6L3.5 10 8 14z' }, { d: 'M12 6l4.5 4L12 14z', fill: true }],
  perfect: ['M4 15.5h2.5v-2.5H9v-2.5h2.5V8H14V5.5h2'],
  dither: [{ rect: [3.5, 3.5, 13, 13, 1] }, { d: 'M3.5 3.5h3.25v3.25H3.5zM10 3.5h3.25v3.25H10zM6.75 6.75H10V10H6.75zM13.25 6.75h3.25V10h-3.25zM3.5 10h3.25v3.25H3.5zM10 10h3.25v3.25H10zM6.75 13.25H10v3.25H6.75zM13.25 13.25h3.25v3.25h-3.25z', fill: true }],
  filled: [{ rect: [3.5, 5, 13, 10, 1], fill: true }],
  'flip-h': ['M10 3v14', 'M7.5 6.5L4 10l3.5 3.5', 'M12.5 6.5L16 10l-3.5 3.5'],
  'flip-v': ['M3 10h14', 'M6.5 7.5L10 4l3.5 3.5', 'M6.5 12.5L10 16l3.5-3.5'],

  // ---- transport
  play: [{ d: 'M6.5 4.6v10.8a.6.6 0 0 0 .9.5l8.4-5.4a.6.6 0 0 0 0-1L7.4 4.1a.6.6 0 0 0-.9.5z', fill: true }],
  pause: [{ d: 'M5.5 4.5h3v11h-3zM11.5 4.5h3v11h-3z', fill: true }],
  stop: [{ rect: [5, 5, 10, 10, 1], fill: true }],
  'step-back': ['M5.5 4.5v11', { d: 'M15 4.8v10.4L7.5 10z', fill: true }],
  'step-forward': ['M14.5 4.5v11', { d: 'M5 4.8v10.4l7.5-5.2z', fill: true }],
  film: [{ rect: [3.5, 4.5, 13, 11, 1.5] }, 'M7 4.5v11', 'M13 4.5v11', 'M3.5 8h3.5M3.5 12h3.5M13 8h3.5M13 12h3.5'],
  rig: [{ circle: [10, 4.8, 1.8] }, 'M10 6.6v5', 'M6 9l4-1 4 1', 'M7.5 16.5l2.5-4.9 2.5 4.9'],

  // ---- status, AI, misc
  sparkles: ['M9 3.5l1.3 3.7 3.7 1.3-3.7 1.3L9 13.5l-1.3-3.7L4 8.5l3.7-1.3z', 'M15 12.5l.6 1.6 1.6.6-1.6.6-.6 1.6-.6-1.6-1.6-.6 1.6-.6z'],
  wand: ['M4 16l8.5-8.5', 'M11 6l3 3', 'M14.5 3v2.5M13.25 4.25h2.5', 'M16.5 8v2M15.5 9h2', 'M8 3.5v2M7 4.5h2'],
  outline: [{ rect: [3.5, 3.5, 13, 13, 1.5] }, { rect: [7, 7, 6, 6, 0.5], fill: true }],
  'check-circle': [{ circle: [10, 10, 6.5] }, 'M7 10.2l2.1 2.1 4-4.3'],
  alert: [{ circle: [10, 10, 6.5] }, 'M10 6.6v4', { circle: [10, 13.3, 0.9], fill: true }],
  info: [{ circle: [10, 10, 6.5] }, 'M10 9.2v4.2', { circle: [10, 6.8, 0.9], fill: true }],
  help: [{ circle: [10, 10, 6.5] }, 'M8 8.2a2 2 0 1 1 2.8 1.8c-.5.3-.8.7-.8 1.3v.4', { circle: [10, 13.8, 0.9], fill: true }],
  keyboard: [{ rect: [2.5, 5.5, 15, 9, 1.5] }, 'M5.5 8.5h1M9.5 8.5h1M13.5 8.5h1M6.5 11.5h7'],
  history: ['M4.2 10a5.8 5.8 0 1 0 1.7-4.1', 'M4 3.8v2.6h2.6', 'M10 6.8V10l2.2 1.6'],
  checks: ['M4 5.5h1.5l1 1 2-2', 'M10.5 5.5h5.5', 'M4 10h1.5l1 1 2-2', 'M10.5 10h5.5', 'M4 14.5h1.5l1 1 2-2', 'M10.5 14.5h5.5'],
  export: ['M10 12V3.5', 'M6.5 7L10 3.5 13.5 7', 'M5 10.5H4.5V16h11v-5.5H15'],
  dot: [{ circle: [10, 10, 3], fill: true }],
  link: ['M8.5 11.5l3-3', 'M7.2 9.8l-1.4 1.4a2.5 2.5 0 0 0 3.5 3.5l1.4-1.4', 'M12.8 10.2l1.4-1.4a2.5 2.5 0 0 0-3.5-3.5L9.3 6.7'],
  code: ['M7.5 6L3.5 10l4 4', 'M12.5 6l4 4-4 4'],
  'mode-master': [{ rect: [3.5, 3.5, 13, 13, 1.5] }, 'M3.8 13.5l3.7-3.2 2.8 2.3 2.4-2 3.5 3'],
  display: [{ rect: [3, 4, 14, 9.5, 1.5] }, 'M7.5 16.5h5', 'M10 13.5v3'],
  sun: [{ circle: [10, 10, 3.2] }, 'M10 3v1.6M10 15.4V17M3 10h1.6M15.4 10H17M5 5l1.1 1.1M13.9 13.9L15 15M5 15l1.1-1.1M13.9 6.1L15 5'],
  moon: ['M15.5 12.3A6 6 0 0 1 7.7 4.5a6 6 0 1 0 7.8 7.8z'],
  boxes: [{ rect: [3.5, 3.5, 8, 9, 1], dash: '2 1.6' }, { rect: [8.5, 7.5, 8, 9, 1] }],
  resize: [{ rect: [3.5, 3.5, 13, 13, 1], dash: '2 1.8' }, 'M9 11l-4.2 4.2', 'M4.8 11.6v3.6h3.6', 'M11 9l4.2-4.2', 'M15.2 8.4V4.8h-3.6'],
  external: ['M11.5 3.5h5v5', 'M16.5 3.5L9.5 10.5', 'M14.5 11.5v3.5A1.5 1.5 0 0 1 13 16.5H5A1.5 1.5 0 0 1 3.5 15V7A1.5 1.5 0 0 1 5 5.5h3.5'],
  zip: [{ rect: [4.5, 3.5, 11, 13, 1.5] }, 'M9 3.5v1.5h2v1.5H9V8h2v1.5H9', { rect: [8.6, 11, 2.8, 2.6, 0.5] }],
};

function shapeEl(s) {
  let el;
  const spec = typeof s === 'string' ? { d: s } : s;
  if (spec.circle) {
    el = document.createElementNS(NS, 'circle');
    const [cx, cy, r] = spec.circle;
    el.setAttribute('cx', cx);
    el.setAttribute('cy', cy);
    el.setAttribute('r', r);
  } else if (spec.rect) {
    el = document.createElementNS(NS, 'rect');
    const [x, y, w, h, rx] = spec.rect;
    el.setAttribute('x', x);
    el.setAttribute('y', y);
    el.setAttribute('width', w);
    el.setAttribute('height', h);
    if (rx) el.setAttribute('rx', rx);
  } else {
    el = document.createElementNS(NS, 'path');
    el.setAttribute('d', spec.d);
  }
  if (spec.fill) {
    el.setAttribute('fill', 'currentColor');
    el.setAttribute('stroke', 'none');
  }
  if (spec.dash) el.setAttribute('stroke-dasharray', spec.dash);
  return el;
}

/** A fresh `<svg class="icon">` for `name` at `size` CSS px (16 or 20 in the UI). */
export function icon(name, size = 16) {
  const svg = document.createElementNS(NS, 'svg');
  svg.setAttribute('viewBox', '0 0 20 20');
  svg.setAttribute('width', String(size));
  svg.setAttribute('height', String(size));
  svg.setAttribute('class', `icon icon-${name}`);
  svg.setAttribute('aria-hidden', 'true');
  svg.setAttribute('focusable', 'false');
  svg.setAttribute('fill', 'none');
  svg.setAttribute('stroke', 'currentColor');
  svg.setAttribute('stroke-width', '1.5');
  svg.setAttribute('stroke-linecap', 'round');
  svg.setAttribute('stroke-linejoin', 'round');
  for (const s of ICONS[name] || []) svg.append(shapeEl(s));
  return svg;
}

const esc = (v) => String(v).replace(/[<>&"]/g, (c) => ({ '<': '&lt;', '>': '&gt;', '&': '&amp;', '"': '&quot;' }[c]));

/** SVG source of an icon's shapes with explicit paint (for data-URI cursors, which have no currentColor). */
export function iconMarkup(name, { stroke = '#fff', width = 1.5 } = {}) {
  return (ICONS[name] || []).map((raw) => {
    const s = typeof raw === 'string' ? { d: raw } : raw;
    const paint = s.fill ? `fill="${stroke}" stroke="none"` : `fill="none" stroke="${stroke}" stroke-width="${width}"`;
    const dash = s.dash ? ` stroke-dasharray="${esc(s.dash)}"` : '';
    if (s.circle) return `<circle cx="${s.circle[0]}" cy="${s.circle[1]}" r="${s.circle[2]}" ${paint}${dash}/>`;
    if (s.rect) {
      const [x, y, w, h, rx] = s.rect;
      return `<rect x="${x}" y="${y}" width="${w}" height="${h}" rx="${rx || 0}" ${paint}${dash}/>`;
    }
    return `<path d="${esc(s.d)}" ${paint}${dash}/>`;
  }).join('');
}

/**
 * Per-tool canvas cursors: a precise crosshair (hotspot at its centre, so the pointer lands on one
 * pixel) with the tool's glyph beside it. Drawn as a dark halo under a white line, so it reads on
 * any backdrop. Returns a CSS `cursor` value.
 */
const cursorCache = new Map();
export function cursorFor(tool) {
  if (cursorCache.has(tool)) return cursorCache.get(tool);
  const glyph = ICONS[tool] ? tool : null;
  const cross = 'M9 1.5v5M9 11.5v5M1.5 9h5M11.5 9h5';
  const parts = [
    `<path d="${cross}" stroke="#000" stroke-opacity=".85" stroke-width="3" stroke-linecap="round" fill="none"/>`,
    `<path d="${cross}" stroke="#fff" stroke-width="1.2" stroke-linecap="round" fill="none"/>`,
    '<rect x="8.4" y="8.4" width="1.2" height="1.2" fill="#fff"/>',
  ];
  if (glyph) {
    parts.push(`<g transform="translate(14.5 14.5) scale(0.82)" stroke-linecap="round" stroke-linejoin="round">${iconMarkup(glyph, { stroke: '#000', width: 4 })}${iconMarkup(glyph, { stroke: '#fff', width: 1.6 })}</g>`);
  }
  const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="32" height="32" viewBox="0 0 32 32">${parts.join('')}</svg>`;
  const css = `url("data:image/svg+xml,${encodeURIComponent(svg)}") 9 9, crosshair`;
  cursorCache.set(tool, css);
  return css;
}

/** Replace the children of every `[data-icon]` element in `root` with its icon (idempotent). */
export function hydrateIcons(root = document) {
  for (const el of root.querySelectorAll('[data-icon]')) {
    if (el.dataset.iconDone === el.dataset.icon) continue;
    const size = Number(el.dataset.iconSize) || 16;
    const old = el.querySelector(':scope > svg.icon');
    const svg = icon(el.dataset.icon, size);
    if (old) old.replaceWith(svg);
    else el.prepend(svg);
    el.dataset.iconDone = el.dataset.icon;
  }
}
