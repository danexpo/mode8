"""mode8.ui: Deterministic 9-slice pixel-art UI kit + Godot 4 StyleBoxTexture / Theme export.

Diffusion models are poor at UI chrome: frames must be pixel-exact, stretchable and identical on
every run. This module synthesizes the classic kit instead -- dialog boxes, window panels, four-state
buttons, recessed inventory slots and health bars -- as palette-locked, binary-alpha 9-slice pieces in
four styles, each a material recipe (:data:`STYLE_MATERIALS`): `bevel` (steel frame, gold corner
plates), `flat` (minimal neutral, cool accent corners), `rounded` (wooden frame, gold inlay) and
`scifi` (hull panel, energy trim); every health bar is a red `blood` fill.

How a piece is built:

  * The frame ramp (ink / shadow / face / light / highlight), the accent ramp and the bar ramp are
    taken by material name from the palette's ramps (:mod:`mode8.ramps`, :func:`ui_ramp`), so the kit
    shades with the same ramps as the palette's tiles and props; a palette too small for a ramp falls
    back to a hue-coherent derivation over all its colors, and two-color palettes degrade gracefully.
  * The art is painted in "role space" (one small integer per pixel) by eroding a corner-cut mask
    ring by ring, so the geometry never depends on the palette. Every decoration is anchored to a
    corner and is a cluster, never a lone pixel (no isolated pixels in any piece); light comes from
    the top-left on every piece; edges and the center are axis-uniform.
  * The 9-slice margins are MEASURED from that role-space art, so a piece is provably stretch-safe:
    tiling and nearest-neighbor stretching give the same pixels, and generating a piece at a larger
    size equals 9-slicing the default one (:func:`render_nine_slice`).

Palette contract: every opaque pixel of a piece is a palette color or the `#000000` outline, alpha is 0
or 255 only, and each piece passes `mode8.lint.lint_image(im, palette=...)`. The kit's font atlas is the
one exception on disk: it is white on purpose (a tint mask), and the Theme colors it per control with
palette colors, so rendered text is palette-locked too.

`generate_ui` writes the PNGs, a 9-slice manifest JSON, one Godot 4 `StyleBoxTexture` `.tres` per
piece, the built-in pixel font (`<name>_font.fnt` + `.png`), a `Theme` `.tres` wiring them to `Button`,
`Panel` / `PanelContainer`, `PopupPanel` / `AcceptDialog`, `ProgressBar`, `Label` and the `DialogBox` /
`SlotFrame` type variations (font, 1:1 font size and readable text colors included), and a ready
`<name>_health_bar.tscn` (a themed `ProgressBar` without the percentage label). Hand-edited art is
re-exported with `source=` + `margins=`.

Godot notes: every path inside the `.tres` / `.tscn` files is relative to the file (BC13), so the kit
folder loads from any `res://` depth. Each StyleBox stretches its edges and center (STRETCH, not TILE)
and draws its texture through a `CanvasTexture` with nearest filtering, so 9-slices stay crisp and
seam-free even in a project left on Godot's default linear filter. The font has no filter of its own:
it is crisp at 1:1 everywhere; for a UI scaled up by a `Control.scale`, set that control's
`texture_filter` to Nearest (or the project setting
`rendering/textures/canvas_textures/default_texture_filter = Nearest`).
"""
from __future__ import annotations

import functools
import json
import os
import re

import numpy as np
from PIL import Image

from .errors import InputError, NotFoundError, validate_output_name
from .godot_paths import check_ref, ext_resource, gd_str, godot_ref, normalize_prefix
from .limits import MAX_ATLAS_SIDE, MAX_CANVAS_SIDE, check_size
from . import __version__, _fsio
from .lint import lint_image
from .pixelize import load_palette, palette_colors, resolve_palette, srgb_to_oklab
from .recolor import ramp_groups

UI_KINDS = ("dialog_box", "panel", "button", "slot_frame", "health_bar")
UI_STYLES = ("bevel", "flat", "rounded", "scifi")
BUTTON_STATES = ("normal", "hover", "pressed", "disabled")
HEALTH_BAR_STATES = ("frame", "fill")
# `<name>_ui.json` manifest identity: `format_version` versions this file format, `mode8_version` the app.
UI_MANIFEST_FORMAT = "mode8-ui-kit"
UI_MANIFEST_VERSION = 2  # 2: STRETCH pieces, relative Godot paths, theme font + scenes
UI_FORMATS = ("png", "json", "godot")

# States emitted per kind (kinds that are not listed emit a single state-less piece).
KIND_STATES: dict[str, tuple[str, ...]] = {"button": BUTTON_STATES, "health_bar": HEALTH_BAR_STATES}

DEFAULT_SIZES: dict[str, tuple[int, int]] = {
    "dialog_box": (48, 32),
    "panel": (32, 32),
    "button": (32, 16),
    "slot_frame": (24, 24),
    "health_bar": (48, 10),
}

RGB = tuple[int, int, int]
BLACK: RGB = (0, 0, 0)

# Each style is a material recipe: the frame's body ramp, the ornament accent ramp and the health bar
# ramp, all picked by name from the palette's ramps (`mode8.ramps`), so a kit is coherent with its
# palette (steel and gold on a gothic palette, wood on a cozy one, panels and energy trim on neon).
STYLE_MATERIALS: dict[str, dict[str, str]] = {
    "bevel": {"body": "metal", "accent": "gold", "bar": "blood"},      # steel JRPG window, gold corner plates
    "flat": {"body": "neutral", "accent": "water", "bar": "blood"},    # minimal neutral, cool accent
    "rounded": {"body": "wood", "accent": "gold", "bar": "blood"},     # cozy wooden frame, gold inlay
    "scifi": {"body": "tech", "accent": "energy", "bar": "blood"},     # hull panel, energy trim
}
MATERIAL_SLOTS = ("body", "accent", "bar")


def _default_palette() -> tuple[RGB, ...]:
    """Built-in colors used when no palette is given: every default material ramp the styles use."""
    out: dict[RGB, None] = {}
    for recipe in STYLE_MATERIALS.values():
        for material in recipe.values():
            for c in _material_ramp(None, material):
                out[c] = None
    return tuple(out)


RAMP_ROLES = (
    "outline", "ink", "shadow", "face", "light", "highlight",
    "accent", "accent_dark", "bar", "bar_highlight", "bar_dark", "accent_light",
)

# Role ids of the role-space art (0 is transparent); order matches RAMP_ROLES.
(_CLEAR, _OUT, _INK, _SHADOW, _FACE, _LIGHT, _HI, _ACCENT, _ACCENT_DK, _BAR, _BAR_HI, _BAR_DK,
 _ACCENT_LT) = range(13)

# Extra content padding (x, y) inside the structural border, per kind.
_CONTENT_PAD: dict[str, tuple[int, int]] = {
    "dialog_box": (4, 3),
    "panel": (2, 2),
    "button": (3, 0),      # 0: a default 16 px button fits one 11 px line of the built-in font
    "slot_frame": (1, 1),
    "health_bar": (0, 0),
}

_REF_SIZE = (64, 64)  # reference canvas the 9-slice margins are measured on
_MIN_BODY_SPAN = 0.28  # OKLab lightness range a hue ramp needs to carry a whole frame
_FACE_LEVEL = 0.42  # where the frame face sits between ink and highlight (dark-leaning UI base)
_ACCENT_CHROMA = 0.08
_ACCENT_HUE_GAP = 40.0
_FAMILY_HUE = 50.0  # degrees: colors this close in hue count as shades of one another
_SIDES = ("left", "top", "right", "bottom")
_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")
_THEME_ID_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")

# Godot theme items a generated piece is wired to: piece key -> ["Type/item", ...].
THEME_ITEMS: dict[str, tuple[str, ...]] = {
    "button_normal": ("Button/normal",),
    "button_hover": ("Button/hover",),
    "button_pressed": ("Button/pressed",),
    "button_disabled": ("Button/disabled",),
    "panel": ("Panel/panel", "PanelContainer/panel"),
    "dialog_box": ("PopupPanel/panel", "AcceptDialog/panel", "DialogBox/panel"),
    "slot_frame": ("SlotFrame/panel",),
    "health_bar_frame": ("ProgressBar/background",),
    "health_bar_fill": ("ProgressBar/fill",),
}
# Theme type variations used above: variation -> base type (set `theme_type_variation` on a node).
THEME_VARIATIONS: dict[str, str] = {"DialogBox": "PanelContainer", "SlotFrame": "PanelContainer"}


# --------------------------------------------------------------------------------------------------
# Palette -> UI ramp
# --------------------------------------------------------------------------------------------------

def _material_ramp(palette, material: str) -> list[RGB]:
    """A 5-tone dark -> light ramp of `material` from the palette (or Mode 8's default ramp)."""
    from .ramps import ramp

    return [tuple(int(v) for v in c) for c in ramp(palette, material, n=5)]


DEFAULT_PALETTE: tuple[RGB, ...] = ()  # filled in below, once the ramp helpers exist


def _palette_colors(palette) -> list[RGB]:
    """Unique colors of a palette path / bundled name, an (N, 3) array, a color list or None."""
    if palette is None:
        return list(DEFAULT_PALETTE)
    return [tuple(int(v) for v in row) for row in palette_colors(palette)]


def _materials(style: str, materials) -> dict[str, str]:
    """The style's material recipe with per-slot overrides (`{"body": "stone"}`), validated."""
    from .ramps import canonical_material

    recipe = dict(STYLE_MATERIALS.get(style, STYLE_MATERIALS["bevel"]))
    if materials is None:
        return recipe
    if not isinstance(materials, dict):
        raise InputError(f"materials must be a dict of {', '.join(MATERIAL_SLOTS)} -> material name, got {materials!r}",
                         param="materials")
    for slot, name in materials.items():
        if slot not in MATERIAL_SLOTS:
            raise InputError(f"unknown materials slot {slot!r}; choose from {', '.join(MATERIAL_SLOTS)}",
                             param="materials")
        try:
            recipe[slot] = canonical_material(str(name))
        except (InputError, KeyError, ValueError) as exc:
            raise InputError(f"unknown material {name!r} for {slot}: {exc}", param="materials") from None
    return recipe


def _hue_dist(a: float, b: float) -> float:
    d = abs(a - b) % 360.0
    return min(d, 360.0 - d)


