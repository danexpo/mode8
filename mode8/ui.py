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

Outline policy (D5, round 2): the outer contour of the bevel, rounded and scifi pieces is the palette's
darkest color, the same rule as props and generated art (:func:`ui_outline_color`), so a HUD sits in a
scene with one outline; `outline_black=True` draws it `#000000` (the Mode 8 1.0 look). The flat style's
contour is its own frame ink in either case.

Palette contract: every opaque pixel of a piece is a palette color (or the `#000000` outline when asked
for, or when the palette has no dark color), alpha is 0 or 255 only, and each piece passes
`mode8.lint.lint_image(im, palette=...)`. The kit's font atlas is the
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

UI_KINDS = ("dialog_box", "panel", "button", "slot_frame", "health_bar", "checkbox", "slider", "tab", "tooltip",
            "cursor")
UI_STYLES = ("bevel", "flat", "rounded", "scifi", "pc98")
BUTTON_STATES = ("normal", "hover", "pressed", "disabled")
HEALTH_BAR_STATES = ("frame", "fill")
CHECKBOX_STATES = ("unchecked", "checked", "unchecked_hover", "checked_hover", "unchecked_disabled", "checked_disabled",
                   "radio_unchecked", "radio_checked", "radio_unchecked_disabled", "radio_checked_disabled")
SLIDER_STATES = ("track", "fill", "fill_hover", "grabber", "grabber_hover", "grabber_disabled")
TAB_STATES = ("selected", "unselected", "hover", "disabled")
# `<name>_ui.json` manifest identity: `format_version` versions this file format, `mode8_version` the app.
UI_MANIFEST_FORMAT = "mode8-ui-kit"
UI_MANIFEST_VERSION = 3  # 3: checkbox / slider / tab / tooltip / cursor, text colors, studs, preview
UI_FORMATS = ("png", "json", "godot")
TEXT_CONTRAST = 4.5      # WCAG AA: every label colour the kit picks reaches this against its surface

# States emitted per kind (kinds that are not listed emit a single state-less piece).
KIND_STATES: dict[str, tuple[str, ...]] = {
    "button": BUTTON_STATES, "health_bar": HEALTH_BAR_STATES, "checkbox": CHECKBOX_STATES,
    "slider": SLIDER_STATES, "tab": TAB_STATES,
}
# Pieces that are icons (drawn as-is, never 9-sliced): (kind, state or None).
ICON_PIECES = frozenset([("checkbox", st) for st in CHECKBOX_STATES]
                        + [("slider", st) for st in ("grabber", "grabber_hover", "grabber_disabled")]
                        + [("cursor", None)])

DEFAULT_SIZES: dict[str, tuple[int, int]] = {
    "dialog_box": (48, 32),
    "panel": (32, 32),
    "button": (32, 16),
    "slot_frame": (24, 24),
    "health_bar": (48, 10),
    "checkbox": (9, 9),
    "slider": (32, 5),
    "tab": (32, 15),
    "tooltip": (32, 15),
    "cursor": (11, 16),
}
# per-state size overrides (the slider's grabber is an icon, not a 32x5 track)
STATE_SIZES: dict[tuple[str, str], tuple[int, int]] = {
    ("slider", "grabber"): (7, 11), ("slider", "grabber_hover"): (7, 11), ("slider", "grabber_disabled"): (7, 11),
}
CURSOR_HOTSPOT = (0, 0)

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
    "pc98": {"body": "sky", "accent": "gold", "bar": "blood"},         # 1990s PC-98 double-line visual novel frame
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
    "field", "button_face",
)

# Role ids of the role-space art (0 is transparent); order matches RAMP_ROLES. `field` is the surface text
# sits on inside windows, slots, tabs and tooltips; `button_face` the face a button label sits on. Both are
# solved per palette so the kit's text colour reaches TEXT_CONTRAST on them (:func:`ui_text_colors`).
(_CLEAR, _OUT, _INK, _SHADOW, _FACE, _LIGHT, _HI, _ACCENT, _ACCENT_DK, _BAR, _BAR_HI, _BAR_DK,
 _ACCENT_LT, _FIELD, _BFACE) = range(15)

# Extra content padding (x, y) inside the structural border, per kind. Label-bearing controls (button,
# tab, tooltip) instead centre one line of text on their visible face (see :func:`_geometry`).
_CONTENT_PAD: dict[str, tuple[int, int]] = {
    "dialog_box": (4, 3),
    "panel": (2, 2),
    "button": (3, 1),
    "slot_frame": (1, 1),
    "health_bar": (0, 0),
    "checkbox": (0, 0),
    "slider": (0, 0),
    "tab": (2, 0),
    "tooltip": (2, 1),
    "cursor": (0, 0),
}
_CENTRED_KINDS = frozenset({"button", "tab", "tooltip"})
FONT_LINE = 11   # the built-in font's line box (mode8.font.LINE_HEIGHT): what Godot centres in a content rect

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
    "slider_track": ("HSlider/slider",),
    "slider_fill": ("HSlider/grabber_area",),
    "slider_fill_hover": ("HSlider/grabber_area_highlight",),
    "tab_selected": ("TabBar/tab_selected", "TabContainer/tab_selected"),
    "tab_unselected": ("TabBar/tab_unselected", "TabContainer/tab_unselected"),
    "tab_hover": ("TabBar/tab_hovered", "TabContainer/tab_hovered"),
    "tab_disabled": ("TabBar/tab_disabled", "TabContainer/tab_disabled"),
    "tooltip": ("TooltipPanel/panel",),
}
# Godot theme icons an icon piece is wired to (through a nearest-filtered CanvasTexture `.tres`).
THEME_ICONS: dict[str, tuple[str, ...]] = {
    "checkbox_unchecked": ("CheckBox/unchecked",),
    "checkbox_checked": ("CheckBox/checked",),
    "checkbox_unchecked_disabled": ("CheckBox/unchecked_disabled",),
    "checkbox_checked_disabled": ("CheckBox/checked_disabled",),
    "checkbox_radio_unchecked": ("CheckBox/radio_unchecked",),
    "checkbox_radio_checked": ("CheckBox/radio_checked",),
    "checkbox_radio_unchecked_disabled": ("CheckBox/radio_unchecked_disabled",),
    "checkbox_radio_checked_disabled": ("CheckBox/radio_checked_disabled",),
    "slider_grabber": ("HSlider/grabber",),
    "slider_grabber_hover": ("HSlider/grabber_highlight",),
    "slider_grabber_disabled": ("HSlider/grabber_disabled",),
}
# Controls that get the kit's focus ring (a 1 px accent StyleBoxFlat outside the control).
FOCUS_ITEMS: dict[str, str] = {"Button/focus": "button", "CheckBox/focus": "checkbox", "HSlider/focus": "slider",
                               "TabBar/tab_focus": "tab", "TabContainer/tab_focus": "tab"}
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
    the palette has two colors. `outline` is `#000000` here; :func:`ui_ramp` sets the kit's outline.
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


def _color_key(c) -> tuple[float, ...]:
    """A hashable, value-exact key of one sRGB color (for the per-color caches below)."""
    if type(c) is tuple and len(c) == 3:
        return (float(c[0]), float(c[1]), float(c[2]))
    return tuple(float(v) for v in np.asarray(c, dtype=float).reshape(-1))


@functools.lru_cache(maxsize=16384)
def _oklab_of(key: tuple[float, ...]) -> tuple[float, float, float]:
    lab = srgb_to_oklab(np.array(key, dtype=float).reshape(1, 3))[0]
    return float(lab[0]), float(lab[1]), float(lab[2])


def _lum(c: RGB) -> float:
    return _oklab_of(_color_key(c))[0]


def ui_outline_color(palette=None, style: str = "bevel", materials: dict | None = None) -> RGB:
    """The kit's outer contour color (D5): the color of the kit's palette closest to black that is not
    `#000000` itself, exactly the rule props follow (:func:`mode8.tile.prop_outline_color`), so a HUD, its
    scene's props and generated actors share one outline. `#000000` only when the palette has no dark
    color (a light-only or one-color palette). With no palette, the darkest of the built-in kit colors."""
    from .tile import prop_outline_color

    return tuple(int(v) for v in prop_outline_color(_kit_palette(palette, style, materials)))  # type: ignore[return-value]


