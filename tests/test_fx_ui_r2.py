"""Round-2 T4 tests: shape-first 8-frame FX, UI kit legibility / centring / new controls, kerned Latin-1 font."""
from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from mode8 import export, font, fx, ui  # noqa: E402
from mode8.lint import lint_image  # noqa: E402
from mode8.pixelize import load_palette_set, resolve_palette  # noqa: E402
from mode8.quality import checker_ratio, orphan_stats  # noqa: E402

FX_PALETTES = (None, "nes_master_gothic", "snes_16bit_overworld", "cyberpunk_neon")
UI_PALETTES = ("nes_master_gothic", "snes_16bit_overworld", "cyberpunk_neon")
# The palette x style x piece loop runs a rotating subset by default (every palette, style and piece still
# appears); MODE8_FULL_MATRIX=1 runs all of it.
FULL_MATRIX = bool(os.environ.get("MODE8_FULL_MATRIX"))


def _opaque(im: Image.Image) -> np.ndarray:
    return np.asarray(im)[..., 3] > 0


def _holes(mask: np.ndarray) -> int:
    """Transparent pixels not connected to the border (a ring's hole)."""
    h, w = mask.shape
    seen = np.zeros_like(mask)
    stack = [(y, x) for y in range(h) for x in (0, w - 1)] + [(y, x) for x in range(w) for y in (0, h - 1)]
    while stack:
        y, x = stack.pop()
        if 0 <= y < h and 0 <= x < w and not mask[y, x] and not seen[y, x]:
            seen[y, x] = True
            stack += [(y + 1, x), (y - 1, x), (y, x + 1), (y, x - 1)]
    return int((~mask & ~seen).sum())