def _derived_ramp(palette=None) -> dict[str, RGB]:
    """Material-free UI roles (the v1 derivation): used for tiny palettes whose named ramps collapse.

    Returns `{role: (r, g, b)}` for :data:`RAMP_ROLES`. `ink` < `shadow` < `face` < `light` <
    `highlight` is a dark -> light ramp taken from the most useful hue-coherent ramp of the palette
    (extended by the palette's darkest / lightest color), `accent` is a bright chromatic color of a
    different hue when one exists, and `bar*` shade the health-bar fill. Roles collapse onto each
    other on tiny palettes, but `accent` always differs from `face` and `bar` from `ink` whenever
    the palette has two colors. `outline` is always `#000000`.
    """
    cols = [c for c in _palette_colors(palette) if c != BLACK]
    if not cols:
        raise InputError("palette has no non-black colors to draw UI with", param="palette")
    lab = srgb_to_oklab(np.array(cols, dtype=float).reshape(-1, 3))
    lum = {c: float(lab[i, 0]) for i, c in enumerate(cols)}
    chroma = {c: float(np.hypot(lab[i, 1], lab[i, 2])) for i, c in enumerate(cols)}
    hue = {c: float(np.degrees(np.arctan2(lab[i, 2], lab[i, 1])) % 360.0) for i, c in enumerate(cols)}

    def by_lum(seq) -> list[RGB]:
        return sorted(seq, key=lambda c: (lum[c], c))

    everything = by_lum(cols)
    groups = ramp_groups(cols)
    group_of = {c: g for g in groups for c in g}

    # --- body ramp: the widest / richest hue-coherent ramp, else soft neutrals, else everything ----
    def score(g: list[RGB]) -> tuple:
        span = lum[g[-1]] - lum[g[0]]
        return (round(span + 0.05 * min(len(g), 5) + 0.3 * (0.5 - lum[g[0]]), 6), len(g), tuple(g))

    def usable(g: list[RGB]) -> bool:
        return len(g) >= 3 and lum[g[-1]] - lum[g[0]] >= _MIN_BODY_SPAN

    candidates = [g for g in groups if usable(g)]
    core: list[RGB] | None = max(candidates, key=score) if candidates else None
    if core is None:
        soft = by_lum(c for c in cols if chroma[c] < _ACCENT_CHROMA)
        core = soft if usable(soft) else None
    if core is None:
        body = list(everything)
        core = body
    else:
        body = list(core)
        if lum[everything[0]] < lum[body[0]] - 0.03:
            body.insert(0, everything[0])
        if lum[everything[-1]] > lum[body[-1]] + 0.03:
            body.append(everything[-1])

    def nearest(seq: list[RGB], target: float, prefer_light: bool = False) -> RGB:
        return min(seq, key=lambda c: (round(abs(lum[c] - target), 6), -lum[c] if prefer_light else lum[c], c))

    ink, hi = body[0], body[-1]
    inner = body[1:-1]
    if inner:
        face = nearest(inner, lum[ink] + _FACE_LEVEL * (lum[hi] - lum[ink]))
    else:
        face = hi
    fi = body.index(face)
    below, above = body[1:fi], body[fi + 1:-1]
    shadow = nearest(below, (lum[ink] + lum[face]) / 2.0, prefer_light=True) if below else ink
    light = nearest(above, (lum[face] + lum[hi]) / 2.0, prefer_light=True) if above else hi

    # --- accent: bright, chromatic, ideally a different hue than the body ---------------------------
    w = np.array([chroma[c] + 1e-6 for c in core])
    rad = np.radians([hue[c] for c in core])
    body_hue = float(np.degrees(np.arctan2((np.sin(rad) * w).sum(), (np.cos(rad) * w).sum())) % 360.0)
    body_neutral = float(np.mean([chroma[c] for c in core])) < 0.035
    taken = {ink, shadow, face}

    def accent_key(c: RGB) -> tuple:
        return (round(chroma[c] + 0.15 * lum[c], 6), c)

    vivid = [c for c in cols if chroma[c] >= _ACCENT_CHROMA and c not in taken]
    bright = [c for c in vivid if lum[c] >= lum[face] + 0.05]
    other_hue = [c for c in bright if body_neutral or _hue_dist(hue[c], body_hue) >= _ACCENT_HUE_GAP]
    if other_hue:
        accent = max(other_hue, key=accent_key)
    elif bright:
        accent = max(bright, key=accent_key)
    else:
        accent = next((c for c in (hi, light, ink) if c != face), face)

    def neighbours(c: RGB) -> tuple[RGB | None, RGB | None]:
        """(next darker, next lighter) shade of `c`: same-hue colors first, else its ramp / the body."""
        if chroma[c] >= 0.04:
            fam = [k for k in cols if chroma[k] >= 0.04 and _hue_dist(hue[k], hue[c]) <= _FAMILY_HUE]
        else:
            fam = [k for k in cols if chroma[k] < 0.04]
        if len(fam) < 2:
            fam = body if c in body else group_of.get(c, [c])

        def closeness(k: RGB) -> tuple:
            return (round(_hue_dist(hue[k], hue[c]) / _FAMILY_HUE * min(chroma[k], chroma[c]) / 0.04
                          + abs(lum[k] - lum[c]) / 0.3, 6), k)

        down = [k for k in fam if lum[k] < lum[c] - 0.02]
        up = [k for k in fam if lum[k] > lum[c] + 0.02]
        return (min(down, key=closeness) if down else None), (min(up, key=closeness) if up else None)

    darker, _ = neighbours(accent)
    accent_dark = darker if darker is not None else (shadow if shadow != accent else ink)

    # --- health-bar fill: must read against the `ink` trough ----------------------------------------
    def reads(c: RGB | None) -> bool:
        return c is not None and c != ink and lum[c] - lum[ink] >= 0.12

    bar = accent if reads(accent) else next((c for c in (hi, light, face) if c != ink), ink)
    bar_dk, bar_up = neighbours(bar)
    if bar_up is not None:
        bar_hi = bar_up
    elif lum[hi] > lum[bar] + 0.03:
        bar_hi = hi
    elif reads(bar_dk):
        bar_hi, bar = bar, bar_dk  # nothing lighter: the stripe keeps the brightest color
        bar_dk = neighbours(bar)[0]
    else:
        bar_hi = bar
    bar_dark = bar_dk if reads(bar_dk) else bar

    accent_light = accent
    _, up = neighbours(accent)
    if up is not None:
        accent_light = up
    roles = (BLACK, ink, shadow, face, light, hi, accent, accent_dark, bar, bar_hi, bar_dark, accent_light)
    return dict(zip(RAMP_ROLES, roles))


def _lum(c: RGB) -> float:
    return float(srgb_to_oklab(np.array(c, dtype=float).reshape(1, 3))[0, 0])


def ui_ramp(palette=None, style: str = "bevel", materials: dict | None = None) -> dict[str, RGB]:
    """The UI color roles of a style on a palette (path, bundled name, color list or None = built-in).

    Returns `{role: (r, g, b)}` for :data:`RAMP_ROLES`. Colors come from the palette's named material
    ramps (:data:`STYLE_MATERIALS`, overridable per slot with `materials={"body": "stone"}`):
    `ink` < `shadow` < `face` < `light` < `highlight` shade the frame (`body`), `accent_dark` <
    `accent` < `accent_light` the ornaments (`accent`), `bar_dark` < `bar` < `bar_highlight` the health
    bar (`bar`). When a palette is too small for a ramp to carry a frame (fewer than 3 tones or too
    little lightness range), that part falls back to a hue-coherent derivation over the whole palette,
    so `accent` still differs from `face` and `bar` from `ink` whenever the palette has two colors.
    `outline` is always `#000000`.
    """
    if style not in UI_STYLES:
        raise InputError(f"unknown UI style '{style}'; choose from {', '.join(UI_STYLES)}", param="style")
    recipe = _materials(style, materials)
    derived = _derived_ramp(palette)
    out = dict(derived)

    body = [c for c in _material_ramp(palette, recipe["body"]) if c != BLACK]
    if len(set(body)) >= 3 and _lum(body[-1]) - _lum(body[0]) >= _MIN_BODY_SPAN:
        out.update(ink=body[0], shadow=body[1], face=body[2], light=body[3], highlight=body[4])
    # The accent must stand apart from every tone the frame itself uses (the flat style's hover swaps its
    # `light` rim for the accent, so the two may never be equal).
    taken = {out["ink"], out["shadow"], out["face"], out["light"]}
    acc = [c for c in _material_ramp(palette, recipe["accent"]) if c != BLACK]
    options = [(acc[3], acc[1], acc[4]), (acc[4], acc[2], acc[4]),
               (derived["accent"], derived["accent_dark"], derived["accent_light"]),
               (derived["accent_light"], derived["accent"], derived["accent_light"]),
               (out["highlight"], out["light"], out["highlight"])]
    bright = [o for o in options if o[0] not in taken and _lum(o[0]) >= _lum(out["face"]) + 0.05]
    loose = [o for o in options if o[0] not in (out["face"], out["light"])]
    pick = (bright or loose or options)[0]
    if pick[0] in taken:
        # Too few colors for a material frame plus a distinct accent (a 4-shade handheld palette): use
        # the whole-palette derivation for frame and accent, which keeps the two apart.
        for k in ("ink", "shadow", "face", "light", "highlight", "accent", "accent_dark", "accent_light"):
            out[k] = derived[k]
    else:
        out.update(accent=pick[0], accent_dark=pick[1], accent_light=pick[2])
    if len({out[k] for k in ("ink", "shadow", "face", "light", "highlight")}) == 1:
        out.update(ink=BLACK, shadow=BLACK)    # one usable color: a 1-bit frame, lines on black

    bar = [c for c in _material_ramp(palette, recipe["bar"]) if c != BLACK]
    # the fill is the tone closest to the material's own mid tone (a red for `blood`) among those that
    # read against the dark trough; its ramp neighbours shade it
    readable = [i for i, c in enumerate(bar) if c != out["ink"] and _lum(c) - _lum(out["ink"]) >= 0.12]
    if len(set(bar)) >= 2 and readable:
        ref = srgb_to_oklab(np.array(_material_ramp(None, recipe["bar"])[2], dtype=float).reshape(1, 3))[0]

        def dist(k: int) -> float:
            lab = srgb_to_oklab(np.array(bar[k], dtype=float).reshape(1, 3))[0]
            return round(float(np.linalg.norm(lab - ref)), 4)

        i = min(readable, key=lambda k: (dist(k), -k))
        lighter = [c for c in bar[i + 1:] if c != bar[i]]
        darker = [c for c in bar[:i] if c != bar[i]]
        out.update(bar=bar[i], bar_highlight=lighter[0] if lighter else bar[i],
                   bar_dark=darker[-1] if darker else bar[i])
    return out



