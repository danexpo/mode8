"""mode8.verify round 1 (wave B): animation limits that scale with the frame height, and BMFont pages
(glyph atlases / tint masks) in the lint-every-PNG pass."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from mode8.font import export_font  # noqa: E402
from mode8.pixelize import load_palette, resolve_palette  # noqa: E402
from mode8.ui import generate_ui  # noqa: E402
from mode8.verify import anim_limits, check_animation_stability, run_verify, verify_assets  # noqa: E402

GOTHIC = resolve_palette("nes_master_gothic")


def _body(h: int, w: int | None = None, dy: int = 0, dx: int = 0, color=(124, 140, 176)) -> Image.Image:
    """A w x h canvas with a block body standing on row h-2 (shifted by dx, dy)."""
    w = w or h
    arr = np.zeros((h, w, 4), dtype=np.uint8)
    bw, bh = max(2, w // 4), max(4, h // 2)
    x0, y1 = w // 2 - bw // 2 + dx, h - 2 + dy
    arr[y1 - bh + 1:y1 + 1, x0:x0 + bw] = (*color, 255)
    return Image.fromarray(arr, "RGBA")


class AnimLimitTests(unittest.TestCase):
    def test_limits_scale_with_height(self) -> None:
        for h, foot, jitter in ((36, 2, 4), (40, 2, 4), (72, 4, 8), (144, 8, 16), (8, 2, 4)):
            lim = anim_limits(h)
            self.assertEqual((lim["max_foot_drift"], lim["max_bbox_jitter"]), (foot, jitter), h)
            self.assertEqual(lim["scaled"], {"max_foot_drift": True, "max_bbox_jitter": True})
        explicit = anim_limits(72, max_foot_drift=1, max_bbox_jitter=0)
        self.assertEqual((explicit["max_foot_drift"], explicit["max_bbox_jitter"]), (1, 0))
        self.assertEqual(explicit["scaled"], {"max_foot_drift": False, "max_bbox_jitter": False})
        mixed = anim_limits(72, max_bbox_jitter=5)
        self.assertEqual((mixed["max_foot_drift"], mixed["max_bbox_jitter"]), (4, 5))
        self.assertEqual(mixed["scaled"], {"max_foot_drift": True, "max_bbox_jitter": False})
        for bad in (-1, True):
            with self.assertRaises(ValueError):
                anim_limits(36, max_foot_drift=bad)

    def test_a_64x72_sprite_is_held_to_the_proportions_of_a_32x36_one(self) -> None:
        big = {"idle": _body(72, 64), "walk_0": _body(72, 64, dy=-3)}  # 3 px at 72 px = 1.5 px at 36 px
        rep = check_animation_stability(big)
        self.assertTrue(rep["pass"], rep["issues"])
        self.assertEqual((rep["max_foot_drift_allowed"], rep["max_bbox_jitter_allowed"]), (4, 8))
        self.assertEqual(rep["limits_scaled"], {"max_foot_drift": True, "max_bbox_jitter": True})
        strict = check_animation_stability(big, max_foot_drift=2)  # an explicit limit works as in 1.0
        self.assertEqual([(i["frame"], i["kind"]) for i in strict["issues"]], [("walk_0", "foot_drift")])
        self.assertEqual(strict["limits_scaled"]["max_foot_drift"], False)
        small = check_animation_stability({"idle": _body(36, 32), "walk_0": _body(36, 32, dy=-3)})
        self.assertEqual([(i["frame"], i["kind"]) for i in small["issues"]], [("walk_0", "foot_drift")])
        self.assertEqual(small["max_foot_drift_allowed"], 2)

    def test_run_verify_defaults_to_scaled_limits(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            frames = Path(td) / "assets" / "hero"
            frames.mkdir(parents=True)
            _body(72, 64).save(frames / "idle.png")
            _body(72, 64, dy=-3).save(frames / "walk_0.png")
            rep = run_verify(assets_dir=Path(td) / "assets", check_anim=True)
            anim = rep["animations"]["hero"]
            self.assertTrue(rep["animation_pass"], anim["issues"])
            self.assertEqual((anim["max_foot_drift_allowed"], anim["max_bbox_jitter_allowed"]), (4, 8))
            rep = run_verify(assets_dir=Path(td) / "assets", check_anim=True, max_foot_drift=2)
            self.assertFalse(rep["animation_pass"])
            self.assertFalse(rep["pass"])


class FontPageTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_ui_kit_font_is_a_tint_mask_and_the_kit_verifies(self) -> None:
        ui = self.tmp / "ui"
        generate_ui("all", str(ui), palette=GOTHIC, name="ui")
        font_png = ui / "ui_font.png"
        arr = np.asarray(Image.open(font_png).convert("RGBA"))
        self.assertEqual({tuple(int(v) for v in c) for c in arr[..., :3][arr[..., 3] >= 128]}, {(255, 255, 255)})
        rep = run_verify(assets_dir=str(ui), palette=GOTHIC)
        self.assertTrue(rep["pass"], rep["failed_assets"])
        self.assertEqual(rep["tint_masks"], ["ui_font.png"])
        rows = {r["file"]: r for r in verify_assets(ui, palette=GOTHIC)["results"]}
        self.assertEqual((rows["ui_font.png"]["font_page"], rows["ui_font.png"]["skipped_rules"]),
                         (True, ["palette", "stray"]))
        self.assertTrue(rows["ui_font.png"]["pass"])
        self.assertNotIn("font_page", rows["ui_panel.png"])  # every other piece is linted in full

    def test_the_same_png_without_its_fnt_is_still_linted_in_full(self) -> None:
        ui = self.tmp / "ui"
        generate_ui("all", str(ui), palette=GOTHIC, name="ui")
        (ui / "ui_font.fnt").unlink()
        rep = run_verify(assets_dir=str(ui), palette=GOTHIC)
        self.assertFalse(rep["pass"])
        failed = {r["file"]: {e["rule"] for e in r["errors"]} for r in rep["failed_assets"]}
        self.assertEqual(failed, {"ui_font.png": {"palette", "stray"}})
        self.assertNotIn("tint_masks", rep)

    def test_colored_font_keeps_the_palette_rule(self) -> None:
        pal = load_palette(GOTHIC)
        light = "#{:02x}{:02x}{:02x}".format(*(int(v) for v in pal[-1]))
        dark = "#{:02x}{:02x}{:02x}".format(*(int(v) for v in pal[0]))
        export_font(str(self.tmp / "font"), name="pixel", color=light, outline=dark)  # two colors: not a mask
        rep = verify_assets(self.tmp / "font", palette=GOTHIC)
        row = rep["results"][0]
        self.assertEqual((row["file"], row["font_page"], row["skipped_rules"]), ("pixel.png", True, ["stray"]))
        self.assertTrue(rep["assets_pass"], rep["failed_assets"])
        self.assertNotIn("tint_masks", rep)
        off = self.tmp / "off"
        export_font(str(off), name="pixel", color="#ff00ff", outline="#00ff00")  # not palette colors
        rep = verify_assets(off, palette=GOTHIC)
        self.assertEqual([{e["rule"] for e in r["errors"]} for r in rep["failed_assets"]], [{"palette"}])

    def test_alpha_rule_still_applies_to_a_font_page(self) -> None:
        ui = self.tmp / "ui"
        generate_ui("panel", str(ui), palette=GOTHIC, name="ui")
        arr = np.array(Image.open(ui / "ui_font.png").convert("RGBA"))
        ys, xs = np.nonzero(arr[..., 3])
        arr[ys[0], xs[0], 3] = 100
        Image.fromarray(arr, "RGBA").save(ui / "ui_font.png")
        rep = verify_assets(ui, palette=GOTHIC)
        bad = {r["file"]: [e["rule"] for e in r["errors"]] for r in rep["failed_assets"]}
        self.assertEqual(bad, {"ui_font.png": ["alpha"]})

    def test_font_pages_are_never_animation_frames(self) -> None:
        hop = self.tmp / "assets" / "hop"
        hop.mkdir(parents=True)
        _body(36, 32).save(hop / "hop_0.png")
        _body(36, 32).save(hop / "hop_1.png")
        export_font(str(hop), name="glyphs")
        rep = verify_assets(self.tmp / "assets", check_anim=True, recursive=True)
        names = [f["name"] for f in rep["animations"]["hop"]["frames"]]
        self.assertEqual(names, ["hop_0", "hop_1"])
        self.assertTrue(rep["animation_pass"])
        self.assertEqual(rep["tint_masks"], [os.path.join("hop", "glyphs.png")])


if __name__ == "__main__":
    unittest.main()
