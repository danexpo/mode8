"""Tests for mode8.ui: deterministic 9-slice pixel-art UI kit + Godot 4 StyleBoxTexture / Theme export.

The optional live check loads the generated `Theme` in a throwaway Godot 4 project headlessly and
asserts the styleboxes it hands to real controls (skipped when no `godot` binary is installed).
"""
from __future__ import annotations

import io
import itertools
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import numpy as np
from PIL import Image

from mode8.errors import InputError
import mode8
from mode8 import ui
from mode8.lint import lint_image
from mode8.pixelize import load_palette_set

REPO_ROOT = Path(__file__).resolve().parent.parent
PALETTE_DIR = REPO_ROOT / "mode8" / "palettes"
PALETTES = sorted(str(p) for p in PALETTE_DIR.glob("*.gpl"))
SNES = str(PALETTE_DIR / "snes_16bit_overworld.gpl")
DMG = str(PALETTE_DIR / "gameboy_dmg.gpl")
SIDES = ("left", "top", "right", "bottom")
# Round 2 (T4): every piece says whether it is 9-sliced (icons are not); the cursor adds its hotspot.
META_KEYS = {"kind", "style", "state", "size", "margins", "content", "min_size", "tile_edges", "nine_slice"}
# The kit's pieces per style: dialog, panel, 4 buttons, slot, 2 health bar, 10 check boxes, 6 slider, 4 tabs,
# tooltip, cursor.
PIECE_COUNT = 31
# The slider fill is a plain bar in the style's accent ramp, inset in its track's bezel (its 9-slice corners are
# transparent): at the 9-slice minimum it is a zero-length (empty) bar, and it shows its style with the track.
SLIDER_FILLS = {("slider", "fill"), ("slider", "fill_hover")}
# The big palette x style x piece matrix runs a rotating subset by default (every palette, kind, state and style
# still appears); MODE8_FULL_MATRIX=1 runs all of it.
FULL_MATRIX = bool(os.environ.get("MODE8_FULL_MATRIX"))


def _arr(im: Image.Image) -> np.ndarray:
    return np.asarray(im.convert("RGBA"))


def _png_bytes(im: Image.Image) -> bytes:
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


def _colors(im: Image.Image) -> set[tuple[int, int, int, int]]:
    return {tuple(int(v) for v in px) for px in _arr(im).reshape(-1, 4)}


def _binary_alpha(im: Image.Image) -> bool:
    return set(np.unique(_arr(im)[..., 3]).tolist()) <= {0, 255}


def _all_pieces():
    for style in ui.UI_STYLES:
        for kind, state in ui.ui_pieces():
            yield kind, style, state


def _nine_slice_pieces():
    """The pieces drawn as 9-slices (round 2: icons -- check boxes, the slider grabber, the cursor -- are not)."""
    for kind, style, state in _all_pieces():
        if (kind, state) not in ui.ICON_PIECES:
            yield kind, style, state


def _default_size(kind: str, state: str | None) -> tuple[int, int]:
    return ui.STATE_SIZES.get((kind, state), ui.DEFAULT_SIZES[kind])


_PIECES: dict = {}


def _piece(kind: str, palette, style: str, state: str | None) -> tuple[Image.Image, dict]:
    """`ui.generate_ui_image` at the default size, computed once per module run (the tests share it; callers get
    copies, so a test that paints on its image cannot leak into another)."""
    key = (kind, palette, style, state)
    if key not in _PIECES:
        _PIECES[key] = ui.generate_ui_image(kind, palette, style=style, state=state)
    im, meta = _PIECES[key]
    return im.copy(), json.loads(json.dumps(meta))


def _matrix():
    """(palette, kind, style, state) of the palette matrix: by default every piece on every palette in one style,
    rotating with the palette and the piece, so every (piece, style) pair still runs on len(PALETTES) / 4 palettes;
    the full product with MODE8_FULL_MATRIX=1."""
    pieces = ui.ui_pieces()
    for p, pal in enumerate(PALETTES):
        for i, (kind, state) in enumerate(pieces):
            styles = ui.UI_STYLES if FULL_MATRIX else (ui.UI_STYLES[(p + i) % len(ui.UI_STYLES)],)
            for style in styles:
                yield pal, kind, style, state


def _read(path: str) -> bytes:
    with open(path, "rb") as fh:
        return fh.read()


class PaletteMatrixTests(unittest.TestCase):
    """Every kind x style x bundled palette: binary alpha, palette-locked, lint-clean, deterministic."""

    def test_bundled_palettes_present(self):
        self.assertGreaterEqual(len(PALETTES), 16)
        self.assertIn(DMG, PALETTES)

    def test_every_kind_style_palette(self):
        checked = 0
        seen = set()
        allowed_on = {pal: load_palette_set(pal) | {(0, 0, 0)} for pal in PALETTES}
        for pal, kind, style, state in _matrix():
            allowed = allowed_on[pal]
            with self.subTest(palette=os.path.basename(pal), kind=kind, style=style, state=state):
                seen.add((kind, style, state))
                im, meta = ui.generate_ui_image(kind, pal, style=style, state=state)
                again, meta2 = ui.generate_ui_image(kind, pal, style=style, state=state)
                self.assertEqual(im.mode, "RGBA")
                self.assertEqual(list(im.size), meta["size"])
                self.assertEqual(im.size, _default_size(kind, state))  # the slider grabber has its own size
                # binary alpha only
                self.assertTrue(_binary_alpha(im))
                # 100% palette-locked (pure black is the outline)
                arr = _arr(im)
                opaque = {tuple(int(v) for v in px) for px in arr[arr[..., 3] == 255][:, :3]}
                self.assertTrue(opaque, "piece has no opaque pixels")
                self.assertLessEqual(opaque, allowed)
                rep = lint_image(im, size=im.size, palette=pal)
                self.assertTrue(rep["pass"], rep["errors"])
                self.assertEqual(rep["warnings"], [])
                self.assertEqual(rep["metrics"]["components"], 1)
                # deterministic: identical pixels, identical encoded bytes, identical metadata
                self.assertEqual(im.tobytes(), again.tobytes())
                self.assertEqual(_png_bytes(im), _png_bytes(again))
                self.assertEqual(meta, meta2)
                checked += 1
        self.assertEqual(len(ui.ui_pieces()), PIECE_COUNT)
        self.assertEqual(checked, len(PALETTES) * PIECE_COUNT * (len(ui.UI_STYLES) if FULL_MATRIX else 1))
        self.assertEqual(seen, set(_all_pieces()))  # every piece in every style, on some palette

    def test_default_palette_is_lint_clean(self):
        for kind, style, state in _all_pieces():
            with self.subTest(kind=kind, style=style, state=state):
                im, _ = ui.generate_ui_image(kind, None, style=style, state=state)
                self.assertTrue(_binary_alpha(im))
                rep = lint_image(im, palette=ui.DEFAULT_PALETTE)
                self.assertTrue(rep["pass"], rep["errors"])

    def test_bundled_palette_name_resolves(self):
        by_name, _ = ui.generate_ui_image("panel", "gameboy_dmg")
        by_path, _ = ui.generate_ui_image("panel", DMG)
        self.assertEqual(by_name.tobytes(), by_path.tobytes())

    def test_ramp_roles_come_from_the_palette(self):
        for pal in PALETTES:
            with self.subTest(palette=os.path.basename(pal)):
                ramp = ui.ui_ramp(pal)
                self.assertEqual(tuple(ramp), ui.RAMP_ROLES)
                colors = load_palette_set(pal)
                # D5 (round 2, B-fix): the outline is the palette's darkest color, the props' rule
                from mode8.tile import prop_outline_color

                self.assertEqual(ramp["outline"], prop_outline_color(pal))
                self.assertNotEqual(ramp["outline"], (0, 0, 0))
                self.assertEqual(ui.ui_ramp(pal, outline_black=True)["outline"], (0, 0, 0))
                for role in ui.RAMP_ROLES[1:]:
                    self.assertIn(ramp[role], colors, role)
                # the roles that must read against each other never collapse
                self.assertNotEqual(ramp["accent"], ramp["face"])
                self.assertNotEqual(ramp["bar"], ramp["ink"])
                self.assertNotEqual(ramp["ink"], ramp["highlight"])

    def test_ramp_is_ordered_dark_to_light(self):
        from mode8.pixelize import srgb_to_oklab

        for pal in PALETTES:
            with self.subTest(palette=os.path.basename(pal)):
                ramp = ui.ui_ramp(pal)
                lum = [float(srgb_to_oklab(np.array(ramp[r], dtype=float))[0])
                       for r in ("ink", "shadow", "face", "light", "highlight")]
                self.assertEqual(lum, sorted(lum))

    def test_tiny_and_inline_palettes_never_crash(self):
        for cols in ([(200, 60, 60)], [(10, 10, 10), (250, 250, 250)], [(0, 0, 0), (90, 120, 200)],
                     np.array([[30, 30, 60], [90, 90, 140], [220, 220, 240]], dtype=np.uint8)):
            ramp = ui.ui_ramp(cols)
            self.assertEqual(set(ramp), set(ui.RAMP_ROLES))
        with self.assertRaises(ValueError):
            ui.ui_ramp([(0, 0, 0)])
        with self.assertRaises(ValueError):
            ui.ui_ramp([(1, 2), (3, 4)])
        with tempfile.TemporaryDirectory() as td:
            one = os.path.join(td, "one.gpl")
            with open(one, "w", encoding="utf-8") as fh:
                fh.write("GIMP Palette\nName: one\n#\n200 60 60 only\n")
            for kind, style, state in _all_pieces():
                im, _ = ui.generate_ui_image(kind, one, style=style, state=state)
                self.assertTrue(lint_image(im, palette=one)["pass"])