def ui_ramp(palette=None, style: str = "bevel", materials: dict | None = None,
            outline_black: bool = False) -> dict[str, RGB]:
    """The UI color roles of a style on a palette (path, bundled name, color list or None = built-in).

    Returns `{role: (r, g, b)}` for :data:`RAMP_ROLES`. Colors come from the palette's named material
    ramps (:data:`STYLE_MATERIALS`, overridable per slot with `materials={"body": "stone"}`):
    `ink` < `shadow` < `face` < `light` < `highlight` shade the frame (`body`), `accent_dark` <
    `accent` < `accent_light` the ornaments (`accent`), `bar_dark` < `bar` < `bar_highlight` the health
    bar (`bar`). When a palette is too small for a ramp to carry a frame (fewer than 3 tones or too
    little lightness range), that part falls back to a hue-coherent derivation over the whole palette,
    so `accent` still differs from `face` and `bar` from `ink` whenever the palette has two colors.
    `outline` is the palette's darkest color (:func:`ui_outline_color`, D5), or `#000000` with
    `outline_black=True`.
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
    out["field"], _ = _solve_surface(out["shadow"], palette, style, materials, out, prefer="field")
    out["button_face"], _ = _solve_surface(out["face"], palette, style, materials, out, prefer="button")
    out["outline"] = BLACK if outline_black else ui_outline_color(palette, style, materials)
    return out


def _lch_of(c: RGB) -> tuple[float, float, float]:
    return _lch_cached(_color_key(c))


@functools.lru_cache(maxsize=16384)
def _lch_cached(key: tuple[float, ...]) -> tuple[float, float, float]:
    lab = np.array(_oklab_of(key))
    return float(lab[0]), float(np.hypot(lab[1], lab[2])), float(np.degrees(np.arctan2(lab[2], lab[1])) % 360.0)


def _text_pick(surface: RGB, cands: list[RGB], tint: RGB, light: bool) -> RGB | None:
    """The candidate closest to `tint` (OKLab) that reaches TEXT_CONTRAST on `surface`, on the light
    (or dark) side of it."""
    ls = _lum(surface)
    ok = [c for c in cands if _contrast(c, surface) >= TEXT_CONTRAST and ((_lum(c) > ls) == light)]
    if not ok:
        return None
    t = np.array(_oklab_of(_color_key(tint)))

    def key(c: RGB) -> tuple:
        d = float(np.linalg.norm(np.array(_oklab_of(_color_key(c))) - t))
        return (round(d, 4), -round(_contrast(c, surface), 3), c)
    return min(ok, key=key)


def _solve_surface(base: RGB, palette, style: str, materials, ramp: dict, prefer: str) -> tuple[RGB, RGB]:
    """(surface, text) for a text-bearing surface near `base`: the surface stays `base` when a palette
    colour reaches TEXT_CONTRAST on it, else it moves to the nearest palette colour of its hue family
    (lightness first) on which one does. Light text is preferred (game UI convention); a button whose face
    would have to move further for light text than for dark text keeps a light face with dark text."""
    cols = [c for c in dict.fromkeys(_kit_palette(palette, style, materials)) if c != BLACK]
    texts = cols + [BLACK]
    light_tint, dark_tint = ramp["highlight"], ramp["ink"]
    lb, cb, hb = _lch_of(base)

    def family_cost(c: RGB) -> float:
        L, C, H = _lch_of(c)
        hue = _hue_dist(H, hb) / 180.0 * min(C, cb) / 0.04 if min(C, cb) > 0.02 else 0.0
        return abs(L - lb) + 0.5 * min(1.0, hue) + 3.0 * max(0.0, abs(C - cb) - 0.025)

    options = []   # (cost, prefer-light rank, surface, text)
    for surf in [base] + [c for c in cols if c != base]:
        cost = 0.0 if surf == base else family_cost(surf) + 0.02
        for light in (True, False):
            t = _text_pick(surf, texts, light_tint if light else dark_tint, light)
            if t is None:
                continue
            bias = 0.0 if light else (0.0 if prefer == "button" else 0.3)
            options.append((round(cost + bias, 5), 0 if light else 1, surf, t))
    if not options:  # no pair reaches the target: the most legible pair near the base
        surf = base
        t = max(texts, key=lambda c: (round(_contrast(c, surf), 3), c))
        return surf, t
    options.sort(key=lambda o: (o[0], o[1], o[2], o[3]))
    return options[0][2], options[0][3]


def ui_text_colors(palette=None, style: str = "bevel", materials: dict | None = None) -> dict[str, RGB]:
    """Label colours of a kit, each reaching TEXT_CONTRAST (4.5:1) on the surface it sits on.

    Keys: `text` (on `field`: dialogs, panels, slots, tooltips, unselected tabs), `button` (on
    `button_face`), `button_pressed`, `disabled` (dimmed, about 2.5:1 on the disabled face), `accent`
    (on `field`, for highlights). Colours are palette colours or `#000000`.
    """
    ramp = ui_ramp(palette, style, materials)
    _, text = _solve_surface(ramp["field"], palette, style, materials, ramp, prefer="field")
    _, btn = _solve_surface(ramp["button_face"], palette, style, materials, ramp, prefer="button")
    pressed_face = ramp["ink"] if style == "scifi" else ramp["button_face"]
    _, pressed = _solve_surface(pressed_face, palette, style, materials, ramp, prefer="button")
    dis_face = ramp["shadow"]
    # dimmed but legible, and of the kit's own family: a frame tone or a near-neutral, never a stray hue
    fam = [ramp[k] for k in ("face", "light", "highlight", "shadow", "ink")]
    fam += [c for c in _kit_palette(palette, style, materials) if c != BLACK and _lch_of(c)[1] < 0.05]
    dim = [c for c in dict.fromkeys(fam) if c != dis_face and _lum(c) > _lum(dis_face)] or [c for c in fam if c != dis_face]
    disabled = min(dim, key=lambda c: (round(abs(_contrast(c, dis_face) - 2.4), 3), c)) if dim else text
    acc = [c for c in (ramp["accent_light"], ramp["accent"], ramp["highlight"]) if _contrast(c, ramp["field"]) >= TEXT_CONTRAST]
    return {"text": text, "button": btn, "button_pressed": pressed, "disabled": disabled,
            "accent": acc[0] if acc else text}



DEFAULT_PALETTE = _default_palette()


def _role_lut(palette, style: str = "bevel", materials: dict | None = None, outline_black: bool = False) -> np.ndarray:
    ramp = ui_ramp(palette, style, materials, outline_black)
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
        self.face_inset = (0, top, 0, 0)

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

    def face(self) -> None:
        """Record the visible face (inside the outline and the raised lip) a label is centred on."""
        x0, y0, x1, y1 = self.bbox()
        self.face_inset = (x0, y0, self.w - 1 - x1, self.h - 1 - y1)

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


def _draw_window(style: str, w: int, h: int, ornate: bool, studs: bool = False) -> _Painter:
    """`panel` (ornate=False) and `dialog_box` (ornate=True): a raised frame around a dark field.
    `studs` adds the bevel style's beveled corner plates (an opt-in ornament)."""
    if style == "bevel":
        p = _Painter(w, h)
        p.ring(_OUT)
        p.ring(_HI, _SHADOW)                   # raised rim, lit top-left (joins take the light)
        p.ring(_FACE)
        if ornate:
            p.ring(_FACE)
        p.mark()
        p.ring(_INK, _LIGHT)                   # the field sits below the rim
        p.fill(_FIELD)
        if ornate and studs:
            _corner_plates(p, 4)               # gold corner plates over the rim
    elif style == "flat":
        p = _Painter(w, h)
        p.ring(_INK)
        line = p.ring(_LIGHT)                  # one crisp light rule: the frame reads against any backdrop
        p.ring(_INK)
        p.mark()
        p.fill(_FIELD)
        p.a[line & p.zone(7 if ornate else 4)] = _ACCENT   # accent corner brackets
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
        p.fill(_FIELD)
    elif style == "pc98":
        # 1990s PC-9801 visual novel double-line window: bright outer rule + dark gap + inner rule
        p = _Painter(w, h)
        p.ring(_OUT)
        p.ring(_HI)
        p.ring(_INK)
        if ornate:
            rule = p.ring(_LIGHT)
            p.a[rule & p.zone(6)] = _ACCENT
            p.ring(_INK)
        p.mark()
        p.fill(_FIELD)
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
        p.fill(_FIELD)
    return p


