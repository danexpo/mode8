"""mode8.compose: Deterministic CPU scene compositors for visual novels (`vn`) and isometric tactics maps (`iso`).

Replaces error-prone hand-written Pillow scripts with exact pixel-grid layout:
  - `compose_vn`: backdrop + bottom-anchored bust (auto-clipped at the dialog box) + 9-slice UI dialog box +
    pixel-measured word-wrapped text + palette lock + lint.
  - `compose_iso`: staggered 2:1 isometric tile grid with stepped elevation cliffs, back-to-front painter's
    depth sort, inline faction recoloring, auto-fitted HUD panels (with contained HP bars), palette lock + lint.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw

from .errors import InputError, require_file
from .font import (
    FONT_FIRST_CHAR,
    FONT_LAST_CHAR,
    FONT_LATIN1,
    LINE_HEIGHT,
    draw_text,
    line_width,
)
from .limits import MAX_CANVAS_SIDE, MAX_SCALE, check_int, check_size
from .lint import lint_image
from .pixelize import load_palette, load_palette_set, resolve_palette, snap_to_palette, srgb_to_oklab
from .recolor import apply_color_map, auto_color_map, load_color_map
from .ui import DEFAULT_PALETTE, UI_STYLES, generate_ui_image, ui_text_colors

COMPOSE_KINDS = ("vn", "iso")
BUST_ALIGNS = ("left", "center", "right")
HUD_POSITIONS = ("top_left", "top_right", "bottom_left", "bottom_right", "top_center", "bottom_center")

_SUPPORTED_ORDS = set(range(FONT_FIRST_CHAR, FONT_LAST_CHAR + 1)) | set(range(FONT_LATIN1[0], FONT_LATIN1[1] + 1))


def _is_supported_char(ch: str) -> bool:
    return ch in ("\n", "\r", "\t") or ord(ch) in _SUPPORTED_ORDS


def _check_text_glyphs(text: str) -> list[str]:
    """Return unique unsupported characters (outside ASCII / Latin-1) in `text`."""
    bad: list[str] = []
    seen: set[str] = set()
    for ch in text:
        if not _is_supported_char(ch) and ch not in seen:
            seen.add(ch)
            bad.append(ch)
    return bad


def _wrap_text(text: str, max_width: int, *, scale: int = 1, mono: bool = False, kern: bool = True) -> list[str]:
    """Word-wrap `text` to fit within `max_width` pixels using exact bitmap font metrics."""
    if max_width <= 0:
        return [ln for ln in text.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    out: list[str] = []
    for para in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if not para.strip():
            out.append("")
            continue
        words = para.split(" ")
        cur = ""
        for word in words:
            cand = f"{cur} {word}".strip() if cur else word
            if line_width(cand, scale=scale, mono=mono, kern=kern) <= max_width:
                cur = cand
                continue
            if cur:
                out.append(cur)
                cur = ""
            # Single long word wider than max_width: hard-split by character so it never escapes the box.
            if line_width(word, scale=scale, mono=mono, kern=kern) <= max_width:
                cur = word
            else:
                chunk = ""
                for ch in word:
                    nxt = chunk + ch
                    if chunk and line_width(nxt, scale=scale, mono=mono, kern=kern) > max_width:
                        out.append(chunk)
                        chunk = ch
                    else:
                        chunk = nxt
                cur = chunk
        if cur:
            out.append(cur)
    return out


def _snap_canvas_to_palette(im: Image.Image, pal_arr: np.ndarray) -> Image.Image:
    """Snap opaque RGB pixels onto `pal_arr` cleanly in OKLab (preserving alpha)."""
    arr = np.asarray(im.convert("RGBA")).copy()
    op = arr[..., 3] >= 128
    snapped = snap_to_palette(arr[..., :3], op, pal_arr, metric="oklab", dither="none")
    arr[..., :3] = np.where(op[..., None], snapped, 0)
    arr[..., 3] = np.where(op, 255, 0)
    return Image.fromarray(arr, "RGBA")


def _parse_hex_rgb(val: Any) -> tuple[int, int, int]:
    if isinstance(val, (list, tuple)) and len(val) == 3:
        return (int(val[0]), int(val[1]), int(val[2]))
    s = str(val).strip().lstrip("#")
    if len(s) == 3:
        s = "".join(c * 2 for c in s)
    if len(s) != 6:
        raise InputError(f"invalid RGB color {val!r}; expected #rrggbb or [r,g,b]", param="sky_color")
    try:
        return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))
    except ValueError as exc:
        raise InputError(f"invalid RGB color {val!r}; expected #rrggbb", param="sky_color") from exc


def _darkest_palette_color(pal_arr: np.ndarray) -> tuple[int, int, int]:
    lab = srgb_to_oklab(pal_arr.astype(float))
    idx = int(np.argmin(lab[:, 0]))
    c = pal_arr[idx]
    return (int(c[0]), int(c[1]), int(c[2]))


def _palette_shade(pal_arr: np.ndarray, target_l: float, prefer_cool: bool = True) -> tuple[int, int, int]:
    """Pick a palette stop near OKLab lightness `target_l` (used for synthesized cliff sides)."""
    lab = srgb_to_oklab(pal_arr.astype(float))
    chroma = np.hypot(lab[:, 1], lab[:, 2])
    score = np.abs(lab[:, 0] - target_l) + 0.35 * chroma
    if prefer_cool:
        score = score + np.where(lab[:, 2] > 0.04, 0.05, 0.0)
    c = pal_arr[int(np.argmin(score))]
    return (int(c[0]), int(c[1]), int(c[2]))


def _save_preview(im: Image.Image, out_path: str, scale: int) -> str | None:
    if not scale:
        return None
    sc = check_int(scale, "preview", 1, MAX_SCALE)
    p = Path(out_path)
    prev = p.with_name(f"{p.stem}_x{sc}{p.suffix or '.png'}")
    im.resize((im.width * sc, im.height * sc), Image.NEAREST).save(prev)
    return str(prev)


def _unique_opaque_colors(im: Image.Image) -> int:
    arr = np.asarray(im.convert("RGBA"))
    op = arr[..., 3] >= 128
    if not op.any():
        return 0
    return int(len(np.unique(arr[..., :3][op].reshape(-1, 3), axis=0)))


def _stretch_nine_slice(im: Image.Image, size: tuple[int, int], margins: tuple[int, int, int, int]) -> Image.Image:
    """Nearest-neighbor 9-slice stretch of an existing UI PNG to exact `(w, h)`."""
    w, h = int(size[0]), int(size[1])
    sw, sh = im.size
    if (sw, sh) == (w, h):
        return im.copy()
    l, t, r, b = margins
    l = min(l, sw // 2, w // 2)
    r = min(r, sw - l, w - l)
    t = min(t, sh // 2, h // 2)
    b = min(b, sh - t, h - t)
    out = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    mw_s, mh_s = max(1, sw - l - r), max(1, sh - t - b)
    mw_d, mh_d = max(0, w - l - r), max(0, h - t - b)
    # 4 corners
    if l and t:
        out.paste(im.crop((0, 0, l, t)), (0, 0))
    if r and t:
        out.paste(im.crop((sw - r, 0, sw, t)), (w - r, 0))
    if l and b:
        out.paste(im.crop((0, sh - b, l, sh)), (0, h - b))
    if r and b:
        out.paste(im.crop((sw - r, sh - b, sw, sh)), (w - r, h - b))
    # 4 edges + center
    if mw_d and t:
        out.paste(im.crop((l, 0, l + mw_s, t)).resize((mw_d, t), Image.NEAREST), (l, 0))
    if mw_d and b:
        out.paste(im.crop((l, sh - b, l + mw_s, sh)).resize((mw_d, b), Image.NEAREST), (l, h - b))
    if mh_d and l:
        out.paste(im.crop((0, t, l, t + mh_s)).resize((l, mh_d), Image.NEAREST), (0, t))
    if mh_d and r:
        out.paste(im.crop((sw - r, t, sw, t + mh_s)).resize((r, mh_d), Image.NEAREST), (w - r, t))
    if mw_d and mh_d:
        out.paste(im.crop((l, t, l + mw_s, t + mh_s)).resize((mw_d, mh_d), Image.NEAREST), (l, t))
    return out


# ---------------------------------------------------------------------------
# Visual Novel / PC-98 scene compositor
# ---------------------------------------------------------------------------


def compose_vn(
    backdrop_path: str,
    out_path: str,
    *,
    bust_path: str | None = None,
    bust_align: str = "right",
    bust_offset: tuple[int, int] = (0, 0),
    box_path: str | None = None,
    box_height: int | None = None,
    box_margin: int = 4,
    ui_style: str = "pc98",
    speaker: str | None = None,
    text: str | None = None,
    palette_path: str | None = None,
    clip_bust: bool = True,
    preview_scale: int = 0,
) -> dict[str, Any]:
    """Composite a pixel-art visual novel / PC-98 cutscene frame deterministically on CPU.

    Layers (bottom to top):
      1. `backdrop_path` (canvas dimensions come from the backdrop)
      2. Optional transparent `bust_path` bottom-anchored and aligned (`left`, `center`, `right`), clipped
         cleanly so no coat/shoulder pixels peek below the dialog box when `clip_bust=True`.
      3. Dialog box (`box_path` stretched via 9-slice, or auto-generated via `mode8.ui` in `ui_style`).
      4. Optional `speaker` header and auto-word-wrapped `text` rendered with Mode 8's built-in bitmap font
         using high-contrast palette-locked colors from `ui_text_colors`.
    """
    require_file(backdrop_path, "backdrop")
    if bust_path is not None:
        require_file(bust_path, "bust")
    if box_path is not None:
        require_file(box_path, "box")
    if bust_align not in BUST_ALIGNS:
        raise InputError(f"unknown bust_align {bust_align!r}; choose from {', '.join(BUST_ALIGNS)}",
                         param="bust_align")
    if ui_style not in UI_STYLES:
        raise InputError(f"unknown ui_style {ui_style!r}; choose from {', '.join(UI_STYLES)}", param="ui_style")
    box_margin = check_int(box_margin, "box_margin", 0, 64)

    pal_resolved = resolve_palette(palette_path) if palette_path else None
    pal_arr = load_palette(pal_resolved) if pal_resolved else None
    pal_set = load_palette_set(pal_resolved) if pal_resolved else None

    warnings: list[str] = []
    with Image.open(backdrop_path) as bd_im:
        canvas = bd_im.convert("RGBA")
    w, h = canvas.size
    check_size((w, h), "backdrop", MAX_CANVAS_SIDE)

    # Dialog box geometry (leaves comfortable room for speaker + 2 dialogue lines on 256x160)
    has_box = bool(box_path or text or speaker)
    bh = int(box_height) if box_height is not None else max(50, int(round(h * 0.31)))
    bh = max(18, min(h - 2 * box_margin, bh))
    bw = max(24, w - 2 * box_margin)
    bx = (w - bw) // 2
    by = h - box_margin - bh

    # 1. Bust layer (placed before the dialog box; clipped cleanly at box bottom so nothing leaks underneath)
    bust_rect: list[int] | None = None
    if bust_path is not None:
        with Image.open(bust_path) as b_im:
            bust = b_im.convert("RGBA")
        dx, dy = int(bust_offset[0]), int(bust_offset[1])
        if bust_align == "left":
            ux = box_margin + 4 + dx
        elif bust_align == "center":
            ux = (w - bust.width) // 2 + dx
        else:
            ux = w - bust.width - box_margin - 4 + dx
        # Anchor bottom of bust to bottom of canvas (or box bottom) so coat sits behind dialog box cleanly
        uy = h - bust.height + dy
        if clip_bust and has_box:
            # Never allow bust pixels below the dialog box's bottom edge (eliminates hem-peek artifacts)
            clip_y = by + bh
            if uy + bust.height > clip_y:
                keep_h = max(0, clip_y - uy)
                bust = bust.crop((0, 0, bust.width, min(bust.height, keep_h)))
        if bust.height > 0 and bust.width > 0:
            canvas.alpha_composite(bust, (ux, uy))
            bust_rect = [ux, uy, bust.width, bust.height]

    # 2. Dialog box layer
    content_insets = (6, 6, 6, 6)
    if has_box:
        if box_path is not None:
            with Image.open(box_path) as bx_im:
                raw_box = bx_im.convert("RGBA")
            box_im = _stretch_nine_slice(raw_box, (bw, bh), (6, 6, 6, 6))
        else:
            box_im, meta = generate_ui_image(
                "dialog_box",
                palette_path=pal_resolved,
                size=(bw, bh),
                style=ui_style,
            )
            cm = meta["content"]
            content_insets = (int(cm["left"]), int(cm["top"]), int(cm["right"]), int(cm["bottom"]))
        canvas.alpha_composite(box_im, (bx, by))

    # 3. Text & speaker nameplate layer
    wrapped_lines: list[str] = []
    truncated_lines: list[str] = []
    if has_box and (speaker or text):
        tc = ui_text_colors(pal_resolved or DEFAULT_PALETTE, style=ui_style)
        body_color = tc.get("dialog_box") or tc.get("panel") or (240, 240, 240)
        accent_color = tc.get("accent") or tc.get("tab_selected") or body_color
        # If accent is too close to box fill, fall back to body_color
        if accent_color == body_color:
            accent_color = body_color

        cl, ct, cr, cb = content_insets
        inner_x = bx + max(cl, 6)
        inner_y = by + max(ct, 5)
        inner_w = max(8, bw - max(cl, 6) - max(cr, 6))
        inner_h = max(LINE_HEIGHT, bh - max(ct, 5) - max(cb, 5))

        # Check for unsupported non-Latin-1 glyphs (e.g. CJK) and warn explicitly
        combined_text = "\n".join(p for p in (speaker, text) if p)
        bad_chars = _check_text_glyphs(combined_text)
        if bad_chars:
            sample = "".join(bad_chars[:8])
            warnings.append(
                f"text contains {len(bad_chars)} unsupported non-Latin-1 character(s) ({sample!r}): "
                "Mode 8's built-in bitmap font supports ASCII and Latin-1 only"
            )

        y_cursor = inner_y
        if speaker:
            sp_lines = _wrap_text(speaker.strip(), inner_w)
            sp_line = sp_lines[0] if sp_lines else ""
            if sp_line:
                draw_text(canvas, (inner_x, y_cursor), sp_line, color=accent_color)
                y_cursor += LINE_HEIGHT

        if text:
            all_lines = _wrap_text(text, inner_w)
            avail_h = inner_y + inner_h - y_cursor
            # Each line advances by LINE_HEIGHT, and the final line only needs 9px (7px cap + 2px descender).
            max_lines = max(1, 1 + max(0, (avail_h - 9) // LINE_HEIGHT))
            wrapped_lines = all_lines[:max_lines]
            truncated_lines = all_lines[max_lines:]
            if truncated_lines:
                warnings.append(
                    f"dialogue wrapped to {len(all_lines)} lines, exceeding the {max_lines}-line dialog box; "
                    f"dropped {len(truncated_lines)} trailing line(s) — shorten text or increase --box-height"
                )
            for ln in wrapped_lines:
                if ln:
                    draw_text(canvas, (inner_x, y_cursor), ln, color=body_color)
                y_cursor += LINE_HEIGHT

    # 4. Palette lock & opaque save
    if pal_arr is not None:
        canvas = _snap_canvas_to_palette(canvas, pal_arr)
    out_im = canvas.convert("RGB")
    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    out_im.save(out_path)

    lint_rep = lint_image(out_im, palette=pal_set)
    prev_path = _save_preview(out_im, out_path, preview_scale)

    report: dict[str, Any] = {
        "ok": True,
        "kind": "vn",
        "out": str(out_path),
        "size": [w, h],
        "colors": _unique_opaque_colors(out_im),
        "palette": pal_resolved,
        "box": [bx, by, bw, bh] if has_box else None,
        "bust": bust_rect,
        "wrapped_lines": wrapped_lines,
        "truncated_lines": truncated_lines,
        "warnings": warnings,
        "lint": lint_rep,
        "pass": bool(lint_rep["pass"]),
    }
    if prev_path:
        report["preview"] = prev_path
    return report


# ---------------------------------------------------------------------------
# Isometric stepped-elevation tactics map compositor
# ---------------------------------------------------------------------------


def _resolve_spec_asset(path_or_kind: str, base_dir: Path, *, palette_path: str | None) -> Image.Image:
    """Load an image path (relative to `base_dir` or CWD) or generate a built-in tile with `kind:<tile_kind>`."""
    s = str(path_or_kind).strip()
    if s.startswith("kind:"):
        from .tile import generate_tile_image

        kind = s.split(":", 1)[1].strip()
        return generate_tile_image(kind, palette=palette_path)[0].convert("RGBA")
    cand = base_dir / s
    path = cand if cand.exists() else Path(s)
    require_file(str(path), "asset")
    with Image.open(path) as im:
        return im.convert("RGBA")


def _parse_cell(cell: Any) -> dict[str, Any] | None:
    if cell is None:
        return None
    if isinstance(cell, str):
        s = cell.strip()
        if not s or s == ".":
            return None
        if ":" in s:
            code, elev_s = s.split(":", 1)
            try:
                elev = int(elev_s)
            except ValueError as exc:
                raise InputError(f"invalid cell elevation in {cell!r}; expected 'CODE:INT'", param="grid") from exc
            return {"tile": code.strip(), "elev": max(0, elev), "overlay": None}
        return {"tile": s, "elev": 0, "overlay": None}
    if isinstance(cell, dict):
        code = str(cell.get("tile") or "").strip()
        if not code:
            return None
        return {
            "tile": code,
            "elev": max(0, int(cell.get("elev", 0))),
            "overlay": str(cell["overlay"]).strip() if cell.get("overlay") else None,
        }
    raise InputError(f"grid cell must be a string, object, or null; got {type(cell).__name__}", param="grid")


def _draw_iso_cliff_block(
    canvas: Image.Image,
    x: int,
    y: int,
    tw: int,
    th: int,
    step_h: int,
    left_col: tuple[int, int, int],
    right_col: tuple[int, int, int],
    edge_col: tuple[int, int, int],
) -> None:
    """Draw a crisp pixel-art 2:1 isometric cliff extrusion directly beneath diamond `(x, y, tw, th)`."""
    hw, hh = tw // 2, th // 2
    draw = ImageDraw.Draw(canvas)
    # Left face (lit side): (x, y+hh) -> (x+hw, y+th) -> (x+hw, y+th+step_h) -> (x, y+hh+step_h)
    left_poly = [(x, y + hh), (x + hw - 1, y + th - 1), (x + hw - 1, y + th + step_h - 1), (x, y + hh + step_h)]
    # Right face (shadow side): (x+hw, y+th) -> (x+tw-1, y+hh) -> (x+tw-1, y+hh+step_h) -> (x+hw, y+th+step_h)
    right_poly = [(x + hw, y + th - 1), (x + tw - 1, y + hh), (x + tw - 1, y + hh + step_h), (x + hw, y + th + step_h - 1)]
    draw.polygon(left_poly, fill=(*left_col, 255))
    draw.polygon(right_poly, fill=(*right_col, 255))
    draw.line([(x + hw, y + th), (x + hw, y + th + step_h - 1)], fill=(*edge_col, 255))
    draw.line([(x, y + hh + step_h), (x + hw - 1, y + th + step_h - 1)], fill=(*edge_col, 255))
    draw.line([(x + hw, y + th + step_h - 1), (x + tw - 1, y + hh + step_h)], fill=(*edge_col, 255))


def _recolor_entity(im: Image.Image, spec: dict[str, Any], base_dir: Path) -> Image.Image:
    """Apply optional inline `recolor` (`target_palette` and/or `color_map`) to a sprite."""
    target_pal = spec.get("target_palette")
    cmap_spec = spec.get("color_map")
    mapping: dict[tuple[int, int, int], tuple[int, int, int]] = {}
    if target_pal:
        dst = resolve_palette(str(target_pal))
        arr = np.asarray(im.convert("RGBA"))
        op = arr[..., 3] >= 128
        src_cols = [tuple(int(v) for v in c) for c in np.unique(arr[..., :3][op].reshape(-1, 3), axis=0)]
        src_cols = [c for c in src_cols if c != (0, 0, 0)]
        if src_cols:
            mapping.update(auto_color_map(src_cols, dst))
    if cmap_spec:
        if isinstance(cmap_spec, str):
            p = base_dir / cmap_spec
            cmap_path = str(p if p.exists() else Path(cmap_spec))
            mapping.update(load_color_map(cmap_path))
        elif isinstance(cmap_spec, dict):
            mapping.update(load_color_map(cmap_spec))
    return apply_color_map(im, mapping) if mapping else im


def _draw_hud_panel(
    canvas: Image.Image,
    item: dict[str, Any],
    *,
    pal_resolved: str | None,
    warnings: list[str],
) -> list[int]:
    """Render one auto-sized HUD panel (with wrapped text and optional contained HP bar) onto `canvas`."""
    kind = str(item.get("kind") or "panel")
    if kind not in ("panel", "dialog_box"):
        raise InputError(f"HUD kind must be 'panel' or 'dialog_box', got {kind!r}", param="hud")
    style = str(item.get("style") or "bevel")
    if style not in UI_STYLES:
        raise InputError(f"unknown HUD style {style!r}; choose from {', '.join(UI_STYLES)}", param="hud")
    text = str(item.get("text") or "").strip()
    hp = item.get("hp")
    margin = int(item.get("margin", 6))

    bad_chars = _check_text_glyphs(text)
    if bad_chars:
        warnings.append(f"HUD text contains unsupported non-Latin-1 character(s) ({''.join(bad_chars[:6])!r})")

    # Probe exact content insets from mode8.ui
    _, probe_meta = generate_ui_image(kind, palette_path=pal_resolved, size=(48, 24), style=style)
    cm = probe_meta["content"]
    cl, ct, cr, cb = max(int(cm["left"]), 5), max(int(cm["top"]), 4), max(int(cm["right"]), 5), max(int(cm["bottom"]), 4)

    explicit_size = item.get("size")
    max_text_w = (int(explicit_size[0]) - cl - cr) if explicit_size else max(40, canvas.width // 2 - cl - cr)
    lines = _wrap_text(text, max_text_w) if text else []

    hp_bar_h = 8 if hp is not None else 0
    hp_gap = 3 if (hp is not None and lines) else 0
    content_w = max([line_width(ln) for ln in lines], default=0)
    if hp is not None:
        content_w = max(content_w, 44)
    content_h = len(lines) * LINE_HEIGHT + hp_gap + hp_bar_h

    if explicit_size:
        pw, ph = check_size((int(explicit_size[0]), int(explicit_size[1])), "hud.size", MAX_CANVAS_SIDE)
    else:
        pw = max(probe_meta["min_size"][0] + 4, content_w + cl + cr)
        ph = max(probe_meta["min_size"][1] + 4, content_h + ct + cb)

    panel_im, _ = generate_ui_image(kind, palette_path=pal_resolved, size=(pw, ph), style=style)

    # Resolve placement (accept `pos`, `align`, or explicit `x`/`y` so small models rarely collide panels)
    pos = item.get("pos")
    if pos is None:
        if item.get("align") is not None:
            pos = item["align"]
        elif item.get("x") is not None and item.get("y") is not None:
            pos = [int(item["x"]), int(item["y"])]
        else:
            pos = "top_left"
    if isinstance(pos, (list, tuple)) and len(pos) == 2:
        px, py = int(pos[0]), int(pos[1])
    elif pos == "top_left":
        px, py = margin, margin
    elif pos == "top_right":
        px, py = canvas.width - pw - margin, margin
    elif pos == "bottom_left":
        px, py = margin, canvas.height - ph - margin
    elif pos == "bottom_right":
        px, py = canvas.width - pw - margin, canvas.height - ph - margin
    elif pos == "top_center":
        px, py = (canvas.width - pw) // 2, margin
    elif pos == "bottom_center":
        px, py = (canvas.width - pw) // 2, canvas.height - ph - margin
    else:
        raise InputError(f"unknown HUD pos {pos!r}; use [x,y] or one of {', '.join(HUD_POSITIONS)}", param="hud")

    canvas.alpha_composite(panel_im, (px, py))

    # Draw text inside content rect
    tc = ui_text_colors(pal_resolved or DEFAULT_PALETTE, style=style)
    text_col = tc.get(kind) or tc.get("panel") or (240, 240, 240)
    ty = py + ct
    avail_h = max(0, ph - ct - cb)
    max_lines = max(1, (avail_h - hp_bar_h - hp_gap + 1) // LINE_HEIGHT) if lines else 0
    for ln in lines[:max_lines]:
        if ln:
            draw_text(canvas, (px + cl, ty), ln, color=text_col)
        ty += LINE_HEIGHT

    # Draw contained HP bar strictly inside the panel's content rect (never pokes outside!)
    if hp is not None:
        if not (isinstance(hp, (list, tuple)) and len(hp) == 2):
            raise InputError("HUD hp must be [current, max]", param="hud")
        cur_hp, max_hp = float(hp[0]), max(1.0, float(hp[1]))
        ratio = max(0.0, min(1.0, cur_hp / max_hp))
        bar_w = max(12, pw - cl - cr)
        bar_h = max(6, min(hp_bar_h, ph - ct - cb))
        bar_y = py + ph - cb - bar_h
        frame_im, _ = generate_ui_image("health_bar", palette_path=pal_resolved, size=(bar_w, bar_h),
                                        style=style, state="frame")
        fill_im, _ = generate_ui_image("health_bar", palette_path=pal_resolved, size=(bar_w, bar_h),
                                       style=style, state="fill")
        canvas.alpha_composite(frame_im, (px + cl, bar_y))
        if ratio > 0:
            crop_w = max(1, int(round(bar_w * ratio)))
            canvas.alpha_composite(fill_im.crop((0, 0, crop_w, bar_h)), (px + cl, bar_y))

    return [px, py, pw, ph]


def compose_iso(
    spec_path_or_dict: str | dict[str, Any],
    out_path: str,
    *,
    palette_path: str | None = None,
    preview_scale: int = 0,
) -> dict[str, Any]:
    """Composite a stepped-elevation isometric tactics scene from a compact JSON spec on CPU.

    Handles exact 2:1 staggered diamond coordinates, vertical cliff stacking for elevations > 0,
    back-to-front painter's depth sorting across tiles/props/units, inline faction recoloring,
    auto-sized HUD panels with contained HP bars, palette locking, and Mode 8 lint.
    """
    if isinstance(spec_path_or_dict, dict):
        spec = spec_path_or_dict
        base_dir = Path.cwd()
    else:
        require_file(spec_path_or_dict, "spec")
        sp = Path(spec_path_or_dict)
        base_dir = sp.parent
        try:
            spec = json.loads(sp.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise InputError(f"invalid JSON in {spec_path_or_dict}: {exc}", param="spec") from exc
        if not isinstance(spec, dict):
            raise InputError("isometric compose spec must be a JSON object", param="spec")

    size_val = spec.get("size") or [320, 180]
    w, h = check_size((int(size_val[0]), int(size_val[1])), "size", MAX_CANVAS_SIDE)

    eff_pal = palette_path or spec.get("palette")
    pal_resolved = resolve_palette(str(eff_pal)) if eff_pal else None
    pal_arr = load_palette(pal_resolved) if pal_resolved else None
    pal_set = load_palette_set(pal_resolved) if pal_resolved else None

    warnings: list[str] = []

    # Load tile dictionary
    raw_tiles = spec.get("tiles") or {}
    if not isinstance(raw_tiles, dict) or not raw_tiles:
        raise InputError("spec.tiles must map at least one tile code to an image path or 'kind:<tile_kind>'",
                         param="tiles")
    tile_imgs: dict[str, Image.Image] = {
        str(k).strip(): _resolve_spec_asset(str(v), base_dir, palette_path=pal_resolved)
        for k, v in raw_tiles.items()
    }
    cliff_im = (
        _resolve_spec_asset(str(spec["cliff"]), base_dir, palette_path=pal_resolved)
        if spec.get("cliff") else None
    )

    first_code, first_tile = next(iter(tile_imgs.items()))
    ts_val = spec.get("tile_size") or [first_tile.width, first_tile.height]
    tw, th = check_size((int(ts_val[0]), int(ts_val[1])), "tile_size", MAX_CANVAS_SIDE)
    if spec.get("tile_size") is not None and (tw, th) != first_tile.size:
        warnings.append(
            f"tile_size {tw}x{th} differs from tile {first_code!r} ({first_tile.width}x{first_tile.height}); "
            "omit tile_size to auto-match the tile sprites"
        )
    step_h = check_int(spec.get("step_height", 8), "step_height", 1, 64)

    # Parse 2D grid
    raw_grid = spec.get("grid")
    if not isinstance(raw_grid, list) or not raw_grid:
        raise InputError("spec.grid must be a non-empty 2D list of tile cells", param="grid")
    cells: dict[tuple[int, int], dict[str, Any]] = {}
    for r, row in enumerate(raw_grid):
        if not isinstance(row, list):
            raise InputError(f"spec.grid[{r}] must be a list", param="grid")
        for c, raw_cell in enumerate(row):
            parsed = _parse_cell(raw_cell)
            if parsed is None:
                continue
            if parsed["tile"] not in tile_imgs:
                raise InputError(f"unknown tile code {parsed['tile']!r} at ({c},{r}); defined: {', '.join(tile_imgs)}",
                                 param="grid")
            if parsed["overlay"] and parsed["overlay"] not in tile_imgs:
                raise InputError(f"unknown overlay tile {parsed['overlay']!r} at ({c},{r})", param="grid")
            cells[(c, r)] = parsed
    if not cells:
        raise InputError("spec.grid has no non-empty cells", param="grid")

    # Compute exact diamond-lattice bounding box so `origin` auto-centers cleanly when omitted
    hw, hh = tw // 2, th // 2
    if spec.get("origin") is not None:
        ox, oy = int(spec["origin"][0]), int(spec["origin"][1])
    else:
        xs = [(c - r) * hw for (c, r) in cells]
        ys_top = [(c + r) * hh - info["elev"] * step_h for (c, r), info in cells.items()]
        ys_bot = [(c + r) * hh + th for (c, r) in cells]
        min_x, max_x = min(xs), max(xs) + tw
        min_y, max_y = min(ys_top), max(ys_bot)
        ox = (w - (max_x - min_x)) // 2 - min_x
        oy = (h - (max_y - min_y)) // 2 - min_y + 4

    def tile_xy(c: int, r: int, elev: int) -> tuple[int, int]:
        return ox + (c - r) * hw, oy + (c + r) * hh - elev * step_h

    # Backdrop fill (subtle 2-band horizon sky or explicit backdrop image, avoiding flat-frame false positives)
    if spec.get("backdrop"):
        bd = _resolve_spec_asset(str(spec["backdrop"]), base_dir, palette_path=pal_resolved)
        canvas = bd.resize((w, h), Image.NEAREST) if bd.size != (w, h) else bd.copy()
    else:
        if spec.get("sky_color"):
            sky_top = _parse_hex_rgb(spec["sky_color"])
        elif pal_arr is not None:
            sky_top = _darkest_palette_color(pal_arr)
        else:
            sky_top = (20, 24, 38)
        canvas = Image.new("RGBA", (w, h), (*sky_top, 255))
        if pal_arr is not None and not spec.get("sky_color"):
            sky_mid = _palette_shade(pal_arr, 0.28, prefer_cool=True)
            if sky_mid != sky_top:
                draw = ImageDraw.Draw(canvas)
                draw.rectangle([0, h // 3, w - 1, (2 * h) // 3], fill=(*sky_mid, 255))

    # Synthesized cliff colors when no cliff PNG is provided
    if pal_arr is not None:
        cliff_left = _palette_shade(pal_arr, 0.42, prefer_cool=False)
        cliff_right = _palette_shade(pal_arr, 0.28, prefer_cool=True)
        cliff_edge = _darkest_palette_color(pal_arr)
    else:
        cliff_left, cliff_right, cliff_edge = (96, 84, 78), (62, 56, 60), (24, 20, 28)

    # Index props and units by (col, row) for clean back-to-front painter's depth sort
    entities: dict[tuple[int, int], list[tuple[int, dict[str, Any]]]] = {}
    for layer_order, key in ((1, "props"), (2, "units")):
        for ent in spec.get(key) or []:
            c, r = int(ent["col"]), int(ent["row"])
            entities.setdefault((c, r), []).append((layer_order, ent))

    # Draw back-to-front by diagonal depth (c + r), then column
    all_coords = sorted(set(cells.keys()) | set(entities.keys()), key=lambda cr: (cr[0] + cr[1], cr[0]))
    placed_entities = 0
    for c, r in all_coords:
        cell = cells.get((c, r))
        if cell is not None:
            elev = cell["elev"]
            # Stack cliff tiers 0 .. elev-1 from bottom up
            for e in range(elev):
                cx, cy = tile_xy(c, r, e + 1)
                if cliff_im is not None:
                    canvas.alpha_composite(cliff_im, (cx, cy + th - cliff_im.height + step_h))
                else:
                    _draw_iso_cliff_block(canvas, cx, cy, tw, th, step_h, cliff_left, cliff_right, cliff_edge)
            tx, ty = tile_xy(c, r, elev)
            t_im = tile_imgs[cell["tile"]]
            # Align tile bottom-center so taller tiles (e.g. thick bevel tiles) seat cleanly
            canvas.alpha_composite(t_im, (tx + (tw - t_im.width) // 2, ty + th - t_im.height))
            if cell["overlay"]:
                ov = tile_imgs[cell["overlay"]]
                canvas.alpha_composite(ov, (tx + (tw - ov.width) // 2, ty + th - ov.height))

        # Draw props then units standing on top of this cell
        for _, ent in sorted(entities.get((c, r), []), key=lambda pair: pair[0]):
            ent_elev = int(ent["elev"]) if ent.get("elev") is not None else (cell["elev"] if cell else 0)
            tx, ty = tile_xy(c, r, ent_elev)
            e_im = _resolve_spec_asset(str(ent["image"]), base_dir, palette_path=pal_resolved)
            if ent.get("recolor"):
                e_im = _recolor_entity(e_im, ent["recolor"], base_dir)
            if str(ent.get("facing") or "").lower() == "left":
                e_im = e_im.transpose(Image.FLIP_LEFT_RIGHT)
            dx, dy = (int(ent["offset"][0]), int(ent["offset"][1])) if ent.get("offset") else (0, 0)
            # Foot anchor sits at center of the tile's top diamond
            ex = tx + tw // 2 - e_im.width // 2 + dx
            ey = ty + hh - e_im.height + 2 + dy
            canvas.alpha_composite(e_im, (ex, ey))
            placed_entities += 1

    # Draw HUD overlays last
    hud_rects: list[list[int]] = []
    for item in spec.get("hud") or []:
        hud_rects.append(_draw_hud_panel(canvas, item, pal_resolved=pal_resolved, warnings=warnings))

    if pal_arr is not None:
        canvas = _snap_canvas_to_palette(canvas, pal_arr)
    out_im = canvas.convert("RGB")
    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    out_im.save(out_path)

    lint_rep = lint_image(out_im, palette=pal_set)
    prev_path = _save_preview(out_im, out_path, preview_scale)

    report: dict[str, Any] = {
        "ok": True,
        "kind": "iso",
        "out": str(out_path),
        "size": [w, h],
        "colors": _unique_opaque_colors(out_im),
        "palette": pal_resolved,
        "cells": len(cells),
        "entities": placed_entities,
        "hud_panels": hud_rects,
        "origin": [ox, oy],
        "warnings": warnings,
        "lint": lint_rep,
        "pass": bool(lint_rep["pass"]),
    }
    if prev_path:
        report["preview"] = prev_path
    return report
