"""mode8.ui: Deterministic 9-slice pixel-art UI kit + Godot 4 StyleBoxTexture / Theme export.

Diffusion models are poor at UI chrome: frames must be pixel-exact, stretchable and identical on
every run. This module synthesizes the classic kit instead -- dialog boxes, window panels, four-state
buttons, recessed inventory slots and health bars -- as palette-locked, binary-alpha 9-slice pieces in
four styles (`bevel`, `flat`, `rounded`, `scifi`).

How a piece is built:

  * A tonal ramp (ink / shadow / face / light / highlight) plus accent and bar colors is extracted
    from ANY palette with OKLab lightness and chroma (:func:`ui_ramp`); two-color palettes degrade
    gracefully and rich palettes pick a hue-coherent ramp with a contrasting accent.
  * The art is painted in "role space" (one small integer per pixel) by eroding a corner-cut mask
    ring by ring, so the geometry never depends on the palette. Every decoration is anchored to a
    corner; edges and the center are axis-uniform.
  * The 9-slice margins are MEASURED from that role-space art, so a piece is provably stretch-safe:
    tiling and nearest-neighbor stretching give the same pixels, and generating a piece at a larger
    size equals 9-slicing the default one (:func:`render_nine_slice`).

Palette contract: every opaque pixel is a palette color or the `#000000` outline, alpha is 0 or 255
only, and each piece passes `mode8.lint.lint_image(im, palette=...)`.

`generate_ui` writes the PNGs, a 9-slice manifest JSON, one Godot 4 `StyleBoxTexture` `.tres` per
piece and a `Theme` `.tres` wiring them to `Button`, `Panel` / `PanelContainer`, `PopupPanel` /
`AcceptDialog`, `ProgressBar` and the `DialogBox` / `SlotFrame` type variations. Hand-edited art is
re-exported with `source=` + `margins=`.

Godot note: import the PNGs with nearest filtering (project setting
`rendering/textures/canvas_textures/default_texture_filter = Nearest`) to keep the pixels crisp.
"""
from __future__ import annotations

import functools
import json
import os
import re

import numpy as np
from PIL import Image

from .errors import InputError, validate_output_name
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
UI_MANIFEST_VERSION = 1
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

# Built-in colors used when no palette is given: a cobalt ramp, white and a gold accent ramp.
DEFAULT_PALETTE: tuple[RGB, ...] = (
    (16, 24, 52), (28, 44, 108), (56, 88, 176), (100, 136, 208), (156, 184, 232), (252, 252, 252),
    (168, 36, 0), (244, 132, 28), (248, 200, 32), (252, 244, 184),
)

RAMP_ROLES = (
    "outline", "ink", "shadow", "face", "light", "highlight",
    "accent", "accent_dark", "bar", "bar_highlight", "bar_dark",
)

# Role ids of the role-space art (0 is transparent); order matches RAMP_ROLES.
_CLEAR, _OUT, _INK, _SHADOW, _FACE, _LIGHT, _HI, _ACCENT, _ACCENT_DK, _BAR, _BAR_HI, _BAR_DK = range(12)