class MetaTests(unittest.TestCase):
    def test_meta_schema(self):
        for kind, style, state in _all_pieces():
            with self.subTest(kind=kind, style=style, state=state):
                im, meta = _piece(kind, SNES, style, state)
                self.assertEqual(set(meta), META_KEYS | ({"hotspot"} if kind == "cursor" else set()))
                self.assertEqual((meta["kind"], meta["style"], meta["state"]), (kind, style, state))
                self.assertEqual(set(meta["margins"]), set(SIDES))
                self.assertEqual(set(meta["content"]), set(SIDES))
                self.assertIs(meta["tile_edges"], False)  # BC13: 9-slice edges STRETCH (no TILE seams)
                json.dumps(meta)
                m, c = meta["margins"], meta["content"]
                if (kind, state) in ui.ICON_PIECES:
                    # Round 2: icons (check boxes, the slider grabber, the cursor) are drawn as-is, never 9-sliced.
                    self.assertIs(meta["nine_slice"], False)
                    self.assertEqual((m, c), (dict.fromkeys(SIDES, 0), dict.fromkeys(SIDES, 0)))
                    self.assertEqual(meta["min_size"], list(im.size))
                    if kind == "cursor":
                        self.assertEqual(meta["hotspot"], [0, 0])
                    continue
                self.assertIs(meta["nine_slice"], True)
                # the selected tab is open at the bottom, where it joins the panel below: no bottom edge
                open_bottom = (kind, state) == ("tab", "selected")
                for side in SIDES:
                    self.assertIsInstance(m[side], int)
                    if open_bottom and side == "bottom":
                        self.assertEqual((m[side], c[side]), (0, 0))
                        continue
                    self.assertGreaterEqual(m[side], 1)
                    self.assertGreaterEqual(c[side], 1)
                self.assertEqual(meta["min_size"], [m["left"] + m["right"], m["top"] + m["bottom"]])
                self.assertLess(meta["min_size"][0], im.width)
                self.assertLess(meta["min_size"][1], im.height)
                self.assertLess(c["left"] + c["right"], im.width)
                if kind == "slider":
                    # Godot draws an HSlider track at its minimum (content) height: the content margins add up to
                    # the 5 px track
                    self.assertEqual(c["top"] + c["bottom"], ui.DEFAULT_SIZES["slider"][1])
                else:
                    self.assertLess(c["top"] + c["bottom"], im.height)

    def test_geometry_is_palette_independent(self):
        for kind, style, state in _all_pieces():
            metas = [_piece(kind, pal, style, state)[1] for pal in (None, SNES, DMG)]
            self.assertEqual(metas[0], metas[1])
            self.assertEqual(metas[0], metas[2])

    def test_default_states(self):
        self.assertEqual(ui.generate_ui_image("button")[1]["state"], "normal")
        self.assertEqual(ui.generate_ui_image("health_bar")[1]["state"], "frame")
        for kind in ("dialog_box", "panel", "slot_frame"):
            self.assertIsNone(ui.generate_ui_image(kind)[1]["state"])

    def test_default_sizes(self):
        self.assertEqual(ui.generate_ui_image("dialog_box")[0].size, (48, 32))
        self.assertEqual(ui.generate_ui_image("panel")[0].size, (32, 32))
        self.assertEqual(ui.generate_ui_image("slot_frame")[0].size, (24, 24))

    def test_dialog_has_generous_padding(self):
        for style in ui.UI_STYLES:
            dialog = ui.generate_ui_image("dialog_box", style=style)[1]["content"]
            panel = ui.generate_ui_image("panel", style=style)[1]["content"]
            for side in SIDES:
                self.assertGreater(dialog[side], panel[side], (style, side))

    def test_styles_and_kinds_are_visually_distinct(self):
        def look(kind: str, style: str, state: str | None) -> bytes:
            im = _piece(kind, SNES, style, state)[0]
            if (kind, state) in SLIDER_FILLS:
                # round 2: the slider fill is a plain bar in the style's accent (bevel and rounded share gold,
                # ui.STYLE_MATERIALS) drawn in its track, so the style shows in the track + fill pair
                track = _piece("slider", SNES, style, "track")[0]
                track.alpha_composite(im)
                im = track
            return im.tobytes()

        for kind, state in ui.ui_pieces():
            seen = {look(kind, s, state) for s in ui.UI_STYLES}
            self.assertEqual(len(seen), len(ui.UI_STYLES), (kind, state))
        for style in ui.UI_STYLES:
            a, _ = ui.generate_ui_image("dialog_box", SNES, (40, 40), style)
            b, _ = ui.generate_ui_image("panel", SNES, (40, 40), style)
            self.assertNotEqual(a.tobytes(), b.tobytes(), style)

    def test_style_signatures(self):
        black = (0, 0, 0, 255)
        clear = lambda im, x, y: _arr(im)[y, x, 3] == 0  # noqa: E731
        bevel, _ = ui.generate_ui_image("panel", SNES, style="bevel")
        ramp = ui.ui_ramp(SNES, style="bevel")
        a = _arr(bevel)
        # crisp 1px outline all around in the palette's darkest color (D5), highlight top/left, shadow
        # bottom/right; outline_black draws the same ring #000000 and changes nothing else
        dark = (*ramp["outline"], 255)
        for edge in (a[0], a[-1], a[:, 0], a[:, -1]):
            self.assertTrue((edge == dark).all())
        inked = _arr(ui.generate_ui_image("panel", SNES, style="bevel", outline_black=True)[0])
        for edge in (inked[0], inked[-1], inked[:, 0], inked[:, -1]):
            self.assertTrue((edge == black).all())
        np.testing.assert_array_equal(inked[1:-1, 1:-1], a[1:-1, 1:-1])
        self.assertEqual(tuple(a[1, 10, :3]), ramp["highlight"])
        self.assertEqual(tuple(a[10, 1, :3]), ramp["highlight"])
        self.assertEqual(tuple(a[-2, 10, :3]), ramp["shadow"])
        self.assertEqual(tuple(a[10, -2, :3]), ramp["shadow"])
        # BC19: no single-pixel rivets on the plain panel; the bevel dialog can carry 4x4 gold corner
        # plates (lit top-left like the frame) instead: opt-in since round 2 (studs=True), with the same geometry.
        self.assertNotIn(ramp["accent"], {c[:3] for c in _colors(bevel)})
        plain, plain_meta = ui.generate_ui_image("dialog_box", SNES, style="bevel")
        self.assertFalse({ramp["accent"], ramp["accent_light"]} & {c[:3] for c in _colors(plain)})
        studded, studded_meta = ui.generate_ui_image("dialog_box", SNES, style="bevel", studs=True)
        self.assertEqual(studded_meta, plain_meta)
        d = _arr(studded)
        dh, dw = d.shape[:2]
        for x0, y0 in ((1, 1), (dw - 5, 1), (1, dh - 5), (dw - 5, dh - 5)):
            plate = d[y0:y0 + 4, x0:x0 + 4, :3]
            self.assertEqual(tuple(plate[0, 0]), ramp["accent_light"], (x0, y0))
            self.assertEqual(tuple(plate[3, 3]), ramp["accent_dark"], (x0, y0))
            self.assertTrue((plate[1:3, 1:3] == ramp["accent"]).all(), (x0, y0))
        # flat: square corners, darkest palette shade border (no black needed)
        flat, _ = ui.generate_ui_image("panel", SNES, style="flat")
        self.assertNotIn(black, _colors(flat))
        self.assertEqual(tuple(_arr(flat)[0, 0, :3]), ui.ui_ramp(SNES, style="flat")["ink"])
        # rounded: 2px cut corners, fully opaque elsewhere on the rim
        rounded, _ = ui.generate_ui_image("panel", SNES, style="rounded")
        w, h = rounded.size
        for x, y in ((0, 0), (1, 0), (0, 1), (w - 1, 0), (0, h - 1), (w - 1, h - 1), (w - 2, h - 1)):
            self.assertTrue(clear(rounded, x, y), (x, y))
        self.assertFalse(clear(rounded, 2, 0))
        self.assertFalse(clear(rounded, 1, 1))
        # scifi: chamfered top-left / bottom-right, square top-right / bottom-left with accent brackets
        scifi, _ = ui.generate_ui_image("panel", SNES, style="scifi")
        self.assertTrue(clear(scifi, 0, 0) and clear(scifi, 3, 0) and clear(scifi, w - 1, h - 1))
        self.assertFalse(clear(scifi, w - 1, 0) or clear(scifi, 0, h - 1))
        self.assertEqual(tuple(_arr(scifi)[1, w - 2, :3]), ui.ui_ramp(SNES, style="scifi")["accent"])

    def test_slot_is_recessed(self):
        ramp = ui.ui_ramp(SNES)
        im, meta = ui.generate_ui_image("slot_frame", SNES, style="bevel")
        a = _arr(im)
        self.assertEqual(im.size, (24, 24))
        # inset shadow on the top/left wall, light catch on the bottom/right wall
        self.assertEqual(tuple(a[2, 12, :3]), ramp["ink"])
        self.assertEqual(tuple(a[12, 2, :3]), ramp["ink"])
        self.assertEqual(tuple(a[-3, 12, :3]), ramp["light"])
        self.assertEqual(tuple(a[12, -3, :3]), ramp["light"])
        # round 2: the well is the `field` surface, solved per palette so the kit's text reads on it at 4.5:1
        self.assertEqual(tuple(a[12, 12, :3]), ramp["field"])

    def test_invalid_arguments(self):
        with self.assertRaises(ValueError):
            ui.generate_ui_image("scrollbar")  # (round 2 made "tooltip" a kind)
        with self.assertRaises(ValueError):
            ui.generate_ui_image("panel", style="glass")
        with self.assertRaises(ValueError):
            ui.generate_ui_image("panel", state="hover")
        with self.assertRaises(ValueError):
            ui.generate_ui_image("button", state="frame")
        with self.assertRaises(ValueError):
            ui.generate_ui_image("health_bar", state="normal")
        for bad in ((0, 16), (16,), "big", (16.5, 16)):
            with self.assertRaises(ValueError):
                ui.generate_ui_image("panel", size=bad)
        with self.assertRaises(InputError):
            ui.generate_ui_image("panel", "no_such_palette_anywhere")

    def test_too_small_size_is_rejected_and_minimum_works(self):
        for kind, style, state in _nine_slice_pieces():  # icons have no 9-slice minimum (test_meta_schema)
            with self.subTest(kind=kind, style=style, state=state):
                _, meta = _piece(kind, SNES, style, state)
                mw, mh = meta["min_size"]
                with self.assertRaises(ValueError):
                    ui.generate_ui_image(kind, SNES, (mw, mh + 8), style, state)
                with self.assertRaises(ValueError):
                    ui.generate_ui_image(kind, SNES, (mw + 8, mh), style, state)
                im, small = ui.generate_ui_image(kind, SNES, (mw + 1, mh + 1), style, state)
                self.assertEqual(small["margins"], meta["margins"])
                self.assertTrue(lint_image(im, palette=SNES)["pass"])