def _draw_button(style: str, state: str, w: int, h: int) -> _Painter:
    """Raised button; `pressed` drops 1px (transparent top row, no visible side) with an inverted bevel."""
    pressed, hover, disabled = state == "pressed", state == "hover", state == "disabled"
    top = 1 if pressed else 0
    cuts = {"bevel": (0, 0, 0, 0), "flat": (0, 0, 0, 0), "rounded": (1, 1, 1, 1), "scifi": (3, 0, 0, 3), "pc98": (0, 0, 0, 0)}[style]
    p = _Painter(w, h, cuts, top)
    outline = _INK if (style == "flat" or disabled) else _OUT
    p.ring(outline)
    if not pressed:
        p.lip(_INK if style != "flat" else _SHADOW)
    p.face()

    if style in ("bevel", "rounded"):
        if pressed:
            p.ring(_INK, _LIGHT)
            p.mark()
            p.fill(_BFACE)
        elif disabled:
            p.ring(_FACE)
            p.mark()
            p.fill(_SHADOW)
        else:
            p.ring(_HI, _SHADOW)
            p.mark()
            if hover:
                p.ring(_ACCENT)
            p.fill(_BFACE)
    elif style == "flat":
        if pressed:
            p.ring(_SHADOW)
            p.mark()
            p.fill(_BFACE)
        elif disabled:
            p.ring(_FACE)
            p.mark()
            p.fill(_SHADOW)
        else:
            p.ring(_ACCENT if hover else _LIGHT)
            p.mark()
            p.fill(_BFACE)
    elif style == "pc98":
        if pressed:
            p.ring(_SHADOW)
            p.ring(_INK)
            p.mark()
            p.fill(_FIELD)
        elif disabled:
            p.ring(_SHADOW)
            p.mark()
            p.fill(_INK)
        elif hover:
            p.ring(_ACCENT)
            p.ring(_HI)
            p.mark()
            p.fill(_BFACE)
        else:
            p.ring(_HI)
            p.ring(_INK)
            p.mark()
            p.fill(_BFACE)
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
            p.fill(_BFACE)
        else:
            trim = p.ring(_FACE)
            p.a[trim & p.zone(6, _DIAG)] = _ACCENT
            p.a[trim & p.zone(4, _ANTI)] = _ACCENT
            p.mark()
            p.fill(_BFACE)
    return p


def _draw_slot(style: str, w: int, h: int) -> _Painter:
    """Recessed slot: inset shadow along the top/left wall, light catch along the bottom/right."""
    if style == "bevel":
        p = _Painter(w, h)
        p.ring(_OUT)
        p.ring(_FACE)
        p.ring(_INK, _LIGHT)
        p.mark()
        p.fill(_FIELD)
    elif style == "flat":
        p = _Painter(w, h)
        p.ring(_INK)                           # 1px outline
        p.ring(_LIGHT)                         # flat light rule, same on all four sides
        p.ring(_INK)                           # recess line around the well
        p.mark()
        p.fill(_FIELD)
    elif style == "rounded":
        p = _Painter(w, h, (2, 2, 2, 2))
        p.ring(_OUT)
        p.ring(_FACE)
        p.ring(_INK, _LIGHT)
        p.mark()
        p.fill(_FIELD)
    elif style == "pc98":
        p = _Painter(w, h)
        p.ring(_OUT)
        rule = p.ring(_HI)
        p.a[rule & p.zone(4)] = _ACCENT
        p.ring(_INK)
        p.mark()
        p.fill(_FIELD)
    else:  # scifi
        p = _Painter(w, h, (3, 0, 0, 3))
        p.ring(_OUT)
        trim = p.ring(_FACE)
        p.a[trim & p.zone(4, _ANTI)] = _ACCENT
        p.ring(_INK, _LIGHT)
        p.mark()
        p.fill(_FIELD)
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
        p.ring(_LIGHT)
    elif style == "rounded":
        p = _Painter(w, h, (1, 1, 1, 1))
        p.ring(_OUT)
        p.ring(_LIGHT, _SHADOW)
    elif style == "pc98":
        p = _Painter(w, h)
        p.ring(_OUT)
        p.ring(_HI)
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
    elif style == "pc98":
        p.a[y0, x0 + 1:x1] = _BAR_HI
        p.a[y1, x0 + 1:x1] = _BAR_DK
    else:
        p.a[y0, x0 + 2:x1 + 1] = _BAR_HI
        p.a[y1, x0:x1 - 1] = _BAR_DK
    return p


_STYLE_CUT = {"bevel": 0, "flat": 0, "rounded": 1, "scifi": 2, "pc98": 0}


def _draw_checkbox(style: str, state: str, w: int, h: int) -> _Painter:
    """A recessed check box (an icon): dark well, a check mark in the accent when checked, the rim lit
    with the accent on hover, everything muted when disabled."""
    radio = state.startswith("radio_")
    if radio:
        state = state[len("radio_"):]
    checked = state.startswith("checked")
    hover, disabled = state.endswith("_hover"), state.endswith("_disabled")
    c = _STYLE_CUT[style]
    cuts = (c, c, c, c) if style == "rounded" else ((c, 0, 0, c) if style == "scifi" else (0, 0, 0, 0))
    if radio:
        cuts = (2, 2, 2, 2)   # radio buttons are round in every style
    p = _Painter(w, h, cuts)
    p.ring(_INK if (disabled or style == "flat") else _OUT)
    p.face()
    if hover:
        if style == "pc98":
            rim = p.ring(_HI)
            p.a[rim & p.zone(2)] = _ACCENT
        else:
            p.ring(_ACCENT)
    elif style == "flat":
        p.ring(_SHADOW if disabled else _LIGHT)
    elif style == "pc98":
        p.ring(_SHADOW if disabled else _HI)
    else:
        p.ring(_INK if disabled else _SHADOW, _FACE if disabled else _LIGHT)
    p.mark()
    p.fill(_SHADOW if disabled else (_INK if style == "pc98" else _FIELD))
    if checked:
        x0, y0, x1, y1 = p.bbox()
        iw, ih = x1 - x0 + 1, y1 - y0 + 1
        art = _DOT_ART if radio else (_CHECK_ART if min(iw, ih) >= 5 else _CHECK_SMALL)
        ah, aw = len(art), len(art[0])
        ox, oy = x0 + (iw - aw) // 2, y0 + (ih - ah) // 2
        role = _FACE if disabled else (_ACCENT_LT if hover else _ACCENT)
        for yy, row in enumerate(art):
            for xx, ch in enumerate(row):
                if ch == "#" and 0 <= oy + yy < h and 0 <= ox + xx < w:
                    p.a[oy + yy, ox + xx] = role
    return p


_CHECK_ART = ("....#", "...##", "#.##.", "###..", ".#...")
_CHECK_SMALL = ("..#", "##.", ".#.")
_DOT_ART = (".#.", "###", ".#.")


def _draw_slider(style: str, state: str, w: int, h: int) -> _Painter:
    """`track` (a recessed groove), `fill` (the accent bar in the groove, same canvas), `fill_hover`,
    and the `grabber` icon in normal / hover / disabled."""
    if state.startswith("grabber"):
        hover, disabled = state == "grabber_hover", state == "grabber_disabled"
        cuts = (1, 1, 1, 1) if style == "rounded" else ((2, 0, 0, 2) if style == "scifi" else (0, 0, 0, 0))
        p = _Painter(w, h, cuts)
        p.ring(_INK if (disabled or style == "flat") else _OUT)
        p.face()
        if disabled:
            p.ring(_FACE)
            p.fill(_SHADOW)
        elif style == "flat":
            p.ring(_ACCENT if hover else _LIGHT)
            p.fill(_BFACE)
        elif style == "pc98":
            p.ring(_ACCENT if hover else _HI)
            p.fill(_BFACE)
        else:
            p.ring(_HI, _SHADOW)
            if hover:
                p.ring(_ACCENT)
            p.fill(_BFACE)
        p.mark()
        x0, y0, x1, y1 = p.bbox()
        cx = (x0 + x1) // 2
        if not disabled and y1 - y0 >= 4:
            p.a[y0 + 1:y1, cx] = _ACCENT if hover else _SHADOW   # a grip groove
        return p
    p = _Painter(w, h, (1, 1, 1, 1) if style == "rounded" else (0, 0, 0, 0))
    p.ring(_INK if style == "flat" else _OUT)
    p.face()
    p.mark()
    if state == "track":
        if style == "pc98":
            p.ring(_HI)
            p.fill(_INK)
        else:
            p.ring(_INK, _LIGHT) if style != "flat" else p.ring(_INK)
            p.fill(_SHADOW)
        return p
    x0, y0, x1, y1 = p.bbox()
    p.a[:] = _CLEAR
    p.fill(_ACCENT_LT if state == "fill_hover" else _ACCENT)
    p.a[y0, x0:x1 + 1] = _HI if style == "pc98" else _ACCENT_LT
    p.a[y1, x0:x1 + 1] = _ACCENT_DK
    return p