DEFAULT_PALETTE = _default_palette()


def _role_lut(palette, style: str = "bevel", materials: dict | None = None) -> np.ndarray:
    ramp = ui_ramp(palette, style, materials)
    lut = np.zeros((len(RAMP_ROLES) + 1, 4), dtype=np.uint8)
    for i, role in enumerate(RAMP_ROLES, start=1):
        lut[i] = (*ramp[role], 255)
    return lut


# --------------------------------------------------------------------------------------------------
# Role-space painter
# --------------------------------------------------------------------------------------------------

def _chamfer(mask: np.ndarray, box: tuple[int, int, int, int], cuts: tuple[int, int, int, int]) -> np.ndarray:
    """Cut `(tl, tr, bl, br)` diagonal corners (n pixels per leg) off `mask` relative to `box`."""
    x0, y0, x1, y1 = box
    yy, xx = np.mgrid[0:mask.shape[0], 0:mask.shape[1]]
    tl, tr, bl, br = cuts
    out = mask.copy()
    out &= (xx - x0) + (yy - y0) >= tl
    out &= (x1 - xx) + (yy - y0) >= tr
    out &= (xx - x0) + (y1 - yy) >= bl
    out &= (x1 - xx) + (y1 - yy) >= br
    return out


def _erode(mask: np.ndarray) -> np.ndarray:
    p = np.pad(mask, 1, constant_values=False)
    return mask & p[:-2, 1:-1] & p[2:, 1:-1] & p[1:-1, :-2] & p[1:-1, 2:]


class _Painter:
    """Paint a framed box ring by ring into a role-id array.

    `m` is the still-unpainted interior; `ring()` paints its 4-connected boundary and shrinks it, so
    cut corners stay crisp and get one pixel tighter on every ring.
    """

    def __init__(self, w: int, h: int, cuts: tuple[int, int, int, int] = (0, 0, 0, 0), top: int = 0) -> None:
        self.w, self.h = w, h
        self.box = (0, top, w - 1, h - 1)
        self.a = np.zeros((h, w), dtype=np.uint8)
        m = np.zeros((h, w), dtype=bool)
        m[top:, :] = True
        self.m = _chamfer(m, self.box, cuts)
        self.inset = (0, top, 0, 0)

    def bbox(self) -> tuple[int, int, int, int]:
        ys, xs = np.nonzero(self.m)
        if not len(xs):
            raise InputError("UI piece is too small for its frame", param="size")
        return int(xs.min()), int(ys.min()), int(xs.max()), int(ys.max())

    def ring(self, tl: int, br: int | None = None, corner: int | None = None) -> np.ndarray:
        """Paint the boundary ring: solid `tl`, or lit `tl` on top/left-facing pixels, `br` on
        bottom/right-facing ones and `corner` where both meet (top-right / bottom-left)."""
        inner = _erode(self.m)
        ring = self.m & ~inner
        if br is None:
            self.a[ring] = tl
        else:
            p = np.pad(self.m, 1, constant_values=False)
            lit = ~p[:-2, 1:-1] | ~p[1:-1, :-2]
            dim = ~p[2:, 1:-1] | ~p[1:-1, 2:]
            self.a[ring & lit & ~dim] = tl
            self.a[ring & dim & ~lit] = br
            self.a[ring & lit & dim] = tl if corner is None else corner
        self.m = inner
        return ring

    def lip(self, role: int) -> None:
        """Paint the 1px bottom contour of the interior (a raised button's visible side)."""
        keep = self.m.copy()
        keep[:-1] &= self.m[1:]
        keep[-1] = False
        self.a[self.m & ~keep] = role
        self.m = keep

    def cut(self, cuts: tuple[int, int, int, int], role: int) -> None:
        """Chamfer the interior's corners, painting the removed gussets with `role`."""
        new = _chamfer(self.m, self.bbox(), cuts)
        self.a[self.m & ~new] = role
        self.m = new

    def fill(self, role: int) -> None:
        self.a[self.m] = role

    def mark(self) -> None:
        """Record the interior as the content area (the structural border ends here)."""
        x0, y0, x1, y1 = self.bbox()
        self.inset = (x0, y0, self.w - 1 - x1, self.h - 1 - y1)

    def zone(self, t: int, corners: tuple[int, int, int, int] = (1, 1, 1, 1)) -> np.ndarray:
        """Pixels within `t` (per axis) of the selected `(tl, tr, bl, br)` box corners."""
        x0, y0, x1, y1 = self.box
        yy, xx = np.mgrid[0:self.h, 0:self.w]
        near_l, near_r = (xx - x0) < t, (x1 - xx) < t
        near_t, near_b = (yy - y0) < t, (y1 - yy) < t
        z = np.zeros((self.h, self.w), dtype=bool)
        for on, zx, zy in zip(corners, (near_l, near_r, near_l, near_r), (near_t, near_t, near_b, near_b)):
            if on:
                z |= zx & zy
        return z

    def dots(self, dx: int, dy: int, role: int, corners: tuple[int, int, int, int] = (1, 1, 1, 1)) -> None:
        """Paint one pixel at offset `(dx, dy)` from each selected box corner (mirrored)."""
        x0, y0, x1, y1 = self.box
        pts = ((x0 + dx, y0 + dy), (x1 - dx, y0 + dy), (x0 + dx, y1 - dy), (x1 - dx, y1 - dy))
        for on, (x, y) in zip(corners, pts):
            if on and 0 <= x < self.w and 0 <= y < self.h:
                self.a[y, x] = role


_ALL = (1, 1, 1, 1)
_DIAG = (1, 0, 0, 1)   # top-left + bottom-right (the chamfered pair of the scifi style)
_ANTI = (0, 1, 1, 0)   # top-right + bottom-left


def _corner_plates(p: _Painter, size: int, inset: int = 1, corners: tuple[int, int, int, int] = _ALL) -> None:
    """Paint a beveled accent plate (`size` x `size`, lit from the top-left like the frame) into each
    selected corner, `inset` px in from the edge. Every color forms a cluster: no single-pixel dots."""
    plate = np.full((size, size), _ACCENT, dtype=np.uint8)
    plate[0, :] = _ACCENT_LT
    plate[:, 0] = _ACCENT_LT
    plate[-1, :] = _ACCENT_DK
    plate[:, -1] = _ACCENT_DK
    plate[0, -1] = _ACCENT       # the two joins take the mid tone, as a lit bevel does
    plate[-1, 0] = _ACCENT
    x0, y0, x1, y1 = p.box
    spots = ((x0 + inset, y0 + inset), (x1 - inset - size + 1, y0 + inset),
             (x0 + inset, y1 - inset - size + 1), (x1 - inset - size + 1, y1 - inset - size + 1))
    for on, (x, y) in zip(corners, spots):
        if on:
            p.a[y:y + size, x:x + size] = plate


def _draw_window(style: str, w: int, h: int, ornate: bool) -> _Painter:
    """`panel` (ornate=False) and `dialog_box` (ornate=True): a raised frame around a dark field."""
    if style == "bevel":
        p = _Painter(w, h)
        p.ring(_OUT)
        p.ring(_HI, _SHADOW)                   # raised rim, lit top-left (joins take the light)
        p.ring(_FACE)
        if ornate:
            p.ring(_FACE)
        p.mark()
        p.ring(_INK, _LIGHT)                   # the field sits below the rim
        p.fill(_SHADOW)
        if ornate:
            _corner_plates(p, 4)               # gold corner plates over the rim
    elif style == "flat":
        p = _Painter(w, h)
        p.ring(_INK)
        p.ring(_SHADOW)
        line = p.ring(_FACE)
        p.mark()
        p.fill(_SHADOW)
        if ornate:
            p.a[line & p.zone(7)] = _ACCENT    # accent corner brackets (5 px legs)
        else:
            p.a[line & p.zone(4)] = _ACCENT    # short accent corners (2 px legs)
    elif style == "rounded":
        p = _Painter(w, h, (2, 2, 2, 2))
        p.ring(_OUT)
        p.ring(_HI, _SHADOW)
        p.ring(_FACE)
        if ornate:
            p.ring(_ACCENT)                    # inlaid gold pinstripe
            p.ring(_FACE)
        p.ring(_INK)
        p.mark()
        p.cut((1, 1, 1, 1), _INK)              # round the inner field too
        p.fill(_SHADOW)
    else:  # scifi
        c = 5 if ornate else 4
        p = _Painter(w, h, (c, 0, 0, c))
        p.ring(_OUT)
        trim = p.ring(_FACE)
        p.a[trim & p.zone(c + 3, _DIAG)] = _ACCENT   # chamfer brackets
        p.a[trim & p.zone(5, _ANTI)] = _ACCENT       # square corner brackets
        if ornate:
            p.cut((0, 4, 4, 0), _FACE)         # trim gussets in the square corners
        p.ring(_INK)
        p.mark()
        p.fill(_SHADOW)
    return p


def _draw_button(style: str, state: str, w: int, h: int) -> _Painter:
    """Raised button; `pressed` drops 1px (transparent top row, no visible side) with an inverted bevel."""
    pressed, hover, disabled = state == "pressed", state == "hover", state == "disabled"
    top = 1 if pressed else 0
    cuts = {"bevel": (0, 0, 0, 0), "flat": (0, 0, 0, 0), "rounded": (1, 1, 1, 1), "scifi": (3, 0, 0, 3)}[style]
    p = _Painter(w, h, cuts, top)
    outline = _INK if (style == "flat" or disabled) else _OUT
    p.ring(outline)
    if not pressed:
        p.lip(_INK if style != "flat" else _SHADOW)

    if style in ("bevel", "rounded"):
        if pressed:
            p.ring(_INK, _LIGHT)
            p.mark()
            p.fill(_FACE)
        elif disabled:
            p.ring(_FACE)
            p.mark()
            p.fill(_SHADOW)
        else:
            p.ring(_HI, _SHADOW)
            p.mark()
            if hover:
                p.ring(_ACCENT)
            p.fill(_FACE)
    elif style == "flat":
        if pressed:
            p.ring(_SHADOW)
            p.mark()
            p.fill(_FACE)
        elif disabled:
            p.ring(_FACE)
            p.mark()
            p.fill(_SHADOW)
        else:
            p.ring(_ACCENT if hover else _LIGHT)
            p.mark()
            p.fill(_FACE)
    else:  # scifi
        if pressed:
            trim = p.ring(_INK, _FACE)
            p.a[trim & p.zone(5, _DIAG)] = _ACCENT_DK
            p.mark()
            p.fill(_INK)
        elif disabled:
            p.ring(_FACE)
            p.mark()
            p.fill(_SHADOW)
        elif hover:
            p.ring(_ACCENT)
            p.mark()
            p.ring(_FACE)
            p.fill(_SHADOW)
        else:
            trim = p.ring(_FACE)
            p.a[trim & p.zone(6, _DIAG)] = _ACCENT
            p.a[trim & p.zone(4, _ANTI)] = _ACCENT
            p.mark()
            p.fill(_SHADOW)
    return p