class ButtonTests(unittest.TestCase):
    def test_all_four_states_exist(self):
        self.assertEqual(ui.BUTTON_STATES, ("normal", "hover", "pressed", "disabled"))
        self.assertEqual(ui.KIND_STATES["button"], ui.BUTTON_STATES)
        self.assertEqual([s for k, s in ui.ui_pieces(["button"])], list(ui.BUTTON_STATES))

    def test_states_are_visually_distinct_on_every_palette(self):
        for pal in PALETTES + [None]:
            for style in ui.UI_STYLES:
                with self.subTest(palette=os.path.basename(pal or "default"), style=style):
                    ims = {st: ui.generate_ui_image("button", pal, style=style, state=st)[0] for st in ui.BUTTON_STATES}
                    self.assertEqual({im.size for im in ims.values()}, {(32, 16)})
                    for a, b in itertools.combinations(ui.BUTTON_STATES, 2):
                        diff = int((_arr(ims[a]) != _arr(ims[b])).any(axis=-1).sum())
                        self.assertGreaterEqual(diff, 8, f"{a} vs {b} differ by only {diff} px")

    def test_pressed_is_shifted_one_pixel_down(self):
        for style in ui.UI_STYLES:
            with self.subTest(style=style):
                normal, nm = ui.generate_ui_image("button", SNES, style=style, state="normal")
                pressed, pm = ui.generate_ui_image("button", SNES, style=style, state="pressed")
                self.assertTrue((_arr(pressed)[0, :, 3] == 0).all(), "pressed top row must be transparent")
                self.assertTrue((_arr(normal)[0, 4:-4, 3] == 255).all())
                self.assertTrue((_arr(pressed)[-1, 4:-4, 3] == 255).all())
                # the label follows the face: content shifts 1px down, keeping its height
                self.assertEqual(pm["content"]["top"], nm["content"]["top"] + 1)
                self.assertEqual(pm["content"]["bottom"], nm["content"]["bottom"] - 1)
                self.assertEqual(pm["content"]["left"], nm["content"]["left"])

    def test_pressed_bevel_is_inverted(self):
        ramp = ui.ui_ramp(SNES)
        normal = _arr(ui.generate_ui_image("button", SNES, style="bevel", state="normal")[0])
        pressed = _arr(ui.generate_ui_image("button", SNES, style="bevel", state="pressed")[0])
        self.assertEqual(tuple(normal[1, 10, :3]), ramp["highlight"])      # lit top edge
        self.assertEqual(tuple(normal[-3, 10, :3]), ramp["shadow"])        # shaded bottom edge
        self.assertEqual(tuple(pressed[2, 10, :3]), ramp["ink"])           # dark top edge
        self.assertEqual(tuple(pressed[-2, 10, :3]), ramp["light"])        # lit bottom edge

    def test_hover_has_accent_rim_and_same_layout_as_normal(self):
        for style in ui.UI_STYLES:
            ramp = ui.ui_ramp(SNES, style=style)  # BC19: every style colors from its own material ramps
            with self.subTest(style=style):
                normal, nm = ui.generate_ui_image("button", SNES, style=style, state="normal")
                hover, hm = ui.generate_ui_image("button", SNES, style=style, state="hover")
                count = lambda im: int((_arr(im)[..., :3] == ramp["accent"]).all(axis=-1).sum())  # noqa: E731
                self.assertGreater(count(hover), count(normal) + 40)
                self.assertEqual(hm["content"], nm["content"])
                np.testing.assert_array_equal(_arr(hover)[..., 3], _arr(normal)[..., 3])

    def test_disabled_is_muted(self):
        from mode8.pixelize import srgb_to_oklab

        def contrast(im: Image.Image) -> float:
            a = _arr(im)
            lum = srgb_to_oklab(a[..., :3][a[..., 3] == 255].astype(float))[:, 0]
            return float(lum.max() - lum.min())

        for style in ui.UI_STYLES:
            normal, _ = ui.generate_ui_image("button", SNES, style=style, state="normal")
            disabled, _ = ui.generate_ui_image("button", SNES, style=style, state="disabled")
            self.assertLess(contrast(disabled), contrast(normal), style)
            self.assertNotIn((0, 0, 0, 255), _colors(disabled))


class HealthBarTests(unittest.TestCase):
    def test_frame_and_fill_exist_with_side_margins(self):
        self.assertEqual(ui.HEALTH_BAR_STATES, ("frame", "fill"))
        self.assertEqual([s for _, s in ui.ui_pieces(["health_bar"])], ["frame", "fill"])
        for pal in (None, SNES, DMG):
            for style in ui.UI_STYLES:
                with self.subTest(style=style, palette=pal):
                    frame, fm = ui.generate_ui_image("health_bar", pal, style=style, state="frame")
                    fill, lm = ui.generate_ui_image("health_bar", pal, style=style, state="fill")
                    self.assertEqual(frame.size, fill.size)
                    for meta in (fm, lm):
                        self.assertGreaterEqual(meta["margins"]["left"], 1)
                        self.assertGreaterEqual(meta["margins"]["right"], 1)
                        self.assertLess(meta["margins"]["left"] + meta["margins"]["right"], frame.width)
                        self.assertLess(meta["margins"]["top"] + meta["margins"]["bottom"], frame.height)
                    # the frame keeps its vertical margins minimal (just the bezel)
                    self.assertLessEqual(fm["margins"]["top"], 3)
                    self.assertLessEqual(fm["margins"]["bottom"], 3)
                    self.assertNotEqual(frame.tobytes(), fill.tobytes())

    def test_fill_sits_inside_the_trough(self):
        for style in ui.UI_STYLES:
            with self.subTest(style=style):
                ramp = ui.ui_ramp(SNES, style=style)  # BC19: per-style material ramps
                frame, fm = ui.generate_ui_image("health_bar", SNES, style=style, state="frame")
                fill, lm = ui.generate_ui_image("health_bar", SNES, style=style, state="fill")
                fa, la = _arr(frame), _arr(fill)
                trough = (fa[..., :3] == ramp["ink"]).all(axis=-1) & (fa[..., 3] == 255)
                bar = la[..., 3] == 255
                self.assertTrue(bar.any())
                c = fm["content"]
                inside = np.zeros_like(bar)
                inside[c["top"]:frame.height - c["bottom"], c["left"]:frame.width - c["right"]] = True
                self.assertFalse((bar & ~inside).any(), "fill leaks onto the bezel")
                # a solid dark field; where the outline shares the trough's color (D5) a chamfered corner pixel
                # takes the trim's color instead of touching the outline on a diagonal (no checkerboard)
                ys, xs = np.nonzero(inside & ~trough)
                corners = {(c["top"], c["left"]), (c["top"], frame.width - c["right"] - 1),
                           (frame.height - c["bottom"] - 1, c["left"]),
                           (frame.height - c["bottom"] - 1, frame.width - c["right"] - 1)}
                self.assertLessEqual({(int(y), int(x)) for y, x in zip(ys, xs)}, corners,
                                     "trough is not a solid dark field")
                self.assertEqual(lm["content"], fm["content"])
                # bright fill with a top highlight stripe
                colors = {tuple(int(v) for v in px) for px in la[bar][:, :3]}
                self.assertIn(ramp["bar"], colors)
                self.assertIn(ramp["bar_highlight"], colors)
                rows = np.flatnonzero(bar.any(axis=1))
                stripe = la[rows[0]:rows[0] + 2][..., :3]
                self.assertTrue((stripe == ramp["bar_highlight"]).all(axis=-1).any())

    def test_partial_fill_composites_cleanly(self):
        for style in ui.UI_STYLES:
            frame, fm = ui.generate_ui_image("health_bar", SNES, style=style, state="frame")
            fill, lm = ui.generate_ui_image("health_bar", SNES, style=style, state="fill")
            wide = ui.render_nine_slice(frame, fm["margins"], (80, frame.height))
            for bar_w in (lm["min_size"][0], 30, 80):
                part = ui.render_nine_slice(fill, lm["margins"], (bar_w, fill.height))
                both = wide.copy()
                both.alpha_composite(part, (0, 0))
                self.assertTrue(lint_image(both, palette=SNES)["pass"], (style, bar_w))
                np.testing.assert_array_equal(_arr(both)[..., 3], _arr(wide)[..., 3])