def _draw_tab(style: str, state: str, w: int, h: int) -> _Painter:
    """Tabs: `selected` is raised and open at the bottom so it joins the panel below; the others sit
    2 px lower, darker, closed at the bottom; `hover` lights the rim with the accent; `disabled` is muted."""
    selected = state == "selected"
    hover, disabled = state == "hover", state == "disabled"
    top = 0 if selected else 2
    c = 2 if style == "rounded" else (3 if style == "scifi" else 0)
    cuts = (c, c, 0, 0) if style != "scifi" else (c, 0, 0, 0)
    p = _Painter(w, h, cuts, top)
    outline = _INK if (style == "flat" or disabled) else _OUT
    if selected:
        # painted 2 px taller and cropped: no outline and no lit ring along the bottom, so the face runs
        # into the panel's top edge below the tab
        q = _Painter(w, h + 2, cuts, top)
        q.ring(outline)
        q.face()
        if style == "flat":
            q.ring(_LIGHT)
        elif style == "pc98":
            q.ring(_HI)
        else:
            q.ring(_HI, _FACE)
        q.mark()
        q.fill(_BFACE)
        q.a, q.m, q.h = q.a[:h], q.m[:h], h
        q.box = (0, top, w - 1, h - 1)
        q.inset = (q.inset[0], q.inset[1], q.inset[2], max(0, q.inset[3] - 2))
        q.face_inset = (q.face_inset[0], q.face_inset[1], q.face_inset[2], max(0, q.face_inset[3] - 2))
        return q
    p.ring(outline)
    p.face()
    if disabled:
        p.mark()
        p.fill(_SHADOW)
    else:
        if style == "pc98":
            rim = p.ring(_HI if hover else _LIGHT)
            if hover:
                p.a[rim & (np.arange(h)[:, None] <= top + 1)] = _ACCENT
            p.mark()
            p.fill(_INK)
        else:
            p.ring(_ACCENT if hover else (_LIGHT if style == "flat" else _FACE))
            p.mark()
            p.fill(_FIELD)
    return p


def _draw_tooltip(style: str, w: int, h: int) -> _Painter:
    """A compact hint box: outline, one light rule (accent on the top edge), dark field."""
    c = 1 if style == "rounded" else (2 if style == "scifi" else 0)
    cuts = (c, c, c, c) if style == "rounded" else ((c, 0, 0, c) if style == "scifi" else (0, 0, 0, 0))
    p = _Painter(w, h, cuts)
    p.ring(_INK if style == "flat" else _OUT)
    p.face()
    rule = p.ring(_LIGHT)
    x0, y0, x1, y1 = p.box
    p.a[rule & (np.arange(h)[:, None] <= y0 + 1 + c)] = _ACCENT
    p.mark()
    p.fill(_FIELD)
    return p


_CURSOR_ART = (
    "#..........",
    "##.........",
    "#=#........",
    "#==#.......",
    "#===#......",
    "#====#.....",
    "#=====#....",
    "#======#...",
    "#=======#..",
    "#=====####.",
    "#==#==#....",
    "#=#.#==#...",
    "##..#==#...",
    "#....#==#..",
    ".....#==#..",
    "......##...",
)


def _draw_cursor(style: str, w: int, h: int) -> _Painter:
    """The pointer: an outlined arrow, lit body, shaded right edge (hotspot at its tip, (0, 0))."""
    p = _Painter(w, h)
    p.a[:] = _CLEAR
    art = _CURSOR_ART
    for y, row in enumerate(art[:h]):
        for x, ch in enumerate(row[:w]):
            if ch == "#":
                p.a[y, x] = _OUT if style != "flat" else _INK
            elif ch == "=":
                p.a[y, x] = _HI
    body = p.a == _HI
    right = body & ~_shift_mask(body, -1, 0)
    if style == "pc98":
        p.a[right & (np.arange(h)[:, None] >= 4)] = _ACCENT
    else:
        p.a[right & (np.arange(h)[:, None] >= 4)] = _LIGHT
    p.m[:] = False
    p.inset = (0, 0, 0, 0)
    p.face_inset = (0, 0, 0, 0)
    return p


def _shift_mask(m: np.ndarray, dx: int, dy: int) -> np.ndarray:
    out = np.zeros_like(m)
    h, w = m.shape
    ys, yd = (slice(0, h - dy), slice(dy, h)) if dy >= 0 else (slice(-dy, h), slice(0, h + dy))
    xs, xd = (slice(0, w - dx), slice(dx, w)) if dx >= 0 else (slice(-dx, w), slice(0, w + dx))
    out[yd, xd] = m[ys, xs]
    return out


def _draw(kind: str, style: str, state: str | None, w: int, h: int, studs: bool = False) -> _Painter:
    if kind == "panel":
        return _draw_window(style, w, h, ornate=False)
    if kind == "dialog_box":
        return _draw_window(style, w, h, ornate=True, studs=studs)
    if kind == "button":
        return _draw_button(style, state or "normal", w, h)
    if kind == "slot_frame":
        return _draw_slot(style, w, h)
    if kind == "checkbox":
        return _draw_checkbox(style, state or "unchecked", w, h)
    if kind == "slider":
        return _draw_slider(style, state or "track", w, h)
    if kind == "tab":
        return _draw_tab(style, state or "selected", w, h)
    if kind == "tooltip":
        return _draw_tooltip(style, w, h)
    if kind == "cursor":
        return _draw_cursor(style, w, h)
    return _draw_health(style, state or "frame", w, h)


def _despeckle_roles(a: np.ndarray) -> np.ndarray:
    """Give a lone pixel (no 8-neighbour of its role) the most common neighbouring role: small icons
    keep every tone in clusters (P2). Transparent pixels and the outline are left alone."""
    a = a.copy()
    h, w = a.shape
    for y in range(h):
        for x in range(w):
            v = int(a[y, x])
            if v in (_CLEAR, _OUT):
                continue
            nb = [int(a[y + dy, x + dx]) for dy in (-1, 0, 1) for dx in (-1, 0, 1)
                  if (dy or dx) and 0 <= y + dy < h and 0 <= x + dx < w]
            if v in nb:
                continue
            cand = [k for k in nb if k not in (_CLEAR, _OUT)]
            if cand:
                a[y, x] = max(set(cand), key=lambda k: (cand.count(k), -abs(k - v), -k))
    return a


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
def _geometry(kind: str, style: str, state: str | None, studs: bool = False
              ) -> tuple[tuple[int, int, int, int], tuple[int, int, int, int]]:
    """Palette-independent `(margins, content)` of a piece, measured on the reference canvas.

    Label-bearing controls (button, tab, tooltip) get content margins whose top/bottom difference equals
    their face's (the lip, a pressed drop, a lowered tab), so an engine that centres one line of text in
    the content rect (Godot does) centres it on the visible face at any height. Icons have no margins.
    """
    if (kind, state) in ICON_PIECES:
        return (0, 0, 0, 0), (0, 0, 0, 0)
    p = _draw(kind, style, state, *_REF_SIZE, studs=studs)
    margins = _measure_margins(p.a)
    px, py = _CONTENT_PAD[kind]
    if kind in _CENTRED_KINDS:
        fl, ft, fr, fb = p.face_inset
        il, _it, ir, _ib = p.inset
        return margins, (il + px, ft + py, ir + px, fb + py)
    if kind == "slider":   # Godot draws the track at its minimum (content) height: the default 5 px
        h = DEFAULT_SIZES["slider"][1]
        return margins, (margins[0], h // 2, margins[2], h - h // 2)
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
    studs: bool = False,
    outline_black: bool = False,
) -> tuple[Image.Image, dict]:
    """Generate a deterministic, palette-locked, binary-alpha pixel-art 9-slice UI piece (or icon).

    `kind` is one of :data:`UI_KINDS`, `style` one of :data:`UI_STYLES`. `state` selects the piece of
    a multi-piece kind: a :data:`BUTTON_STATES` entry for `button` (default `normal`), `frame` /
    `fill` for `health_bar` (default `frame`); it must stay None for the other kinds. `palette_path`
    is a palette file or bundled palette name (None = :data:`DEFAULT_PALETTE`). Colors come from the
    palette's material ramps per :data:`STYLE_MATERIALS`; `materials` overrides a slot
    (`{"body": "stone", "accent": "gold", "bar": "foliage"}`). `size` defaults to
    :data:`DEFAULT_SIZES` (:data:`STATE_SIZES` for the slider grabber); it must leave at least one
    stretchable pixel between the margins. `studs` adds the bevel dialog's corner plates (opt-in).
    The outer contour is the palette's darkest color (D5, :func:`ui_outline_color`); `outline_black`
    draws it `#000000` instead. Icons (:data:`ICON_PIECES`: check boxes, the slider grabber, the cursor) are drawn at their size and
    never 9-sliced (`meta["nine_slice"]` False, zero margins).

    Returns `(im, meta)` where::

        meta = {
          "kind": kind, "style": style, "state": state, "size": [w, h],
          "margins": {"left": L, "top": T, "right": R, "bottom": B},   # 9-slice texture margins
          "content": {"left": cL, "top": cT, "right": cR, "bottom": cB},  # padding for the content
          "min_size": [L + R, T + B],                                  # smallest 9-slice target
          "tile_edges": False,
          "nine_slice": True,                                          # False for icons
        }

    Edges and center are axis-uniform, so tiling and stretching render identically with nearest
    filtering; `tile_edges` is False (STRETCH) because a stretched region is one quad, so it cannot
    show seams under linear filtering the way repeated tiles do. The `health_bar` `fill` shares the
    frame's canvas (transparent where the bezel is), so drawing both in the same rect seats the bar
    in the trough.
    """
    _check_kind_style(kind, style)
    state = _resolve_state(kind, state)
    icon = (kind, state) in ICON_PIECES
    default = STATE_SIZES.get((kind, state), DEFAULT_SIZES[kind])
    w, h = _check_size(size) if (size is not None and not (icon and kind != "checkbox")) else default
    studs = bool(studs) and kind == "dialog_box" and style == "bevel"
    margins, content = _geometry(kind, style, state, studs)
    left, top, right, bottom = margins
    if not icon and (w < left + right + 1 or h < top + bottom + 1):
        raise InputError(
            f"size {w}x{h} is too small for {style} {piece_key(kind, state)}: "
            f"minimum is {left + right + 1}x{top + bottom + 1}",
            param="size",
        )
    roles = _draw(kind, style, state, w, h, studs=studs).a
    if icon:
        roles = _despeckle_roles(roles)
    # tiny palettes (and the D5 outline, which can share the frame's ink) collapse two roles into one colour on
    # a diagonal: resolve the checkerboard without ever breaking the outer contour
    im = Image.fromarray(_dechecker_keep(_role_lut(palette_path, style, materials, bool(outline_black))[roles],
                                         roles == _OUT)).copy()
    meta = {
        "kind": kind,
        "style": style,
        "state": state,
        "size": [w, h],
        "margins": _sides(margins),
        "content": _sides(content),
        "min_size": [w, h] if icon else [left + right, top + bottom],
        "tile_edges": False,
        "nine_slice": not icon,
    }
    if kind == "cursor":
        meta["hotspot"] = list(CURSOR_HOTSPOT)
    return im, meta


