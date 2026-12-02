"""Quality push round 1, track T4: UI kit and bitmap font engine correctness (BC13, BC18).

* Font: 5x9 cell with real descenders, proportional spacing (tabular digits, `mono` variant), and tight
  BMFont metrics (effects overhang through negative offsets, so outlined glyphs keep a 1 px * scale ink gap).
* UI kit: STRETCH 9-slices drawn through a nearest-filtered `CanvasTexture`, paths relative to each
  resource, a Theme carrying the pixel font at its 1:1 size plus readable text colors, a focus ring and a
  ready `ProgressBar` scene without the percentage label.
* Godot 4 (skipped without a `godot` binary): the kit loads with zero errors from several `res://` depths;
  with Xvfb as well, a real render in a project left on the DEFAULT (linear) filter shows seam-free
  9-slices at 3x and themed controls drawn in the pixel font, pixel for pixel.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from mode8 import font, ui  # noqa: E402
from mode8.font import (  # noqa: E402
    ACCENT_H, ADVANCE, CAP_HEIGHT, DESCENT, GLYPH_H, GLYPH_W, GLYPHS_ABOVE, LEADING, LINE_HEIGHT, export_font,
    glyph_advance, glyph_width, render_text, text_mask, text_width,
)

PRINTABLE = "".join(chr(c) for c in range(32, 127))
# The big palette x style x piece loops run a rotating subset by default (every palette, style and piece still
# appears); MODE8_FULL_MATRIX=1 runs all of them.
FULL_MATRIX = bool(os.environ.get("MODE8_FULL_MATRIX"))


def _parse_fnt(path: str) -> dict:
    with open(path, encoding="utf-8") as fh:
        lines = fh.read().splitlines()
    out: dict = {"char": {}}
    for line in lines:
        tag, _, rest = line.partition(" ")
        kv = dict(re.findall(r'(\w+)=("[^"]*"|\S+)', rest))
        if tag == "char":
            out["char"][int(kv["id"])] = {k: int(v) for k, v in kv.items() if v.lstrip("-").isdigit()}
        else:
            out[tag] = kv
    return out


def _layout_bmfont(fnt: dict, atlas: np.ndarray, text: str) -> tuple[np.ndarray, int, int]:
    """Lay `text` out the way a BMFont renderer (Godot) does: pen + offsets, glyphs composited in order.

    Returns (rgba image, origin x, origin y) where the origin is the pen start / top of the line box.
    """
    line_h = int(fnt["common"]["lineHeight"])
    pad = 8 * max(1, line_h // LINE_HEIGHT)
    width = sum(fnt["char"][ord(ch)]["xadvance"] for ch in text) + 2 * pad
    out = np.zeros((line_h + 2 * pad, width, 4), dtype=np.uint8)
    pen = pad
    for ch in text:
        c = fnt["char"][ord(ch)]
        cell = atlas[c["y"]:c["y"] + c["height"], c["x"]:c["x"] + c["width"]]
        x, y = pen + c["xoffset"], pad + c["yoffset"]
        dst = out[y:y + c["height"], x:x + c["width"]]
        opaque = cell[..., 3] > 0
        dst[opaque] = cell[opaque]
        pen += c["xadvance"]
    return out, pad, pad


def _runs(cols: np.ndarray) -> list[tuple[int, int]]:
    """[(start, end)] runs of True in a 1D bool array."""
    out, start = [], None
    for i, v in enumerate(cols.tolist() + [False]):
        if v and start is None:
            start = i
        elif not v and start is not None:
            out.append((start, i))
            start = None
    return out


class FontGlyphTests(unittest.TestCase):
    def test_cell_metrics(self):
        self.assertEqual((GLYPH_W, GLYPH_H, CAP_HEIGHT, DESCENT, ADVANCE, LINE_HEIGHT, LEADING),
                         (5, 9, 7, 2, 6, 11, 2))
        for ch in PRINTABLE:
            rows = font.GLYPHS[ch]
            self.assertEqual(len(rows), GLYPH_H, ch)
            self.assertTrue(all(0 <= r < 1 << GLYPH_W for r in rows), ch)
            if ch != " ":
                self.assertTrue(any(rows), f"{ch!r} has no ink")

    def test_descenders_hang_below_the_baseline(self):
        below = {ch for ch in PRINTABLE if any(font.GLYPHS[ch][CAP_HEIGHT:])}
        for ch in "gjpqy":
            self.assertIn(ch, below, f"{ch!r} needs a descender")
        for ch in "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789abcdefhiklmnorstuvwxz":
            self.assertNotIn(ch, below, f"{ch!r} must sit on the baseline")

    def test_g_and_q_no_longer_read_as_nine(self):
        nine = font.GLYPHS["9"]
        for ch in "gq":
            self.assertNotEqual(font.GLYPHS[ch], nine)
            self.assertFalse(any(nine[CAP_HEIGHT:]))          # 9 stays on the baseline ...
            self.assertTrue(any(font.GLYPHS[ch][CAP_HEIGHT:]))  # ... g and q do not
            self.assertEqual(font.GLYPHS[ch][:2], (0, 0))     # and start at the x-height, not the cap height
        self.assertNotEqual(font.GLYPHS["g"], font.GLYPHS["q"])

    def test_proportional_widths_and_tabular_digits(self):
        self.assertEqual(glyph_width("i"), 1)
        self.assertEqual(glyph_width("l"), 2)
        self.assertEqual(glyph_width("m"), 5)
        self.assertEqual(glyph_width("."), 1)
        self.assertEqual(glyph_width(" "), font.SPACE_WIDTH)
        for d in "0123456789":
            self.assertEqual(glyph_advance(d), ADVANCE, d)  # scores and timers never jitter
        for ch in PRINTABLE:
            self.assertLessEqual(glyph_advance(ch), ADVANCE, ch)
            self.assertEqual(glyph_advance(ch, mono=True), ADVANCE)
        self.assertEqual(text_width("ii"), 3)
        self.assertEqual(text_width("ii", mono=True), 11)
        self.assertEqual(text_width("Hi"), 5 + 1 + 1)
        self.assertLess(text_width("Illuminated"), text_width("Illuminated", mono=True))

    def test_mask_width_matches_text_width(self):
        for text in ("The quick brown fox", "gypsy jig", "HP 060/100", "a\nlonger line\n", "", " ", "\t?\x00"):
            for mono in (False, True):
                for s in (1, 2):
                    m = text_mask(text, s, mono)
                    self.assertEqual(m.shape[1], text_width(text, s, mono), (text, mono, s))
                    self.assertEqual(m.shape[0], font.text_height(text, s), (text, mono, s))

    def test_proportional_text_keeps_one_pixel_letter_gaps(self):
        text = "Outlined"
        m = text_mask(text)
        runs = _runs(m.any(axis=0))
        self.assertEqual(len(runs), len(text))
        self.assertTrue(all(b[0] - a[1] == 1 for a, b in zip(runs, runs[1:])), runs)

    def test_mono_uses_serifed_i_and_l(self):
        self.assertEqual(font.MONO_GLYPHS["i"], font._parse(font._MONO_ART["i"]))
        self.assertNotEqual(font.MONO_GLYPHS["i"], font.GLYPHS["i"])
        self.assertEqual(font.MONO_GLYPHS["A"], font.GLYPHS["A"])

    def test_render_is_binary_and_deterministic(self):
        a = np.asarray(render_text("Quality gypq 42", (10, 200, 30), 3))
        b = np.asarray(render_text("Quality gypq 42", (10, 200, 30), 3))
        self.assertTrue(np.array_equal(a, b))
        self.assertEqual(set(np.unique(a[..., 3]).tolist()), {0, 255})
        self.assertEqual({tuple(p) for p in a[a[..., 3] > 0][:, :3].tolist()}, {(10, 200, 30)})


class FontExportTests(unittest.TestCase):
    def _export(self, td: str, **kw) -> tuple[dict, dict, np.ndarray]:
        r = export_font(td, **kw)
        fnt = _parse_fnt(r["fnt"])
        with Image.open(r["png"]) as im:
            atlas = np.asarray(im.convert("RGBA")).copy()
        return r, fnt, atlas

    def test_tight_metrics_are_independent_of_effects(self):
        for scale in (1, 2, 3):
            seen = set()
            for effects in ({}, {"outline": "#000000"}, {"shadow": "#202030"},
                            {"outline": "#000000", "shadow": "#202030"}):
                with self.subTest(scale=scale, **effects), tempfile.TemporaryDirectory() as td:
                    r, fnt, _ = self._export(td, scale=scale, **effects)
                    common, info = fnt["common"], fnt["info"]
                    seen.add((info["size"], common["lineHeight"], common["base"]))
                    self.assertEqual(int(info["size"]), GLYPH_H * scale)
                    self.assertEqual(r["size"], GLYPH_H * scale)
                    self.assertEqual(int(common["lineHeight"]), LINE_HEIGHT * scale)
                    self.assertEqual(int(common["base"]), (LEADING + CAP_HEIGHT) * scale)
                    ext_l = scale if "outline" in effects else 0
                    for code, c in fnt["char"].items():
                        # round 2: an accent over a capital uses the leading, so its rect starts ACCENT_H higher
                        above = ACCENT_H * scale if chr(code) in GLYPHS_ABOVE else 0
                        self.assertEqual(c["xoffset"], -ext_l, chr(code))
                        self.assertEqual(c["yoffset"], LEADING * scale - ext_l - above, chr(code))
                        self.assertEqual(c["xadvance"], glyph_advance(chr(code)) * scale, chr(code))
            self.assertEqual(len(seen), 1, seen)

    def test_outlined_glyphs_keep_a_scale_px_ink_gap(self):
        text = "Outlined"
        for scale in (1, 2, 3):
            with self.subTest(scale=scale), tempfile.TemporaryDirectory() as td:
                _, fnt, atlas = self._export(td, color="#ffffff", outline="#000000", scale=scale)
                img, ox, oy = _layout_bmfont(fnt, atlas, text)
                ink = (img[..., 3] > 0) & (img[..., 0] == 255)
                line = (img[..., 3] > 0) & (img[..., 0] == 0)
                runs = _runs(ink.any(axis=0))
                self.assertEqual(len(runs), len(text))
                self.assertEqual({b[0] - a[1] for a, b in zip(runs, runs[1:])}, {scale}, runs)
                # the BMFont layout reproduces the in-process renderer exactly, at the line's cap row
                want = text_mask(text, scale)
                y0 = oy + LEADING * scale
                self.assertTrue(np.array_equal(ink[y0:y0 + want.shape[0], ox:ox + want.shape[1]], want))
                self.assertFalse(ink[:, :ox].any() or ink[:, ox + want.shape[1]:].any())
                # the outline is exactly the 8-neighbourhood ring of the ink (shared in the gaps, never on it)
                m1 = np.pad(text_mask(text), 1)
                ring = np.repeat(np.repeat(font._dilate8(m1) & ~m1, scale, 0), scale, 1)
                got = line[y0 - scale:y0 - scale + ring.shape[0], ox - scale:ox - scale + ring.shape[1]]
                self.assertTrue(np.array_equal(got, ring))
                self.assertEqual(int(line.sum()), int(ring.sum()))

    def test_mono_export_advances_by_the_cell(self):
        with tempfile.TemporaryDirectory() as td:
            r, fnt, atlas = self._export(td, mono=True, scale=2)
            self.assertTrue(r["mono"])
            self.assertEqual({c["xadvance"] for c in fnt["char"].values()}, {ADVANCE * 2})
            img, ox, oy = _layout_bmfont(fnt, atlas, "il1")
            want = text_mask("il1", 2, mono=True)
            ink = img[..., 3] > 0
            self.assertTrue(np.array_equal(ink[oy + 2 * LEADING:oy + 2 * LEADING + want.shape[0],
                                               ox:ox + want.shape[1]], want))
        with self.assertRaises(ValueError):
            export_font(tempfile.gettempdir(), mono="yes")

    def test_json_manifest_v2(self):
        with tempfile.TemporaryDirectory() as td:
            r = export_font(td, name="f", outline="#000000", scale=2)
            with open(r["json"], encoding="utf-8") as fh:
                meta = json.load(fh)
        # round 2: format_version 3 adds the Latin-1 charset, the accent height and the kerning table
        self.assertEqual(meta["format_version"], 3)
        self.assertEqual((meta["charset"], meta["accent_h"], len(meta["chars"])), ("latin1", 4, 191))
        self.assertEqual(len(meta["kernings"]), len(font.KERNING))
        self.assertEqual((meta["size"], meta["cap_height"], meta["descent"], meta["line_height"], meta["base"]),
                         (18, 14, 4, 22, 18))
        self.assertFalse(meta["mono"])
        self.assertEqual(meta["ink_offset"], [2, 2])
        widths = {c["char"]: c["width"] for c in meta["chars"]}
        self.assertEqual(widths["i"], (1 + 2) * 2)     # 1 px ink + 1 px outline each side
        self.assertEqual(widths["m"], (5 + 2) * 2)

    def test_byte_identical_across_runs(self):
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            ra = export_font(a, outline="#000000", shadow="#101010", scale=2)
            rb = export_font(b, outline="#000000", shadow="#101010", scale=2)
            for fa, fb in zip(ra["files"], rb["files"]):
                with open(fa, "rb") as x, open(fb, "rb") as y:
                    self.assertEqual(x.read(), y.read(), os.path.basename(fa))


def _ext_paths(text: str) -> list[str]:
    return re.findall(r'\[ext_resource [^\]]*path="([^"]+)"', text)


class UiGodotResourceTests(unittest.TestCase):
    def test_styleboxes_stretch_through_a_nearest_canvas_texture(self):
        with tempfile.TemporaryDirectory() as td:
            r = ui.generate_ui("all", td)
            for key, path in r["godot"]["styleboxes"].items():
                text = Path(path).read_text()
                self.assertNotIn("res://", text, key)
                if key == "empty":
                    # round 2: a CheckBox draws its box as an icon, so its styles are an empty StyleBox
                    self.assertEqual(os.path.basename(path), "ui_checkbox_empty.tres")
                    self.assertTrue(text.startswith('[gd_resource type="StyleBoxEmpty" format=3]'), text)
                    for side in ("left", "top", "right", "bottom"):
                        self.assertIn(f"content_margin_{side} = 0.0", text)
                    continue
                if key == "button_focus":
                    self.assertIn('[gd_resource type="StyleBoxFlat"', text)
                    self.assertIn("draw_center = false", text)
                    self.assertIn("anti_aliasing = false", text)
                    continue
                self.assertIn("axis_stretch_horizontal = 0", text)
                self.assertIn("axis_stretch_vertical = 0", text)
                self.assertIn('[sub_resource type="CanvasTexture" id="CanvasTexture_nearest"]', text)
                self.assertIn("texture_filter = 1", text)
                self.assertIn('texture = SubResource("CanvasTexture_nearest")', text)
                self.assertEqual(_ext_paths(text), [f"ui_{key}.png"])
                self.assertEqual(r["godot"]["texture_res_paths"][key], f"ui_{key}.png")
                self.assertIs(r["piece_meta"][key]["tile_edges"], False)

    def test_theme_carries_font_size_and_readable_colors(self):
        with tempfile.TemporaryDirectory() as td:
            r = ui.generate_ui("all", td)
            theme = Path(r["godot"]["theme"]).read_text()
            for f in ("ui_font.png", "ui_font.fnt"):
                self.assertTrue(os.path.isfile(os.path.join(td, f)), f)
                self.assertIn(os.path.join(td, f), r["files"])
            self.assertIn('[ext_resource type="FontFile" path="ui_font.fnt"', theme)
            self.assertRegex(theme, r'default_font = ExtResource\("\d+_font"\)')
            self.assertIn(f"default_font_size = {GLYPH_H}", theme)
            self.assertIn("Label/constants/line_spacing = 0", theme)
            self.assertIn('Button/styles/focus = ExtResource(', theme)
            for item in ("Button/colors/font_color", "Button/colors/font_disabled_color", "Label/colors/font_color",
                         "ProgressBar/colors/font_color"):
                self.assertIn(item + " = Color(", theme)
            self.assertNotIn("res://", theme)
            self.assertEqual(r["godot"]["font"], {"file": "ui_font.fnt", "res_path": "ui_font.fnt", "size": GLYPH_H,
                                                  "builtin": True, "tinted": True})
            with open(r["json"], encoding="utf-8") as fh:
                manifest = json.load(fh)
            self.assertEqual(manifest["format_version"], 3)  # round 2: new controls, text colors, studs
            self.assertIsNone(manifest["godot"]["res_prefix"])
            self.assertEqual(manifest["godot"]["font"]["size"], GLYPH_H)
            self.assertEqual(manifest["godot"]["scenes"], {"health_bar": "ui_health_bar.tscn",
                                                           "preview": "ui_preview.tscn"})

    def test_text_colors_are_readable_and_prefer_light_text(self):
        for style in ui.UI_STYLES:
            for palette in (None, "gameboy_dmg", "snes_16bit_overworld", "cyberpunk_neon", "nes_master_gothic",
                            "cozy_pastel_rpg"):
                with self.subTest(style=style, palette=palette):
                    ramp = ui.ui_ramp(palette, style)
                    # the pieces _theme_text_colors reads (button states, panel, health-bar frame)
                    images = {ui.piece_key(k, s): ui.generate_ui_image(k, palette, None, style, s)[0]
                              for k, s in ui.ui_pieces(["button", "panel", "health_bar"])}
                    extremes = ui._palette_extremes(palette, style, None)
                    colors = ui._theme_text_colors(ramp, images, extremes)
                    cands = [ramp["highlight"], ramp["light"], ramp["ink"], *extremes, (0, 0, 0)]
                    pal = set(ui._kit_palette(palette, style, None)) | {(0, 0, 0)}
                    for item, piece in (("Button/font_color", "button_normal"), ("Label/font_color", "panel"),
                                        ("Button/font_pressed_color", "button_pressed")):
                        fill = ui._fill_color(images[piece])
                        got = ui._contrast(colors[item], fill)
                        self.assertIn(colors[item], pal)                         # palette-locked text
                        hi = ui._contrast(ramp["highlight"], fill)
                        if hi >= 3.0 and ui._lum(ramp["highlight"]) > ui._lum(fill):
                            self.assertEqual(colors[item], ramp["highlight"])   # light text when it reads
                        elif got < 3.0:
                            self.assertAlmostEqual(got, max(ui._contrast(c, fill) for c in cands), places=3)
                        self.assertGreaterEqual(got, 3.0, (item, colors[item], fill))
                    dis = ui._fill_color(images["button_disabled"])
                    self.assertLess(ui._contrast(colors["Button/font_disabled_color"], dis),
                                    ui._contrast(colors["Button/font_color"], ui._fill_color(images["button_normal"])))

    def test_health_bar_scene_hides_the_percentage(self):
        with tempfile.TemporaryDirectory() as td:
            r = ui.generate_ui(["health_bar"], td, size=(64, 8))
            scene = Path(r["godot"]["scenes"]["health_bar"]).read_text()
        self.assertIn('[ext_resource type="Theme" path="ui_theme.tres" id="1_theme"]', scene)
        self.assertIn('[node name="HealthBar" type="ProgressBar"]', scene)
        self.assertIn("show_percentage = false", scene)
        self.assertIn("custom_minimum_size = Vector2(64, 8)", scene)
        with tempfile.TemporaryDirectory() as td:
            r = ui.generate_ui(["panel"], td)
            self.assertEqual(r["godot"]["scenes"], {})
            self.assertNotIn("Button/styles/focus", Path(r["godot"]["theme"]).read_text())

    def test_absolute_prefix_mode_keeps_v1_paths(self):
        with tempfile.TemporaryDirectory() as td:
            r = ui.generate_ui("all", td, godot_res_prefix="res://ui/kit/")
            for path in [*r["godot"]["styleboxes"].values(), r["godot"]["theme"], *r["godot"]["scenes"].values()]:
                for p in _ext_paths(Path(path).read_text()):
                    self.assertTrue(p.startswith("res://ui/kit/ui_"), (path, p))
            self.assertEqual(r["godot"]["theme_res_path"], "res://ui/kit/ui_theme.tres")
            self.assertEqual(r["godot"]["font"]["res_path"], "res://ui/kit/ui_font.fnt")
            r = ui.generate_ui(["panel"], os.path.join(td, "root"), godot_res_prefix="res://")
            self.assertEqual(_ext_paths(Path(r["godot"]["styleboxes"]["panel"]).read_text()), ["res://ui_panel.png"])
            for relative in (None, "", "relative"):
                r = ui.generate_ui(["panel"], os.path.join(td, "rel"), godot_res_prefix=relative)
                self.assertEqual(r["godot"]["texture_res_paths"]["panel"], "ui_panel.png")

    def test_font_options(self):
        with tempfile.TemporaryDirectory() as td:
            r = ui.generate_ui("all", os.path.join(td, "ui"), font=None)
            theme = Path(r["godot"]["theme"]).read_text()
            self.assertNotIn("default_font", theme)
            self.assertNotIn("font_color", theme)
            self.assertIsNone(r["godot"]["font"])
            self.assertFalse(any(f.endswith((".fnt", "_font.png")) for f in r["files"]))
            # a starter-style colored + outlined font elsewhere in the project: wired relatively, colors kept
            fr = export_font(os.path.join(td, "font"), name="font", color="#ffe080", outline="#000000")
            r = ui.generate_ui("all", os.path.join(td, "ui2"), font=fr["fnt"])
            theme = Path(r["godot"]["theme"]).read_text()
            self.assertIn('[ext_resource type="FontFile" path="../font/font.fnt"', theme)
            self.assertIn(f"default_font_size = {GLYPH_H}", theme)
            self.assertIn("Button/colors/font_color = Color(1, 1, 1, 1)", theme)
            self.assertIn("Button/colors/font_disabled_color = Color(1, 1, 1, 0.501961)", theme)
            self.assertFalse(r["godot"]["font"]["tinted"])
            # a white, effect-free Mode 8 font is tinted by the theme like the built-in one
            fw = export_font(os.path.join(td, "white"), name="w")
            r = ui.generate_ui("all", os.path.join(td, "ui3"), font=fw["fnt"])
            self.assertTrue(r["godot"]["font"]["tinted"])
            self.assertNotIn("Color(1, 1, 1, 1)", Path(r["godot"]["theme"]).read_text())
            with self.assertRaises(ui.NotFoundError):
                ui.generate_ui("all", os.path.join(td, "x"), font=os.path.join(td, "missing.fnt"))
            # with a res:// prefix a font outside the export root has no res:// path
            with self.assertRaises(ValueError):
                ui.generate_ui("all", os.path.join(td, "ui4"), font=fr["fnt"], godot_res_prefix="res://ui")

    def test_builders(self):
        text = ui.build_godot_stylebox("p.png", (1, 2, 3, 4), tile_edges=True, nearest=False, draw_center=False)
        self.assertIn("axis_stretch_horizontal = 1", text)
        self.assertIn('texture = ExtResource("1_texture")', text)
        self.assertIn("draw_center = false", text)
        self.assertIn("load_steps=2", text)
        self.assertNotIn("CanvasTexture", text)
        for bad in ("/abs/p.png", "C:/p.png", "http://x/p.png", 'a"b.png', "", None):
            with self.assertRaises(ValueError):
                ui.build_godot_stylebox(bad, (1, 1, 1, 1))
        theme = ui.build_godot_theme("t", {"Panel/panel": "p.tres"}, font="f.fnt", font_size=9,
                                     colors={"Label/font_color": (255, 0, 0)},
                                     constants={"Button/outline_size": 0})
        self.assertIn('[ext_resource type="FontFile" path="f.fnt" id="2_font"]', theme)
        self.assertIn("default_font_size = 9", theme)
        self.assertIn("Label/colors/font_color = Color(1, 0, 0, 1)", theme)
        self.assertIn("Button/constants/outline_size = 0", theme)
        self.assertIn("load_steps=3", theme)
        for kw in ({"font_size": 0}, {"font_size": True}, {"colors": {"Label/font_color": (300, 0, 0)}},
                   {"colors": {"bad key": (0, 0, 0)}}, {"constants": {"Button/outline_size": 1.5}}):
            with self.assertRaises(ValueError):
                ui.build_godot_theme("t", {"Panel/panel": "p.tres"}, **kw)
        ring = ui.build_godot_focus_stylebox((248, 200, 32))
        self.assertIn("border_color = Color(0.972549, 0.784314, 0.12549, 1)", ring)
        self.assertIn("expand_margin_top = 1.0", ring)
        with self.assertRaises(ValueError):
            ui.build_godot_focus_stylebox((0, 0, 0), width=-1)

    def test_default_button_fits_one_line_of_the_font(self):
        for style in ui.UI_STYLES:
            for state in ui.BUTTON_STATES:
                meta = ui.generate_ui_image("button", style=style, state=state)[1]
                c = meta["content"]
                self.assertLessEqual(c["top"] + c["bottom"] + LINE_HEIGHT, ui.DEFAULT_SIZES["button"][1],
                                     (style, state, c))

    def test_byte_identical_across_runs(self):
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            ra = ui.generate_ui("all", a, style="scifi", palette="cyberpunk_neon")
            rb = ui.generate_ui("all", b, style="scifi", palette="cyberpunk_neon")
            self.assertEqual([os.path.basename(f) for f in ra["files"]], [os.path.basename(f) for f in rb["files"]])
            for fa, fb in zip(ra["files"], rb["files"]):
                with open(fa, "rb") as x, open(fb, "rb") as y:
                    self.assertEqual(x.read(), y.read(), os.path.basename(fa))


class UiArtRoundTwoTests(unittest.TestCase):
    """Round 2 UI art (started early in round 1): material recipes per style, no stray pixels."""

    PALETTES = (None, "nes_master_gothic", "snes_16bit_overworld", "cozy_pastel_rpg", "cyberpunk_neon",
                "gameboy_dmg", "vibrant_16", "monochrome_1bit")

    @staticmethod
    def _orphans(im: Image.Image) -> int:
        a = np.asarray(im.convert("RGBA")).astype(np.int64)
        key = (a[..., 0] << 24) | (a[..., 1] << 16) | (a[..., 2] << 8) | a[..., 3]
        h, w = key.shape
        p = np.pad(key, 1, constant_values=-1)
        same = np.zeros((h, w), dtype=bool)
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                if dx or dy:
                    same |= p[1 + dy:1 + dy + h, 1 + dx:1 + dx + w] == key
        return int(((a[..., 3] > 0) & ~same).sum())

    def test_no_isolated_pixels_in_any_piece(self):
        pieces = ui.ui_pieces()
        for p, palette in enumerate(self.PALETTES):
            for i, (kind, state) in enumerate(pieces):
                # every piece on every palette; the style rotates (all styles with MODE8_FULL_MATRIX=1)
                styles = ui.UI_STYLES if FULL_MATRIX else (ui.UI_STYLES[(p + i) % len(ui.UI_STYLES)],)
                for style in styles:
                    for size in (None, (72, 40) if kind != "health_bar" else (80, 12)):
                        with self.subTest(palette=palette, style=style, piece=ui.piece_key(kind, state), size=size):
                            im, _ = ui.generate_ui_image(kind, palette, size, style, state)
                            self.assertEqual(self._orphans(im), 0)

    def test_styles_take_their_materials_from_the_palette_ramps(self):
        from mode8.ramps import ramp

        self.assertEqual(set(ui.STYLE_MATERIALS), set(ui.UI_STYLES))
        for style, recipe in ui.STYLE_MATERIALS.items():
            r = ui.ui_ramp(None, style)
            body = ramp(None, recipe["body"], n=5)
            self.assertEqual([r[k] for k in ("ink", "shadow", "face", "light", "highlight")], [tuple(c) for c in body])
            acc = ramp(None, recipe["accent"], n=5)
            self.assertEqual((r["accent_dark"], r["accent"], r["accent_light"]), (tuple(acc[1]), tuple(acc[3]), tuple(acc[4])))
            self.assertIn(r["bar"], [tuple(c) for c in ramp(None, "blood", n=5)])
        # every color a default piece uses is in the built-in palette (so the kit lints clean)
        for style in ui.UI_STYLES:
            for kind, state in ui.ui_pieces():
                im, _ = ui.generate_ui_image(kind, None, None, style, state)
                a = np.asarray(im)
                used = {tuple(c) for c in a[a[..., 3] > 0][:, :3].tolist()}
                self.assertLessEqual(used, set(ui.DEFAULT_PALETTE) | {(0, 0, 0)}, (style, kind, state))

    def test_bevel_dialog_has_gold_corner_plates_and_red_health(self):
        r = ui.ui_ramp(None, "bevel")
        # round 2: the corner plates (studs) are opt-in; the plain dialog has none
        plain, _ = ui.generate_ui_image("dialog_box")
        p = np.asarray(plain)
        self.assertFalse({r["accent_light"], r["accent"]} & {tuple(c) for c in p[p[..., 3] > 0][:, :3].tolist()})
        im, _ = ui.generate_ui_image("dialog_box", studs=True)
        a = np.asarray(im)[..., :3]
        w, h = im.size
        for x, y in ((1, 1), (w - 5, 1), (1, h - 5), (w - 5, h - 5)):   # lit top-left of every plate
            self.assertEqual(tuple(a[y, x]), r["accent_light"])
            self.assertEqual(tuple(a[y + 3, x + 3]), r["accent_dark"])
        fill, _ = ui.generate_ui_image("health_bar", state="fill")
        f = np.asarray(fill)
        reds = {tuple(c) for c in f[f[..., 3] > 0][:, :3].tolist()}
        self.assertEqual(reds, {r["bar"], r["bar_highlight"], r["bar_dark"]})
        self.assertTrue(all(c[0] > c[1] and c[0] > c[2] for c in reds), reds)   # red, not the gold accent

    def test_material_overrides(self):
        from mode8.ramps import ramp

        r = ui.ui_ramp(None, "bevel", {"body": "stone", "bar": "foliage"})
        self.assertEqual(r["face"], tuple(ramp(None, "stone", n=5)[2]))
        self.assertIn(r["bar"], [tuple(c) for c in ramp(None, "foliage", n=5)])
        self.assertEqual(ui.ui_ramp(None, "bevel", {"body": "rock"}), ui.ui_ramp(None, "bevel", {"body": "stone"}))
        with tempfile.TemporaryDirectory() as td:
            rep = ui.generate_ui(["panel"], td, materials={"body": "stone"})
            self.assertTrue(rep["pass"])
            for bad in ({"frame": "stone"}, {"body": "unobtainium"}, "stone"):
                with self.assertRaises(ValueError):
                    ui.generate_ui(["panel"], os.path.join(td, "x"), materials=bad)
            self.assertFalse(os.path.exists(os.path.join(td, "x")))

    def test_tiny_palettes_still_draw_a_frame(self):
        for palette in ([(0, 0, 0), (255, 255, 255)], [(20, 20, 20), (240, 240, 240)], "monochrome_1bit",
                        [(10, 10, 60), (200, 40, 40), (250, 250, 250)]):
            for style in ui.UI_STYLES:
                with self.subTest(palette=palette, style=style):
                    r = ui.ui_ramp(palette, style)
                    # D5: the darkest palette color; #000000 only when the palette has no other dark
                    want = (0, 0, 0) if palette == [(0, 0, 0), (255, 255, 255)] else ui.ui_outline_color(palette, style)
                    self.assertEqual(r["outline"], want)
                    self.assertNotEqual(want, (255, 255, 255))
                    im, _ = ui.generate_ui_image("dialog_box", palette, None, style)
                    a = np.asarray(im)
                    self.assertLessEqual(set(np.unique(a[..., 3]).tolist()), {0, 255})   # binary alpha
                    opaque = {tuple(c) for c in a[a[..., 3] > 0][:, :3].tolist()}
                    self.assertGreaterEqual(len(opaque), 2, opaque)                     # a visible frame

    def test_button_states_stay_distinct_on_every_bundled_palette(self):
        import glob

        pals = sorted(glob.glob(str(Path(ui.__file__).parent / "palettes" / "*.gpl"))) + [None]
        for palette in pals:
            for style in ui.UI_STYLES:
                ims = {st: np.asarray(ui.generate_ui_image("button", palette, None, style, st)[0])
                       for st in ui.BUTTON_STATES}
                for a, b in (("normal", "hover"), ("normal", "pressed"), ("normal", "disabled"), ("hover", "pressed")):
                    with self.subTest(palette=palette and os.path.basename(palette), style=style, pair=(a, b)):
                        self.assertGreaterEqual(int((ims[a] != ims[b]).any(axis=-1).sum()), 8)

    def test_every_style_and_bundled_palette_lints_clean(self):
        with tempfile.TemporaryDirectory() as td:
            for p, palette in enumerate(self.PALETTES):
                # every palette, each style on two of them (all pairs with MODE8_FULL_MATRIX=1)
                for style in (ui.UI_STYLES if FULL_MATRIX else (ui.UI_STYLES[p % len(ui.UI_STYLES)],)):
                    with self.subTest(palette=palette, style=style):
                        r = ui.generate_ui("all", os.path.join(td, f"{palette}_{style}"), palette=palette,
                                           style=style, formats=("png",))
                        self.assertTrue(r["pass"], r["lint"])


# ------------------------------------------------------------------------------------------------
# Godot 4
# ------------------------------------------------------------------------------------------------

def _godot_bin() -> str | None:
    found = shutil.which("godot") or shutil.which("godot4")
    if found:
        return found
    return "/usr/bin/godot" if os.path.isfile("/usr/bin/godot") else None


def _godot_env(proj: str, software_gl: bool = False) -> dict:
    h = os.path.join(proj, ".home")
    env = dict(os.environ, HOME=h, XDG_DATA_HOME=os.path.join(h, "d"), XDG_CONFIG_HOME=os.path.join(h, "c"),
               XDG_CACHE_HOME=os.path.join(h, "k"))
    if software_gl:
        env["LIBGL_ALWAYS_SOFTWARE"] = "1"
    return env


# A brand-new project: nothing but a name (Godot's DEFAULT linear canvas filter stays in effect).
_PROJECT = 'config_version=5\n\n[application]\nconfig/name="t4_probe"\n'

_LOAD_GD = """extends SceneTree
var fails := 0
func _bad(msg: String) -> void:
\tfails += 1
\tprint("CHECKFAIL " + msg)