class NineSliceTests(unittest.TestCase):
    TARGETS = {"small": None, "wide": (96, 40), "tall": (36, 120)}

    def _check(self, src: Image.Image, margins: dict, size: tuple[int, int], tile: bool) -> Image.Image:
        out = ui.render_nine_slice(src, margins, size, tile_edges=tile)
        self.assertEqual(out.size, size)
        self.assertEqual(out.mode, "RGBA")
        s, o = _arr(src), _arr(out)
        left, top, right, bottom = (margins[k] for k in SIDES)
        h, w = o.shape[:2]
        # corners are copied pixel-for-pixel
        np.testing.assert_array_equal(o[:top, :left], s[:top, :left])
        np.testing.assert_array_equal(o[:top, w - right:], s[:top, s.shape[1] - right:])
        np.testing.assert_array_equal(o[h - bottom:, :left], s[s.shape[0] - bottom:, :left])
        np.testing.assert_array_equal(o[h - bottom:, w - right:], s[s.shape[0] - bottom:, s.shape[1] - right:])
        # zero new colors, binary alpha preserved
        self.assertLessEqual(_colors(out), _colors(src))
        self.assertTrue(_binary_alpha(out))
        return out

    def test_three_target_sizes_for_every_piece(self):
        for kind, style, state in _nine_slice_pieces():
            src, meta = _piece(kind, SNES, style, state)
            m = meta["margins"]
            for label, size in self.TARGETS.items():
                size = size or tuple(meta["min_size"])
                with self.subTest(kind=kind, style=style, state=state, target=label):
                    for tile in (True, False):
                        out = self._check(src, m, size, tile)
                        if label == "small" and (kind, state) in SLIDER_FILLS:
                            self.assertFalse(_arr(out)[..., 3].any())   # a zero-length fill: nothing drawn
                        else:
                            self.assertTrue(lint_image(out, palette=SNES)["pass"])

    def test_identity_at_source_size(self):
        for kind, style, state in _all_pieces():
            src, meta = _piece(kind, SNES, style, state)
            for tile in (True, False):
                out = ui.render_nine_slice(src, meta["margins"], src.size, tile)
                self.assertEqual(out.tobytes(), src.tobytes(), (kind, style, state, tile))

    def test_generated_pieces_are_stretch_safe(self):
        """Edges / center are axis-uniform: tiling == stretching == generating at the target size."""
        for kind, style, state in _nine_slice_pieces():
            src, meta = _piece(kind, SNES, style, state)
            for size in ((97, 41), (35, 121), (meta["min_size"][0] + 1, meta["min_size"][1] + 1)):
                with self.subTest(kind=kind, style=style, state=state, size=size):
                    tiled = ui.render_nine_slice(src, meta["margins"], size, True)
                    stretched = ui.render_nine_slice(src, meta["margins"], size, False)
                    direct, dmeta = ui.generate_ui_image(kind, SNES, size, style, state)
                    self.assertEqual(tiled.tobytes(), stretched.tobytes())
                    self.assertEqual(tiled.tobytes(), direct.tobytes())
                    self.assertEqual(dmeta["margins"], meta["margins"])

    def test_margins_are_tight(self):
        """One pixel less on any side would cut into a corner decoration.

        Round 2: the `field` / `button_face` roles are solved per palette and can share a colour with a frame role
        on one palette (the selected tab's face == its right bevel on SNES; the slider fill's lit top == its body),
        so a side counts as tight when one pixel less changes the render on one of three palettes."""
        def changed(kind, style, state, side, pal) -> bool:
            src, meta = _piece(kind, pal, style, state)
            big = (src.width + 9, src.height + 9)
            want = ui.generate_ui_image(kind, pal, big, style, state)[0].tobytes()
            looser = dict(meta["margins"], **{side: meta["margins"][side] - 1})
            return ui.render_nine_slice(src, looser, big).tobytes() != want

        for kind, style, state in _nine_slice_pieces():
            meta = _piece(kind, SNES, style, state)[1]
            for side in SIDES:
                if meta["margins"][side] == 0:
                    continue  # an open edge (the selected tab's bottom) has no margin to loosen
                self.assertTrue(any(changed(kind, style, state, side, pal) for pal in (SNES, None, DMG)),
                                (kind, style, state, side))

    @staticmethod
    def _patterned() -> tuple[Image.Image, dict]:
        """7x6 source whose center columns / rows all differ, so tile and stretch are observable."""
        a = np.zeros((6, 7, 4), dtype=np.uint8)
        for y in range(6):
            for x in range(7):
                a[y, x] = (40 * x, 40 * y, 200, 255)
        a[0, 0] = a[0, 6] = a[5, 0] = a[5, 6] = (0, 0, 0, 0)
        return Image.fromarray(a), {"left": 2, "top": 1, "right": 2, "bottom": 2}

    def test_tile_repeats_and_crops_the_center(self):
        src, m = self._patterned()
        s = _arr(src)
        out = _arr(self._check(src, m, (12, 9), True))
        xs = [0, 1, 2, 3, 4, 2, 3, 4, 2, 3, 5, 6]      # center cols 2..4 tiled over 8 px, last tile cropped
        ys = [0, 1, 2, 3, 1, 2, 3, 4, 5]               # center rows 1..3 tiled over 6 px
        np.testing.assert_array_equal(out, s[np.ix_(ys, xs)])

    def test_stretch_is_nearest_neighbour(self):
        src, m = self._patterned()
        s = _arr(src)
        out = _arr(self._check(src, m, (10, 12), False))
        xs = [0, 1, 2, 2, 3, 3, 4, 4, 5, 6]            # 3 center cols -> 6 px, each doubled
        ys = [0, 1, 1, 1, 2, 2, 2, 3, 3, 3, 4, 5]      # 3 center rows -> 9 px, each tripled
        np.testing.assert_array_equal(out, s[np.ix_(ys, xs)])
        shrunk = _arr(self._check(src, m, (5, 4), False))   # center squeezed to a single row / column
        np.testing.assert_array_equal(shrunk, s[np.ix_([0, 2, 4, 5], [0, 1, 3, 5, 6])])

    def test_minimum_size_keeps_only_corners(self):
        src, m = self._patterned()
        s = _arr(src)
        out = _arr(self._check(src, m, (4, 3), True))
        np.testing.assert_array_equal(out, s[np.ix_([0, 4, 5], [0, 1, 5, 6])])

    def test_too_small_target_raises(self):
        src, meta = ui.generate_ui_image("panel", SNES)
        mw, mh = meta["min_size"]
        for size in ((mw - 1, 40), (40, mh - 1), (1, 1)):
            with self.assertRaises(ValueError):
                ui.render_nine_slice(src, meta["margins"], size)
        with self.assertRaises(ValueError):
            ui.render_nine_slice(src, meta["margins"], (0, 40))
        ui.render_nine_slice(src, meta["margins"], (mw, mh))  # the exact minimum is fine

    def test_bad_margins_raise(self):
        src, _ = self._patterned()
        ok = {"left": 2, "top": 1, "right": 2, "bottom": 2}
        for bad in (
            {"left": 2, "top": 1, "right": 2},                       # missing side
            dict(ok, extra=1),                                       # unknown key
            dict(ok, left=-1),                                       # negative
            dict(ok, left=1.5),                                      # not an integer
            dict(ok, left=True),                                     # bool is not a margin
            dict(ok, left=6),                                        # wider than the image
            dict(ok, top=5),                                         # taller than the image
            (1, 2, 3), "2,1,2,2", None,
        ):
            with self.subTest(margins=bad):
                with self.assertRaises(ValueError):
                    ui.render_nine_slice(src, bad, (20, 20))
        # margins covering a whole axis cannot grow along it, but still render at the exact size
        full = {"left": 4, "top": 1, "right": 3, "bottom": 2}
        with self.assertRaises(ValueError):
            ui.render_nine_slice(src, full, (20, 9))
        self.assertEqual(ui.render_nine_slice(src, full, (7, 9)).size, (7, 9))

    def test_tuple_margins_and_non_rgba_input(self):
        src, m = self._patterned()
        a = ui.render_nine_slice(src, m, (15, 11))
        b = ui.render_nine_slice(src, (2, 1, 2, 2), (15, 11))
        self.assertEqual(a.tobytes(), b.tobytes())
        rgb = ui.render_nine_slice(src.convert("RGB"), m, (15, 11))
        self.assertEqual(rgb.mode, "RGBA")
        self.assertTrue((_arr(rgb)[..., 3] == 255).all())

    def test_does_not_mutate_the_source(self):
        src, meta = ui.generate_ui_image("dialog_box", SNES)
        before = src.tobytes()
        ui.render_nine_slice(src, meta["margins"], (100, 60))
        self.assertEqual(src.tobytes(), before)