def _dechecker_keep(arr: np.ndarray, keep: np.ndarray, max_passes: int = 6) -> np.ndarray:
    """:func:`mode8.fx._dechecker` (no two-colour 2x2 checkerboards, P3: the darker diagonal pair yields one
    pixel to the other colour) that never takes the pixel from `keep` (the outer contour) when the other
    pixel of the same diagonal can yield instead, so a chamfered corner keeps an unbroken outline."""
    out = arr.copy()
    for _ in range(max_passes):
        op = out[..., 3] >= 128
        k = (out[..., 0].astype(np.int64) << 16) | (out[..., 1].astype(np.int64) << 8) | out[..., 2].astype(np.int64)
        p, q, r, s_ = k[:-1, :-1], k[:-1, 1:], k[1:, :-1], k[1:, 1:]
        allop = op[:-1, :-1] & op[:-1, 1:] & op[1:, :-1] & op[1:, 1:]
        chk = allop & (p == s_) & (q == r) & (p != q)
        if not chk.any():
            break
        for y, x in zip(*np.nonzero(chk)):
            if not (k[y, x] == k[y + 1, x + 1] and k[y, x + 1] == k[y + 1, x] and k[y, x] != k[y, x + 1]):
                continue  # already fixed by a neighbouring block this pass
            a, b = out[y, x, :3].copy(), out[y, x + 1, :3].copy()
            if _lum(tuple(int(v) for v in a)) <= _lum(tuple(int(v) for v in b)):
                spots, color = ((y, x), (y + 1, x + 1)), b
            else:
                spots, color = ((y, x + 1), (y + 1, x)), a
            yy, xx = next((sp for sp in spots if not keep[sp]), spots[0])
            out[yy, xx, :3] = color
            k[yy, xx] = (int(color[0]) << 16) | (int(color[1]) << 8) | int(color[2])
    return out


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
    icons: dict[str, str] | None = None,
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
    tuple of 0..255 ints and `constants` maps `"Button/outline_size"` to an int. `icons` maps
    `"CheckBox/checked"` to a texture path (a PNG, or a `CanvasTexture` `.tres` for nearest filtering;
    same path rules). `name` becomes the theme's `resource_name`.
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
    icon_items: list[tuple[str, str, str]] = []
    for key, target in (icons or {}).items():
        ctype, item = _theme_item(key, "icons")
        path = resolve(target, f"icon path for {key!r}")
        rtype = "CanvasTexture" if path.endswith(".tres") else "Texture2D"
        if (rtype, path) not in ext:
            ext[(rtype, path)] = f"{len(ext) + 1}_{ctype}_{item}"
        icon_items.append((ctype, item, ext[(rtype, path)]))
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
    lines += [f'{ctype}/icons/{item} = ExtResource("{rid}")' for ctype, item, rid in icon_items]
    lines += [f'{ctype}/styles/{item} = ExtResource("{rid}")' for ctype, item, rid in items]
    lines.append("")
    return "\n".join(lines)


def build_godot_canvas_texture(texture_res_path: str) -> str:
    """Return Godot 4 `.tres` text for a `CanvasTexture` drawing a PNG with nearest filtering (used for
    the kit's theme icons, so check boxes and grabbers stay crisp under a linear project filter)."""
    _check_res_path(texture_res_path, "texture_res_path")
    return "\n".join([
        '[gd_resource type="CanvasTexture" load_steps=2 format=3]',
        "",
        ext_resource("Texture2D", texture_res_path, "1_texture"),
        "",
        "[resource]",
        'diffuse_texture = ExtResource("1_texture")',
        "texture_filter = 1",
        "",
    ])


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


_PREVIEW_KINDS = frozenset({"dialog_box", "panel", "button", "slot_frame", "health_bar", "checkbox", "slider", "tab",
                            "tooltip", "cursor"})


def build_godot_empty_stylebox() -> str:
    """Godot 4 `.tres` text of a `StyleBoxEmpty` with zero content margins (check boxes draw no frame)."""
    return "\n".join(['[gd_resource type="StyleBoxEmpty" format=3]', "", "[resource]",
                      *(f"content_margin_{s} = 0.0" for s in _SIDES), ""])


