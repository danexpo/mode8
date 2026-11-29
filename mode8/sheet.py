"""mode8.sheet: deterministic multi-row, auto-wrapping labeled contact sheets.

All text uses the built-in :mod:`mode8.font` 5x7 pixel font (zero anti-aliasing, identical output on
every platform), so a sheet is a pure function of its inputs and saves byte-identically every run.

Layout: an optional header bar (the shared ``<prefix>_`` stem, or an explicit `header`), then the
ungrouped items, then one section per group (each starting on a fresh row under a banner). Cells are
laid out left-to-right and wrap so the sheet never exceeds `max_width` (nor `max_cols` columns).
Labels wrap at ``_``/``-``/space onto at most 3 lines and are middle-ellipsized (``...``) when still
too wide, so every label box stays strictly inside its own cell column.
"""
from __future__ import annotations

import os

from PIL import Image

from .errors import InputError
from .font import ADVANCE, GLYPH_H, LINE_HEIGHT, draw_text, line_width, text_height, text_width

MARGIN = 8
GAP = 4
CELL_PAD = 4          # sprite padding inside a cell (each side)
LABEL_PAD = 2         # horizontal label padding inside a cell (each side)
LABEL_TOP = 3         # label top offset inside a cell
MAX_LABEL_LINES = 3
TARGET_SPRITE_PX = 96
MAX_AUTO_SCALE = 6
MIN_LABEL_CHARS = 10
ELLIPSIS = "..."

STATUS_COLORS: dict[str, tuple[int, int, int]] = {
    "pass": (120, 235, 160),
    "ok": (120, 235, 160),
    "fail": (255, 110, 110),
    "error": (255, 110, 110),
    "draft": (140, 156, 196),
}
DEFAULT_LABEL_COLOR = (200, 210, 235)
HEADER_COLOR = (235, 240, 255)
BANNER_COLOR = (150, 200, 255)
_WRAP_CHARS = "_- "


def _shade(c: tuple[int, int, int], d: int) -> tuple[int, int, int]:
    return tuple(max(0, min(255, int(v) + d)) for v in c)  # type: ignore[return-value]


def shared_prefix(names: list[str]) -> str:
    """Longest shared ``_``-delimited leading stem (names equal to the stem are allowed)."""
    if len(names) < 2:
        return ""
    split = [n.split("_") for n in names]
    n_common = 0
    for toks in zip(*split):
        if len(set(toks)) != 1:
            break
        n_common += 1
    # A name equal to the stem itself (e.g. the master sprite) is allowed and shown unchanged, but at
    # least one name must keep a remainder.
    while n_common > 0 and not any(len(t) > n_common for t in split):
        n_common -= 1
    if n_common <= 0:
        return ""
    stem = "_".join(split[0][:n_common])
    return stem if stem.strip() else ""


def _strip(name: str, stem: str) -> str:
    if stem and name.startswith(stem + "_") and len(name) > len(stem) + 1:
        return name[len(stem) + 1:]
    return name