class GodotTextTests(unittest.TestCase):
    M = {"left": 4, "top": 5, "right": 6, "bottom": 7}

    def test_stylebox_text(self):
        text = ui.build_godot_stylebox("res://assets/ui_panel.png", self.M, {"left": 8, "top": 9, "right": 10, "bottom": 11})
        lines = text.splitlines()
        # BC13: the texture is wrapped in a nearest-filtered CanvasTexture (crisp in any project) and the
        # 9-slice edges STRETCH by default (seam-free at any size).
        self.assertEqual(lines[0], '[gd_resource type="StyleBoxTexture" load_steps=3 format=3]')
        self.assertIn('[ext_resource type="Texture2D" path="res://assets/ui_panel.png" id="1_texture"]', lines)
        self.assertIn('[sub_resource type="CanvasTexture" id="CanvasTexture_nearest"]', lines)
        self.assertIn('diffuse_texture = ExtResource("1_texture")', lines)
        self.assertIn("texture_filter = 1", lines)
        self.assertIn("[resource]", lines)
        self.assertIn('texture = SubResource("CanvasTexture_nearest")', lines)
        for side, tex, con in zip(SIDES, (4, 5, 6, 7), (8, 9, 10, 11)):
            self.assertIn(f"texture_margin_{side} = {tex}.0", lines)
            self.assertIn(f"content_margin_{side} = {con}.0", lines)
        self.assertIn("axis_stretch_horizontal = 0", lines)
        self.assertIn("axis_stretch_vertical = 0", lines)
        self.assertTrue(text.endswith("\n"))
        # tile_edges=True / nearest=False keep the v1 forms (TILE edges, a plain Texture2D reference).
        v1 = ui.build_godot_stylebox("res://p.png", self.M, tile_edges=True, nearest=False).splitlines()
        self.assertEqual(v1[0], '[gd_resource type="StyleBoxTexture" load_steps=2 format=3]')
        self.assertIn('texture = ExtResource("1_texture")', v1)
        self.assertIn("axis_stretch_horizontal = 1", v1)
        self.assertIn("axis_stretch_vertical = 1", v1)

    def test_stylebox_stretch_and_default_content(self):
        text = ui.build_godot_stylebox("res://p.png", (1, 2, 3, 4), tile_edges=False)
        self.assertIn("axis_stretch_horizontal = 0", text)
        self.assertIn("axis_stretch_vertical = 0", text)
        for side, v in zip(SIDES, (1, 2, 3, 4)):
            self.assertIn(f"texture_margin_{side} = {v}.0", text)
            self.assertIn(f"content_margin_{side} = {v}.0", text)

    def test_stylebox_validation(self):
        for bad in ("/abs/p.png", "res://", 'res://a"b.png', "res://a\nb.png", None):
            with self.assertRaises(ValueError):
                ui.build_godot_stylebox(bad, self.M)
        for ok in ("assets/p.png", "../ui/p.png"):  # BC13: relative to the .tres
            self.assertIn(f'path="{ok}"', ui.build_godot_stylebox(ok, self.M))
        with self.assertRaises(ValueError):
            ui.build_godot_stylebox("res://p.png", {"left": 1})
        with self.assertRaises(ValueError):
            ui.build_godot_stylebox("res://p.png", self.M, content={"left": -1, "top": 0, "right": 0, "bottom": 0})

    def test_theme_text(self):
        text = ui.build_godot_theme(
            "hud",
            {
                "Button/normal": "ui_button_normal_stylebox.tres",
                "Button/hover": "ui_button_hover_stylebox.tres",
                "Panel/panel": "ui_panel_stylebox.tres",
                "PanelContainer/panel": "ui_panel_stylebox.tres",
                "ProgressBar/styles/fill": "res://bars/fill.tres",
                "SlotFrame/panel": "ui_slot_frame_stylebox.tres",
            },
            res_prefix="res://ui/",
            variations={"SlotFrame": "PanelContainer"},
        )
        lines = text.splitlines()
        # the shared panel stylebox is one ext_resource: 5 unique resources + the theme itself
        self.assertEqual(lines[0], '[gd_resource type="Theme" load_steps=6 format=3]')
        ext = [ln for ln in lines if ln.startswith("[ext_resource")]
        self.assertEqual(len(ext), 5)
        self.assertIn('[ext_resource type="StyleBox" path="res://ui/ui_button_normal_stylebox.tres" id="1_Button_normal"]', ext)
        self.assertIn('[ext_resource type="StyleBox" path="res://bars/fill.tres" id="4_ProgressBar_fill"]', ext)
        self.assertIn('resource_name = "hud"', lines)
        self.assertIn('Button/styles/normal = ExtResource("1_Button_normal")', lines)
        self.assertIn('Button/styles/hover = ExtResource("2_Button_hover")', lines)
        self.assertIn('Panel/styles/panel = ExtResource("3_Panel_panel")', lines)
        self.assertIn('PanelContainer/styles/panel = ExtResource("3_Panel_panel")', lines)
        self.assertIn('ProgressBar/styles/fill = ExtResource("4_ProgressBar_fill")', lines)
        self.assertIn('SlotFrame/base_type = &"PanelContainer"', lines)
        self.assertLess(lines.index("[resource]"), lines.index('Button/styles/normal = ExtResource("1_Button_normal")'))

    def test_theme_root_prefix(self):
        text = ui.build_godot_theme("ui", {"Panel/panel": "p.tres"}, res_prefix="res://")
        self.assertIn('path="res://p.tres"', text)

    def test_theme_validation(self):
        ok = {"Panel/panel": "p.tres"}
        with self.assertRaises(ValueError):
            ui.build_godot_theme("ui", {})
        with self.assertRaises(ValueError):
            ui.build_godot_theme("", ok)
        with self.assertRaises(ValueError):
            ui.build_godot_theme("ui", ok, res_prefix="assets")
        for key in ("Panel", "Panel/a/b/c", "Pan el/panel", "Panel/pa\"nel", 3):
            with self.assertRaises(ValueError):
                ui.build_godot_theme("ui", {key: "p.tres"})
        for target in ("", 'a"b.tres', "a\nb.tres", None):
            with self.assertRaises(ValueError):
                ui.build_godot_theme("ui", {"Panel/panel": target})
        with self.assertRaises(ValueError):
            ui.build_godot_theme("ui", ok, variations={"Slot Frame": "PanelContainer"})