# Extra content padding (x, y) inside the structural border, per kind.
_CONTENT_PAD: dict[str, tuple[int, int]] = {
    "dialog_box": (4, 3),
    "panel": (2, 2),
    "button": (3, 1),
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

def _palette_colors(palette) -> list[RGB]:
    """Unique colors of a palette path / bundled name, an (N, 3) array, a color list or None."""
    if palette is None:
        return list(DEFAULT_PALETTE)
    return [tuple(int(v) for v in row) for row in palette_colors(palette)]


def _hue_dist(a: float, b: float) -> float:
    d = abs(a - b) % 360.0
    return min(d, 360.0 - d)


def ui_ramp(palette=None) -> dict[str, RGB]:
    """Extract the UI color roles from a palette (path, bundled name, color list or None = built-in).

    Returns `{role: (r, g, b)}` for :data:`RAMP_ROLES`. `ink` < `shadow` < `face` < `light` <
    `highlight` is a dark -> light ramp taken from the most useful hue-coherent ramp of the palette
    (extended by the palette's darkest / lightest color), `accent` is a bright chromatic color of a
    different hue when one exists, and `bar*` shade the health-bar fill. Roles collapse onto each
    other on tiny palettes, but `accent` always differs from `face` and `bar` from `ink` whenever
    the palette has two colors. `outline` is always `#000000`.
    """
    cols = [c for c in _palette_colors(palette) if c != BLACK]
    if not cols:
        raise InputError("palette has no non-black colors to draw UI with")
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

    roles = (BLACK, ink, shadow, face, light, hi, accent, accent_dark, bar, bar_hi, bar_dark)
    return dict(zip(RAMP_ROLES, roles))


def _role_lut(palette) -> np.ndarray:
    ramp = ui_ramp(palette)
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
            raise InputError("UI piece is too small for its frame")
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


def _draw_window(style: str, w: int, h: int, ornate: bool) -> _Painter:
    """`panel` (ornate=False) and `dialog_box` (ornate=True): a raised frame around a dark field."""
    if style == "bevel":
        p = _Painter(w, h)
        p.ring(_OUT)
        p.ring(_HI, _SHADOW, _FACE)
        p.ring(_FACE)
        if ornate:
            p.ring(_FACE)
            p.mark()
            p.cut((3, 3, 3, 3), _FACE)         # corner gussets
            p.ring(_INK, _LIGHT, _FACE)
            p.fill(_SHADOW)
            p.dots(2, 2, _ACCENT)              # 2x2 rivet, shaded bottom-right
            p.dots(3, 2, _ACCENT)
            p.dots(2, 3, _ACCENT)
            p.dots(3, 3, _ACCENT_DK)
            p.dots(5, 5, _ACCENT)              # gem set in each gusset
        else:
            p.mark()
            p.ring(_INK, _LIGHT, _FACE)
            p.fill(_SHADOW)
            p.dots(2, 2, _ACCENT)              # corner rivets
    elif style == "flat":
        p = _Painter(w, h)
        p.ring(_INK)
        p.ring(_SHADOW)
        line = p.ring(_FACE)
        p.mark()
        p.fill(_SHADOW)
        if ornate:
            p.a[line & p.zone(7)] = _ACCENT    # accent corner brackets (4px legs)
            p.dots(4, 4, _ACCENT)
        else:
            p.a[line & p.zone(3)] = _ACCENT    # accent corner pixels
    elif style == "rounded":
        p = _Painter(w, h, (2, 2, 2, 2))
        p.ring(_OUT)
        p.ring(_HI, _SHADOW, _FACE)
        p.ring(_FACE)
        if ornate:
            p.ring(_ACCENT_DK)                 # inlaid pinstripe
            p.ring(_FACE)
        p.ring(_INK)
        p.mark()
        p.cut((1, 1, 1, 1), _INK)              # round the inner field too
        p.fill(_SHADOW)
        if ornate:
            x0 = p.inset[0]
            p.dots(x0 + 1, x0 + 1, _ACCENT)    # corner studs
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
        if ornate:
            p.dots(3, 3, _ACCENT, _ANTI)       # gusset studs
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
            p.ring(_INK, _LIGHT, _FACE)
            p.mark()
            p.fill(_FACE)
        elif disabled:
            p.ring(_FACE)
            p.mark()
            p.fill(_SHADOW)
        else:
            p.ring(_HI, _SHADOW, _LIGHT if hover else _FACE)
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
            trim = p.ring(_INK, _FACE, _SHADOW)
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
        p.ring(_INK, _LIGHT, _SHADOW)
        p.mark()
        p.fill(_SHADOW)
        p.dots(1, 1, _HI)                      # bezel corner studs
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
        p.ring(_INK, _LIGHT, _SHADOW)
        p.mark()
        p.fill(_SHADOW)
    else:  # scifi
        p = _Painter(w, h, (3, 0, 0, 3))
        p.ring(_OUT)
        trim = p.ring(_FACE)
        p.a[trim & p.zone(4, _ANTI)] = _ACCENT
        p.ring(_INK, _LIGHT, _SHADOW)
        p.mark()
        p.fill(_SHADOW)
    return p


def _draw_health(style: str, state: str, w: int, h: int) -> _Painter:
    """Health bar: `frame` is the bezel + dark trough, `fill` the bright bar sitting in the trough
    (same canvas size, transparent where the bezel is, so both share one rect)."""
    if style == "bevel":
        p = _Painter(w, h)
        p.ring(_OUT)
        p.ring(_LIGHT, _SHADOW, _FACE)
    elif style == "flat":
        p = _Painter(w, h)
        p.ring(_INK)
        p.ring(_FACE)
    elif style == "rounded":
        p = _Painter(w, h, (1, 1, 1, 1))
        p.ring(_OUT)
        p.ring(_LIGHT, _SHADOW, _FACE)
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
            raise InputError(f"UI kind '{kind}' has no states (got state={state!r})")
        return None
    if state is None:
        return states[0]
    if state not in states:
        raise InputError(f"unknown {kind} state '{state}'; choose from {', '.join(states)}")
    return state


def _check_kind_style(kind: str, style: str) -> None:
    if kind not in UI_KINDS:
        raise InputError(f"unknown UI kind '{kind}'; choose from {', '.join(UI_KINDS)}")
    if style not in UI_STYLES:
        raise InputError(f"unknown UI style '{style}'; choose from {', '.join(UI_STYLES)}")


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
            raise InputError(f"unknown UI kind '{kind}'; choose from {', '.join(UI_KINDS)}")
        out.extend((kind, st) for st in KIND_STATES.get(kind, (None,)))
    return out


def generate_ui_image(
    kind: str,
    palette_path: str | None = None,
    size: tuple[int, int] | None = None,
    style: str = "bevel",
    state: str | None = None,
) -> tuple[Image.Image, dict]:
    """Generate a deterministic, palette-locked, binary-alpha pixel-art 9-slice UI piece.

    `kind` is one of :data:`UI_KINDS`, `style` one of :data:`UI_STYLES`. `state` selects the piece of
    a multi-piece kind: a :data:`BUTTON_STATES` entry for `button` (default `normal`), `frame` /
    `fill` for `health_bar` (default `frame`); it must stay None for the other kinds. `palette_path`
    is a palette file or bundled palette name (None = :data:`DEFAULT_PALETTE`). `size` defaults to
    :data:`DEFAULT_SIZES`; it must leave at least one stretchable pixel between the margins.

    Returns `(im, meta)` where::

        meta = {
          "kind": kind, "style": style, "state": state, "size": [w, h],
          "margins": {"left": L, "top": T, "right": R, "bottom": B},   # 9-slice texture margins
          "content": {"left": cL, "top": cT, "right": cR, "bottom": cB},  # padding for the content
          "min_size": [L + R, T + B],                                  # smallest 9-slice target
          "tile_edges": True,
        }

    Edges and center are axis-uniform, so tiling and stretching render identically; `tile_edges` is
    True because tiling never resamples a texel. The `health_bar` `fill` shares the frame's canvas
    (transparent where the bezel is), so drawing both in the same rect seats the bar in the trough.
    """
    _check_kind_style(kind, style)
    state = _resolve_state(kind, state)
    w, h = _check_size(size) if size is not None else DEFAULT_SIZES[kind]
    margins, content = _geometry(kind, style, state)
    left, top, right, bottom = margins
    if w < left + right + 1 or h < top + bottom + 1:
        raise InputError(
            f"size {w}x{h} is too small for {style} {piece_key(kind, state)}: "
            f"minimum is {left + right + 1}x{top + bottom + 1}"
        )
    roles = _draw(kind, style, state, w, h).a
    im = Image.fromarray(_role_lut(palette_path)[roles]).copy()  # copy: an editable image, not a view
    meta = {
        "kind": kind,
        "style": style,
        "state": state,
        "size": [w, h],
        "margins": _sides(margins),
        "content": _sides(content),
        "min_size": [left + right, top + bottom],
        "tile_edges": True,
    }
    return im, meta


def _norm_margins(margins, what: str = "margins") -> dict[str, int]:
    """Validate a `{"left","top","right","bottom"}` dict or `(L, T, R, B)` sequence of ints >= 0."""
    if isinstance(margins, dict):
        missing = [s for s in _SIDES if s not in margins]
        extra = [k for k in margins if k not in _SIDES]
        if missing or extra:
            raise InputError(f"{what} must have exactly the keys {', '.join(_SIDES)}; got {sorted(map(str, margins))}")
        values = [margins[s] for s in _SIDES]
    elif isinstance(margins, (list, tuple)) and len(margins) == 4:
        values = list(margins)
    else:
        raise InputError(f"{what} must be a dict with {', '.join(_SIDES)} or a (left, top, right, bottom) tuple")
    out: dict[str, int] = {}
    for side, v in zip(_SIDES, values):
        if isinstance(v, bool) or not isinstance(v, (int, np.integer)) or int(v) < 0:
            raise InputError(f"{what}[{side!r}] must be an integer >= 0, got {v!r}")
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
        raise InputError(f"margins {m} do not fit inside the {w}x{h} image")
    if tw < left + right or th < top + bottom:
        raise InputError(
            f"target size {tw}x{th} is smaller than the 9-slice minimum {left + right}x{top + bottom}"
        )
    if (tw > left + right and w == left + right) or (th > top + bottom and h == top + bottom):
        raise InputError(f"margins {m} leave no stretchable center in the {w}x{h} image")
    xs = _axis_map(w, left, right, tw, tile_edges)
    ys = _axis_map(h, top, bottom, th, tile_edges)
    return Image.fromarray(np.ascontiguousarray(src[np.ix_(ys, xs)])).copy()


# --------------------------------------------------------------------------------------------------
# Godot 4 resources
# --------------------------------------------------------------------------------------------------

def _gd_str(text: str) -> str:
    return text.replace("\\", "\\\\").replace('"', '\\"')


def _check_res_path(path, what: str) -> str:
    if not isinstance(path, str) or not path.startswith("res://") or len(path) <= len("res://"):
        raise InputError(f"{what} must be a res:// path, got {path!r}")
    if _CONTROL_RE.search(path) or '"' in path or "\\" in path:
        raise InputError(f"{what} must not contain quotes, backslashes or control characters")
    return path


def _res_prefix(prefix) -> str:
    """Validate a `res://` folder prefix; `res://` itself normalizes so `f"{p}/{file}"` stays valid."""
    if not isinstance(prefix, str) or not prefix.startswith("res://"):
        raise InputError(f"godot res prefix must be a string starting with 'res://', got {prefix!r}")
    if _CONTROL_RE.search(prefix) or '"' in prefix or "'" in prefix or "\\" in prefix:
        raise InputError("godot res prefix must not contain quotes, backslashes or control characters")
    out = prefix.rstrip("/")
    return "res:/" if out == "res:" else out


def build_godot_stylebox(
    texture_res_path: str,
    margins: dict[str, int],
    content: dict[str, int] | None = None,
    tile_edges: bool = True,
) -> str:
    """Return valid Godot 4 `.tres` text for a `StyleBoxTexture` resource.

    `texture_res_path` is the `res://` path of the 9-slice PNG. `margins` become `texture_margin_*`,
    `content` (default: the texture margins) becomes `content_margin_*`, and
    `axis_stretch_horizontal` / `axis_stretch_vertical` are 1 (TILE) when `tile_edges` else
    0 (STRETCH).
    """
    _check_res_path(texture_res_path, "texture_res_path")
    m = _norm_margins(margins)
    c = _norm_margins(content, "content") if content is not None else dict(m)
    axis = 1 if tile_edges else 0
    lines = [
        '[gd_resource type="StyleBoxTexture" load_steps=2 format=3]',
        "",
        f'[ext_resource type="Texture2D" path="{_gd_str(texture_res_path)}" id="1_texture"]',
        "",
        "[resource]",
    ]
    lines += [f"content_margin_{s} = {float(c[s])!r}" for s in _SIDES]
    lines.append('texture = ExtResource("1_texture")')
    lines += [f"texture_margin_{s} = {float(m[s])!r}" for s in _SIDES]
    lines += [f"axis_stretch_horizontal = {axis}", f"axis_stretch_vertical = {axis}", ""]
    return "\n".join(lines)


def _theme_key(key) -> tuple[str, str]:
    parts = key.split("/") if isinstance(key, str) else []
    if len(parts) == 3 and parts[1] == "styles":
        parts = [parts[0], parts[2]]
    if len(parts) != 2 or not all(_THEME_ID_RE.fullmatch(p) for p in parts):
        raise InputError(f"theme item {key!r} must look like 'Button/normal' (control type / stylebox name)")
    return parts[0], parts[1]


def build_godot_theme(
    name: str,
    styleboxes: dict[str, str],
    res_prefix: str = "res://assets",
    variations: dict[str, str] | None = None,
) -> str:
    """Return valid Godot 4 `.tres` text for a `Theme` resource wiring StyleBox `.tres` files.

    `styleboxes` maps `"<ControlType>/<stylebox name>"` (e.g. `"Button/normal"`, `"Panel/panel"`,
    `"ProgressBar/fill"`) to a stylebox `.tres` file name under `res_prefix` (or a full `res://`
    path). `variations` (`{"SlotFrame": "PanelContainer"}`) declares theme type variations, so a
    custom type can carry its own styleboxes; pick it on a node with `theme_type_variation`.
    `name` becomes the theme's `resource_name`.
    """
    if not isinstance(name, str) or not name.strip() or _CONTROL_RE.search(name):
        raise InputError("theme name must be a non-empty string without control characters")
    if not styleboxes:
        raise InputError("build_godot_theme needs at least one stylebox")
    prefix = _res_prefix(res_prefix)
    ext: dict[str, str] = {}   # res path -> ext_resource id
    items: list[tuple[str, str, str]] = []
    for key, target in styleboxes.items():
        ctype, item = _theme_key(key)
        if not isinstance(target, str) or not target:
            raise InputError(f"stylebox path for {key!r} must be a non-empty string")
        path = target if target.startswith("res://") else f"{prefix}/{target.lstrip('/')}"
        _check_res_path(path, f"stylebox path for {key!r}")
        if path not in ext:
            ext[path] = f"{len(ext) + 1}_{ctype}_{item}"
        items.append((ctype, item, ext[path]))
    var_lines = []
    for vtype, base in (variations or {}).items():
        if not (isinstance(vtype, str) and isinstance(base, str)
                and _THEME_ID_RE.fullmatch(vtype) and _THEME_ID_RE.fullmatch(base)):
            raise InputError(f"theme variation {vtype!r} -> {base!r} must be two control type names")
        var_lines.append(f'{vtype}/base_type = &"{base}"')

    lines = [f'[gd_resource type="Theme" load_steps={len(ext) + 1} format=3]', ""]
    lines += [f'[ext_resource type="StyleBox" path="{_gd_str(p)}" id="{i}"]' for p, i in ext.items()]
    lines += ["", "[resource]", f'resource_name = "{_gd_str(name)}"']
    lines += var_lines
    lines += [f'{ctype}/styles/{item} = ExtResource("{rid}")' for ctype, item, rid in items]
    lines.append("")
    return "\n".join(lines)


# --------------------------------------------------------------------------------------------------
# Kit export
# --------------------------------------------------------------------------------------------------

def _norm_kinds(kinds) -> list[str]:
    if isinstance(kinds, str):
        kinds = list(UI_KINDS) if kinds.strip().lower() == "all" else [k for k in re.split(r"[,\s]+", kinds) if k]
    try:
        out = list(dict.fromkeys(kinds))
    except TypeError:
        raise InputError(f"kinds must be a UI kind or a list of UI kinds, got {kinds!r}") from None
    if not out:
        raise InputError(f"no UI kinds given; choose from {', '.join(UI_KINDS)}")
    return out


def _norm_formats(formats) -> list[str]:
    if isinstance(formats, str):
        formats = [f for f in re.split(r"[,\s]+", formats) if f]
    out = list(dict.fromkeys(formats)) if formats else list(UI_FORMATS)
    unknown = [f for f in out if f not in UI_FORMATS]
    if unknown:
        raise InputError(f"unknown UI format(s) {', '.join(map(str, unknown))}; choose from {', '.join(UI_FORMATS)}")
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
        raise InputError(f"unknown UI piece '{piece}' for a source re-export; choose a kind or one of {keys}")
    source = os.fspath(source)
    if not os.path.isfile(source):
        raise InputError(f"source image not found: {source}")
    m = _norm_margins(margins)
    with Image.open(source) as src:
        im = src.convert("RGBA")
    w, h = im.size
    if m["left"] + m["right"] >= w or m["top"] + m["bottom"] >= h:
        raise InputError(
            f"margins {m} do not fit inside the {w}x{h} source image "
            "(left + right and top + bottom must leave at least one stretchable pixel)"
        )
    meta = {
        "kind": kind,
        "style": None,
        "state": state,
        "size": [w, h],
        "margins": m,
        "content": dict(m),
        "min_size": [m["left"] + m["right"], m["top"] + m["bottom"]],
        "tile_edges": True,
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
        tex = f"{prefix}/{stem}.png"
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


def generate_ui(
    kinds: list[str] | tuple[str, ...] | str,
    out_dir: str,
    palette: str | None = None,
    style: str = "bevel",
    name: str = "ui",
    formats: tuple[str, ...] | list[str] = ("png", "json", "godot"),
    godot_res_prefix: str = "res://assets",
    source: str | None = None,
    margins: dict[str, int] | tuple[int, int, int, int] | None = None,
    sheet: str | None = None,
    size: tuple[int, int] | None = None,
) -> dict:
    """Generate UI kit pieces, 9-slice metadata JSON, Godot StyleBoxTexture + Theme .tres files, and optional contact sheet.

    `kinds` is one kind, a list of kinds, a comma-separated string, or `"all"`. Every piece is
    written as `<name>_<kind>[_<state>].png` (`button` emits its four states, `health_bar` its
    `frame` and `fill`). `formats` picks the outputs:

      * `png`   -- the piece images,
      * `json`  -- `<name>_ui.json`, the kit manifest with per-piece size / margins / content / min_size
        (and, with `godot`, the theme file, the normalized `res_prefix` and the theme items),
      * `godot` -- `<name>_<piece>_stylebox.tres` per piece (plus the PNG it references at
        `<godot_res_prefix>/<name>_<piece>.png`) and `<name>_theme.tres` wiring them per
        :data:`THEME_ITEMS` / :data:`THEME_VARIATIONS`.

    `size` overrides the default size of every requested kind (most useful with a single kind).
    `sheet` also renders a labeled contact sheet of every piece plus stretched 9-slice previews.

    Re-export mode: with `source` (a hand-edited PNG) and `margins` (a dict or `(L, T, R, B)` tuple)
    nothing is synthesized. `kinds` must name the single piece it is (`"panel"`, `"button_hover"`,
    ...); the margins are validated against the image, and the PNG (copied unless it already is the
    output file), a one-piece `<name>_<piece>_ui.json` and its `StyleBoxTexture` are emitted under the
    same names the kit uses, so an existing theme keeps working. `palette` is then only linted.

    Returns a JSON-friendly report: `name`, `out_dir`, `style`, `kinds`, `formats`, `source` (``None``,
    or ``{"path", "copied"}`` for a re-export), `pieces` (``{piece: PNG path}`` of the written piece
    images; empty without `png` / `godot`), `piece_meta` (``{piece: meta + "image"/"stylebox"}``),
    `files` (everything written), `lint`, and `json` / `godot` / `sheet` sections for the requested
    outputs. Every key keeps one type across invocations. Output is byte-identical across runs.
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
            raise InputError("re-exporting hand-edited art needs both `source` (PNG path) and `margins`")
        if len(kinds) != 1:
            raise InputError("a source re-export handles exactly one piece; pass a single kind such as 'panel'")
        return _export_source(kinds[0], out_dir, name, formats, prefix, source, margins, palette_path, sheet_path)

    if style not in UI_STYLES:
        raise InputError(f"unknown UI style '{style}'; choose from {', '.join(UI_STYLES)}")
    pieces: dict[str, dict] = {}
    images: dict[str, Image.Image] = {}
    for kind, state in ui_pieces(kinds):
        im, meta = generate_ui_image(kind, palette_path, size, style, state)
        key = piece_key(kind, state)
        images[key] = im
        pieces[key] = meta

    os.makedirs(out_dir, exist_ok=True)
    lint_palette = palette_path if palette_path is not None else DEFAULT_PALETTE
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
    if "godot" in formats:
        styleboxes: dict[str, str] = {}
        textures: dict[str, str] = {}
        for key, meta in pieces.items():
            tres_name = f"{name}_{key}_stylebox.tres"
            textures[key] = f"{prefix}/{name}_{key}.png"
            styleboxes[key] = _write_text(
                os.path.join(out_dir, tres_name),
                build_godot_stylebox(textures[key], meta["margins"], meta["content"], meta["tile_edges"]),
            )
            entries[key]["stylebox"] = tres_name
            result["files"].append(styleboxes[key])
            for item in THEME_ITEMS.get(key, ()):
                theme_items[item] = tres_name
        used = {item.split("/")[0] for item in theme_items}
        variations = {v: base for v, base in THEME_VARIATIONS.items() if v in used}
        theme = _write_text(
            os.path.join(out_dir, f"{name}_theme.tres"),
            build_godot_theme(name, theme_items, godot_res_prefix, variations),
        )
        result["files"].append(theme)
        result["godot"] = {
            "theme": theme,
            "theme_res_path": f"{prefix}/{name}_theme.tres",
            "styleboxes": styleboxes,
            "texture_res_paths": textures,
            "theme_items": theme_items,
            "variations": variations,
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
    "RAMP_ROLES",
    "THEME_ITEMS",
    "THEME_VARIATIONS",
    "UI_FORMATS",
    "UI_KINDS",
    "UI_MANIFEST_FORMAT",
    "UI_MANIFEST_VERSION",
    "UI_STYLES",
    "build_godot_stylebox",
    "build_godot_theme",
    "generate_ui",
    "generate_ui_image",
    "piece_key",
    "render_nine_slice",
    "ui_pieces",
    "ui_ramp",
]