func _check(kit: String) -> void:
\tvar theme: Theme = load(kit + "/ui_theme.tres")
\tif theme == null:
\t\t_bad("theme " + kit)
\t\treturn
\tif not (theme.default_font is FontFile) or theme.default_font_size != __SIZE__:
\t\t_bad("font " + kit)
\tvar ok := 0
\tfor item in [["Button", "normal"], ["Button", "pressed"], ["Panel", "panel"], ["DialogBox", "panel"], ["SlotFrame", "panel"], ["ProgressBar", "background"], ["ProgressBar", "fill"]]:
\t\tvar sb = theme.get_stylebox(item[1], item[0])
\t\tif not (sb is StyleBoxTexture) or not (sb.texture is CanvasTexture):
\t\t\t_bad("stylebox %s/%s in %s" % [item[0], item[1], kit])
\t\t\tcontinue
\t\tif sb.axis_stretch_horizontal != StyleBoxTexture.AXIS_STRETCH_MODE_STRETCH or sb.axis_stretch_vertical != StyleBoxTexture.AXIS_STRETCH_MODE_STRETCH:
\t\t\t_bad("tile mode %s/%s" % item)
\t\tif sb.texture.texture_filter != CanvasItem.TEXTURE_FILTER_NEAREST or sb.texture.diffuse_texture == null or sb.texture.get_width() <= 0:
\t\t\t_bad("canvas texture %s/%s" % item)
\t\tok += 1
\tif not (theme.get_stylebox("focus", "Button") is StyleBoxFlat):
\t\t_bad("focus " + kit)
\tvar bar = load(kit + "/ui_health_bar.tscn").instantiate()
\tif not (bar is ProgressBar) or bar.show_percentage or bar.theme == null:
\t\t_bad("health bar " + kit)
\tbar.free()
\tif theme.get_constant("line_spacing", "Label") != 0:
\t\t_bad("line spacing " + kit)
\tprint("CHECK %s styleboxes=%d font=%s" % [kit, ok, theme.default_font.resource_path.get_file()])