class GenerateUiTests(unittest.TestCase):
    PIECES = [
        "dialog_box", "panel", "button_normal", "button_hover", "button_pressed", "button_disabled",
        "slot_frame", "health_bar_frame", "health_bar_fill",
        # round 2 (T4): check boxes, slider, tabs, tooltip, cursor
        "checkbox_unchecked", "checkbox_checked", "checkbox_unchecked_hover", "checkbox_checked_hover",
        "checkbox_unchecked_disabled", "checkbox_checked_disabled", "checkbox_radio_unchecked",
        "checkbox_radio_checked", "checkbox_radio_unchecked_disabled", "checkbox_radio_checked_disabled",
        "slider_track", "slider_fill", "slider_fill_hover", "slider_grabber", "slider_grabber_hover",
        "slider_grabber_disabled", "tab_selected", "tab_unselected", "tab_hover", "tab_disabled", "tooltip", "cursor",
    ]
    # icons ship as a nearest-filtered CanvasTexture `<name>_<piece>_texture.tres`, not a 9-slice stylebox
    ICONS = [p for p in PIECES if p.startswith(("checkbox_", "slider_grabber", "cursor"))]

    def test_full_kit_outputs(self):
        with tempfile.TemporaryDirectory() as td:
            out = os.path.join(td, "kit")
            r = ui.generate_ui(ui.UI_KINDS, out, SNES, style="rounded", name="hud")
            self.assertEqual(list(r["piece_meta"]), self.PIECES)
            self.assertEqual(len(self.PIECES), PIECE_COUNT)
            self.assertEqual(set(self.ICONS), {ui.piece_key(k, st) for k, st in ui.ICON_PIECES})
            self.assertEqual(r["kinds"], list(ui.UI_KINDS))
            self.assertEqual(r["style"], "rounded")
            self.assertEqual(r["lint"], {"pass": True, "failed": {}})
            nine = [p for p in self.PIECES if p not in self.ICONS]
            expect = {f"hud_{p}.png" for p in self.PIECES} | {f"hud_{p}_stylebox.tres" for p in nine}
            expect |= {f"hud_{p}_texture.tres" for p in self.ICONS}
            expect |= {"hud_ui.json", "hud_theme.tres"}
            # BC13: the built-in pixel font (a white tint mask the Theme colors), the Button focus ring and a
            # themed health-bar scene ship with the kit; round 2 adds the empty CheckBox stylebox (the box is
            # an icon) and the mock-screen preview scene.
            expect |= {"hud_font.png", "hud_font.fnt", "hud_button_focus_stylebox.tres", "hud_health_bar.tscn",
                       "hud_checkbox_empty.tres", "hud_preview.tscn"}
            self.assertEqual(set(os.listdir(out)), expect)
            self.assertEqual({os.path.basename(f) for f in r["files"]}, expect)
            self.assertEqual(len(r["files"]), len(expect))
            for f in r["files"]:
                self.assertTrue(os.path.isfile(f), f)

            for key in self.PIECES:
                entry = r["piece_meta"][key]
                with Image.open(os.path.join(out, entry["image"])) as im:
                    self.assertEqual(list(im.size), entry["size"])
                    self.assertTrue(lint_image(im, palette=SNES)["pass"])
                if key in self.ICONS:
                    self.assertIs(entry["nine_slice"], False)
                    self.assertEqual(entry["texture"], f"hud_{key}_texture.tres")
                    self.assertNotIn("stylebox", entry)
                    tres = _read(os.path.join(out, entry["texture"])).decode()
                    self.assertTrue(tres.startswith('[gd_resource type="CanvasTexture"'), key)
                    self.assertIn(f'[ext_resource type="Texture2D" path="hud_{key}.png" id="1_texture"]', tres)
                    self.assertIn("texture_filter = 1", tres)  # nearest
                    continue
                self.assertIs(entry["nine_slice"], True)
                tres = _read(os.path.join(out, entry["stylebox"])).decode()
                self.assertIn(f'path="hud_{key}.png"', tres)  # BC13: relative to the stylebox
                self.assertEqual(r["godot"]["texture_res_paths"][key], f"hud_{key}.png")
                for side in SIDES:
                    self.assertIn(f"texture_margin_{side} = {entry['margins'][side]}.0", tres)
                    self.assertIn(f"content_margin_{side} = {entry['content'][side]}.0", tres)
                self.assertIn("axis_stretch_horizontal = 0", tres)  # BC13: STRETCH
                self.assertIn('texture = SubResource("CanvasTexture_nearest")', tres)

            manifest = json.loads(_read(r["json"]))
            self.assertEqual(manifest["format"], "mode8-ui-kit")
            self.assertEqual(manifest["format_version"], ui.UI_MANIFEST_VERSION)
            self.assertEqual(ui.UI_MANIFEST_VERSION, 3)  # round 2: new kinds, text colors, studs
            self.assertEqual(manifest["text_colors"], r["text_colors"])
            self.assertEqual(set(r["text_colors"]), {"text", "button", "button_pressed", "disabled", "accent"})
            self.assertIs(manifest["studs"], False)  # bevel corner studs are opt-in
            self.assertEqual(manifest["mode8_version"], mode8.__version__)
            self.assertEqual(manifest["name"], "hud")
            self.assertEqual(manifest["style"], "rounded")
            self.assertEqual(manifest["palette"], "snes_16bit_overworld.gpl")
            self.assertEqual(manifest["pieces"], r["piece_meta"])
            for key in self.PIECES:
                extra = ({"image", "texture"} | ({"hotspot"} if key == "cursor" else set())) if key in self.ICONS \
                    else {"image", "stylebox"}
                self.assertEqual(set(manifest["pieces"][key]), META_KEYS | extra)
            self.assertEqual(manifest["godot"]["theme"], "hud_theme.tres")
            self.assertEqual(manifest["godot"]["theme_items"], r["godot"]["theme_items"])
            self.assertIsNone(manifest["godot"]["res_prefix"])  # relative mode
            self.assertEqual(r["godot"]["font"], {"file": "hud_font.fnt", "res_path": "hud_font.fnt", "size": 9,
                                                  "builtin": True, "tinted": True})
            self.assertEqual(manifest["godot"]["font"]["file"], "hud_font.fnt")
            self.assertEqual(r["godot"]["scenes"], {"health_bar": os.path.join(out, "hud_health_bar.tscn"),
                                                    "preview": os.path.join(out, "hud_preview.tscn")})

            theme = _read(r["godot"]["theme"]).decode()
            for item, tres_name in r["godot"]["theme_items"].items():
                ctype, sb = item.split("/")
                self.assertRegex(theme, rf'(?m)^{ctype}/styles/{sb} = ExtResource\("\d+_\w+"\)$')
                self.assertIn(f'path="{tres_name}"', theme)
            self.assertIn('[ext_resource type="FontFile" path="hud_font.fnt"', theme)
            self.assertIn("default_font_size = 9", theme)
            for item in ("Button/normal", "Button/hover", "Button/pressed", "Button/disabled", "Button/focus",
                         "Panel/panel", "PanelContainer/panel", "ProgressBar/background", "ProgressBar/fill",
                         # round 2: the new controls
                         "HSlider/slider", "HSlider/grabber_area", "TabBar/tab_selected", "TabContainer/panel",
                         "TooltipPanel/panel", "CheckBox/normal"):
                self.assertIn(item, r["godot"]["theme_items"])
            self.assertEqual(r["godot"]["theme_items"]["CheckBox/normal"], "hud_checkbox_empty.tres")
            for icon, tres_name in r["godot"]["theme_icons"].items():
                ctype, name = icon.split("/")
                self.assertRegex(theme, rf'(?m)^{ctype}/icons/{name} = ExtResource\("\d+_\w+"\)$')
                self.assertIn(f'path="{tres_name}"', theme)
            self.assertEqual(r["godot"]["theme_icons"]["CheckBox/checked"], "hud_checkbox_checked_texture.tres")
            self.assertEqual(r["godot"]["theme_items"]["Button/hover"], "hud_button_hover_stylebox.tres")
            self.assertEqual(r["godot"]["theme_items"]["ProgressBar/fill"], "hud_health_bar_fill_stylebox.tres")
            self.assertIn('SlotFrame/base_type = &"PanelContainer"', theme)
            self.assertIn('DialogBox/base_type = &"PanelContainer"', theme)

    def test_byte_identical_across_runs_and_no_local_paths(self):
        with tempfile.TemporaryDirectory() as td:
            outs = []
            for run in ("a", "b"):
                out = os.path.join(td, run, "kit")
                sheet = os.path.join(td, run, "sheet.png")
                r = ui.generate_ui("all", out, DMG, style="scifi", sheet=sheet)
                outs.append((out, sheet, r))
            (out_a, sheet_a, ra), (out_b, sheet_b, rb) = outs
            names = sorted(os.listdir(out_a))
            self.assertEqual(names, sorted(os.listdir(out_b)))
            # each piece: png + stylebox (icons: CanvasTexture); + json, theme, font png/fnt, focus stylebox, the
            # empty CheckBox stylebox, health-bar and preview scenes
            self.assertEqual(len(names), PIECE_COUNT * 2 + 2 + 6)
            for n in names:
                self.assertEqual(_read(os.path.join(out_a, n)), _read(os.path.join(out_b, n)), n)
            self.assertEqual(_read(sheet_a), _read(sheet_b))
            self.assertEqual(ra["piece_meta"], rb["piece_meta"])
            for n in names:
                if n.endswith((".json", ".tres", ".tscn", ".fnt")):
                    text = _read(os.path.join(out_a, n)).decode()
                    self.assertNotIn(td, text, n)
                    self.assertNotIn(str(REPO_ROOT), text, n)
                    self.assertNotIn(os.sep + "tmp", text, n)

    def test_files_match_in_memory_images(self):
        with tempfile.TemporaryDirectory() as td:
            r = ui.generate_ui(["button", "panel"], td, SNES, style="flat", formats=["png"])
            self.assertEqual(r["formats"], ["png"])
            self.assertNotIn("godot", r)
            self.assertNotIn("json", r)
            self.assertEqual(len(os.listdir(td)), 5)
            for key, path in r["pieces"].items():
                kind = "button" if key.startswith("button") else key
                state = key[len("button_"):] if key.startswith("button") else None
                im, _ = ui.generate_ui_image(kind, SNES, style="flat", state=state)
                with Image.open(path) as disk:
                    self.assertEqual(disk.convert("RGBA").tobytes(), im.tobytes())
                self.assertEqual(_read(path), _png_bytes(im))

    def test_kinds_and_formats_normalisation(self):
        with tempfile.TemporaryDirectory() as td:
            r = ui.generate_ui("panel, slot_frame", os.path.join(td, "a"), formats="json")
            self.assertEqual(r["kinds"], ["panel", "slot_frame"])
            self.assertEqual(os.listdir(os.path.join(td, "a")), ["ui_ui.json"])
            self.assertIsNone(json.loads(_read(r["json"]))["palette"])
            self.assertNotIn("godot", json.loads(_read(r["json"])))
            # godot alone still writes the textures its styleboxes reference
            # (plus the Theme's built-in font, BC13)
            g = ui.generate_ui("slot_frame", os.path.join(td, "b"), formats=("godot",), godot_res_prefix="res://")
            self.assertEqual(sorted(os.listdir(os.path.join(td, "b"))),
                             ["ui_font.fnt", "ui_font.png", "ui_slot_frame.png", "ui_slot_frame_stylebox.tres",
                              "ui_theme.tres"])
            self.assertIn('path="res://ui_slot_frame.png"', _read(g["godot"]["styleboxes"]["slot_frame"]).decode())
            # theme_items hold exactly the strings written into the Theme (BC13)
            self.assertEqual(g["godot"]["theme_items"], {"SlotFrame/panel": "res://ui_slot_frame_stylebox.tres"})
            # font=None: the v1 kit without a font
            nf = ui.generate_ui("slot_frame", os.path.join(td, "nf"), formats=("godot",), font=None)
            self.assertEqual(sorted(os.listdir(os.path.join(td, "nf"))),
                             ["ui_slot_frame.png", "ui_slot_frame_stylebox.tres", "ui_theme.tres"])
            self.assertIsNone(nf["godot"]["font"])
            self.assertEqual(nf["godot"]["theme_items"], {"SlotFrame/panel": "ui_slot_frame_stylebox.tres"})
            self.assertEqual(g["godot"]["variations"], {"SlotFrame": "PanelContainer"})
            # duplicates collapse, order is kept
            d = ui.generate_ui(["panel", "button", "panel"], os.path.join(td, "c"), formats=["png"])
            self.assertEqual(d["kinds"], ["panel", "button"])

    def test_custom_size(self):
        with tempfile.TemporaryDirectory() as td:
            r = ui.generate_ui("panel", td, SNES, size=(64, 40))
            self.assertEqual(r["piece_meta"]["panel"]["size"], [64, 40])
            with Image.open(r["pieces"]["panel"]) as im:
                self.assertEqual(im.size, (64, 40))

    def test_invalid_arguments_write_nothing(self):
        with tempfile.TemporaryDirectory() as td:
            out = os.path.join(td, "never")
            for kwargs in (
                {"kinds": "scrollbar"}, {"kinds": []}, {"kinds": "panel", "style": "glass"},
                {"kinds": "panel", "formats": ["png", "svg"]}, {"kinds": "panel", "name": "../x"},
                {"kinds": "panel", "name": ""}, {"kinds": "panel", "godot_res_prefix": "assets"},
                {"kinds": "panel", "size": (4, 4)}, {"kinds": "panel", "margins": (4, 4, 4, 4)},
                {"kinds": "panel", "source": os.path.join(td, "missing.png")},
            ):
                with self.subTest(kwargs=kwargs):
                    with self.assertRaises(ValueError):
                        ui.generate_ui(out_dir=out, **kwargs)
            self.assertFalse(os.path.exists(out))