def build_godot_preview_scene(theme_path: str, hover_stylebox_path: str, cursor_path: str, backdrop) -> str:
    """Return Godot 4 `.tscn` text of the kit's mock screen (the same layout as :func:`render_ui_preview`):
    real `Button`, `CheckBox`, `HSlider`, `TabBar`, `PanelContainer`, `Label` and `ProgressBar` nodes under
    one themed root whose `texture_filter` is Nearest, so it renders crisp at any scale even in a project
    left on Godot's linear default. The first button takes focus; the second shows the hover look."""
    from . import font as F

    for pth, what in ((theme_path, "theme_path"), (hover_stylebox_path, "hover_stylebox_path"), (cursor_path, "cursor_path")):
        _check_res_path(pth, what)
    W, H = PREVIEW_SIZE
    bg = tuple(int(v) for v in backdrop)
    lines = ['[gd_scene load_steps=5 format=3]', "",
             ext_resource("Theme", theme_path, "1_theme"),
             ext_resource("StyleBox", hover_stylebox_path, "2_hover"),
             ext_resource("Texture2D", cursor_path, "3_cursor"), "",
             '[sub_resource type="GDScript" id="GDScript_focus"]',
             'script/source = "extends Control\\n\\nfunc _ready() -> void:\\n\\t$Yes.grab_focus()\\n"', "",
             f'[node name="UiPreview" type="Control"]', "texture_filter = 1", "layout_mode = 3", "anchors_preset = 0",
             f"offset_right = {float(W)!r}", f"offset_bottom = {float(H)!r}", 'theme = ExtResource("1_theme")',
             'script = SubResource("GDScript_focus")', ""]

    def node(name, typ, x, y, w, h, parent=".", props=()):
        lines.extend([f'[node name="{name}" type="{typ}" parent="{parent}"]', "layout_mode = 0",
                      f"offset_left = {float(x)!r}", f"offset_top = {float(y)!r}",
                      f"offset_right = {float(x + w)!r}", f"offset_bottom = {float(y + h)!r}", *props, ""])

    node("Backdrop", "ColorRect", 0, 0, W, H, props=(f"color = {_gd_color(bg)}", "mouse_filter = 2"))
    node("Dialog", "PanelContainer", 4, 4, 130, 40, props=('theme_type_variation = &"DialogBox"',))
    lines.extend(['[node name="Text" type="Label" parent="Dialog"]', "layout_mode = 2", "size_flags_vertical = 0",
                  f'text = "{_gd_str("Welcome, traveler." + chr(10) + "Ève sealed the gate.")}"', ""])
    for i, (name, props) in enumerate((("Yes", ()), ("No", ('theme_override_styles/normal = ExtResource("2_hover")',)),
                                       ("Wait", ("toggle_mode = true", "button_pressed = true")),
                                       ("Run", ("disabled = true",)))):
        node(name, "Button", 4 + i * 33, 50, 31, 16, props=(f'text = "{name}"', *props))
    cx = 4
    for name, props in (("Sound", ("button_pressed = true",)), ("Music", ()),
                        ("Hints", ("disabled = true", "button_pressed = true"))):
        w = DEFAULT_SIZES["checkbox"][0] + 3 + F.text_width(name)
        node(name, "CheckBox", cx, 72, w, 9, props=(f'text = "{name}"', *props))
        cx += w + 7
    node("VolumeLabel", "Label", 4, 86, F.text_width("Volume"), FONT_LINE, props=('text = "Volume"',))
    node("Volume", "HSlider", 4 + F.text_width("Volume") + 5, 86, 70, 11, props=("value = 60.0",))
    node("HPLabel", "Label", 4, 102, F.text_width("HP"), FONT_LINE, props=('text = "HP"',))
    node("HP", "ProgressBar", 4 + F.text_width("HP") + 5, 103, 80, DEFAULT_SIZES["health_bar"][1],
         props=("value = 62.0", "show_percentage = false"))
    node("Tabs", "TabBar", 142, 18 - DEFAULT_SIZES["tab"][1], 78, DEFAULT_SIZES["tab"][1],
         props=("tab_count = 3", "clip_tabs = false", 'tab_0/title = "Bag"', 'tab_1/title = "Gear"', 'tab_2/title = "Map"'))
    node("Bag", "Panel", 140, 18, 80, 60)
    for j in range(2):
        for i in range(2):
            node(f"Slot{j * 2 + i + 1}", "PanelContainer", 14 + i * 27, 6 + j * 26, 24, 24, parent="Bag",
                 props=('theme_type_variation = &"SlotFrame"',))
    tip_w = F.text_width("Iron key") + 2 * (_CONTENT_PAD["tooltip"][0] + 2)
    node("Tooltip", "PanelContainer", 170, 48, tip_w, DEFAULT_SIZES["tooltip"][1],
         props=('theme_type_variation = &"TooltipPanel"',))
    lines.extend(['[node name="Text" type="Label" parent="Tooltip"]', "layout_mode = 2",
                  'theme_type_variation = &"TooltipLabel"', 'text = "Iron key"', ""])
    cw, ch = DEFAULT_SIZES["cursor"]
    node("Cursor", "TextureRect", 37 + 31 - 8, 50 + 2, cw, ch, props=('texture = ExtResource("3_cursor")', "mouse_filter = 2"))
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
        if state not in (None, "normal", "frame", "track", "selected") or not meta.get("nine_slice", True):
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
    hi, lo = sorted((_wcag_lum(_color_key(a)), _wcag_lum(_color_key(b))), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


@functools.lru_cache(maxsize=16384)
def _wcag_lum(key: tuple[float, ...]) -> float:
    """WCAG 2 relative luminance of one sRGB color (cached: the text-contrast solver asks for the same few
    palette colors hundreds of thousands of times per kit)."""
    v = np.asarray(key, dtype=float) / 255.0
    v = np.where(v <= 0.04045, v / 12.92, ((v + 0.055) / 1.055) ** 2.4)
    return float(0.2126 * v[0] + 0.7152 * v[1] + 0.0722 * v[2])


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


# --------------------------------------------------------------------------------------------------
# Preview: the mock dialog used by the review set, the docs and `mode8 ui --preview`
# --------------------------------------------------------------------------------------------------

PREVIEW_SIZE = (224, 128)


def _godot_label_y(top: int, h: int, content: dict) -> int:
    """Row of the top of the caps of one line of the built-in font that Godot centres in a control of
    height `h` at `top` with these content margins (line box FONT_LINE, 2 px leading above the caps)."""
    from .font import LEADING

    inner = h - content["top"] - content["bottom"]
    return top + content["top"] + (inner - FONT_LINE) // 2 + LEADING


def render_ui_preview(palette=None, style: str = "bevel", materials: dict | None = None, studs: bool = False,
                      scale: int = 1, outline_black: bool = False) -> tuple[Image.Image, dict]:
    """Render the kit's mock screen: a tabbed panel of slots with a tooltip, a dialog box with text,
    buttons in all four states (the first focused, the cursor on the hovered one), check boxes, a slider
    and a health bar, laid out with the kit's own 9-slice math and labels placed the way Godot centres
    them. Returns `(image, report)`; `report["labels"]` measures every label: its vertical and
    horizontal offset from the centre of the face it sits on (px) and its WCAG contrast against that
    face; `report["pass"]` is true when every enabled label is centred within 1 px and reaches
    TEXT_CONTRAST. The image is `PREVIEW_SIZE` * `scale` (nearest)."""
    from . import font as F

    W, H = PREVIEW_SIZE
    ramp = ui_ramp(palette, style, materials)
    tc = ui_text_colors(palette, style, materials)
    bg = _preview_backdrop(palette, style, materials)
    canvas = Image.new("RGBA", (W, H), (*bg, 255))
    labels: list[dict] = []

    def piece(kind, state=None, size=None):
        im, meta = generate_ui_image(kind, palette, None, style, state, materials, studs=studs,
                                     outline_black=outline_black)
        if size is not None and meta["nine_slice"] and tuple(size) != tuple(meta["size"]):
            im = render_nine_slice(im, meta["margins"], size, False)
        return im, meta

    def put(kind, state, xy, size=None):
        im, meta = piece(kind, state, size)
        canvas.alpha_composite(im, (int(xy[0]), int(xy[1])))
        return im, meta

    def label(text, x, y, color, face_box, surface, enabled=True, centred=True, across=True):
        """Draw `text` with caps top at (x, y); measure it against `face_box` = (x0, y0, x1, y1)."""
        F.draw_text(canvas, (x, y), text, color)
        tw = F.text_width(text)
        fx0, fy0, fx1, fy1 = face_box
        entry = {"text": text, "x": x, "y": y, "color": "#%02x%02x%02x" % color,
                 "surface": "#%02x%02x%02x" % surface, "contrast": round(_contrast(color, surface), 2),
                 "enabled": enabled}
        if centred:
            entry["dy"] = round((y + (F.CAP_HEIGHT - 1) / 2.0) - (fy0 + fy1) / 2.0, 2)
            entry["dx"] = round((x + (tw - 1) / 2.0) - (fx0 + fx1) / 2.0, 2) if across else 0.0
        labels.append(entry)

    def face_box(meta, x, y, w, h):
        return _face_rect(style, meta["kind"], meta["state"], x, y, w, h)

    # tabbed panel with slots (right) --------------------------------------------------------------
    px, py, pw, ph = 140, 18, 80, 60
    put("panel", None, (px, py), (pw, ph))
    tx = px + 2
    for i, (name, st) in enumerate((("Bag", "selected"), ("Gear", "unselected"), ("Map", "hover"))):
        tw = F.text_width(name)
        tm = piece("tab", st)[1]
        w = max(tm["min_size"][0], tw + tm["content"]["left"] + tm["content"]["right"])
        th = DEFAULT_SIZES["tab"][1]
        put("tab", st, (tx, py - th), (w, th))
        col = tc["button"] if st == "selected" else tc["text"]
        surf = ramp["button_face"] if st == "selected" else ramp["field"]
        ly = _godot_label_y(py - th, th, tm["content"])
        lx = tx + tm["content"]["left"] + (w - tm["content"]["left"] - tm["content"]["right"] - tw) // 2
        label(name, lx, ly, col, face_box(tm, tx, py - th, w, th), surf)
        tx += w + 1
    for j in range(2):
        for i in range(2):
            put("slot_frame", None, (px + 14 + i * 27, py + 6 + j * 26), (24, 24))
    # tooltip over the panel
    tip = "Iron key"
    tm = piece("tooltip")[1]
    tw = F.text_width(tip)
    tw_box = tw + tm["content"]["left"] + tm["content"]["right"]
    th_box = DEFAULT_SIZES["tooltip"][1]
    tx0, ty0 = px + 30, py + 30
    put("tooltip", None, (tx0, ty0), (tw_box, th_box))
    label(tip, tx0 + tm["content"]["left"], _godot_label_y(ty0, th_box, tm["content"]), tc["text"],
          face_box(tm, tx0, ty0, tw_box, th_box), ramp["field"])

    # dialog box (left) -----------------------------------------------------------------------------
    dx, dy, dw, dh = 4, 4, 130, 40
    _, dm = put("dialog_box", None, (dx, dy), (dw, dh))
    F.draw_text(canvas, (dx + dm["content"]["left"], dy + dm["content"]["top"] + F.LEADING),
                "Welcome, traveler.\nÈve sealed the gate.", tc["text"])
    labels.append({"text": "dialog", "contrast": round(_contrast(tc["text"], ramp["field"]), 2), "enabled": True,
                   "color": "#%02x%02x%02x" % tc["text"], "surface": "#%02x%02x%02x" % ramp["field"]})

    # buttons in all four states --------------------------------------------------------------------
    bx, by, bh = 4, 50, DEFAULT_SIZES["button"][1]
    centres = []
    for name, st in (("Yes", "normal"), ("No", "hover"), ("Wait", "pressed"), ("Run", "disabled")):
        bm = piece("button", st)[1]
        bw = 31
        put("button", st, (bx, by), (bw, bh))
        tw = F.text_width(name)
        lx = bx + bm["content"]["left"] + (bw - bm["content"]["left"] - bm["content"]["right"] - tw) // 2
        ly = _godot_label_y(by, bh, bm["content"])
        if st == "disabled":
            col, surf = tc["disabled"], ramp["shadow"]
        elif st == "pressed":
            col, surf = tc["button_pressed"], (ramp["ink"] if style == "scifi" else ramp["button_face"])
        else:
            col, surf = tc["button"], ramp["button_face"]
        label(name, lx, ly, col, face_box(bm, bx, by, bw, bh), surf, enabled=st != "disabled")
        centres.append((bx, by, bw, bh))
        bx += bw + 2
    # focus ring around the first button (Godot draws the focus StyleBoxFlat 1 px outside)
    fx, fy, fw, fh = centres[0]
    ring = Image.new("RGBA", (fw + 2, fh + 2), (0, 0, 0, 0))
    ra = np.array(ring)
    ra[0, :] = ra[-1, :] = ra[:, 0] = ra[:, -1] = (*ramp["accent"], 255)
    canvas.alpha_composite(Image.fromarray(ra), (fx - 1, fy - 1))

    # check boxes -----------------------------------------------------------------------------------
    cy0 = by + bh + 6
    cx0 = 4
    for name, st in (("Sound", "checked"), ("Music", "unchecked_hover"), ("Hints", "checked_disabled")):
        cim, cm = put("checkbox", st, (cx0, cy0))
        col = tc["disabled"] if st.endswith("disabled") else tc["text"]
        ly = cy0 + (cim.height - F.CAP_HEIGHT) // 2
        label(name, cx0 + cim.width + 3, ly, col, (cx0, cy0, cx0 + cim.width - 1, cy0 + cim.height - 1), bg,
              enabled=not st.endswith("disabled"), across=False)
        cx0 += cim.width + 3 + F.text_width(name) + 7

    # slider -----------------------------------------------------------------------------------------
    sy = cy0 + 14
    F.draw_text(canvas, (4, sy + 2), "Volume", tc["text"])
    labels.append({"text": "Volume", "contrast": round(_contrast(tc["text"], bg), 2), "enabled": True,
                   "color": "#%02x%02x%02x" % tc["text"], "surface": "#%02x%02x%02x" % bg})
    sx, sw = 4 + F.text_width("Volume") + 5, 70
    gim, _ = piece("slider", "grabber")
    trk_y = sy + (gim.height - DEFAULT_SIZES["slider"][1]) // 2
    put("slider", "track", (sx, trk_y), (sw, DEFAULT_SIZES["slider"][1]))
    fw_ = int(sw * 0.6)
    put("slider", "fill", (sx, trk_y), (fw_, DEFAULT_SIZES["slider"][1]))
    put("slider", "grabber", (sx + fw_ - gim.width // 2, sy))

    # health bar ------------------------------------------------------------------------------------
    hy = sy + gim.height + 6
    F.draw_text(canvas, (4, hy + 1), "HP", tc["text"])
    hm = piece("health_bar", "frame")[1]
    hx, hw = 4 + F.text_width("HP") + 5, 80
    put("health_bar", "frame", (hx, hy), (hw, hm["size"][1]))
    fm = piece("health_bar", "fill")[1]
    mp = fm["min_size"][0]
    put("health_bar", "fill", (hx, hy), (mp + int(0.62 * (hw - mp)), hm["size"][1]))

    # cursor on the hovered button ------------------------------------------------------------------
    hx0, hy0, hw0, hh0 = centres[1]
    put("cursor", None, (hx0 + hw0 - 8, hy0 + 2))

    enabled = [l for l in labels if l.get("enabled")]
    centred = [l for l in enabled if "dy" in l]
    report = {
        "palette": os.path.basename(palette) if isinstance(palette, str) else None,
        "style": style,
        "size": [W * scale, H * scale],
        "labels": labels,
        "min_contrast": min(l["contrast"] for l in enabled),
        "max_offset": max(max(abs(l["dy"]), abs(l["dx"])) for l in centred),
        "pass": all(l["contrast"] >= TEXT_CONTRAST for l in enabled)
                and all(abs(l["dy"]) <= 1 and abs(l["dx"]) <= 1 for l in centred),
    }
    if scale > 1:
        canvas = canvas.resize((W * scale, H * scale), Image.NEAREST)
    return canvas, report


def _preview_backdrop(palette, style: str, materials: dict | None) -> RGB:
    """The mock's backdrop: the darkest kit tone the body text still reads on (labels such as check
    boxes and the slider caption sit straight on the game's background)."""
    ramp = ui_ramp(palette, style, materials)
    text = ui_text_colors(palette, style, materials)["text"]
    darkest = min(_kit_palette(palette, style, materials), key=_lum)
    return next((c for c in (ramp["ink"], darkest, ramp["field"]) if _contrast(text, c) >= TEXT_CONTRAST),
                ramp["field"])


def _face_rect(style: str, kind: str, state: str | None, x: int, y: int, w: int, h: int) -> tuple[int, int, int, int]:
    """(x0, y0, x1, y1) of the visible face of a piece drawn at (x, y) with size (w, h)."""
    fl, ft, fr, fb = _face_insets(style, kind, state)
    return x + fl, y + ft, x + w - 1 - fr, y + h - 1 - fb


@functools.lru_cache(maxsize=None)
def _face_insets(style: str, kind: str, state: str | None) -> tuple[int, int, int, int]:
    return _draw(kind, style, state, *_REF_SIZE).face_inset


def _theme_colors(tc: dict[str, RGB], keys) -> dict[str, RGB]:
    """Theme font colours for the controls present (`keys` = piece keys) from :func:`ui_text_colors`."""
    present = {k.split("_")[0] for k in keys} | {"label"}
    out: dict[str, RGB] = {"Label/font_color": tc["text"]}
    if "button" in present:
        out.update({"Button/font_color": tc["button"], "Button/font_focus_color": tc["button"],
                    "Button/font_hover_color": tc["button"], "Button/font_pressed_color": tc["button_pressed"],
                    "Button/font_hover_pressed_color": tc["button_pressed"],
                    "Button/font_disabled_color": tc["disabled"]})
    if "checkbox" in present:
        out.update({"CheckBox/font_color": tc["text"], "CheckBox/font_focus_color": tc["text"],
                    "CheckBox/font_pressed_color": tc["text"], "CheckBox/font_hover_color": tc["accent"],
                    "CheckBox/font_hover_pressed_color": tc["accent"], "CheckBox/font_disabled_color": tc["disabled"]})
    if "tab" in present:
        for t in ("TabBar", "TabContainer"):
            out.update({f"{t}/font_selected_color": tc["button"], f"{t}/font_unselected_color": tc["text"],
                        f"{t}/font_hovered_color": tc["accent"], f"{t}/font_disabled_color": tc["disabled"]})
    if "tooltip" in present:
        out["TooltipLabel/font_color"] = tc["text"]
    if "health" in present:
        out["ProgressBar/font_color"] = tc["text"]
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
    studs: bool = False,
    preview: str | None = None,
    preview_scale: int = 3,
    outline_black: bool = False,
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

    Controls: dialog box, panel, button (normal / hover / pressed / disabled), slot, health bar, check box
    (unchecked / checked, hover and disabled of each), slider (track, fill, fill hover, grabber in normal /
    hover / disabled), tab (selected / unselected / hover / disabled), tooltip and cursor. Every focusable
    control gets the accent focus ring; every label colour reaches 4.5:1 on its surface
    (:func:`ui_text_colors`, reported as `text_colors`); label-bearing pieces centre one line of the
    built-in font on their face through their content margins. With `godot` and every kind, a
    `<name>_preview.tscn` mock screen is written too (crisp at any scale).

    `studs` adds the bevel dialog's beveled gold corner plates (opt-in since round 2). The pieces' outer
    contour is the palette's darkest color, like props and generated art (D5, :func:`ui_outline_color`);
    `outline_black` draws it `#000000` (reported and recorded in the manifest as `outline_black`). `preview` writes
    :func:`render_ui_preview` (the mock screen, `preview_scale` x) to that PNG path and adds its measured
    label report as `preview`.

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
        im, meta = generate_ui_image(kind, palette_path, size, style, state, materials, studs=studs,
                                     outline_black=outline_black)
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
        "studs": bool(studs),
        "outline_black": bool(outline_black),
        "text_colors": {k: "#%02x%02x%02x" % v for k, v in ui_text_colors(palette_path, style, materials).items()},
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
        icon_items: dict[str, str] = {}
        for key, meta in pieces.items():
            if not meta.get("nine_slice", True):
                # an icon: a nearest-filtered CanvasTexture the theme (or a TextureRect) can use
                tres_name = f"{name}_{key}_texture.tres"
                tres = os.path.join(out_dir, tres_name)
                textures[key] = ref(os.path.join(out_dir, f"{name}_{key}.png"), tres)
                result["files"].append(_write_text(tres, build_godot_canvas_texture(textures[key])))
                entries[key]["texture"] = tres_name
                for item in THEME_ICONS.get(key, ()):
                    icon_items[item] = ref(tres, theme_file)
                continue
            tres_name = f"{name}_{key}_stylebox.tres"
            tres = os.path.join(out_dir, tres_name)
            textures[key] = ref(os.path.join(out_dir, f"{name}_{key}.png"), tres)
            styleboxes[key] = _write_text(
                tres, build_godot_stylebox(textures[key], meta["margins"], meta["content"], meta["tile_edges"]))
            entries[key]["stylebox"] = tres_name
            result["files"].append(styleboxes[key])
            for item in THEME_ITEMS.get(key, ()):
                theme_items[item] = ref(tres, theme_file)
        if "panel" in pieces:
            theme_items["TabContainer/panel"] = ref(os.path.join(out_dir, f"{name}_panel_stylebox.tres"), theme_file)
        present = {meta["kind"] for meta in pieces.values()}
        if "checkbox" in present:
            tres = os.path.join(out_dir, f"{name}_checkbox_empty.tres")
            styleboxes["empty"] = _write_text(tres, build_godot_empty_stylebox())
            result["files"].append(styleboxes["empty"])
            for item in ("CheckBox/normal", "CheckBox/pressed", "CheckBox/hover", "CheckBox/hover_pressed",
                         "CheckBox/disabled"):
                theme_items[item] = ref(tres, theme_file)
        focus_items = [item for item, kind in FOCUS_ITEMS.items() if kind in present]
        if focus_items:
            # Keyboard / gamepad focus: a 1 px accent ring just outside the control, instead of Godot's
            # default blue box; it never hides the pressed / hover frame underneath.
            tres = os.path.join(out_dir, f"{name}_button_focus_stylebox.tres")
            styleboxes["button_focus"] = _write_text(tres, build_godot_focus_stylebox(ui_ramp(palette_path, style, materials)["accent"]))
            result["files"].append(styleboxes["button_focus"])
            for item in focus_items:
                theme_items[item] = ref(tres, theme_file)

        kit_font = _kit_font(font, out_dir, name)
        font_ref = None
        colors: dict[str, RGB] = {}
        if kit_font is not None:
            result["files"].extend(kit_font["files"])
            font_ref = ref(kit_font["path"], theme_file)
            text = _theme_colors(ui_text_colors(palette_path, style, materials), pieces)
            if kit_font["tinted"]:
                colors = text
            else:  # baked colors: draw them as-is, dim only the disabled state
                colors = {k: (255, 255, 255) for k in text}
                for k in colors:
                    if k.endswith("font_disabled_color"):
                        colors[k] = (255, 255, 255, 128)
            font_manifest = {"file": os.path.relpath(kit_font["path"], out_dir).replace(os.sep, "/"),
                             "res_path": font_ref, "size": kit_font["size"], "builtin": kit_font["builtin"],
                             "tinted": kit_font["tinted"]}
        used = {item.split("/")[0] for item in theme_items}
        variations = {v: base for v, base in THEME_VARIATIONS.items() if v in used}
        # paths in `theme_items` are already final (relative or res://), so no prefix is re-applied
        # The font's line height already holds its leading; Godot's Label / Button add 3 px more by default.
        constants = {"Label/line_spacing": 0, "Button/line_spacing": 0} if kit_font is not None else {}
        if "checkbox" in present:
            constants["CheckBox/h_separation"] = 3
        theme = _write_text(theme_file, build_godot_theme(
            name, theme_items, None, variations, font=font_ref,
            font_size=kit_font["size"] if kit_font else None, colors=colors or None, constants=constants or None,
            icons=icon_items or None))
        result["files"].append(theme)
        theme_ref = f"{prefix}/{name}_theme.tres" if prefix is not None else f"{name}_theme.tres"
        scenes: dict[str, str] = {}
        if "health_bar_frame" in pieces:
            scene = os.path.join(out_dir, f"{name}_health_bar.tscn")
            scenes["health_bar"] = _write_text(scene, build_godot_health_bar_scene(
                ref(theme_file, scene), tuple(pieces["health_bar_frame"]["size"])))
            result["files"].append(scenes["health_bar"])
        if _PREVIEW_KINDS <= present:
            scene = os.path.join(out_dir, f"{name}_preview.tscn")
            scenes["preview"] = _write_text(scene, build_godot_preview_scene(
                ref(theme_file, scene), ref(os.path.join(out_dir, f"{name}_button_hover_stylebox.tres"), scene),
                ref(os.path.join(out_dir, f"{name}_cursor.png"), scene), _preview_backdrop(palette_path, style, materials)))
            result["files"].append(scenes["preview"])
        result["godot"] = {
            "theme": theme,
            "theme_res_path": theme_ref,
            "styleboxes": styleboxes,
            "texture_res_paths": textures,
            "theme_items": theme_items,
            "theme_icons": icon_items,
            "variations": variations,
            "font": font_manifest,
            "scenes": scenes,
        }

    if "json" in formats:
        manifest: dict = {
            "format": UI_MANIFEST_FORMAT, "format_version": UI_MANIFEST_VERSION, "mode8_version": __version__,
            "name": name, "style": style,
            "palette": os.path.basename(palette_path) if isinstance(palette_path, str) else None,
            "studs": bool(studs),
            "outline_black": bool(outline_black),
            "text_colors": result["text_colors"],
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
    if preview:
        if isinstance(preview_scale, bool) or not isinstance(preview_scale, (int, np.integer)) or not 1 <= preview_scale <= 8:
            raise InputError(f"preview_scale must be an integer in 1..8, got {preview_scale!r}", param="preview_scale")
        pim, prep = render_ui_preview(palette_path, style, materials, studs, scale=int(preview_scale),
                                      outline_black=outline_black)
        preview = os.fspath(preview)
        os.makedirs(os.path.dirname(os.path.abspath(preview)), exist_ok=True)
        _fsio.save_image(preview, pim, format="PNG")
        result["files"].append(preview)
        result["preview"] = dict(prep, path=preview)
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
    "CHECKBOX_STATES",
    "FOCUS_ITEMS",
    "ICON_PIECES",
    "PREVIEW_SIZE",
    "SLIDER_STATES",
    "TAB_STATES",
    "TEXT_CONTRAST",
    "THEME_ICONS",
    "build_godot_canvas_texture",
    "build_godot_empty_stylebox",
    "build_godot_focus_stylebox",
    "build_godot_preview_scene",
    "build_godot_health_bar_scene",
    "build_godot_stylebox",
    "build_godot_theme",
    "generate_ui",
    "generate_ui_image",
    "piece_key",
    "render_nine_slice",
    "render_ui_preview",
    "ui_outline_color",
    "ui_pieces",
    "ui_ramp",
    "ui_text_colors",
]