def _draw_slot(style: str, w: int, h: int) -> _Painter:
    """Recessed slot: inset shadow along the top/left wall, light catch along the bottom/right."""
    if style == "bevel":
        p = _Painter(w, h)
        p.ring(_OUT)
        p.ring(_FACE)
        p.ring(_INK, _LIGHT)
        p.mark()
        p.fill(_SHADOW)
    elif style == "flat":
        p = _Painter(w, h)
        p.ring(_INK)                           # 1px outline
        p.ring(_FACE)                          # flat inner border, same on all four sides
        p.ring(_INK)                           # recess line around the well
        p.mark()
        p.fill(_SHADOW)
    elif style == "rounded":
        p = _Painter(w, h, (2, 2, 2, 2))
        p.ring(_OUT)
        p.ring(_FACE)
        p.ring(_INK, _LIGHT)
        p.mark()
        p.fill(_SHADOW)
    else:  # scifi
        p = _Painter(w, h, (3, 0, 0, 3))
        p.ring(_OUT)
        trim = p.ring(_FACE)
        p.a[trim & p.zone(4, _ANTI)] = _ACCENT
        p.ring(_INK, _LIGHT)
        p.mark()
        p.fill(_SHADOW)
    return p


def _draw_health(style: str, state: str, w: int, h: int) -> _Painter:
    """Health bar: `frame` is the bezel + dark trough, `fill` the bright bar sitting in the trough
    (same canvas size, transparent where the bezel is, so both share one rect)."""
    if style == "bevel":
        p = _Painter(w, h)
        p.ring(_OUT)
        p.ring(_LIGHT, _SHADOW)
    elif style == "flat":
        p = _Painter(w, h)
        p.ring(_INK)
        p.ring(_FACE)
    elif style == "rounded":
        p = _Painter(w, h, (1, 1, 1, 1))
        p.ring(_OUT)
        p.ring(_LIGHT, _SHADOW)
    else:  # scifi
        p = _Painter(w, h, (2, 0, 0, 2))
        p.ring(_OUT)
        trim = p.ring(_FACE)
        p.a[trim & p.zone(3, _ANTI)] = _ACCENT
    p.mark()
    if state == "frame":
        p.fill(_INK)
        return p

    x0, y0, x1, y1 = p.bbox()
    p.a[:] = _CLEAR
    if style == "rounded":
        p.m = _chamfer(p.m, (x0, y0, x1, y1), (1, 1, 1, 1))
    elif style == "scifi":
        p.m = _chamfer(p.m, (x0, y0, x1, y1), (2, 0, 0, 2))  # slanted leading edge
    p.fill(_BAR)
    if style == "bevel":
        p.a[y0, x0:x1 + 1] = _BAR_HI
        p.a[y0:y1 + 1, x0] = _BAR_HI
        p.a[y1, x0:x1 + 1] = _BAR_DK
        p.a[y0:y1 + 1, x1] = _BAR_DK
    elif style == "flat":
        p.a[y0 + 1, x0 + 1:x1] = _BAR_HI
    elif style == "rounded":
        p.a[y0 + 1, x0 + 1:x1] = _BAR_HI
        p.a[y1, x0 + 1:x1] = _BAR_DK
    else:
        p.a[y0, x0 + 2:x1 + 1] = _BAR_HI
        p.a[y1, x0:x1 - 1] = _BAR_DK
    return p


def _draw(kind: str, style: str, state: str | None, w: int, h: int) -> _Painter:
    if kind == "panel":
        return _draw_window(style, w, h, ornate=False)
    if kind == "dialog_box":
        return _draw_window(style, w, h, ornate=True)
    if kind == "button":
        return _draw_button(style, state or "normal", w, h)
    if kind == "slot_frame":
        return _draw_slot(style, w, h)
    return _draw_health(style, state or "frame", w, h)


def _measure_margins(a: np.ndarray) -> tuple[int, int, int, int]:
    """Smallest `(left, top, right, bottom)` such that every column / row between them is identical."""
    h, w = a.shape[:2]
    flat = a.reshape(h, w, -1)

    def edge(diff: np.ndarray, mid: int) -> tuple[int, int]:
        before = np.flatnonzero(diff[:mid])
        after = np.flatnonzero(diff[mid:])
        return (int(before[-1]) + 1 if len(before) else 0), (len(diff) - mid - int(after[0]) if len(after) else 0)

    cx, cy = w // 2, h // 2
    left, right = edge((flat != flat[:, cx:cx + 1]).any(axis=(0, 2)), cx)
    top, bottom = edge((flat != flat[cy:cy + 1]).any(axis=(1, 2)), cy)
    return left, top, right, bottom


@functools.lru_cache(maxsize=None)
def _geometry(kind: str, style: str, state: str | None) -> tuple[tuple[int, int, int, int], tuple[int, int, int, int]]:
    """Palette-independent `(margins, content)` of a piece, measured on the reference canvas."""
    p = _draw(kind, style, state, *_REF_SIZE)
    margins = _measure_margins(p.a)
    px, py = _CONTENT_PAD[kind]
    il, it, ir, ib = p.inset
    return margins, (il + px, it + py, ir + px, ib + py)


# --------------------------------------------------------------------------------------------------
# Public image API
# --------------------------------------------------------------------------------------------------

def _resolve_state(kind: str, state: str | None) -> str | None:
    states = KIND_STATES.get(kind)
    if states is None:
        if state is not None:
            raise InputError(f"UI kind '{kind}' has no states (got state={state!r})", param="state")
        return None
    if state is None:
        return states[0]
    if state not in states:
        raise InputError(f"unknown {kind} state '{state}'; choose from {', '.join(states)}", param="state")
    return state


def _check_kind_style(kind: str, style: str) -> None:
    if kind not in UI_KINDS:
        raise InputError(f"unknown UI kind '{kind}'; choose from {', '.join(UI_KINDS)}", param="kinds")
    if style not in UI_STYLES:
        raise InputError(f"unknown UI style '{style}'; choose from {', '.join(UI_STYLES)}", param="style")


def _check_size(size, max_side: int = MAX_CANVAS_SIDE) -> tuple[int, int]:
    return check_size(size, "size", max_side)


def _sides(values) -> dict[str, int]:
    return dict(zip(_SIDES, (int(v) for v in values)))


def piece_key(kind: str, state: str | None = None) -> str:
    """Stable piece name used in file names and manifests: `panel`, `button_hover`, `health_bar_fill`."""
    return kind if state is None else f"{kind}_{state}"


def ui_pieces(kinds=UI_KINDS) -> list[tuple[str, str | None]]:
    """Every `(kind, state)` piece emitted for `kinds`, in output order."""
    out: list[tuple[str, str | None]] = []
    for kind in kinds:
        if kind not in UI_KINDS:
            raise InputError(f"unknown UI kind '{kind}'; choose from {', '.join(UI_KINDS)}", param="kinds")
        out.extend((kind, st) for st in KIND_STATES.get(kind, (None,)))
    return out


def generate_ui_image(
    kind: str,
    palette_path: str | None = None,
    size: tuple[int, int] | None = None,
    style: str = "bevel",
    state: str | None = None,
    materials: dict | None = None,
) -> tuple[Image.Image, dict]:
    """Generate a deterministic, palette-locked, binary-alpha pixel-art 9-slice UI piece.

    `kind` is one of :data:`UI_KINDS`, `style` one of :data:`UI_STYLES`. `state` selects the piece of
    a multi-piece kind: a :data:`BUTTON_STATES` entry for `button` (default `normal`), `frame` /
    `fill` for `health_bar` (default `frame`); it must stay None for the other kinds. `palette_path`
    is a palette file or bundled palette name (None = :data:`DEFAULT_PALETTE`). Colors come from the
    palette's material ramps per :data:`STYLE_MATERIALS`; `materials` overrides a slot
    (`{"body": "stone", "accent": "gold", "bar": "foliage"}`). `size` defaults to
    :data:`DEFAULT_SIZES`; it must leave at least one stretchable pixel between the margins.

    Returns `(im, meta)` where::

        meta = {
          "kind": kind, "style": style, "state": state, "size": [w, h],
          "margins": {"left": L, "top": T, "right": R, "bottom": B},   # 9-slice texture margins
          "content": {"left": cL, "top": cT, "right": cR, "bottom": cB},  # padding for the content
          "min_size": [L + R, T + B],                                  # smallest 9-slice target
          "tile_edges": False,
        }

    Edges and center are axis-uniform, so tiling and stretching render identically with nearest
    filtering; `tile_edges` is False (STRETCH) because a stretched region is one quad, so it cannot
    show seams under linear filtering the way repeated tiles do. The `health_bar` `fill` shares the
    frame's canvas (transparent where the bezel is), so drawing both in the same rect seats the bar
    in the trough.
    """
    _check_kind_style(kind, style)
    state = _resolve_state(kind, state)
    w, h = _check_size(size) if size is not None else DEFAULT_SIZES[kind]
    margins, content = _geometry(kind, style, state)
    left, top, right, bottom = margins
    if w < left + right + 1 or h < top + bottom + 1:
        raise InputError(
            f"size {w}x{h} is too small for {style} {piece_key(kind, state)}: "
            f"minimum is {left + right + 1}x{top + bottom + 1}",
            param="size",
        )
    roles = _draw(kind, style, state, w, h).a
    im = Image.fromarray(_role_lut(palette_path, style, materials)[roles]).copy()  # copy: an editable image, not a view
    meta = {
        "kind": kind,
        "style": style,
        "state": state,
        "size": [w, h],
        "margins": _sides(margins),
        "content": _sides(content),
        "min_size": [left + right, top + bottom],
        "tile_edges": False,
    }
    return im, meta