class SourceReexportTests(unittest.TestCase):
    """Hand-edited PNG + margins -> PNG copy, 9-slice JSON and StyleBoxTexture."""

    def _hand_edited(self, td: str) -> tuple[str, dict, tuple[int, int, int]]:
        im, meta = ui.generate_ui_image("panel", SNES, style="bevel")
        ramp = ui.ui_ramp(SNES)
        px = im.load()
        for x in range(1, 4):          # the artist paints a gem into the top-left corner
            px[x, 1] = (*ramp["accent"], 255)
            px[1, x] = (*ramp["accent"], 255)
        src = os.path.join(td, "art", "my_panel.png")
        os.makedirs(os.path.dirname(src))
        im.save(src)
        return src, meta, ramp["accent"]

    def test_reexport_with_tuple_margins(self):
        with tempfile.TemporaryDirectory() as td:
            src, meta, accent = self._hand_edited(td)
            out = os.path.join(td, "out")
            m = meta["margins"]
            r = ui.generate_ui("panel", out, SNES, name="hud", source=src,
                               margins=(m["left"], m["top"], m["right"], m["bottom"]))
            self.assertEqual(sorted(os.listdir(out)), ["hud_panel.png", "hud_panel_stylebox.tres", "hud_panel_ui.json"])
            self.assertEqual(sorted(r["files"]), sorted(os.path.join(out, n) for n in os.listdir(out)))
            entry = r["piece_meta"]["panel"]
            self.assertEqual(entry["margins"], m)
            self.assertEqual(entry["content"], m)
            self.assertEqual(entry["size"], [32, 32])
            self.assertEqual(entry["min_size"], meta["min_size"])
            self.assertEqual((entry["kind"], entry["state"], entry["style"]), ("panel", None, None))
            self.assertTrue(r["source"]["copied"])
            self.assertEqual(r["lint"], {"pass": True, "failed": {}})
            with Image.open(r["pieces"]["panel"]) as copy, Image.open(src) as orig:
                self.assertEqual(copy.convert("RGBA").tobytes(), orig.convert("RGBA").tobytes())
                self.assertEqual(copy.getpixel((2, 1))[:3], accent)   # the hand edit survived
            tres = _read(r["godot"]["styleboxes"]["panel"]).decode()
            self.assertIn('path="hud_panel.png"', tres)  # BC13: relative to the stylebox
            for side in SIDES:
                self.assertIn(f"texture_margin_{side} = {m[side]}.0", tres)
            self.assertIsNone(r["godot"]["theme"])
            manifest = json.loads(_read(r["json"]))
            self.assertEqual(manifest["source"], "my_panel.png")
            self.assertEqual(manifest["pieces"]["panel"]["margins"], m)
            self.assertEqual(manifest["pieces"]["panel"]["image"], "hud_panel.png")
            self.assertEqual(manifest["pieces"]["panel"]["stylebox"], "hud_panel_stylebox.tres")
            self.assertNotIn(td, _read(r["json"]).decode())
            # the hand-edited corner stays pixel-exact when the re-exported piece is 9-sliced
            with Image.open(r["pieces"]["panel"]) as copy:
                big = ui.render_nine_slice(copy, entry["margins"], (70, 50))
            self.assertEqual(big.getpixel((2, 1))[:3], accent)
            self.assertTrue(lint_image(big, palette=SNES)["pass"])

    def test_reexport_in_place_with_dict_margins_and_state(self):
        with tempfile.TemporaryDirectory() as td:
            kit = ui.generate_ui("button", td, SNES)
            hover = kit["pieces"]["button_hover"]
            with Image.open(hover) as im:
                edited = im.convert("RGBA")
            edited.putpixel((5, 5), (*ui.ui_ramp(SNES)["accent"], 255))
            edited.save(hover)
            before = _read(hover)
            margins = {"left": 5, "top": 4, "right": 5, "bottom": 6}
            r = ui.generate_ui("button_hover", td, SNES, source=hover, margins=margins, formats=("png", "godot"))
            self.assertFalse(r["source"]["copied"])
            self.assertEqual(_read(hover), before)                     # same file: never rewritten
            self.assertEqual((r["piece_meta"]["button_hover"]["kind"], r["piece_meta"]["button_hover"]["state"]),
                             ("button", "hover"))
            tres = _read(os.path.join(td, "ui_button_hover_stylebox.tres")).decode()
            self.assertIn("texture_margin_bottom = 6.0", tres)
            self.assertIn("texture_margin_left = 5.0", tres)
            # the kit theme still points at the stylebox that was just rewritten
            self.assertIn("ui_button_hover_stylebox.tres", _read(kit["godot"]["theme"]).decode())
            self.assertNotIn("json", r)

    def test_reexport_is_deterministic(self):
        with tempfile.TemporaryDirectory() as td:
            src, meta, _ = self._hand_edited(td)
            blobs = []
            for run in ("a", "b"):
                out = os.path.join(td, run)
                ui.generate_ui("panel", out, source=src, margins=meta["margins"])
                blobs.append({n: _read(os.path.join(out, n)) for n in sorted(os.listdir(out))})
            self.assertEqual(blobs[0], blobs[1])

    def test_margins_must_fit_the_source(self):
        with tempfile.TemporaryDirectory() as td:
            src, _, _ = self._hand_edited(td)
            out = os.path.join(td, "out")
            for bad in ((16, 4, 16, 4), (4, 16, 4, 16), (40, 0, 0, 0), (-1, 4, 4, 4), (4, 4, 4), (1.5, 4, 4, 4),
                        {"left": 4, "top": 4}):
                with self.subTest(margins=bad):
                    with self.assertRaises(ValueError):
                        ui.generate_ui("panel", out, source=src, margins=bad)
            with self.assertRaises(ValueError):
                ui.generate_ui("panel", out, source=src)                       # margins missing
            with self.assertRaises(ValueError):
                ui.generate_ui(["panel", "button"], out, source=src, margins=(4, 4, 4, 4))
            with self.assertRaises(ValueError):
                ui.generate_ui("button_glow", out, source=src, margins=(4, 4, 4, 4))
            self.assertFalse(os.path.exists(out))
            ui.generate_ui("panel", out, source=src, margins=(15, 0, 16, 0))   # 1px center is enough

    def test_reexport_reports_off_palette_art(self):
        with tempfile.TemporaryDirectory() as td:
            src = os.path.join(td, "bad.png")
            Image.new("RGBA", (16, 16), (255, 0, 255, 128)).save(src)
            r = ui.generate_ui("slot_frame", os.path.join(td, "out"), SNES, source=src, margins=(2, 2, 2, 2))
            self.assertFalse(r["lint"]["pass"])
            self.assertIn("alpha", r["lint"]["failed"]["slot_frame"])
            self.assertIn("palette", r["lint"]["failed"]["slot_frame"])


class ContactSheetTests(unittest.TestCase):
    def test_sheet_is_a_valid_png(self):
        with tempfile.TemporaryDirectory() as td:
            sheet = os.path.join(td, "sheets", "hud_sheet.png")
            r = ui.generate_ui(ui.UI_KINDS, os.path.join(td, "kit"), SNES, name="hud", sheet=sheet)
            self.assertTrue(os.path.isfile(sheet))
            self.assertIn(sheet, r["files"])
            self.assertEqual(_read(sheet)[:8], b"\x89PNG\r\n\x1a\n")
            with Image.open(sheet) as im:
                im.load()
                self.assertEqual(im.format, "PNG")
                self.assertEqual(list(im.size), r["sheet"]["size"])
                self.assertGreater(im.width, 400)
                self.assertGreater(im.height, 200)
                self.assertLessEqual(im.width, 1600)
                colors = {c[:3] for c in _colors(im)}
            self.assertEqual(r["sheet"]["pieces"], PIECE_COUNT)
            # one stretched preview per 9-sliced kind (not the check box and cursor icons)
            self.assertEqual(r["sheet"]["previews"], len(ui.UI_KINDS) - 2)
            self.assertGreaterEqual(r["sheet"]["scale"], 2)
            # every kit color really shows up on the sheet (pieces are composited unscaled-in-color)
            ramp = ui.ui_ramp(SNES)
            for role in ("ink", "face", "highlight", "accent", "bar"):
                self.assertIn(ramp[role], colors, role)

    def test_sheet_without_kit_files_and_for_source(self):
        with tempfile.TemporaryDirectory() as td:
            sheet = os.path.join(td, "s.png")
            r = ui.generate_ui("health_bar", os.path.join(td, "kit"), DMG, formats=["json"], sheet=sheet)
            self.assertEqual(r["sheet"]["pieces"], 2)
            self.assertEqual(r["sheet"]["previews"], 1)
            with Image.open(sheet) as im:
                self.assertEqual(im.format, "PNG")
            src = os.path.join(td, "panel.png")
            ui.generate_ui_image("panel", DMG)[0].save(src)
            sheet2 = os.path.join(td, "s2.png")
            r2 = ui.generate_ui("panel", os.path.join(td, "re"), DMG, source=src, margins=(4, 4, 4, 4), sheet=sheet2)
            self.assertEqual((r2["sheet"]["pieces"], r2["sheet"]["previews"]), (1, 1))
            with Image.open(sheet2) as im:
                self.assertEqual(im.format, "PNG")


def _godot_bin() -> str | None:
    found = shutil.which("godot") or shutil.which("godot4")
    if found:
        return found
    return "/usr/bin/godot" if os.path.isfile("/usr/bin/godot") else None