func _initialize():
__CHECKS__
\tprint("CHECK fails=%d" % fails)
\tquit(1 if fails else 0)
"""


@unittest.skipUnless(_godot_bin(), "Godot 4 binary not installed")
class GodotLoadTests(unittest.TestCase):
    def test_kit_loads_from_any_depth_with_zero_errors(self):
        godot = _godot_bin()
        with tempfile.TemporaryDirectory() as proj:
            kits = ["kit", "a/kit", "a/b/c/kit"]
            for k in kits:
                ui.generate_ui("all", os.path.join(proj, k), style="rounded", palette="snes_16bit_overworld")
            # absolute mode at its declared folder still works
            ui.generate_ui("all", os.path.join(proj, "abs/kit"), godot_res_prefix="res://abs/kit")
            kits.append("abs/kit")
            with open(os.path.join(proj, "project.godot"), "w", encoding="utf-8") as fh:
                fh.write(_PROJECT)
            checks = "\n".join(f'\t_check("res://{k}")' for k in kits)
            with open(os.path.join(proj, "check.gd"), "w", encoding="utf-8") as fh:
                fh.write(_LOAD_GD.replace("__CHECKS__", checks).replace("__SIZE__", str(GLYPH_H)))
            outs = []
            for args in (["--import"], ["--script", "res://check.gd"]):
                p = subprocess.run([godot, "--headless", "--path", proj, *args], capture_output=True, text=True,
                                   env=_godot_env(proj), timeout=240)
                outs.append(p.stdout + p.stderr)
                self.assertEqual(p.returncode, 0, "\n".join(outs))
        # Known Godot 4 headless quirk, also hit by v1 fonts: when several BMFont files import at once the
        # dummy renderer sometimes reports `Parameter "t" is null` from texture_2d_initialize. It is
        # tolerated in the import pass only; the load pass must be spotless.
        imp = [ln for ln in outs[0].splitlines()
               if 'Parameter "t" is null' not in ln
               and "dummy/storage/texture_storage.h" not in ln
               and "DummyTexture" not in ln]
        log = "\n".join(imp) + "\n" + outs[1]
        for marker in ("CHECKFAIL", "ERROR", "WARNING", "SCRIPT ERROR", "Parse Error", "Failed loading", "Cannot open"):
            self.assertNotIn(marker, log, log)
        self.assertIn("CHECK fails=0", log)
        for k in kits:
            self.assertIn(f"CHECK res://{k} styleboxes=7 font=ui_font.fnt", log)


_RENDER_GD = """extends Control
## Default-filter render probe: five 9-slices stretched to 170x34 at 3x, then themed controls at 1x.
func _ready() -> void:
\tvar seams := Control.new()
\tseams.scale = Vector2(3, 3)
\tadd_child(seams)
\tvar y := 0.0
\tfor n in ["panel", "dialog_box", "button_normal", "health_bar_frame", "slot_frame"]:
\t\tvar p := Panel.new()
\t\tp.add_theme_stylebox_override("panel", load("res://kit/ui_" + n + "_stylebox.tres"))
\t\tp.position = Vector2(0, y)
\t\tp.size = Vector2(170, 34)
\t\tseams.add_child(p)
\t\ty += 40
\tvar box := Control.new()
\tbox.position = Vector2(600, 20)
\tbox.theme = load("res://kit/ui_theme.tres")
\tadd_child(box)
\tvar b := Button.new()
\tb.text = "Play"
\tbox.add_child(b)
\tvar dlg := PanelContainer.new()
\tdlg.theme_type_variation = &"DialogBox"
\tdlg.position = Vector2(0, 30)
\tbox.add_child(dlg)
\tvar l := Label.new()
\tl.text = "Hi there\\ngypq 42"
\tdlg.add_child(l)
\tvar ol := Label.new()
\tol.text = "Outlined"
\tol.add_theme_font_override("font", load("res://ol/ol.fnt"))
\tol.add_theme_font_size_override("font_size", __SIZE__)
\tol.add_theme_color_override("font_color", Color(1, 1, 1, 1))
\tol.position = Vector2(0, 100)
\tbox.add_child(ol)
\tawait get_tree().process_frame
\tawait get_tree().process_frame
\tfor pair in [["button", b], ["label", l], ["outlined", ol]]:
\t\tvar r: Rect2 = pair[1].get_global_rect()
\t\tprint("RECT %s %d %d %d %d" % [pair[0], int(r.position.x), int(r.position.y), int(r.size.x), int(r.size.y)])
\tawait RenderingServer.frame_post_draw
\tget_viewport().get_texture().get_image().save_png("res://shot.png")
\tprint("SHOT done")
\tget_tree().quit()
"""


@unittest.skipUnless(_godot_bin() and shutil.which("xvfb-run"), "Godot 4 and xvfb-run are needed for a real render")
class GodotRenderTests(unittest.TestCase):
    """A real OpenGL (compatibility) render under Xvfb, in a project that keeps Godot's default filter."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        proj = cls.proj = cls.tmp.name
        cls.kit = ui.generate_ui("all", os.path.join(proj, "kit"))
        export_font(os.path.join(proj, "ol"), name="ol", color="#ffffff", outline="#000000")
        with open(os.path.join(proj, "project.godot"), "w", encoding="utf-8") as fh:
            fh.write(_PROJECT)
        with open(os.path.join(proj, "probe.gd"), "w", encoding="utf-8") as fh:
            fh.write(_RENDER_GD.replace("__SIZE__", str(GLYPH_H)))
        with open(os.path.join(proj, "probe.tscn"), "w", encoding="utf-8") as fh:
            fh.write('[gd_scene load_steps=2 format=3]\n\n[ext_resource type="Script" path="res://probe.gd" id="1"]\n\n'
                     '[node name="probe" type="Control"]\nscript = ExtResource("1")\n')
        godot = _godot_bin()
        env = _godot_env(proj, software_gl=True)
        imp = subprocess.run([godot, "--headless", "--path", proj, "--import"], capture_output=True, text=True,
                             env=env, timeout=240)
        run = subprocess.run(["xvfb-run", "-a", "-s", "-screen 0 1280x720x24", godot, "--path", proj,
                              "--rendering-driver", "opengl3", "res://probe.tscn"], capture_output=True, text=True,
                             env=env, timeout=240)
        cls.log = imp.stdout + imp.stderr + run.stdout + run.stderr
        cls.rects = {}
        for line in cls.log.splitlines():
            if line.startswith("RECT "):
                _, name, x, y, w, h = line.split()
                cls.rects[name] = (int(x), int(y), int(w), int(h))
        shot = os.path.join(proj, "shot.png")
        cls.shot = np.asarray(Image.open(shot).convert("RGB")).astype(int) if os.path.isfile(shot) else None

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def setUp(self):
        if self.shot is None:
            self.skipTest("Godot could not render under Xvfb here:\n" + self.log[-2000:])
        for marker in ("SCRIPT ERROR", "Parse Error", "Failed loading", "Cannot open"):
            self.assertNotIn(marker, self.log, self.log)
        self.assertNotIn("ERROR:", "\n".join(ln for ln in self.log.splitlines() if "xic" not in ln.lower()), self.log)

    def test_stretched_nine_slices_have_no_interior_lines(self):
        for i, key in enumerate(["panel", "dialog_box", "button_normal", "health_bar_frame", "slot_frame"]):
            m = self.kit["piece_meta"][key]["margins"]
            y0 = 120 * i
            # the stretched center region at 3x, one source pixel inside each margin
            inner = self.shot[y0 + 3 * (m["top"] + 1):y0 + 3 * (34 - m["bottom"] - 1),
                              3 * (m["left"] + 1):3 * (170 - m["right"] - 1)]
            colors = {tuple(c) for c in inner.reshape(-1, 3).tolist()}
            self.assertEqual(len(colors), 1, f"{key}: {len(colors)} colors inside the stretched center")
            with Image.open(self.kit["pieces"][key]) as im:
                src = im.convert("RGB").getpixel((im.width // 2, im.height // 2))
            self.assertEqual(colors.pop(), tuple(src), key)
            # and the border is the source art, nearest-scaled (crisp): only colors of the piece itself
            band = self.shot[y0:y0 + 102, 0:510].reshape(-1, 3)
            with Image.open(self.kit["pieces"][key]) as im:
                art = {tuple(c[:3]) for c, a in zip(np.asarray(im.convert("RGBA")).reshape(-1, 4).tolist(),
                                                     np.asarray(im.convert("RGBA"))[..., 3].reshape(-1).tolist()) if a}
            self.assertLessEqual({tuple(c) for c in band.tolist()}, art | {self._clear()}, key)

    def _clear(self) -> tuple[int, int, int]:
        return tuple(self.shot[-1, -1].tolist())

    def _ink(self, rect, color) -> np.ndarray:
        x, y, w, h = rect
        crop = self.shot[y:y + h, x:x + w]
        mask = (crop == np.array(color)).all(axis=2)
        ys, xs = np.nonzero(mask)
        self.assertTrue(len(xs), f"no {color} pixels in {rect}")
        return mask[ys.min():ys.max() + 1, xs.min():xs.max() + 1]

    def _want(self, text: str) -> np.ndarray:
        m = text_mask(text)
        ys, xs = np.nonzero(m)
        return m[ys.min():ys.max() + 1, xs.min():xs.max() + 1]

    def _theme_color(self, item: str) -> tuple[int, int, int]:
        theme = Path(self.kit["godot"]["theme"]).read_text()
        vals = re.search(re.escape(item) + r" = Color\(([^)]*)\)", theme).group(1).split(",")
        return tuple(int(round(float(v) * 255)) for v in vals[:3])

    def test_themed_button_and_label_use_the_pixel_font(self):
        x, y, w, h = self.rects["button"]
        c = self.kit["piece_meta"]["button_normal"]["content"]
        rect = (x + c["left"], y + c["top"], w - c["left"] - c["right"], h - c["top"] - c["bottom"])
        self.assertEqual(h, ui.DEFAULT_SIZES["button"][1])  # one line of the font fits the default button
        got = self._ink(rect, self._theme_color("Button/colors/font_color"))
        self.assertTrue(np.array_equal(got, self._want("Play")), "button text is not the pixel font 1:1")
        got = self._ink(self.rects["label"], self._theme_color("Label/colors/font_color"))
        self.assertTrue(np.array_equal(got, self._want("Hi there\ngypq 42")), "label text / line height")
        # binary coverage: only the fill and the ink inside the button's content box
        bx, by, bw, bh = rect
        region = {tuple(p) for p in self.shot[by:by + bh, bx:bx + bw].reshape(-1, 3).tolist()}
        self.assertEqual(len(region), 2, region)

    def test_outlined_font_keeps_one_pixel_gaps_in_godot(self):
        x, y, w, h = self.rects["outlined"]
        crop = self.shot[y - 2:y + h + 2, x - 2:x + w + 2]
        ink = (crop == 255).all(axis=2)
        ys, xs = np.nonzero(ink)
        ink = ink[ys.min():ys.max() + 1, xs.min():xs.max() + 1]
        self.assertTrue(np.array_equal(ink, self._want("Outlined")))
        runs = _runs(ink.any(axis=0))
        self.assertEqual({b[0] - a[1] for a, b in zip(runs, runs[1:])}, {1}, runs)
        line = (crop == 0).all(axis=2)[ys.min() - 1:ys.max() + 2, xs.min() - 1:xs.max() + 2]
        m1 = np.pad(ink, 1)
        self.assertTrue(np.array_equal(line, font._dilate8(m1) & ~m1), "outline must be the exact 1 px ring")


if __name__ == "__main__":
    unittest.main()