class StandaloneFxTests(unittest.TestCase):
    def test_eight_keyed_frames_with_durations(self) -> None:
        self.assertEqual(len(fx.STANDALONE_FX_KINDS), 8)
        for kind in fx.STANDALONE_FX_KINDS:
            frames, meta = fx.generate_fx_frames(kind)
            self.assertEqual(len(frames), 8, kind)
            anim = meta["animation"]
            self.assertEqual(anim["durations"], list(fx.FX_DURATIONS[kind]), kind)
            self.assertAlmostEqual(anim["fps"], 8000.0 / sum(fx.FX_DURATIONS[kind]), places=2)
            self.assertEqual(anim["loop"], kind in fx.FX_LOOPS)
            json.dumps(meta)

    def test_clean_pixels_on_every_palette(self) -> None:
        """P3 zero, no lone pixels, binary alpha, palette-locked, lint-clean, deterministic."""
        for pal in FX_PALETTES:
            allowed = load_palette_set(resolve_palette(pal)) if pal else None
            for kind in fx.STANDALONE_FX_KINDS:
                frames, meta = fx.generate_fx_frames(kind, palette_path=pal, seed=3)
                again, _ = fx.generate_fx_frames(kind, palette_path=pal, seed=3)
                for name, im in frames.items():
                    label = f"{pal}/{name}"
                    a = np.asarray(im)
                    self.assertEqual(set(np.unique(a[..., 3]).tolist()) - {0, 255}, set(), label)
                    self.assertEqual(checker_ratio(im), 0.0, label)
                    self.assertEqual(orphan_stats(im)["orphans"], 0, label)
                    self.assertTrue(np.array_equal(a, np.asarray(again[name])), label)
                    if allowed is not None:
                        cols = {tuple(c) for c in a[a[..., 3] > 0][:, :3].tolist()}
                        self.assertTrue(cols <= allowed, label)
                        self.assertTrue(lint_image(im, palette=pal)["pass"], label)
                    self.assertLessEqual(len(meta["colors_used"]), 16, label)

    def test_shape_first_motion(self) -> None:
        """Anticipation smaller than the burst, mass leaves by shrinking, never a disc-then-ring."""
        for kind in fx.STANDALONE_FX_KINDS:
            frames = list(fx.generate_fx_frames(kind)[0].values())
            areas = [int(_opaque(f).sum()) for f in frames]
            self.assertGreaterEqual(len({f.tobytes() for f in frames}), 7, kind)
            for i, f in enumerate(frames):
                m = _opaque(f)
                self.assertLessEqual(_holes(m), max(6, int(0.1 * m.sum())), f"{kind}_{i:02d} has a hole (ring)")
            if kind == "sparkle":
                continue
            peak = max(areas)
            self.assertLess(areas[0], peak, kind)
            self.assertLess(areas[-1], 0.5 * peak, kind)

    def test_outline_policies(self) -> None:
        def ring(im):
            a = np.asarray(im)
            op = a[..., 3] > 0
            p = np.pad(~op, 1, constant_values=True)
            edge = op & (p[:-2, 1:-1] | p[2:, 1:-1] | p[1:-1, :-2] | p[1:-1, 2:])
            return {tuple(c) for c in a[edge][:, :3].tolist()}

        im = fx.generate_fx_frames("explosion", palette_path="nes_master_gothic", outline="ramp")[0]["explosion_02"]
        self.assertNotIn((0, 0, 0), ring(im))      # D5: the darkest ramp tone, not #000000
        im = fx.generate_fx_frames("explosion", outline="black")[0]["explosion_02"]
        self.assertEqual(ring(im), {(0, 0, 0)})
        none = fx.generate_fx_frames("explosion", outline="none")[0]["explosion_02"]
        ramp = fx.generate_fx_frames("explosion", outline="ramp")[0]["explosion_02"]
        self.assertLess(int(_opaque(none).sum()), int(_opaque(ramp).sum()))
        with self.assertRaises(ValueError):
            fx.generate_fx_frames("explosion", outline="thick")

    def test_other_counts_and_sizes_stay_clean(self) -> None:
        for kind in ("explosion", "slash_arc", "heal"):
            for n, size in ((4, None), (12, (48, 48))):
                frames, meta = fx.generate_fx_frames(kind, frames=n, size=size)
                self.assertEqual(len(frames), n)
                self.assertEqual(len(meta["animation"]["durations"]), n)
                for name, im in frames.items():
                    self.assertEqual(checker_ratio(im), 0.0, name)
                    self.assertEqual(orphan_stats(im)["orphans"], 0, name)

    def test_dissolve_has_no_dither(self) -> None:
        from mode8.drafts import make_draft_image

        src = make_draft_image("humanoid_right", resolve_palette("nes_master_gothic"))
        frames, _ = fx.generate_fx_frames("dissolve", src=src, frames=8)
        counts = [int(_opaque(im).sum()) for im in frames.values()]
        self.assertTrue(all(a >= b for a, b in zip(counts, counts[1:])), counts)
        self.assertLess(counts[-1], 0.2 * counts[0])
        for name, im in frames.items():
            self.assertEqual(checker_ratio(im), 0.0, name)

    def test_timing_sidecar_reaches_export(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            res = fx.generate_fx("explosion,sparkle", os.path.join(td, "fx"))
            self.assertTrue(res["timing_sidecar"].endswith("fx.anim.json"))
            doc = json.load(open(res["timing_sidecar"]))
            self.assertEqual(doc["animations"]["explosion"]["durations"], list(fx.FX_DURATIONS["explosion"]))
            fx.generate_fx("heal", os.path.join(td, "fx"))           # a second run merges, never drops
            doc = json.load(open(res["timing_sidecar"]))
            self.assertEqual(set(doc["animations"]), {"explosion", "sparkle", "heal"})
            exp = export.export_sprites(os.path.join(td, "fx"), os.path.join(td, "exp"), name="fx", formats=["atlas"])
            self.assertTrue(exp["animations"]["sparkle"]["loop"])
            self.assertFalse(exp["animations"]["explosion"]["loop"])


class UiKitTests(unittest.TestCase):
    def test_every_piece_clean_on_every_palette(self) -> None:
        pals = [None] + sorted(p[:-4] for p in os.listdir(Path(ui.__file__).parent / "palettes") if p.endswith(".gpl"))
        pieces = ui.ui_pieces()
        seen = set()
        for p, pal in enumerate(pals):
            for i, (kind, state) in enumerate(pieces):
                # every piece on every palette; the style rotates with the palette and the piece, so every
                # (piece, style) pair still runs on several palettes (all of them with MODE8_FULL_MATRIX=1)
                for style in (ui.UI_STYLES if FULL_MATRIX else (ui.UI_STYLES[(p + i) % len(ui.UI_STYLES)],)):
                    seen.add((kind, state, style))
                    lint_pal = pal if pal else ui._kit_palette(None, style, None)
                    im, meta = ui.generate_ui_image(kind, pal, None, style, state)
                    label = f"{pal}/{style}/{ui.piece_key(kind, state)}"
                    self.assertEqual(checker_ratio(im), 0.0, label)
                    self.assertEqual(orphan_stats(im)["orphans"], 0, label)
                    self.assertTrue(lint_image(im, palette=lint_pal)["pass"], label)
        self.assertEqual(len(seen), len(pieces) * len(ui.UI_STYLES))

    def test_outline_follows_the_palette_d5(self) -> None:
        """B-fix (round 2): UI pieces outline in the palette's darkest color like props and generated art;
        outline_black=True draws #000000. Text keeps 4.5:1 either way."""
        from mode8.tile import prop_outline_color

        pals = sorted(p[:-4] for p in os.listdir(Path(ui.__file__).parent / "palettes") if p.endswith(".gpl"))
        black = np.array([0, 0, 0])
        for p, pal in enumerate([None] + pals):
            dark = prop_outline_color(pal) if pal else ui.ui_outline_color(None)
            self.assertIn(dark, ui._kit_palette(pal, "bevel", None))
            for style in ui.UI_STYLES:
                for i, (kind, state) in enumerate(ui.ui_pieces()):
                    if not FULL_MATRIX and (p + i) % 3:
                        continue
                    im, _ = ui.generate_ui_image(kind, pal, None, style, state)
                    a = np.asarray(im)
                    on = a[..., 3] == 255
                    label = f"{pal}/{style}/{ui.piece_key(kind, state)}"
                    self.assertFalse((a[..., :3][on] == black).all(-1).any(), label)
                    inked, _ = ui.generate_ui_image(kind, pal, None, style, state, outline_black=True)
                    b = np.asarray(inked)
                    np.testing.assert_array_equal(b[..., 3], a[..., 3])
                    # the outer contour is what changes: darkest color <-> #000000 (the flat style and disabled
                    # pieces draw their contour in the frame ink either way; fills have none). Where the
                    # outline shares a tone with the frame ink, a chamfer's diagonal step is resolved inside
                    # the frame (no checkerboard, the contour unbroken): two pixels per corner at most.
                    ring = (a[..., :3] != b[..., :3]).any(-1)
                    swapped = ring & (a[..., :3] == np.array(dark)).all(-1) & (b[..., :3] == black).all(-1)
                    self.assertLessEqual(int((ring & ~swapped).sum()), 8, label)
                    if style != "flat" and (kind in ("panel", "dialog_box", "slot_frame") or (
                            kind in ("button", "tab") and state != "disabled") or (kind, state) == ("health_bar", "frame")):
                        self.assertTrue(ring.any(), label)
                        pad = np.pad(on, 1)
                        edge = on & ~(pad[:-2, 1:-1] & pad[2:, 1:-1] & pad[1:-1, :-2] & pad[1:-1, 2:])
                        if kind == "tab" and state == "selected":
                            edge[-1] = False                     # open at the bottom: it joins the panel
                        self.assertTrue((a[edge][:, :3] == np.array(dark)).all(), f"{label}: contour broken")
                        self.assertTrue((b[edge][:, :3] == black).all(), f"{label}: black contour broken")
                    self.assertTrue(lint_image(inked, palette=(pal or ui._kit_palette(None, style, None)))["pass"], label)
        with tempfile.TemporaryDirectory() as td:
            rep = ui.generate_ui(["panel", "button"], td, palette="nes_master_gothic", outline_black=True)
            self.assertTrue(rep["outline_black"])
            self.assertTrue(json.load(open(rep["json"]))["outline_black"])
            self.assertFalse(ui.generate_ui(["panel"], os.path.join(td, "d5"), palette="nes_master_gothic")["outline_black"])
            ok, rep = ui.render_ui_preview("nes_master_gothic", "rounded", outline_black=True)
            self.assertTrue(rep["pass"])

    def test_text_reaches_4_5_to_1(self) -> None:
        pals = [None] + sorted(p[:-4] for p in os.listdir(Path(ui.__file__).parent / "palettes") if p.endswith(".gpl"))
        for pal in pals:
            for style in ui.UI_STYLES:
                ramp, tc = ui.ui_ramp(pal, style), ui.ui_text_colors(pal, style)
                self.assertGreaterEqual(ui._contrast(tc["text"], ramp["field"]), ui.TEXT_CONTRAST, (pal, style))
                self.assertGreaterEqual(ui._contrast(tc["button"], ramp["button_face"]), ui.TEXT_CONTRAST, (pal, style))

    def test_mock_labels_centred_and_legible(self) -> None:
        """Acceptance T4-2: 4 styles x 3 palettes, labels centred within 1 px, contrast >= 4.5 (measured)."""
        for pal in UI_PALETTES:
            for style in ui.UI_STYLES:
                im, rep = ui.render_ui_preview(pal, style)
                self.assertEqual(im.size, ui.PREVIEW_SIZE)
                self.assertTrue(rep["pass"], (pal, style, [l for l in rep["labels"] if l.get("enabled")]))
                self.assertGreaterEqual(rep["min_contrast"], 4.5)
                self.assertLessEqual(rep["max_offset"], 1.0)

    def test_content_margins_centre_on_the_face(self) -> None:
        for style in ui.UI_STYLES:
            for kind, state in ui.ui_pieces(["button", "tab", "tooltip"]):
                _, meta = ui.generate_ui_image(kind, None, None, style, state)
                fl, ft, fr, fb = ui._face_insets(style, kind, state)
                c = meta["content"]
                self.assertEqual(c["top"] - c["bottom"], ft - fb, (style, kind, state))
                self.assertGreaterEqual(meta["size"][1] - c["top"] - c["bottom"], ui.FONT_LINE, (style, kind, state))

    def test_studs_are_opt_in(self) -> None:
        plain, _ = ui.generate_ui_image("dialog_box", "nes_master_gothic", None, "bevel")
        studs, _ = ui.generate_ui_image("dialog_box", "nes_master_gothic", None, "bevel", studs=True)
        acc = ui.ui_ramp("nes_master_gothic", "bevel")["accent"]
        n = lambda im: int((np.asarray(im)[..., :3] == np.array(acc)).all(-1).sum())  # noqa: E731
        self.assertEqual(n(plain), 0)
        self.assertGreater(n(studs), 8)

    def test_new_controls_and_icons(self) -> None:
        for kind in ("checkbox", "slider", "tab", "tooltip", "cursor"):
            self.assertIn(kind, ui.UI_KINDS)
        _, meta = ui.generate_ui_image("cursor")
        self.assertEqual((meta["nine_slice"], meta["hotspot"]), (False, [0, 0]))
        _, meta = ui.generate_ui_image("slider", state="grabber")
        self.assertEqual(meta["size"], [7, 11])
        self.assertFalse(meta["nine_slice"])
        for st in ui.CHECKBOX_STATES:
            im, meta = ui.generate_ui_image("checkbox", state=st)
            self.assertEqual(im.size, (9, 9), st)

    def test_godot_export_wires_every_control(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            rep = ui.generate_ui("all", td, palette="nes_master_gothic", style="scifi", preview=os.path.join(td, "p.png"))
            self.assertTrue(rep["pass"])
            self.assertTrue(rep["preview"]["pass"])
            theme = open(rep["godot"]["theme"]).read()
            for item in ("CheckBox/icons/checked", "CheckBox/icons/radio_unchecked", "HSlider/icons/grabber_highlight",
                         "HSlider/styles/slider", "TabBar/styles/tab_selected", "TabContainer/styles/panel",
                         "TooltipPanel/styles/panel", "CheckBox/styles/focus", "HSlider/styles/focus",
                         "TabBar/styles/tab_focus", "TooltipLabel/colors/font_color", "CheckBox/constants/h_separation"):
                self.assertIn(item, theme, item)
            for key in rep["piece_meta"]:
                meta = rep["piece_meta"][key]
                if not meta["nine_slice"]:
                    tres = open(os.path.join(td, meta["texture"])).read()
                    self.assertIn("texture_filter = 1", tres)
            scene = open(rep["godot"]["scenes"]["preview"]).read()
            self.assertIn("texture_filter = 1", scene)
            for ref in re.findall(r'path="([^"]+)"', scene):
                self.assertTrue(os.path.isfile(os.path.join(td, ref)), ref)
            manifest = json.load(open(rep["json"]))
            self.assertEqual(manifest["format_version"], 3)
            self.assertIn("text_colors", manifest)


class FontR2Tests(unittest.TestCase):
    def test_latin1_supplement(self) -> None:
        for code in range(160, 256):
            self.assertIn(chr(code), font.GLYPHS, hex(code))
        for ch, (base, _mark) in font._COMPOSED.items():
            self.assertNotEqual(font._FULL[ch], font._FULL[base], ch)
        for ch in "ÀÉÎÕÜÅÑ":
            self.assertIn(ch, font.GLYPHS_ABOVE, ch)           # capitals carry the accent in the leading
        self.assertLessEqual(font.ACCENT_H, font.LEADING)     # so it never meets the descenders above
        self.assertEqual(font.text_height("Élan"), font.GLYPH_H + font.ACCENT_H)
        self.assertEqual(font.text_top("Élan"), font.ACCENT_H)
        self.assertEqual(font.text_top("Elan"), 0)
        self.assertEqual(font.render_text("“quote”").size, font.render_text('"quote"').size)

    def test_kerning_tightens_without_touching(self) -> None:
        for pair in ("To", "Ty", "LT", "P.", "Yo"):
            self.assertLess(font.kerning(*pair), 0, pair)
            self.assertLess(font.text_width(pair), font.text_width(pair, kern=False), pair)
        self.assertEqual(font.kerning("T", "o", mono=True), 0)
        self.assertEqual(font.text_width("To", mono=True), font.text_width("To", mono=True, kern=False))
        for (a, b), k in font.KERNING.items():
            self.assertTrue(-font.MAX_KERN <= k < 0)
            xs, width = font._pens(a + b, False, True)
            canvas_a = np.zeros((font._FULL_H, width + 2), dtype=bool)
            canvas_b = np.zeros_like(canvas_a)
            for canvas, ch, x in ((canvas_a, a, xs[0]), (canvas_b, b, xs[1])):
                x0, w = font._SPANS[ch]
                canvas[:, x:x + w] |= font._GLYPH_MASKS[ch][:, x0:x0 + w]
            grown = canvas_a.copy()
            for dy in (-1, 0, 1):
                for dx in (-1, 0, 1):
                    grown |= np.roll(np.roll(canvas_a, dy, axis=0), dx, axis=1)
            self.assertFalse((grown & canvas_b).any(), f"{a}{b} touches after kerning {k}")

    def test_export_latin1_and_kernings(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            r = font.export_font(td, scale=2)
            self.assertEqual((r["glyph_count"], r["charset"]), (191, "latin1"))
            fnt = open(r["fnt"]).read()
            m = re.search(r"^kernings count=(\d+)$", fnt, re.M)
            self.assertIsNotNone(m)
            self.assertEqual(int(m.group(1)), r["kerning_pairs"])
            self.assertIn(f"kerning first={ord('T')} second={ord('o')} amount={2 * font.kerning('T', 'o')}", fnt)
            e = re.search(rf"^char id={ord('É')} .*yoffset=(-?\d+)", fnt, re.M)
            self.assertEqual(int(e.group(1)), (font.LEADING - font.ACCENT_H) * 2)
            a = font.export_font(os.path.join(td, "a"), charset="ascii", kern=False)
            self.assertEqual(a["glyph_count"], 95)
            self.assertNotIn("kerning", open(a["fnt"]).read())
            mono = font.export_font(os.path.join(td, "m"), mono=True)
            self.assertNotIn("kernings", open(mono["fnt"]).read())


if __name__ == "__main__":
    unittest.main()