_CHECK_GD = """extends SceneTree

var failures := 0

func _margins(sb) -> String:
\treturn "%d,%d,%d,%d" % [int(sb.texture_margin_left), int(sb.texture_margin_top), int(sb.texture_margin_right), int(sb.texture_margin_bottom)]

func _content(sb) -> String:
\treturn "%d,%d,%d,%d" % [int(sb.content_margin_left), int(sb.content_margin_top), int(sb.content_margin_right), int(sb.content_margin_bottom)]

func _expect(label: String, sb, tex_file: String, margins: String, content: String) -> void:
\tvar ok: bool = sb != null and sb is StyleBoxTexture
\tvar png = null
\tif ok:
\t\t# BC13: a nearest-filtered CanvasTexture wraps the PNG; edges STRETCH
\t\tok = sb.texture != null and sb.texture is CanvasTexture and int(sb.texture.texture_filter) == 1
\t\tif ok:
\t\t\tpng = sb.texture.diffuse_texture
\t\tok = ok and png != null and png.resource_path.get_file() == tex_file
\t\tok = ok and _margins(sb) == margins and _content(sb) == content
\t\tok = ok and sb.axis_stretch_horizontal == StyleBoxTexture.AXIS_STRETCH_MODE_STRETCH
\t\tok = ok and sb.axis_stretch_vertical == StyleBoxTexture.AXIS_STRETCH_MODE_STRETCH
\tif ok:
\t\tprint("CHECK %s class=%s tex=%s size=%dx%d margins=%s content=%s" % [label, sb.get_class(), png.resource_path.get_file(), sb.texture.get_width(), sb.texture.get_height(), _margins(sb), _content(sb)])
\telse:
\t\tfailures += 1
\t\tprint("CHECKFAIL %s got=%s" % [label, sb])

var theme
var btn: Button
var panel: Panel
var slot: PanelContainer
var dialog: PanelContainer
var bar: ProgressBar
var frames := 0

func _initialize():
\ttheme = load("res://assets/__NAME___theme.tres")
\tif theme == null or not (theme is Theme):
\t\tprint("CHECKFAIL theme")
\t\tquit(1)
\t\treturn
\tprint("CHECK theme class=%s name=%s" % [theme.get_class(), theme.resource_name])
\tbtn = Button.new()
\tbtn.text = "OK"
\tbtn.theme = theme
\troot.add_child(btn)
\tpanel = Panel.new()
\tpanel.theme = theme
\troot.add_child(panel)
\tvar holder := PanelContainer.new()
\tholder.theme = theme
\troot.add_child(holder)
\tslot = PanelContainer.new()
\tslot.theme_type_variation = "SlotFrame"
\tholder.add_child(slot)
\tdialog = PanelContainer.new()
\tdialog.theme_type_variation = "DialogBox"
\tholder.add_child(dialog)
\tbar = ProgressBar.new()
\tbar.theme = theme
\troot.add_child(bar)

func _process(_delta):
\tframes += 1
\tif frames < 2:
\t\treturn false
__EXPECTS__
\tprint("CHECK popup=%s" % theme.has_stylebox("panel", "PopupPanel"))
\tprint("CHECK focus=%s" % btn.get_theme_stylebox("focus").get_class())
\tprint("CHECK fontinfo class=%s size=%d" % [theme.default_font.get_class() if theme.default_font else "null", theme.default_font_size])
\tprint("CHECK variation=%s" % theme.get_type_variation_base("SlotFrame"))
\tprint("CHECK button_min=%s" % btn.get_minimum_size())
\tprint("CHECK failures=%d" % failures)
\tquit(1 if failures > 0 else 0)
\treturn true
"""


@unittest.skipUnless(_godot_bin(), "Godot 4 binary not installed")
class GodotHeadlessTests(unittest.TestCase):
    NODES = {
        "button_normal": ('btn.get_theme_stylebox("normal")', "Button/normal"),
        "button_hover": ('btn.get_theme_stylebox("hover")', "Button/hover"),
        "button_pressed": ('btn.get_theme_stylebox("pressed")', "Button/pressed"),
        "button_disabled": ('btn.get_theme_stylebox("disabled")', "Button/disabled"),
        "panel": ('panel.get_theme_stylebox("panel")', "Panel/panel"),
        "dialog_box": ('dialog.get_theme_stylebox("panel")', "DialogBox/panel"),
        "slot_frame": ('slot.get_theme_stylebox("panel")', "SlotFrame/panel"),
        "health_bar_frame": ('bar.get_theme_stylebox("background")', "ProgressBar/background"),
        "health_bar_fill": ('bar.get_theme_stylebox("fill")', "ProgressBar/fill"),
    }

    def _run(self, style: str, palette: str | None, name: str) -> None:
        godot = _godot_bin()
        with tempfile.TemporaryDirectory() as proj:
            assets = os.path.join(proj, "assets")
            r = ui.generate_ui(ui.UI_KINDS, out_dir=assets, palette=palette, style=style, name=name,
                               formats=("png", "json", "godot"))
            self.assertTrue(r["lint"]["pass"])
            expects = []
            for key, (getter, item) in self.NODES.items():
                self.assertIn(item, r["godot"]["theme_items"])
                e = r["piece_meta"][key]
                m = ",".join(str(e["margins"][s]) for s in SIDES)
                c = ",".join(str(e["content"][s]) for s in SIDES)
                expects.append(f'\t_expect("{key}", {getter}, "{e["image"]}", "{m}", "{c}")')
            script = _CHECK_GD.replace("__NAME__", name).replace("__EXPECTS__", "\n".join(expects))
            with open(os.path.join(proj, "project.godot"), "w", encoding="utf-8") as fh:
                fh.write('config_version=5\n\n[application]\nconfig/name="ui_probe"\n')
            with open(os.path.join(proj, "check.gd"), "w", encoding="utf-8") as fh:
                fh.write(script)
            env = dict(os.environ, HOME=proj, XDG_DATA_HOME=os.path.join(proj, ".data"),
                       XDG_CONFIG_HOME=os.path.join(proj, ".config"), XDG_CACHE_HOME=os.path.join(proj, ".cache"))
            outs = []
            for args in (["--import"], ["--script", "res://check.gd"]):
                p = subprocess.run([godot, "--headless", "--path", proj, *args], capture_output=True, text=True,
                                   env=env, timeout=180)
                outs.append(p.stdout + p.stderr)
                self.assertEqual(p.returncode, 0, "\n".join(outs))
        log = "\n".join(outs)
        for marker in ("CHECKFAIL", "ERROR", "Parse Error", "SCRIPT ERROR", "Failed loading", "Cannot open"):
            self.assertNotIn(marker, log, log)
        checks = {}
        for line in log.splitlines():
            if line.startswith("CHECK "):
                label, _, rest = line[6:].partition(" ")
                checks[label] = dict(kv.split("=", 1) for kv in rest.split(" ") if "=" in kv) if rest else {}
                if "=" in label:
                    k, v = label.split("=", 1)
                    checks[k] = v
        self.assertEqual(checks.get("theme"), {"class": "Theme", "name": name}, log)
        self.assertEqual(checks.get("failures"), "0", log)
        self.assertEqual(checks.get("popup"), "true", log)
        self.assertEqual(checks.get("focus"), "StyleBoxFlat", log)  # BC13: 1 px accent focus ring
        self.assertEqual(checks.get("fontinfo"), {"class": "FontFile", "size": "9"}, log)  # BC13: theme font 1:1
        self.assertEqual(checks.get("variation"), "PanelContainer", log)
        for key in self.NODES:
            e = r["piece_meta"][key]
            got = checks.get(key)
            self.assertIsNotNone(got, f"{key} missing from Godot output:\n{log}")
            self.assertEqual(got["class"], "StyleBoxTexture", key)
            self.assertEqual(got["tex"], e["image"], key)
            self.assertEqual(got["size"], f"{e['size'][0]}x{e['size'][1]}", key)
            self.assertEqual(got["margins"], ",".join(str(e["margins"][s]) for s in SIDES), key)
            self.assertEqual(got["content"], ",".join(str(e["content"][s]) for s in SIDES), key)
        # exact texture margins of the Button "normal" stylebox, as Godot reports them
        normal = r["piece_meta"]["button_normal"]["margins"]
        self.assertEqual(checks["button_normal"]["margins"],
                         f"{normal['left']},{normal['top']},{normal['right']},{normal['bottom']}")

    def test_theme_loads_and_styles_controls(self):
        self._run("bevel", None, "ui")

    def test_every_style_loads_in_godot(self):
        for style, palette in (("flat", DMG), ("rounded", SNES), ("scifi", str(PALETTE_DIR / "cyberpunk_neon.gpl"))):
            with self.subTest(style=style):
                self._run(style, palette, f"hud_{style}")


class ReviewRegressionTests(unittest.TestCase):
    def test_rgba_palette_rows_keep_their_colors(self):
        rgb = [tuple(int(v) for v in row) for row in ui._palette_colors(SNES)]
        rgba = [(*c, 255) for c in rgb]
        self.assertEqual(ui._palette_colors(rgba), rgb)
        self.assertEqual(ui._palette_colors(np.array(rgba, dtype=np.uint8)), rgb)
        self.assertEqual(ui._palette_colors([v for c in rgb for v in c]), rgb)  # flat RGB list
        self.assertEqual(ui.ui_ramp(rgba), ui.ui_ramp(rgb))
        a, _ = ui.generate_ui_image("panel", rgba, style="bevel")
        b, _ = ui.generate_ui_image("panel", rgb, style="bevel")
        self.assertEqual(a.tobytes(), b.tobytes())

    def test_flat_slot_and_panel_are_symmetric_frames(self):
        ramp = ui.ui_ramp(SNES, style="flat")  # BC19: the flat style's own ramps (neutral + water)
        for kind in ("slot_frame", "panel"):
            with self.subTest(kind=kind):
                im, meta = ui.generate_ui_image(kind, SNES, style="flat")
                a = _arr(im)
                # Mirror-symmetric on both axes: no lopsided bands or single stray dots.
                np.testing.assert_array_equal(a, a[::-1])
                np.testing.assert_array_equal(a, a[:, ::-1])
                np.testing.assert_array_equal(a, a.transpose(1, 0, 2))
                for edge in (a[0], a[-1], a[:, 0], a[:, -1]):  # 1px outline all around
                    self.assertEqual({tuple(px[:3]) for px in edge}, {ramp["ink"]})
                m = meta["margins"]
                self.assertEqual(len({m["left"], m["top"], m["right"], m["bottom"]}), 1)
        slot, meta = ui.generate_ui_image("slot_frame", SNES, style="flat")
        a = _arr(slot)
        self.assertEqual(slot.size, (24, 24))
        mid = a.shape[0] // 2
        # outline, flat inner border (round 2: a light rule, legible on any palette), recess line, then the well
        # (the `field` surface text sits on)
        self.assertEqual([tuple(a[mid, x, :3]) for x in range(4)],
                         [ramp["ink"], ramp["light"], ramp["ink"], ramp["field"]])
        self.assertEqual(meta["margins"], {"left": 3, "top": 3, "right": 3, "bottom": 3})
        self.assertNotIn(ramp["accent"], {tuple(px[:3]) for px in a.reshape(-1, 4)})
        self.assertTrue(lint_image(slot, palette=SNES)["pass"])


if __name__ == "__main__":
    unittest.main()