def _norm_margins(margins, what: str = "margins") -> dict[str, int]:
    """Validate a `{"left","top","right","bottom"}` dict or `(L, T, R, B)` sequence of ints >= 0."""
    if isinstance(margins, dict):
        missing = [s for s in _SIDES if s not in margins]
        extra = [k for k in margins if k not in _SIDES]
        if missing or extra:
            raise InputError(f"{what} must have exactly the keys {', '.join(_SIDES)}; got {sorted(map(str, margins))}", param=what)
        values = [margins[s] for s in _SIDES]
    elif isinstance(margins, (list, tuple)) and len(margins) == 4:
        values = list(margins)
    else:
        raise InputError(f"{what} must be a dict with {', '.join(_SIDES)} or a (left, top, right, bottom) tuple", param=what)
    out: dict[str, int] = {}
    for side, v in zip(_SIDES, values):
        if isinstance(v, bool) or not isinstance(v, (int, np.integer)) or int(v) < 0:
            raise InputError(f"{what}[{side!r}] must be an integer >= 0, got {v!r}", param=what)
        out[side] = int(v)
    return out


def _axis_map(src: int, lo: int, hi: int, dst: int, tile: bool) -> np.ndarray:
    """Source index for every target index along one axis (fixed ends, tiled / stretched middle)."""
    mid_src, mid_dst = src - lo - hi, dst - lo - hi
    idx = np.empty(dst, dtype=np.int64)
    idx[:lo] = np.arange(lo)
    idx[dst - hi:] = src - hi + np.arange(hi)
    if mid_dst > 0:
        i = np.arange(mid_dst, dtype=np.int64)
        idx[lo:lo + mid_dst] = lo + (i % mid_src if tile else ((2 * i + 1) * mid_src) // (2 * mid_dst))
    return idx


def render_nine_slice(
    im: Image.Image,
    margins: dict[str, int],
    size: tuple[int, int],
    tile_edges: bool = True,
) -> Image.Image:
    """Stretch/tile a 9-slice UI image cleanly to `size=(w, h)` using exact integer pixel math.

    The four corners are copied pixel-exact; edges and center are tiled from their top/left origin
    (`tile_edges=True`, a trailing partial tile is cropped) or nearest-neighbor stretched
    (`tile_edges=False`). The output is a pure pixel gather of the source, so it never contains a new
    color or alpha value. `margins` is a `{"left","top","right","bottom"}` dict (an `(L, T, R, B)`
    tuple also works). Raises ValueError when the margins do not fit the image, when `size` is
    smaller than `(left + right, top + bottom)`, or when an axis must grow but has no center.
    """
    m = _norm_margins(margins)
    tw, th = _check_size(size, MAX_ATLAS_SIDE)
    src = np.asarray(im.convert("RGBA"))
    h, w = src.shape[:2]
    left, top, right, bottom = (m[s] for s in _SIDES)
    if left + right > w or top + bottom > h:
        raise InputError(f"margins {m} do not fit inside the {w}x{h} image", param="margins")
    if tw < left + right or th < top + bottom:
        raise InputError(
            f"target size {tw}x{th} is smaller than the 9-slice minimum {left + right}x{top + bottom}",
            param="margins",
        )
    if (tw > left + right and w == left + right) or (th > top + bottom and h == top + bottom):
        raise InputError(f"margins {m} leave no stretchable center in the {w}x{h} image", param="margins")
    xs = _axis_map(w, left, right, tw, tile_edges)
    ys = _axis_map(h, top, bottom, th, tile_edges)
    return Image.fromarray(np.ascontiguousarray(src[np.ix_(ys, xs)])).copy()


# --------------------------------------------------------------------------------------------------
# Godot 4 resources
# --------------------------------------------------------------------------------------------------

def _gd_str(text: str) -> str:
    return gd_str(text)


def _check_res_path(path, what: str, param: str | None = None) -> str:
    """A path for an `ext_resource` line: `res://...`, `uid://...` or relative to the resource file."""
    return check_ref(path, param=param or what)


def _res_prefix(prefix) -> str | None:
    """Validate a `godot_res_prefix`: None / "" / "relative" = paths relative to each resource (the
    default), else a `res://` folder (`res://` itself normalizes so `f"{p}/{file}"` stays valid)."""
    return normalize_prefix(prefix)


def _raw_prefix(prefix: str | None) -> str | None:
    """Undo :func:`_res_prefix`'s `res://` -> `res:/` normalization before handing a prefix back to
    :func:`mode8.godot_paths.godot_ref` (which normalizes again)."""
    return "res://" if prefix == "res:/" else prefix


def _gd_color(rgba) -> str:
    """`Color(r, g, b, a)` from 0..255 ints (alpha optional)."""
    vals = [int(v) for v in rgba]
    if len(vals) == 3:
        vals.append(255)
    if len(vals) != 4 or any(not 0 <= v <= 255 for v in vals):
        raise InputError(f"theme color must be 3 or 4 ints in 0..255, got {rgba!r}", param="colors")
    return "Color(" + ", ".join(f"{v / 255:.6g}" for v in vals) + ")"


def build_godot_stylebox(
    texture_res_path: str,
    margins: dict[str, int],
    content: dict[str, int] | None = None,
    tile_edges: bool = False,
    nearest: bool = True,
    draw_center: bool = True,
) -> str:
    """Return valid Godot 4 `.tres` text for a `StyleBoxTexture` resource.

    `texture_res_path` is the path of the 9-slice PNG as written into the file: relative to the
    `.tres` (``"ui_panel.png"``, the default Mode 8 writes) or a `res://` / `uid://` path. `margins`
    become `texture_margin_*`, `content` (default: the texture margins) becomes `content_margin_*`,
    and `axis_stretch_horizontal` / `axis_stretch_vertical` are 0 (STRETCH, the default: one quad per
    region, so no seams even under linear filtering) or 1 (TILE) when `tile_edges`. With `nearest`
    (default) the texture is wrapped in a `CanvasTexture` sub-resource whose `texture_filter` is
    Nearest, so the box renders crisp whatever the project's default canvas filter is.
    `draw_center=False` draws only the border (used for an overlay such as a focus ring).
    """
    _check_res_path(texture_res_path, "texture_res_path")
    m = _norm_margins(margins)
    c = _norm_margins(content, "content") if content is not None else dict(m)
    axis = 1 if tile_edges else 0
    lines = [
        f'[gd_resource type="StyleBoxTexture" load_steps={3 if nearest else 2} format=3]',
        "",
        ext_resource("Texture2D", texture_res_path, "1_texture"),
        "",
    ]
    if nearest:
        lines += [
            '[sub_resource type="CanvasTexture" id="CanvasTexture_nearest"]',
            'diffuse_texture = ExtResource("1_texture")',
            "texture_filter = 1",
            "",
        ]
    lines.append("[resource]")
    lines += [f"content_margin_{s} = {float(c[s])!r}" for s in _SIDES]
    lines.append('texture = SubResource("CanvasTexture_nearest")' if nearest else 'texture = ExtResource("1_texture")')
    lines += [f"texture_margin_{s} = {float(m[s])!r}" for s in _SIDES]
    lines += [f"axis_stretch_horizontal = {axis}", f"axis_stretch_vertical = {axis}"]
    if not draw_center:
        lines.append("draw_center = false")
    lines.append("")
    return "\n".join(lines)


def _theme_key(key) -> tuple[str, str]:
    parts = key.split("/") if isinstance(key, str) else []
    if len(parts) == 3 and parts[1] == "styles":
        parts = [parts[0], parts[2]]
    if len(parts) != 2 or not all(_THEME_ID_RE.fullmatch(p) for p in parts):
        raise InputError(f"theme item {key!r} must look like 'Button/normal' (control type / stylebox name)")
    return parts[0], parts[1]


def _theme_item(key, kind: str) -> tuple[str, str]:
    """`"Button/font_color"` (or `"Button/colors/font_color"`) -> ("Button", "font_color")."""
    parts = key.split("/") if isinstance(key, str) else []
    if len(parts) == 3 and parts[1] == kind:
        parts = [parts[0], parts[2]]
    if len(parts) != 2 or not all(_THEME_ID_RE.fullmatch(p) for p in parts):
        raise InputError(f"theme {kind} item {key!r} must look like 'Button/font_color' (control type / item name)",
                         param=kind)
    return parts[0], parts[1]


def build_godot_theme(
    name: str,
    styleboxes: dict[str, str],
    res_prefix: str | None = None,
    variations: dict[str, str] | None = None,
    font: str | None = None,
    font_size: int | None = None,
    colors: dict[str, tuple] | None = None,
    constants: dict[str, int] | None = None,
) -> str:
    """Return valid Godot 4 `.tres` text for a `Theme` resource wiring StyleBox `.tres` files and a font.

    `styleboxes` maps `"<ControlType>/<stylebox name>"` (e.g. `"Button/normal"`, `"Panel/panel"`,
    `"ProgressBar/fill"`) to a stylebox `.tres` path. With `res_prefix=None` (the default) a path is
    written as given, relative to the theme file (``"ui_panel_stylebox.tres"``); with a `res://`
    `res_prefix` a bare file name is joined to it. Full `res://` / `uid://` paths are always kept.
    `variations` (`{"SlotFrame": "PanelContainer"}`) declares theme type variations, so a custom type
    can carry its own styleboxes; pick it on a node with `theme_type_variation`. `font` (a `.fnt` /
    font resource path, same rules) becomes `default_font` and `font_size` `default_font_size` (use the
    bitmap font's own size so it draws 1:1). `colors` maps `"Button/font_color"` to an `(r, g, b[, a])`
    tuple of 0..255 ints and `constants` maps `"Button/outline_size"` to an int. `name` becomes the
    theme's `resource_name`.
    """
    if not isinstance(name, str) or not name.strip() or _CONTROL_RE.search(name):
        raise InputError("theme name must be a non-empty string without control characters")
    if not styleboxes:
        raise InputError("build_godot_theme needs at least one stylebox")
    prefix = _res_prefix(res_prefix)

    def resolve(target: str, what: str) -> str:
        if not isinstance(target, str) or not target:
            raise InputError(f"{what} must be a non-empty string")
        if prefix is not None and not target.startswith(("res://", "uid://")):
            target = f"{prefix}/{target.lstrip('/')}"
        return _check_res_path(target, what)

    ext: dict[tuple[str, str], str] = {}   # (type, path) -> ext_resource id
    items: list[tuple[str, str, str]] = []
    for key, target in styleboxes.items():
        ctype, item = _theme_key(key)
        path = resolve(target, f"stylebox path for {key!r}")
        if ("StyleBox", path) not in ext:
            ext[("StyleBox", path)] = f"{len(ext) + 1}_{ctype}_{item}"
        items.append((ctype, item, ext[("StyleBox", path)]))
    font_id = None
    if font is not None:
        fpath = resolve(font, "font path")
        font_id = f"{len(ext) + 1}_font"
        ext[("FontFile", fpath)] = font_id
    if font_size is not None and (isinstance(font_size, bool) or not isinstance(font_size, (int, np.integer))
                                  or not 1 <= int(font_size) <= 1024):
        raise InputError(f"font_size must be an integer in 1..1024, got {font_size!r}", param="font_size")
    var_lines = []
    for vtype, base in (variations or {}).items():
        if not (isinstance(vtype, str) and isinstance(base, str)
                and _THEME_ID_RE.fullmatch(vtype) and _THEME_ID_RE.fullmatch(base)):
            raise InputError(f"theme variation {vtype!r} -> {base!r} must be two control type names")
        var_lines.append(f'{vtype}/base_type = &"{base}"')
    color_lines = []
    for key, rgba in (colors or {}).items():
        ctype, item = _theme_item(key, "colors")
        color_lines.append(f"{ctype}/colors/{item} = {_gd_color(rgba)}")
    const_lines = []
    for key, value in (constants or {}).items():
        ctype, item = _theme_item(key, "constants")
        if isinstance(value, bool) or not isinstance(value, (int, np.integer)):
            raise InputError(f"theme constant {key!r} must be an int, got {value!r}", param="constants")
        const_lines.append(f"{ctype}/constants/{item} = {int(value)}")

    lines = [f'[gd_resource type="Theme" load_steps={len(ext) + 1} format=3]', ""]
    lines += [ext_resource(t, p, i) for (t, p), i in ext.items()]
    lines += ["", "[resource]", f'resource_name = "{_gd_str(name)}"']
    if font_id is not None:
        lines.append(f'default_font = ExtResource("{font_id}")')
    if font_size is not None:
        lines.append(f"default_font_size = {int(font_size)}")
    lines += var_lines
    lines += color_lines
    lines += const_lines
    lines += [f'{ctype}/styles/{item} = ExtResource("{rid}")' for ctype, item, rid in items]
    lines.append("")
    return "\n".join(lines)


def build_godot_focus_stylebox(color, width: int = 1, expand: int = 1) -> str:
    """Return Godot 4 `.tres` text for a focus ring: a `StyleBoxFlat` border with no fill and no
    anti-aliasing, `width` px thick, drawn `expand` px outside the control.

    Godot draws the focus stylebox over every button state, so a ring outside the frame marks the
    focused control without hiding its pressed / hover look (and replaces Godot's default blue box).
    """
    for label, v in (("width", width), ("expand", expand)):
        if isinstance(v, bool) or not isinstance(v, (int, np.integer)) or not 0 <= int(v) <= 16:
            raise InputError(f"focus ring {label} must be an integer in 0..16, got {v!r}", param=label)
    lines = ['[gd_resource type="StyleBoxFlat" format=3]', "", "[resource]", "draw_center = false"]
    lines += [f"border_width_{s} = {int(width)}" for s in _SIDES]
    lines.append(f"border_color = {_gd_color(color)}")
    lines += [f"expand_margin_{s} = {float(expand)!r}" for s in _SIDES]
    lines += ["anti_aliasing = false", ""]
    return "\n".join(lines)


def build_godot_health_bar_scene(theme_path: str, size: tuple[int, int], value: float = 100.0,
                                 node_name: str = "HealthBar") -> str:
    """Return Godot 4 `.tscn` text for a themed `ProgressBar` health bar with no percentage label.

    `show_percentage` is a node property, not a theme item, so a Theme alone cannot turn the "60%"
    text off; instance this scene instead. `theme_path` follows the `ext_resource` path rules
    (relative to the scene, or `res://`); `size` is the bar's minimum size.
    """
    _check_res_path(theme_path, "theme_path")
    w, h = _check_size(size)
    if not _THEME_ID_RE.fullmatch(node_name or ""):
        raise InputError(f"node name {node_name!r} must be an identifier", param="node_name")
    return "\n".join([
        '[gd_scene load_steps=2 format=3]',
        "",
        ext_resource("Theme", theme_path, "1_theme"),
        "",
        f'[node name="{node_name}" type="ProgressBar"]',
        f"custom_minimum_size = Vector2({w}, {h})",
        f"offset_right = {float(w)!r}",
        f"offset_bottom = {float(h)!r}",
        'theme = ExtResource("1_theme")',
        f"value = {float(value)!r}",
        "show_percentage = false",
        "",
    ])


# --------------------------------------------------------------------------------------------------
# Kit export
# --------------------------------------------------------------------------------------------------

def _norm_kinds(kinds) -> list[str]:
    if isinstance(kinds, str):
        kinds = list(UI_KINDS) if kinds.strip().lower() == "all" else [k for k in re.split(r"[,\s]+", kinds) if k]
    try:
        out = list(dict.fromkeys(kinds))
    except TypeError:
        raise InputError(f"kinds must be a UI kind or a list of UI kinds, got {kinds!r}", param="kinds") from None
    if not out:
        raise InputError(f"no UI kinds given; choose from {', '.join(UI_KINDS)}", param="kinds")
    return out


def _norm_formats(formats) -> list[str]:
    if isinstance(formats, str):
        formats = [f for f in re.split(r"[,\s]+", formats) if f]
    out = list(dict.fromkeys(formats)) if formats else list(UI_FORMATS)
    unknown = [f for f in out if f not in UI_FORMATS]
    if unknown:
        raise InputError(f"unknown UI format(s) {', '.join(map(str, unknown))}; choose from {', '.join(UI_FORMATS)}", param="formats")
    return out


def _check_name(name) -> str:
    return validate_output_name(name, "UI kit name")


def _write_text(path: str, text: str) -> str:
    return _fsio.write_text(path, text)  # atomic, "\n" newlines, never writes through a symlink


def _lint_summary(lints: dict[str, dict]) -> dict:
    failed = {k: [e["rule"] for e in rep["errors"]] for k, rep in lints.items() if not rep["pass"]}
    return {"pass": not failed, "failed": failed}


def _preview_size(kind: str, size: tuple[int, int], min_size: list[int]) -> tuple[int, int]:
    w, h = size
    grow = {
        "dialog_box": (w + w // 2, h + h // 4),
        "panel": (w + w // 2, h + h // 4),
        "button": (w + w // 2, h + 2),
        "slot_frame": (w + w // 3, h + h // 3),
        "health_bar": (w + w // 3, h),
    }.get(kind, (w + w // 2, h + h // 4))
    return max(grow[0], min_size[0]), max(grow[1], min_size[1])


def _sheet_items(name: str, pieces: dict[str, dict], images: dict[str, Image.Image]):
    """Contact-sheet items: every piece, then 9-slice previews stretched past their source size."""
    items = [(f"{name}_{key}", images[key]) for key in pieces]
    previews: list[tuple[str, Image.Image]] = []
    for key, meta in pieces.items():
        kind, state = meta["kind"], meta["state"]
        if state not in (None, "normal", "frame"):
            continue
        tw, th = _preview_size(kind, tuple(meta["size"]), meta["min_size"])
        try:
            big = render_nine_slice(images[key], meta["margins"], (tw, th), meta["tile_edges"])
            fill_key = piece_key(kind, "fill")
            if state == "frame" and fill_key in pieces:
                fmeta = pieces[fill_key]
                min_w = fmeta["min_size"][0]
                fw = min_w + int(round(0.65 * (tw - min_w)))   # the bar at ~65%, as a ProgressBar draws it
                fill = render_nine_slice(images[fill_key], fmeta["margins"], (fw, th), fmeta["tile_edges"])
                big.alpha_composite(fill, (0, 0))
        except ValueError:
            continue  # a hand-edited piece that cannot grow has no stretched preview
        previews.append((f"{name}_{kind}_{tw}x{th}", big))
    return items, previews


def _write_sheet(sheet_path: str, name: str, pieces: dict[str, dict], images: dict[str, Image.Image],
                 style: str | None = None) -> dict:
    from .sheet import render_contact_sheet

    items, previews = _sheet_items(name, pieces, images)
    side = max(max(im.size) for _, im in items + previews)
    scale = max(1, min(4, 288 // side))
    groups = [("pieces", [n for n, _ in items])]
    if previews:
        groups.append(("9-slice", [n for n, _ in previews]))
    header = f"UI kit: {name}" + (f" ({style})" if style else "")
    _, report = render_contact_sheet(items + previews, sheet_path, scale=scale, groups=groups, header=header)
    return {"path": sheet_path, "size": report["size"], "scale": report["scale"],
            "pieces": len(items), "previews": len(previews)}


def _export_source(
    piece: str, out_dir: str, name: str, formats: list[str], prefix: str | None,
    source: str, margins, palette_path: str | None, sheet_path: str | None,
) -> dict:
    """Re-export a hand-edited 9-slice PNG: validated margins -> PNG copy, manifest, StyleBoxTexture."""
    kind = next((k for k in sorted(UI_KINDS, key=len, reverse=True) if piece == k or piece.startswith(k + "_")), None)
    state = piece[len(kind) + 1:] if kind and piece != kind else None
    if kind is None or (state is not None and state not in KIND_STATES.get(kind, ())):
        keys = ", ".join(piece_key(k, s) for k, s in ui_pieces())
        raise InputError(f"unknown UI piece '{piece}' for a source re-export; choose a kind or one of {keys}", param="kinds")
    source = os.fspath(source)
    if not os.path.isfile(source):
        raise NotFoundError(f"source image not found: {source}", path=source, param="source")
    m = _norm_margins(margins)
    with Image.open(source) as src:
        im = src.convert("RGBA")
    w, h = im.size
    if m["left"] + m["right"] >= w or m["top"] + m["bottom"] >= h:
        raise InputError(
            f"margins {m} do not fit inside the {w}x{h} source image "
            "(left + right and top + bottom must leave at least one stretchable pixel)",
            param="margins",
        )
    meta = {
        "kind": kind,
        "style": None,
        "state": state,
        "size": [w, h],
        "margins": m,
        "content": dict(m),
        "min_size": [m["left"] + m["right"], m["top"] + m["bottom"]],
        "tile_edges": False,
    }
    stem = f"{name}_{piece}"
    os.makedirs(out_dir, exist_ok=True)
    lint = lint_image(im, palette=palette_path, file_label=f"{stem}.png")
    entry = dict(meta, image=f"{stem}.png")
    result: dict = {
        "name": name, "out_dir": out_dir, "style": None, "kinds": [kind], "formats": formats,
        "source": {"path": source, "copied": False}, "pieces": {}, "piece_meta": {piece: entry}, "files": [],
        "lint": _lint_summary({piece: lint}),
    }
    result["pass"] = result["lint"]["pass"]
    if "png" in formats or "godot" in formats:
        png = os.path.join(out_dir, f"{stem}.png")
        copied = not (os.path.exists(png) and os.path.samefile(png, source))
        if copied:
            _fsio.save_image(png, im, format="PNG")
        result["files"].append(png)
        result["pieces"][piece] = png
        result["source"]["copied"] = copied
    if "godot" in formats:
        tres = os.path.join(out_dir, f"{stem}_stylebox.tres")
        tex = godot_ref(os.path.join(out_dir, f"{stem}.png"), referrer=tres, prefix=_raw_prefix(prefix), root=out_dir)
        _write_text(tres, build_godot_stylebox(tex, m, meta["content"], meta["tile_edges"]))
        entry["stylebox"] = f"{stem}_stylebox.tres"
        result["files"].append(tres)
        result["godot"] = {"theme": None, "styleboxes": {piece: tres}, "texture_res_paths": {piece: tex}, "theme_items": {}}
    if "json" in formats:
        js = os.path.join(out_dir, f"{stem}_ui.json")
        manifest = {
            "format": UI_MANIFEST_FORMAT, "format_version": UI_MANIFEST_VERSION, "mode8_version": __version__,
            "name": name, "style": None,
            "palette": os.path.basename(palette_path) if isinstance(palette_path, str) else None,
            "source": os.path.basename(source), "pieces": {piece: entry},
        }
        _write_text(js, json.dumps(manifest, indent=2) + "\n")
        result["files"].append(js)
        result["json"] = js
    if sheet_path:
        result["sheet"] = _write_sheet(sheet_path, name, {piece: meta}, {piece: im})
        result["files"].append(sheet_path)
    return result


def _contrast(a: RGB, b: RGB) -> float:
    """WCAG 2 contrast ratio of two sRGB colors."""
    def lum(c: RGB) -> float:
        v = np.asarray(c, dtype=float) / 255.0
        v = np.where(v <= 0.04045, v / 12.92, ((v + 0.055) / 1.055) ** 2.4)
        return float(0.2126 * v[0] + 0.7152 * v[1] + 0.0722 * v[2])
    hi, lo = sorted((lum(a), lum(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def _kit_palette(palette, style: str, materials: dict | None) -> list[RGB]:
    """The colors a kit may use: the palette's, or with no palette the built-in palette plus the
    default ramps of an overridden recipe."""
    if palette is not None:
        return _palette_colors(palette)
    cols = dict.fromkeys(DEFAULT_PALETTE)
    for material in _materials(style, materials).values():
        cols.update(dict.fromkeys(_material_ramp(None, material)))
    return list(cols)


def _palette_extremes(palette, style: str, materials: dict | None) -> tuple[RGB, ...]:
    """The lightest and darkest non-black colors available to the kit (text fallbacks): the palette's,
    or with no palette those of the style's own default ramps (never another style's hues)."""
    if palette is None:
        cols = [c for m in _materials(style, materials).values() for c in _material_ramp(None, m) if c != BLACK]
    else:
        cols = [c for c in _palette_colors(palette) if c != BLACK]
    if not cols:
        return ()
    by_l = sorted(cols, key=lambda c: (_lum(c), c))
    return tuple(dict.fromkeys((by_l[-1], by_l[0])))


def _fill_color(im: Image.Image) -> RGB:
    """The color text sits on: the center pixel of a generated piece (its axis-uniform fill)."""
    r, g, b, _a = im.getpixel((im.width // 2, im.height // 2))
    return int(r), int(g), int(b)


def _theme_text_colors(ramp: dict[str, RGB], images: dict[str, Image.Image],
                       extremes: tuple[RGB, ...] = ()) -> dict[str, RGB]:
    """Readable font colors per control/state from the kit's own ramp (WCAG contrast against each fill).

    `extremes` are extra palette colors (the palette's lightest and darkest) for ramps too short to
    carry text. Text stays palette-locked: a ramp tone, one of `extremes`, or the black outline color.
    """
    cands = list(dict.fromkeys([ramp["highlight"], ramp["light"], ramp["ink"], *extremes, BLACK]))
    lights = list(dict.fromkeys([ramp["highlight"], *extremes]))

    def best(fill: RGB) -> RGB:
        # Light text on a darker fill is the game-UI convention: the ramp's highlight (else the
        # palette's lightest color) whenever it reaches 3:1, else whichever candidate contrasts most
        # (dark text on light pastel fills).
        for c in lights:
            if _contrast(c, fill) >= 3.0 and _lum(c) > _lum(fill):
                return c
        return max(cands, key=lambda c: (round(_contrast(c, fill), 3), c != BLACK, c))

    def muted(fill: RGB, strong: RGB) -> RGB:
        # visibly dimmer than enabled text but still legible (about 2.2:1), from the ramp
        pool = [ramp[r] for r in ("face", "light", "shadow", "highlight", "ink") if ramp[r] not in (BLACK, fill)]
        pool = [c for c in dict.fromkeys(pool) if c != strong] or [strong]
        return min(pool, key=lambda c: (abs(_contrast(c, fill) - 2.2), c))

    out: dict[str, RGB] = {}
    if "button_normal" in images:
        normal = best(_fill_color(images["button_normal"]))
        out["Button/font_color"] = normal
        out["Button/font_focus_color"] = normal
        for state, item in (("hover", "font_hover_color"), ("pressed", "font_pressed_color")):
            key = f"button_{state}"
            out[f"Button/{item}"] = best(_fill_color(images[key])) if key in images else normal
        out["Button/font_hover_pressed_color"] = out["Button/font_pressed_color"]
        if "button_disabled" in images:
            out["Button/font_disabled_color"] = muted(_fill_color(images["button_disabled"]), normal)
    panel_key = next((k for k in ("panel", "dialog_box", "slot_frame") if k in images), None)
    label = best(_fill_color(images[panel_key])) if panel_key else ramp["highlight"]
    out["Label/font_color"] = label
    if "health_bar_frame" in images:
        out["ProgressBar/font_color"] = best(_fill_color(images["health_bar_frame"]))
    return out


def _fnt_info(path: str) -> dict:
    """`size` / `lineHeight` of an AngelCode BMFont text file (empty dict when unreadable)."""
    try:
        with open(path, encoding="utf-8") as fh:
            head = fh.read(4096)
    except (OSError, UnicodeDecodeError):
        return {}
    out: dict = {}
    m = re.search(r"^info\b.*?\bsize=(-?\d+)", head, re.M)
    if m:
        out["size"] = abs(int(m.group(1)))
    m = re.search(r"^common\b.*?\blineHeight=(\d+)", head, re.M)
    if m:
        out["line_height"] = int(m.group(1))
    return out


def _kit_font(font, out_dir: str, name: str) -> dict | None:
    """Export the built-in font next to the kit (`font="builtin"`) or describe a user `.fnt` file."""
    if font is None or font is False:
        return None
    if font is True or font == "builtin":
        from .font import export_font

        rep = export_font(out_dir, name=f"{name}_font", color=(255, 255, 255), formats=("png", "fnt"))
        return {"builtin": True, "path": rep["fnt"], "files": list(rep["files"]), "size": rep["size"],
                "tinted": True}
    if not isinstance(font, (str, os.PathLike)):
        raise InputError(f"font must be 'builtin', None or the path of a .fnt font, got {font!r}", param="font")
    path = os.fspath(font)
    if not os.path.isfile(path):
        raise NotFoundError(f"font not found: {path}", path=path, param="font")
    info = _fnt_info(path)
    # A Mode 8 font exported in white is tinted by the theme; any other font keeps its baked colors.
    tinted = False
    meta_path = os.path.splitext(path)[0] + "_font.json"
    if os.path.isfile(meta_path):
        try:
            with open(meta_path, encoding="utf-8") as fh:
                meta = json.load(fh)
            tinted = str(meta.get("color", "")).lower() == "#ffffff" and not meta.get("outline") and not meta.get("shadow")
        except (OSError, ValueError, AttributeError):
            tinted = False
    return {"builtin": False, "path": path, "files": [], "size": info.get("size"), "tinted": tinted}


def generate_ui(
    kinds: list[str] | tuple[str, ...] | str,
    out_dir: str,
    palette: str | None = None,
    style: str = "bevel",
    name: str = "ui",
    formats: tuple[str, ...] | list[str] = ("png", "json", "godot"),
    godot_res_prefix: str | None = None,
    source: str | None = None,
    margins: dict[str, int] | tuple[int, int, int, int] | None = None,
    sheet: str | None = None,
    size: tuple[int, int] | None = None,
    font: str | bool | None = "builtin",
    materials: dict | None = None,
) -> dict:
    """Generate UI kit pieces, 9-slice metadata JSON, Godot StyleBoxTexture + Theme .tres files, and optional contact sheet.

    `kinds` is one kind, a list of kinds, a comma-separated string, or `"all"`. Every piece is
    written as `<name>_<kind>[_<state>].png` (`button` emits its four states, `health_bar` its
    `frame` and `fill`). `formats` picks the outputs:

      * `png`   -- the piece images,
      * `json`  -- `<name>_ui.json`, the kit manifest with per-piece size / margins / content / min_size
        (and, with `godot`, the theme file, the `res_prefix` (None = relative paths), the theme items
        and the font),
      * `godot` -- `<name>_<piece>_stylebox.tres` per piece (STRETCH, nearest-filtered, referencing the
        PNG next to it), `<name>_button_focus_stylebox.tres` (a 1 px accent focus ring outside the
        button, a `StyleBoxFlat`) when buttons are generated, `<name>_theme.tres` wiring them per :data:`THEME_ITEMS` /
        :data:`THEME_VARIATIONS` with the font, its 1:1 size and readable text colors, and
        `<name>_health_bar.tscn` (a themed `ProgressBar` with `show_percentage = false`) when the
        `health_bar` kind is generated.

    `godot_res_prefix` None (default) writes every path relative to the resource that holds it, so the
    folder can sit at any `res://` depth (BC13); a `res://` folder writes absolute `<prefix>/<file>`
    paths instead. `font` (only with `godot`): `"builtin"` (default) also exports the built-in pixel
    font in white as `<name>_font.png` + `<name>_font.fnt` and the theme tints it per control; a path
    to an existing `.fnt` wires that font instead (its baked colors are kept unless it is a white Mode 8
    font); None writes a theme without a font (Godot's default font).

    `materials` overrides the style's material recipe per slot (:data:`STYLE_MATERIALS`, e.g.
    `{"body": "stone"}`). `size` overrides the default size of every requested kind (most useful with
    a single kind). `sheet` also renders a labeled contact sheet of every piece plus stretched 9-slice previews.

    Re-export mode: with `source` (a hand-edited PNG) and `margins` (a dict or `(L, T, R, B)` tuple)
    nothing is synthesized. `kinds` must name the single piece it is (`"panel"`, `"button_hover"`,
    ...); the margins are validated against the image, and the PNG (copied unless it already is the
    output file), a one-piece `<name>_<piece>_ui.json` and its `StyleBoxTexture` are emitted under the
    same names the kit uses, so an existing theme keeps working. `palette` is then only linted.

    Returns a JSON-friendly report: `name`, `out_dir`, `style`, `kinds`, `formats`, `source` (``None``,
    or ``{"path", "copied"}`` for a re-export), `pieces` (``{piece: PNG path}`` of the written piece
    images; empty without `png` / `godot`), `piece_meta` (``{piece: meta + "image"/"stylebox"}``),
    `files` (everything written), `lint`, and `json` / `godot` / `sheet` sections for the requested
    outputs. Path strings in the `godot` section are exactly what the resources contain (relative in
    the default mode). Every key keeps one type across invocations. Output is byte-identical across runs.
    """
    palette_path, sheet_path = palette, sheet
    formats = _norm_formats(formats)
    name = _check_name(name)
    kinds = _norm_kinds(kinds)
    prefix = _res_prefix(godot_res_prefix) if "godot" in formats else None
    if isinstance(palette_path, (str, os.PathLike)):
        palette_path = resolve_palette(os.fspath(palette_path))
    elif palette_path is not None:
        palette_path = [[int(v) for v in row] for row in palette_colors(palette_path)]
    out_dir = os.fspath(out_dir)
    if sheet_path is not None:
        sheet_path = os.fspath(sheet_path)

    if source is not None or margins is not None:
        if source is None or margins is None:
            raise InputError("re-exporting hand-edited art needs both `source` (PNG path) and `margins`", param="margins" if source else "source")
        if len(kinds) != 1:
            raise InputError("a source re-export handles exactly one piece; pass a single kind such as 'panel'", param="kinds")
        return _export_source(kinds[0], out_dir, name, formats, prefix, source, margins, palette_path, sheet_path)

    if style not in UI_STYLES:
        raise InputError(f"unknown UI style '{style}'; choose from {', '.join(UI_STYLES)}", param="style")
    _materials(style, materials)
    if font is not None and font is not False and font is not True and font != "builtin":
        if not isinstance(font, (str, os.PathLike)) or not os.path.isfile(os.fspath(font)):
            raise NotFoundError(f"font not found: {font!r} (use 'builtin', None or a .fnt path)",
                                path=str(font), param="font")
    pieces: dict[str, dict] = {}
    images: dict[str, Image.Image] = {}
    for kind, state in ui_pieces(kinds):
        im, meta = generate_ui_image(kind, palette_path, size, style, state, materials)
        key = piece_key(kind, state)
        images[key] = im
        pieces[key] = meta

    os.makedirs(out_dir, exist_ok=True)
    lint_palette = palette_path if palette_path is not None else _kit_palette(None, style, materials)
    lints = {k: lint_image(images[k], size=tuple(m["size"]), palette=lint_palette, file_label=f"{name}_{k}.png")
             for k, m in pieces.items()}
    entries = {k: dict(m, image=f"{name}_{k}.png") for k, m in pieces.items()}
    result: dict = {
        "name": name, "out_dir": out_dir, "style": style, "kinds": kinds, "formats": formats,
        "source": None, "pieces": {}, "piece_meta": entries, "files": [], "lint": _lint_summary(lints),
    }
    result["pass"] = result["lint"]["pass"]

    if "png" in formats or "godot" in formats:
        for key, im in images.items():
            png = os.path.join(out_dir, f"{name}_{key}.png")
            _fsio.save_image(png, im, format="PNG")
            result["files"].append(png)
            result["pieces"][key] = png

    theme_items: dict[str, str] = {}
    font_manifest = None
    if "godot" in formats:
        theme_file = os.path.join(out_dir, f"{name}_theme.tres")

        def ref(target: str, referrer: str) -> str:
            return godot_ref(target, referrer=referrer, prefix=_raw_prefix(prefix), root=out_dir)

        styleboxes: dict[str, str] = {}
        textures: dict[str, str] = {}
        for key, meta in pieces.items():
            tres_name = f"{name}_{key}_stylebox.tres"
            tres = os.path.join(out_dir, tres_name)
            textures[key] = ref(os.path.join(out_dir, f"{name}_{key}.png"), tres)
            styleboxes[key] = _write_text(
                tres, build_godot_stylebox(textures[key], meta["margins"], meta["content"], meta["tile_edges"]))
            entries[key]["stylebox"] = tres_name
            result["files"].append(styleboxes[key])
            for item in THEME_ITEMS.get(key, ()):
                theme_items[item] = ref(tres, theme_file)
        if "button_normal" in pieces:
            # Keyboard / gamepad focus: a 1 px accent ring just outside the button, instead of Godot's
            # default blue box; it never hides the pressed / hover frame underneath.
            tres = os.path.join(out_dir, f"{name}_button_focus_stylebox.tres")
            styleboxes["button_focus"] = _write_text(tres, build_godot_focus_stylebox(ui_ramp(palette_path, style, materials)["accent"]))
            result["files"].append(styleboxes["button_focus"])
            theme_items["Button/focus"] = ref(tres, theme_file)

        kit_font = _kit_font(font, out_dir, name)
        font_ref = None
        colors: dict[str, RGB] = {}
        if kit_font is not None:
            result["files"].extend(kit_font["files"])
            font_ref = ref(kit_font["path"], theme_file)
            text = _theme_text_colors(ui_ramp(palette_path, style, materials), images,
                                      _palette_extremes(palette_path, style, materials))
            if kit_font["tinted"]:
                colors = text
            else:  # baked colors: draw them as-is, dim only the disabled state
                colors = {k: (255, 255, 255) for k in text}
                if "Button/font_disabled_color" in colors:
                    colors["Button/font_disabled_color"] = (255, 255, 255, 128)
            font_manifest = {"file": os.path.relpath(kit_font["path"], out_dir).replace(os.sep, "/"),
                             "res_path": font_ref, "size": kit_font["size"], "builtin": kit_font["builtin"],
                             "tinted": kit_font["tinted"]}
        used = {item.split("/")[0] for item in theme_items}
        variations = {v: base for v, base in THEME_VARIATIONS.items() if v in used}
        # paths in `theme_items` are already final (relative or res://), so no prefix is re-applied
        # The font's line height already holds its leading; Godot's Label / Button add 3 px more by default.
        constants = {"Label/line_spacing": 0, "Button/line_spacing": 0} if kit_font is not None else None
        theme = _write_text(theme_file, build_godot_theme(
            name, theme_items, None, variations, font=font_ref,
            font_size=kit_font["size"] if kit_font else None, colors=colors or None, constants=constants))
        result["files"].append(theme)
        theme_ref = f"{prefix}/{name}_theme.tres" if prefix is not None else f"{name}_theme.tres"
        scenes: dict[str, str] = {}
        if "health_bar_frame" in pieces:
            scene = os.path.join(out_dir, f"{name}_health_bar.tscn")
            scenes["health_bar"] = _write_text(scene, build_godot_health_bar_scene(
                ref(theme_file, scene), tuple(pieces["health_bar_frame"]["size"])))
            result["files"].append(scenes["health_bar"])
        result["godot"] = {
            "theme": theme,
            "theme_res_path": theme_ref,
            "styleboxes": styleboxes,
            "texture_res_paths": textures,
            "theme_items": theme_items,
            "variations": variations,
            "font": font_manifest,
            "scenes": scenes,
        }

    if "json" in formats:
        manifest: dict = {
            "format": UI_MANIFEST_FORMAT, "format_version": UI_MANIFEST_VERSION, "mode8_version": __version__,
            "name": name, "style": style,
            "palette": os.path.basename(palette_path) if isinstance(palette_path, str) else None,
            "pieces": entries,
        }
        if "godot" in formats:
            manifest["godot"] = {
                "theme": f"{name}_theme.tres",
                "res_prefix": prefix,
                "theme_items": theme_items,
                "variations": result["godot"]["variations"],
                "font": font_manifest,
                "scenes": {k: os.path.basename(v) for k, v in result["godot"]["scenes"].items()},
            }
        js = _write_text(os.path.join(out_dir, f"{name}_ui.json"), json.dumps(manifest, indent=2) + "\n")
        result["files"].append(js)
        result["json"] = js

    if sheet_path:
        result["sheet"] = _write_sheet(sheet_path, name, pieces, images, style)
        result["files"].append(sheet_path)
    return result


__all__ = [
    "BUTTON_STATES",
    "DEFAULT_PALETTE",
    "DEFAULT_SIZES",
    "HEALTH_BAR_STATES",
    "KIND_STATES",
    "MATERIAL_SLOTS",
    "RAMP_ROLES",
    "STYLE_MATERIALS",
    "THEME_ITEMS",
    "THEME_VARIATIONS",
    "UI_FORMATS",
    "UI_KINDS",
    "UI_MANIFEST_FORMAT",
    "UI_MANIFEST_VERSION",
    "UI_STYLES",
    "build_godot_focus_stylebox",
    "build_godot_health_bar_scene",
    "build_godot_stylebox",
    "build_godot_theme",
    "generate_ui",
    "generate_ui_image",
    "piece_key",
    "render_nine_slice",
    "ui_pieces",
    "ui_ramp",
]