def ellipsize_middle(text: str, max_w: int) -> str:
    """Shorten `text` to fit `max_w` px at scale 1 by replacing its middle with ``...``."""
    if line_width(text) <= max_w:
        return text
    max_chars = max(0, (max_w + 1) // ADVANCE)
    if max_chars <= len(ELLIPSIS):
        return text[:max_chars]
    keep = max_chars - len(ELLIPSIS)
    head = (keep + 1) // 2
    tail = keep - head
    return text[:head] + ELLIPSIS + (text[-tail:] if tail else "")


def _tokens(text: str) -> list[str]:
    out: list[str] = []
    cur = ""
    for ch in text:
        cur += ch
        if ch in _WRAP_CHARS:
            out.append(cur)
            cur = ""
    if cur:
        out.append(cur)
    return out


def wrap_label(text: str, max_w: int, max_lines: int = MAX_LABEL_LINES) -> list[str]:
    """Wrap `text` at ``_``/``-``/space into <= `max_lines` lines that each fit `max_w` px."""
    if not text:
        return [""]
    lines: list[str] = []
    cur = ""
    for tok in _tokens(text):
        if cur and line_width((cur + tok).rstrip(" ")) > max_w:
            lines.append(cur)
            cur = tok
        else:
            cur += tok
    if cur:
        lines.append(cur)
    if len(lines) > max_lines:
        lines = lines[:max_lines - 1] + ["".join(lines[max_lines - 1:])]
    lines = [ln.rstrip(" ") or ln for ln in lines]
    return [ellipsize_middle(ln, max_w) for ln in lines]


def auto_scale(sprite_w: int, sprite_h: int, max_width: int = 1600) -> int:
    """Integer zoom targeting ~96px sprites, clamped 1..6, keeping one cell inside `max_width`."""
    side = max(1, sprite_w, sprite_h)
    sc = max(1, min(MAX_AUTO_SCALE, int(round(TARGET_SPRITE_PX / side))))
    while sc > 1 and 2 * MARGIN + _cell_w(sprite_w, sc) > max_width:
        sc -= 1
    return sc


def _cell_w(sprite_w: int, scale: int) -> int:
    return max(sprite_w * scale + 2 * CELL_PAD, MIN_LABEL_CHARS * ADVANCE + 2 * CELL_PAD)


def _status_color(status: dict[str, str] | None, name: str, text: str) -> tuple[int, int, int]:
    if not status:
        return DEFAULT_LABEL_COLOR
    st = status.get(name, status.get(text))
    if st is None:
        return DEFAULT_LABEL_COLOR
    return STATUS_COLORS.get(str(st).strip().lower(), DEFAULT_LABEL_COLOR)


def _fit_line(text: str, max_w: int, scale: int = 1) -> tuple[str, int]:
    """Pick the largest scale <= `scale` the text fits at, ellipsizing at scale 1 as a last resort."""
    for s in range(scale, 1, -1):
        if text_width(text, s) <= max_w:
            return text, s
    return ellipsize_middle(text, max_w), 1


def render_contact_sheet(
    items: list[tuple[str, Image.Image]],
    out_path: str | None = None,
    *,
    scale: int | None = None,
    max_width: int = 1600,
    max_cols: int = 12,
    groups: list[tuple[str, list[str]]] | None = None,
    status: dict[str, str] | None = None,
    bg: tuple[int, int, int] = (20, 22, 34),
    cell_bg: tuple[int, int, int] = (28, 32, 48),
    header: str | None = None,
) -> tuple[Image.Image, dict]:
    """Lay out labeled, zoomed sprites in an auto-wrapping grid and return ``(sheet_rgb, report)``.

    `groups` (``[(title, [item names])]``) puts each group on fresh rows under a banner; items not in
    any group come first. `status` maps item name (or displayed label) to ``PASS``/``FAIL``/``draft``
    to tint its label. When `out_path` is given the sheet is saved there as PNG (parents created).
    """
    items = [(str(n), im) for n, im in items]
    if not items:
        raise InputError("render_contact_sheet needs at least one item", param="items")
    max_width = int(max_width)
    if max_width < 1:
        raise InputError(f"max_width must be >= 1, got {max_width}", param="max_width")
    max_cols = max(1, int(max_cols))
    imgs = [im if im.mode == "RGBA" else im.convert("RGBA") for _, im in items]
    sw = max(im.width for im in imgs)
    sh = max(im.height for im in imgs)
    if scale is None:
        sc = auto_scale(sw, sh, max_width)
    else:
        if isinstance(scale, bool) or int(scale) != scale or int(scale) < 1:
            raise InputError(f"scale must be an integer >= 1, got {scale!r}", param="scale")
        sc = int(scale)

    names = [n for n, _ in items]
    stem = shared_prefix(names)
    header_text = header if header is not None else (stem or None)
    if header_text is not None and not str(header_text).strip():
        header_text = None

    # --- sections: ungrouped first, then one per group --------------------------------------------
    index_of: dict[str, int] = {}
    for i, n in enumerate(names):
        index_of.setdefault(n, i)
    sections: list[tuple[str | None, list[int]]] = []
    if groups:
        grouped: set[int] = set()
        group_secs: list[tuple[str | None, list[int]]] = []
        for title, members in groups:
            idxs = [index_of[m] for m in members if m in index_of]
            if idxs:
                group_secs.append((str(title), idxs))
                grouped.update(idxs)
        rest = [i for i in range(len(items)) if i not in grouped]
        if rest:
            sections.append((None, rest))
        sections.extend(group_secs)
    else:
        sections.append((None, list(range(len(items)))))

    cw = _cell_w(sw, sc)
    label_w = cw - 2 * LABEL_PAD
    cols = max(1, min(max_cols, (max_width - 2 * MARGIN + GAP) // (cw + GAP)))
    cols = min(cols, max(len(idxs) for _, idxs in sections))

    # --- labels ------------------------------------------------------------------------------------
    cells: list[tuple[int, str | None, list[str]]] = []
    for title, idxs in sections:
        for i in idxs:
            text = _strip(names[i], stem)
            if title is not None:
                text = _strip(text, title)
            cells.append((i, title, wrap_label(text, label_w)))
    n_lines = max(len(lines) for _, _, lines in cells)
    label_h = (n_lines - 1) * LINE_HEIGHT + GLYPH_H
    sprite_top = LABEL_TOP + label_h + 3
    ch = sprite_top + sh * sc + CELL_PAD

    W = 2 * MARGIN + cols * cw + (cols - 1) * GAP
    # header
    head_scale = 1
    head_draw = None
    head_h = 0
    if header_text is not None:
        head_draw, head_scale = _fit_line(str(header_text).replace("\n", " "), W - 2 * MARGIN, 2)
        head_h = GLYPH_H * head_scale + 10
    banner_h = GLYPH_H + 8

    # --- vertical layout ---------------------------------------------------------------------------
    y = head_h + MARGIN if head_h else MARGIN
    banners: list[tuple[str, int, int]] = []
    placements: list[tuple[int, int]] = []
    rows = 0
    for title, idxs in sections:
        if title is not None:
            banners.append((title, len(idxs), y))
            y += banner_h + GAP
        for r0 in range(0, len(idxs), cols):
            chunk = idxs[r0:r0 + cols]
            for c in range(len(chunk)):
                placements.append((MARGIN + c * (cw + GAP), y))
            y += ch + GAP
            rows += 1
    H = y - GAP + MARGIN

    sheet = Image.new("RGBA", (W, H), (*bg, 255))
    if head_h:
        sheet.paste((*_shade(bg, 10), 255), (0, 0, W, head_h))
        hy = (head_h - GLYPH_H * head_scale) // 2
        draw_text(sheet, (MARGIN, hy), head_draw, HEADER_COLOR, head_scale)
    group_report = []
    for title, count, by in banners:
        sheet.paste((*_shade(cell_bg, 10), 255), (MARGIN, by, W - MARGIN, by + banner_h))
        txt = ellipsize_middle(f"{title} ({count})", W - 2 * MARGIN - 8)
        draw_text(sheet, (MARGIN + 4, by + (banner_h - GLYPH_H) // 2), txt, BANNER_COLOR)
        group_report.append({"title": title, "count": count, "box": [MARGIN, by, W - 2 * MARGIN, banner_h]})

    sprite_bg = (*_shade(cell_bg, -8), 255)
    labels_report = []
    for (i, title, lines), (cx, cy) in zip(cells, placements):
        name = names[i]
        im = imgs[i]
        sheet.paste((*cell_bg, 255), (cx, cy, cx + cw, cy + ch))
        sheet.paste(sprite_bg, (cx + 2, cy + sprite_top - 1, cx + cw - 2, cy + ch - 2))
        z = im.resize((im.width * sc, im.height * sc), Image.NEAREST) if sc > 1 else im
        zx = cx + (cw - z.width) // 2
        zy = cy + sprite_top + sh * sc - z.height
        sheet.alpha_composite(z, (zx, zy))
        text = "\n".join(lines)
        tw = max(line_width(ln) for ln in lines)
        th = text_height(text) if text else 0
        bx = cx + (cw - tw) // 2
        by = cy + LABEL_TOP
        color = _status_color(status, name, text)
        for li, ln in enumerate(lines):
            lx = cx + (cw - line_width(ln)) // 2
            draw_text(sheet, (lx, by + li * LINE_HEIGHT), ln, color)
        labels_report.append({
            "name": name,
            "text": text,
            "box": [bx, by, tw, th],
            "cell": [cx, cy, cw, ch],
            "group": title,
        })

    out = sheet.convert("RGB")
    report = {
        "cols": cols,
        "rows": rows,
        "cell": [cw, ch],
        "scale": sc,
        "size": [W, H],
        "header": None if header_text is None else str(header_text),
        "prefix": stem or None,
        "groups": group_report,
        "labels": labels_report,
    }
    if out_path:
        os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
        out.save(out_path, format="PNG")
        report["path"] = out_path
    return out, report


__all__ = [
    "auto_scale",
    "ellipsize_middle",
    "render_contact_sheet",
    "shared_prefix",
    "wrap_label",
]
