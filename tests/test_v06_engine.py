"""v0.6 engine tests: adaptive chroma key + edge despill, palette-swap recolor + Godot shader, VFX frame kit."""
from __future__ import annotations

from mode8.errors import NotFoundError
import contextlib
import io
import json
import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
from PIL import Image

import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from timeouts import TimeLimitMixin  # noqa: E402
from mode8 import cli, export, fx, gen, recolor  # noqa: E402
from mode8.drafts import make_draft, make_draft_image
from mode8.lint import add_outer_outline, key_fringe_mask, lint_image, lint_sprite
from mode8.pixelize import (
    KEY_CANDIDATES,
    despill_edges,
    load_palette,
    load_palette_set,
    parse_key_color,
    pick_key_color,
    pixelize_image,
    resolve_palette,
    srgb_to_oklab,
)
try:  # `unittest discover -s tests` puts tests/ on sys.path; `-m unittest tests.x` resolves the package form
    from test_gen_doctor import MockComfy
except ImportError:  # pragma: no cover - depends on the runner
    from tests.test_gen_doctor import MockComfy

NEON = resolve_palette("cyberpunk_neon")
CRIMSON = resolve_palette("nes_crimson_hero")
COBALT = resolve_palette("nes_cobalt_brick")
MONO = resolve_palette("monochrome_1bit")
GOTHIC = resolve_palette("nes_master_gothic")
MAGENTA = (255, 0, 255)


def _run_cli(argv: list[str]) -> tuple[int, dict]:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = cli.main(argv)
    return code, json.loads(buf.getvalue().strip().splitlines()[-1])


def _colors(im: Image.Image) -> set[tuple[int, int, int]]:
    a = np.asarray(im.convert("RGBA"))
    px = a[..., :3][a[..., 3] > 0]
    return {tuple(int(v) for v in c) for c in np.unique(px.reshape(-1, 3), axis=0)} if len(px) else set()


def _sprite(palette: str, archetype: str = "humanoid_right") -> Image.Image:
    return add_outer_outline(make_draft_image(archetype, palette))


class _TmpCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()


# ---------------------------------------------------------------------------
# Adaptive key color
# ---------------------------------------------------------------------------

class TestKeyColor(unittest.TestCase):
    def _margin(self, pal: np.ndarray, rgb) -> float:
        lab = srgb_to_oklab(pal)
        return float(np.sqrt(((lab - srgb_to_oklab(np.array(rgb, dtype=float))) ** 2).sum(-1)).min())

    def test_no_palette_defaults_to_magenta(self) -> None:
        self.assertEqual(pick_key_color(None), (MAGENTA, "magenta", 1.0))
        self.assertEqual(pick_key_color(np.zeros((0, 3), dtype=np.uint8)), (MAGENTA, "magenta", 1.0))

    def test_cyberpunk_neon_avoids_magenta_with_larger_margin(self) -> None:
        pal = load_palette(NEON)
        rgb, name, margin = pick_key_color(pal)
        self.assertNotEqual(name, "magenta")
        self.assertEqual(rgb, KEY_CANDIDATES[name])
        mag = self._margin(pal, MAGENTA)
        self.assertGreater(margin, mag + 0.03, (name, margin, mag))
        self.assertAlmostEqual(margin, self._margin(pal, rgb), places=6)
        # the chosen key has the (near-)largest margin of every candidate
        best = max(self._margin(pal, c) for c in KEY_CANDIDATES.values())
        self.assertGreaterEqual(margin, best - 0.0100001)

    def test_classic_palettes_keep_magenta(self) -> None:
        for p in (CRIMSON, GOTHIC):
            with self.subTest(p=p):
                self.assertEqual(pick_key_color(load_palette(p))[1], "magenta")

    def test_every_bundled_palette_gets_a_safe_key(self) -> None:
        from mode8.pixelize import list_bundled_palettes
        for name in list_bundled_palettes():
            pal = load_palette(resolve_palette(name))
            _, kname, margin = pick_key_color(pal)
            with self.subTest(palette=name, key=kname):
                self.assertGreater(margin, 0.14, "key must sit outside the lint fringe radius")

    def test_parse_key_color_forms(self) -> None:
        pal = load_palette(CRIMSON)
        self.assertEqual(parse_key_color("auto", pal), pick_key_color(pal))
        self.assertEqual(parse_key_color(None, pal), pick_key_color(pal))
        rgb, name, m = parse_key_color("green", pal)
        self.assertEqual((rgb, name), ((0, 255, 0), "green"))
        self.assertAlmostEqual(m, self._margin(pal, (0, 255, 0)), places=6)
        self.assertEqual(parse_key_color("#00FF00", pal)[:2], ((0, 255, 0), "green"))
        self.assertEqual(parse_key_color((0, 0, 255))[:2], ((0, 0, 255), "blue"))
        self.assertEqual(parse_key_color("#123456"), ((0x12, 0x34, 0x56), "custom", 1.0))
        for bad in ("purple", "#12345", (1, 2), (300, 0, 0), "zz0000"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                parse_key_color(bad, pal)


# ---------------------------------------------------------------------------
# Edge despill
# ---------------------------------------------------------------------------

CYAN_NEON = (48, 236, 240)
PINK_NEON = (240, 52, 152)


def _blend(c, k, t: float) -> tuple[int, int, int]:
    return tuple(int(round(a + (b - a) * t)) for a, b in zip(c, k))


class TestDespill(unittest.TestCase):
    def _neon_sprite(self) -> tuple[np.ndarray, np.ndarray]:
        rgb = np.zeros((12, 12, 3), dtype=np.uint8)
        rgb[:] = MAGENTA
        rgb[3:9, 3:9] = CYAN_NEON
        rgb[5:7, 3:9] = PINK_NEON  # neon pink band reaching both silhouette edges
        rgb[3, 4:8] = _blend(CYAN_NEON, MAGENTA, 0.6)  # heavy fringe on the top edge
        rgb[8, 4:6] = _blend(CYAN_NEON, MAGENTA, 0.3)  # light spill on the bottom edge
        alpha = np.zeros((12, 12), dtype=np.uint8)
        alpha[3:9, 3:9] = 255
        return rgb, alpha

    def test_strips_fringe_and_keeps_neon_interior(self) -> None:
        rgb, alpha = self._neon_sprite()
        out_rgb, out_a = despill_edges(rgb, alpha, MAGENTA)
        # heavy fringe dropped, light spill restored to the interior neon
        self.assertTrue((out_a[3, 4:8] == 0).all())
        self.assertTrue((out_rgb[8, 4:6] == CYAN_NEON).all())
        self.assertTrue((out_a[8, 4:6] == 255).all())
        # genuine neon pink on the edge (P == interior C) is never touched
        self.assertTrue((out_rgb[5:7, 3] == PINK_NEON).all())
        self.assertTrue((out_rgb[5:7, 8] == PINK_NEON).all())
        # interior pixels are never altered
        np.testing.assert_array_equal(out_rgb[4:8, 4:8], rgb[4:8, 4:8])
        np.testing.assert_array_equal(out_a[4:8, 4:8], alpha[4:8, 4:8])
        # the remaining edge has no key fringe at all
        arr = np.dstack([out_rgb, out_a])
        self.assertEqual(int(key_fringe_mask(arr, MAGENTA).sum()), 0)

    def test_noop_cases(self) -> None:
        rgb, alpha = self._neon_sprite()
        full = np.full_like(alpha, 255)
        r2, a2 = despill_edges(rgb, full, MAGENTA)
        np.testing.assert_array_equal(r2, rgb)
        np.testing.assert_array_equal(a2, full)
        empty = np.zeros_like(alpha)
        r3, a3 = despill_edges(rgb, empty, MAGENTA)
        np.testing.assert_array_equal(a3, empty)
        # isolated single pixel (no interior neighbour) is kept verbatim
        a4 = np.zeros_like(alpha)
        a4[1, 1] = 255
        r4, a4o = despill_edges(rgb, a4, MAGENTA)
        self.assertEqual(int(a4o[1, 1]), 255)
        np.testing.assert_array_equal(r4[1, 1], rgb[1, 1])
        # inputs are never mutated
        rgb0, alpha0 = self._neon_sprite()
        despill_edges(rgb0, alpha0, MAGENTA)
        np.testing.assert_array_equal(rgb0, self._neon_sprite()[0])

    def test_pixelize_image_despill_before_snap(self) -> None:
        rgb, alpha = self._neon_sprite()
        im = Image.fromarray(rgb, "RGB").resize((48, 48), Image.NEAREST)
        pal = load_palette(NEON)
        plain, _ = pixelize_image(im, size=(12, 12), palette=pal, key_color=MAGENTA, key_tol=40)
        clean, _ = pixelize_image(im, size=(12, 12), palette=pal, key_color=MAGENTA, key_tol=40, despill=True)
        pa, ca = np.asarray(plain), np.asarray(clean)
        # without despill the 60% blend snaps onto a pink/violet palette tone along the top edge
        self.assertTrue((pa[3, 4:8, 3] == 255).all())
        self.assertTrue((ca[3, 4:8, 3] == 0).all())
        self.assertTrue((ca[8, 4:6, :3] == np.array(load_palette(NEON))[
            np.argmin(((load_palette(NEON).astype(int) - CYAN_NEON) ** 2).sum(-1))]).all())
        self.assertTrue(_colors(clean) <= load_palette_set(NEON))


# ---------------------------------------------------------------------------
# Lint key fringe
# ---------------------------------------------------------------------------

class TestLintKeyFringe(_TmpCase):
    def _img(self) -> Image.Image:
        arr = np.zeros((8, 8, 4), dtype=np.uint8)
        arr[2:6, 2:6] = (*CYAN_NEON, 255)
        arr[2, 3] = (250, 10, 245, 255)  # fringe pixel on the edge
        arr[4, 4] = (250, 10, 245, 255)  # interior: not fringe
        return Image.fromarray(arr, "RGBA")

    def test_metric_warning_and_error(self) -> None:
        im = self._img()
        base = lint_image(im)
        self.assertNotIn("key_fringe_pixels", base["metrics"])
        rep = lint_image(im, key_color=MAGENTA)
        self.assertEqual(rep["metrics"]["key_fringe_pixels"], 1)
        self.assertTrue(rep["pass"])
        self.assertEqual([w["rule"] for w in rep["warnings"]], ["key_fringe"])
        strict = lint_image(im, key_color=MAGENTA, check_key_fringe=True)
        self.assertFalse(strict["pass"])
        self.assertEqual(strict["errors"][0]["pixels"], [[3, 2]])
        self.assertEqual(lint_image(im, key_color=(0, 255, 0))["metrics"]["key_fringe_pixels"], 0)
        p = self.tmp / "f.png"
        im.save(p)
        self.assertEqual(lint_sprite(str(p), key_color=MAGENTA)["metrics"]["key_fringe_pixels"], 1)


# ---------------------------------------------------------------------------
# generate_asset key options (mock ComfyUI echoes the uploaded key canvas)
# ---------------------------------------------------------------------------

class _KeyGenCase(TimeLimitMixin, _TmpCase):
    """Mock-ComfyUI fixture for key-color generation tests (a mock that never answers fails, not hangs)."""

    time_limit = 120

    def setUp(self) -> None:
        super().setUp()
        self.comfy = MockComfy()
        env = {k: v for k, v in os.environ.items() if not k.startswith("MODE8_")}
        env["COMFY_URL"] = self.comfy.url
        self._env = mock.patch.dict(os.environ, env, clear=True)
        self._env.start()

    def tearDown(self) -> None:
        self._env.stop()
        self.comfy.close()
        super().tearDown()

    def _draft(self, palette: str) -> Path:
        d = self.tmp / f"draft_{Path(palette).stem}.png"
        make_draft("humanoid_right", str(d), palette_path=palette)
        return d

    def _upload_corner(self, idx: int = 0) -> tuple[int, int, int]:
        raw = list(self.comfy.uploads.values())[idx]
        return tuple(int(v) for v in Image.open(io.BytesIO(raw)).convert("RGB").getpixel((0, 0)))

    def _gen(self, palette: str, **kw) -> dict:
        args = dict(prompt="neon runner", out_path=str(self.tmp / "out.png"), palette_path=palette,
                    draft_path=str(self._draft(palette)), n=1, seed=5, poll_interval=0.01, outline_black=True,
                    timeout_s=60)
        args.update(kw)
        return gen.generate_asset(**args)


class TestGenerateKey(_KeyGenCase):
    def test_auto_key_on_neon_palette(self) -> None:
        res = self._gen(NEON)
        exp_rgb, exp_name, exp_margin = pick_key_color(load_palette(NEON))
        self.assertEqual(res["key_name"], exp_name)
        self.assertNotEqual(res["key_name"], "magenta")
        self.assertEqual(res["key_color"], "#%02x%02x%02x" % exp_rgb)
        self.assertEqual(res["key_margin"], round(exp_margin, 4))
        self.assertTrue(res["despill"])
        self.assertEqual(self._upload_corner(), exp_rgb)
        self.assertTrue(res["pass"], res["lint_errors"])
        self.assertEqual(res["key_fringe_pixels"], 0)
        prompt = json.dumps(self.comfy.prompts["p0"])
        self.assertIn(res["key_color"], prompt)
        self.assertIn(exp_name, prompt)
        self.assertNotIn("magenta", prompt)
        out = Image.open(res["out"])
        self.assertTrue(_colors(out) <= load_palette_set(NEON) | {(0, 0, 0)})

    def test_auto_key_on_crimson_stays_magenta(self) -> None:
        res = self._gen(CRIMSON)
        self.assertEqual((res["key_name"], res["key_color"]), ("magenta", "#ff00ff"))
        self.assertEqual(self._upload_corner(), MAGENTA)

    def test_explicit_green_key_name_and_hex(self) -> None:
        for spec in ("green", "#00ff00", (0, 255, 0)):
            with self.subTest(spec=spec):
                self.comfy.uploads.clear()
                res = self._gen(CRIMSON, key_color=spec, despill=False)
                self.assertEqual(res["key_name"], "green")
                self.assertEqual(res["key_color"], "#00ff00")
                self.assertFalse(res["despill"])
                exp = parse_key_color("green", load_palette(CRIMSON))[2]
                self.assertEqual(res["key_margin"], round(exp, 4))
                self.assertEqual(self._upload_corner(), (0, 255, 0))
                self.assertTrue(res["pass"], res["lint_errors"])

    def test_ref_upload_uses_same_key(self) -> None:
        ref = self.tmp / "ref.png"
        make_draft("knight_right", str(ref), palette_path=NEON)
        res = self._gen(NEON, ref_path=str(ref))
        # Round 2 (T1): a draft-guided run renders two passes by default: the draft and the ref are uploaded for
        # pass 1, then pass 1's reduction is uploaded as the pass-2 draft. Every upload sits on the same key.
        self.assertEqual((res["passes_requested"], res["passes"]), (2, 2))
        self.assertEqual(len(self.comfy.uploads), 3)
        self.assertEqual(self._upload_corner(0), self._upload_corner(1))
        self.assertEqual(self._upload_corner(2), self._upload_corner(1))
        self.assertEqual("#%02x%02x%02x" % self._upload_corner(1), res["key_color"])

    def test_auto_palette_keys_against_draft_colors(self) -> None:
        res = self._gen(NEON, palette_path=None, colors=8)
        d = np.asarray(Image.open(self.tmp / "draft_cyberpunk_neon.png").convert("RGBA"))
        exp = pick_key_color(np.unique(d[..., :3][d[..., 3] >= 128].reshape(-1, 3), axis=0))
        self.assertEqual(res["key_name"], exp[1])

    def test_invalid_key_rejected_before_comfy(self) -> None:
        with self.assertRaises(ValueError):
            self._gen(CRIMSON, key_color="chartreuse")
        self.assertEqual(self.comfy.prompts, {})

    def test_cli_gen_key_and_no_despill(self) -> None:
        draft = self._draft(CRIMSON)
        code, res = _run_cli(["gen", "knight", "--out", str(self.tmp / "c.png"), "--palette", "nes_crimson_hero",
                              "--draft", str(draft), "--n", "1", "--seed", "3", "--key-color", "cyan", "--no-despill"])
        self.assertEqual(code, 0, res)
        self.assertEqual((res["key_name"], res["key_color"], res["despill"]), ("cyan", "#00ffff", False))
        code, res = _run_cli(["gen", "knight", "--out", str(self.tmp / "c.png"), "--palette", "nes_crimson_hero",
                              "--draft", str(draft), "--n", "1", "--key-color", "nope"])
        self.assertEqual(code, 2)  # InputError
        self.assertEqual(res["error"]["type"], "InputError")


class TestPreparePromptKey(unittest.TestCase):
    def test_default_identical_and_custom_keys(self) -> None:
        legacy = gen._prepare_prompt("knight", "kleinedit")
        self.assertIn("bright magenta #ff00ff", legacy)
        self.assertEqual(gen._prepare_prompt("knight", "kleinedit", key_rgb=MAGENTA, key_name="magenta"), legacy)
        g = gen._prepare_prompt("knight", "kleinedit", key_rgb=(0, 255, 0), key_name="green")
        self.assertIn("bright green #00ff00", g)
        self.assertNotIn("magenta", g)
        # BC5: a draft-guided prompt is wrapped in the repaint instruction, and the key cue is named once.
        self.assertTrue(g.startswith(gen.REPAINT_TEMPLATE.format(style="pixel art game sprite", subject="knight")))
        # Re-preparing never stacks a second background cue (the key is already named) ...
        again = gen._prepare_prompt(g, "kleinedit", key_rgb=(0, 255, 0), key_name="green")
        self.assertEqual(again.count("bright green #00ff00"), 1)
        # ... and a prompt that already is a repaint instruction ("Redraw ..." / "Repaint ...") is not re-wrapped.
        redraw = "Redraw image 1 as a knight. Keep the flat bright green #00ff00 background empty."
        self.assertEqual(gen._prepare_prompt(redraw, "kleinedit", key_rgb=(0, 255, 0), key_name="green"), redraw)
        # prompt_mode="raw" sends the prompt untouched (BC5 opt-out).
        self.assertEqual(gen._prepare_prompt("knight", "kleinedit", prompt_mode="raw"), "knight")
        c = gen._prepare_prompt("knight", "kleinedit", key_rgb=(18, 52, 86), key_name="custom")
        self.assertIn("chroma-key #123456", c)
        # BC5: a transparent text-to-image (style) render names its key background too (no floor, no shadow);
        # an opaque one only gets the subject.
        st = gen._prepare_prompt("knight", "style", key_rgb=(0, 255, 0), key_name="green")
        self.assertTrue(st.startswith("knight. "))
        self.assertIn("plain flat bright green #00ff00 background", st)
        self.assertIn("no ground shadow", st)
        self.assertEqual(gen._prepare_prompt("knight", "style", transparent=False), "knight.")


# ---------------------------------------------------------------------------
# Recolor
# ---------------------------------------------------------------------------

class TestRampsAndMaps(unittest.TestCase):
    def test_ramp_groups_partition_sorted(self) -> None:
        for p in (CRIMSON, NEON, MONO, GOTHIC):
            with self.subTest(p=p):
                pal = [tuple(int(v) for v in c) for c in load_palette(p)]
                ramps = recolor.ramp_groups(p)
                flat = [c for r in ramps for c in r]
                self.assertEqual(sorted(flat), sorted(c for c in set(pal) if c != (0, 0, 0)))
                self.assertEqual(len(flat), len(set(flat)))
                for r in ramps:
                    L = srgb_to_oklab(np.array(r, dtype=float))[:, 0]
                    self.assertTrue(np.all(np.diff(L) >= -1e-12))
        self.assertEqual(recolor.ramp_groups(np.array([[0, 0, 0]])), [])
        self.assertGreaterEqual(len(recolor.ramp_groups(NEON)), 4)  # neon splits into several hue ramps

    def test_auto_color_map_deterministic_and_on_palette(self) -> None:
        for src, dst in ((CRIMSON, COBALT), (CRIMSON, NEON), (NEON, MONO), (MONO, NEON), (GOTHIC, CRIMSON)):
            with self.subTest(src=src, dst=dst):
                m = recolor.auto_color_map(src, dst)
                self.assertEqual(m, recolor.auto_color_map(load_palette(src), load_palette(dst)))
                src_set = load_palette_set(src) - {(0, 0, 0)}
                self.assertEqual(set(m), src_set)
                self.assertTrue(set(m.values()) <= load_palette_set(dst))
                self.assertNotIn((0, 0, 0), set(m.values()))
                # Round 2 (T5): the value structure survives per material family: inside a family the lightness
                # order is strict; across families a darker color may land lighter by at most MAX_INVERSION.
                plan = recolor.recolor_plan(src, dst)
                self.assertEqual(plan["mapping"], m)
                fam_of = {c: k for k, f in enumerate(plan["families"]) for c in f}
                self.assertEqual(set(fam_of), src_set)
                lum = dict(zip(sorted(src_set), srgb_to_oklab(np.array(sorted(src_set), dtype=float))[:, 0].tolist()))
                out_l = {c: float(srgb_to_oklab(np.array([m[c]], dtype=float))[0, 0]) for c in src_set}
                for a in src_set:
                    for b in src_set:
                        if lum[a] < lum[b] - 1e-9:
                            inv = out_l[a] - out_l[b]
                            bound = 1e-9 if fam_of[a] == fam_of[b] else recolor.MAX_INVERSION + 1e-9
                            self.assertLessEqual(inv, bound, (a, b, fam_of[a] == fam_of[b]))
        with self.assertRaises(ValueError):
            recolor.auto_color_map(CRIMSON, np.array([[0, 0, 0]]))

    def test_apply_color_map_exact(self) -> None:
        im = _sprite(CRIMSON)
        m = recolor.auto_color_map(CRIMSON, COBALT)
        out = recolor.apply_color_map(im, m)
        a, b = np.asarray(im), np.asarray(out)
        np.testing.assert_array_equal(a[..., 3], b[..., 3])
        black = (a[..., :3] == 0).all(-1) & (a[..., 3] > 0)
        self.assertTrue(black.any())
        self.assertTrue((b[black][:, :3] == 0).all())
        self.assertTrue(_colors(out) <= load_palette_set(COBALT) | {(0, 0, 0)})
        self.assertTrue(lint_image(out, palette=COBALT)["pass"])
        # hex-string mapping, unmapped colors left verbatim, explicit black kept with preserve_black
        some = next(iter(_colors(im) - {(0, 0, 0)}))
        hm = {"#%02x%02x%02x" % some: "#010203", "#000000": "#ffffff"}
        out2 = np.asarray(recolor.apply_color_map(im, hm))
        self.assertTrue(((out2[..., :3] == (1, 2, 3)).all(-1) == ((a[..., :3] == some).all(-1) & (a[..., 3] > 0))).all())
        self.assertTrue((out2[black][:, :3] == 0).all())
        out3 = np.asarray(recolor.apply_color_map(im, hm, preserve_black=False))
        self.assertTrue((out3[black][:, :3] == 255).all())


class TestRecolorSprites(_TmpCase):
    def setUp(self) -> None:
        super().setUp()
        self.src = self.tmp / "src"
        self.src.mkdir()
        for arch in ("humanoid_right", "knight_right", "slime"):
            _sprite(CRIMSON, arch).save(self.src / f"hero_{arch}.png")

    def test_directory_auto_from_sprite_colors(self) -> None:
        out = self.tmp / "out"
        res = recolor.recolor_sprites(str(self.src), str(out), target_palette="nes_cobalt_brick")
        json.dumps(res)
        self.assertEqual(res["count"], 3)
        self.assertEqual(res["mode"], "auto")
        self.assertEqual(res["off_palette_pixels"], 0)
        self.assertEqual(res["unmapped_colors"], [])
        for f in res["files"]:
            im = Image.open(f)
            self.assertTrue(_colors(im) <= load_palette_set(COBALT) | {(0, 0, 0)})
            self.assertTrue(lint_image(im, palette=COBALT)["pass"])
            orig = np.asarray(Image.open(self.src / Path(f).name).convert("RGBA"))
            np.testing.assert_array_equal(np.asarray(im.convert("RGBA"))[..., 3], orig[..., 3])
        self.assertTrue(all(re.fullmatch(r"#[0-9a-f]{6}", k) and re.fullmatch(r"#[0-9a-f]{6}", v)
                            for k, v in res["mapping"].items()))

    def test_single_list_from_palette_and_name(self) -> None:
        one = str(self.src / "hero_slime.png")
        res = recolor.recolor_sprites(one, str(self.tmp / "o1"), source_palette=CRIMSON, target_palette=NEON, name="neon")
        self.assertEqual([Path(f).name for f in res["files"]], ["hero_slime_neon.png"])
        self.assertEqual(set(res["mapping"]), {"#%02x%02x%02x" % c for c in load_palette_set(CRIMSON)} - {"#000000"})
        res2 = recolor.recolor_sprites([one, str(self.src / "hero_knight_right.png")], str(self.tmp / "o2"),
                                       target_palette=MONO)
        self.assertEqual(res2["count"], 2)
        for f in res2["files"]:
            self.assertTrue(_colors(Image.open(f)) <= load_palette_set(MONO) | {(0, 0, 0)})

    def test_explicit_json_map_and_errors(self) -> None:
        cols = sorted(_colors(Image.open(self.src / "hero_slime.png")) - {(0, 0, 0)})
        mp = self.tmp / "map.json"
        mp.write_text(json.dumps({"mapping": {"#%02x%02x%02x" % cols[0]: "#00ff00"}}))
        res = recolor.recolor_sprites(str(self.src / "hero_slime.png"), str(self.tmp / "o"), color_map=str(mp))
        self.assertEqual(res["mode"], "explicit")
        self.assertEqual(res["mapping"], {"#%02x%02x%02x" % cols[0]: "#00ff00"})
        self.assertGreater(len(res["unmapped_colors"]), 0)
        self.assertIn((0, 255, 0), _colors(Image.open(res["files"][0])))
        with self.assertRaises(ValueError):
            recolor.recolor_sprites(str(self.src), str(self.tmp / "x"))
        with self.assertRaises(ValueError):
            recolor.recolor_sprites(str(self.src), str(self.src), target_palette=COBALT)
        with self.assertRaises(NotFoundError):
            recolor.recolor_sprites(str(self.tmp / "missing.png"), str(self.tmp / "x"), target_palette=COBALT)


def _check_gdshader(test: unittest.TestCase, text: str) -> None:
    test.assertTrue(text.startswith("shader_type canvas_item;"))
    test.assertIn("uniform sampler2D palette_tex : filter_nearest;", text)
    test.assertIn("uniform int variant_index = 0;", text)
    test.assertIn("void fragment()", text)
    test.assertIn("texelFetch(palette_tex, ivec2(i, 0), 0)", text)
    test.assertEqual(text.count("{"), text.count("}"))
    test.assertEqual(text.count("("), text.count(")"))
    for line in text.splitlines():  # every statement line ends properly
        s = line.strip()
        if s and not s.startswith("//") and not s.endswith(("{", "}")):
            test.assertTrue(s.endswith(";"), line)


class TestPaletteShader(_TmpCase):
    def test_lookup_texture_shader_and_material(self) -> None:
        res = recolor.export_palette_shader(CRIMSON, {"cobalt": "nes_cobalt_brick", "neon": NEON, "mono": MONO},
                                            str(self.tmp / "gd"), name="hero")
        json.dumps(res)
        src = [tuple(int(v) for v in c) for c in load_palette(CRIMSON) if tuple(c) != (0, 0, 0)]
        self.assertEqual(res["colors"], len(src))
        self.assertEqual(res["variants"], ["cobalt", "neon", "mono"])
        self.assertEqual(res["variant_index"], {"cobalt": 1, "neon": 2, "mono": 3})
        tex = np.asarray(Image.open(res["palette_tex"]).convert("RGBA"))
        self.assertEqual(tex.shape, (4, len(src), 4))
        self.assertTrue((tex[..., 3] == 255).all())
        self.assertEqual([tuple(int(v) for v in c) for c in tex[0, :, :3]], src)
        for row, pal in ((1, COBALT), (2, NEON), (3, MONO)):
            row_cols = {tuple(int(v) for v in c) for c in tex[row, :, :3]}
            self.assertTrue(row_cols <= load_palette_set(pal), (row, row_cols))
            self.assertNotIn((0, 0, 0), row_cols)
            m = recolor.auto_color_map(CRIMSON, pal)
            self.assertEqual([tuple(int(v) for v in c) for c in tex[row, :, :3]], [m[c] for c in src])
        text = Path(res["shader"]).read_text()
        _check_gdshader(self, text)
        self.assertIn(f"const int COLOR_COUNT = {len(src)};", text)
        mat = Path(res["material"]).read_text()
        self.assertTrue(mat.startswith('[gd_resource type="ShaderMaterial"'))
        # BC13: relative to the ShaderMaterial by default; godot_res_prefix still forces res:// paths.
        self.assertIn('path="hero_palette_swap.gdshader"', mat)
        self.assertIn('path="hero_palettes.png"', mat)
        prefixed = recolor.export_palette_shader(CRIMSON, {"cobalt": "nes_cobalt_brick"}, str(self.tmp / "gd_res"),
                                                 name="hero", godot_res_prefix="res://assets")
        pmat = Path(prefixed["material"]).read_text()
        self.assertIn('path="res://assets/hero_palette_swap.gdshader"', pmat)
        self.assertIn('path="res://assets/hero_palettes.png"', pmat)
        self.assertIn('shader_parameter/palette_tex = ExtResource("2_palettes")', mat)
        self.assertIn("shader_parameter/variant_index = 0", mat)
        self.assertIs(export.export_palette_shader, recolor.export_palette_shader)

    def test_explicit_dict_variant_and_validation(self) -> None:
        res = recolor.export_palette_shader(np.array([[10, 20, 30], [200, 100, 50], [0, 0, 0]]),
                                            {"x": {"#0a141e": "#ffffff"}}, str(self.tmp / "g2"))
        tex = np.asarray(Image.open(res["palette_tex"]).convert("RGBA"))
        self.assertEqual(tex.shape[:2], (2, 2))
        self.assertEqual(tuple(tex[1, 0, :3]), (255, 255, 255))
        self.assertEqual(tuple(tex[1, 1, :3]), (200, 100, 50))
        with self.assertRaises(ValueError):
            recolor.export_palette_shader(CRIMSON, {}, str(self.tmp / "g3"))
        with self.assertRaises(ValueError):
            recolor.export_palette_shader(CRIMSON, {"a": COBALT}, str(self.tmp / "g3"), name="../evil")


class TestRecolorCli(_TmpCase):
    def test_cli_recolor_and_shader(self) -> None:
        src = self.tmp / "frames"
        src.mkdir()
        _sprite(CRIMSON).save(src / "hero_idle.png")
        _sprite(CRIMSON, "knight_right").save(src / "hero_walk_0.png")
        out = self.tmp / "out"
        code, res = _run_cli(["recolor", str(src), "--out-dir", str(out), "--source-palette", "nes_crimson_hero",
                              "--target-palette", "nes_cobalt_brick", "--shader",
                              "--variants", "cobalt=nes_cobalt_brick,neon=cyberpunk_neon", "--name", "hero"])
        self.assertEqual(code, 0, res)
        self.assertEqual(res["count"], 2)
        self.assertEqual(res["off_palette_pixels"], 0)
        self.assertEqual(res["shader"]["variants"], ["cobalt", "neon"])
        _check_gdshader(self, Path(res["shader"]["shader"]).read_text())
        for f in res["files"]:
            self.assertTrue(lint_image(Image.open(f), palette=COBALT)["pass"])
        # shader-only with sprite-derived source colors
        code, res2 = _run_cli(["recolor", str(src / "hero_idle.png"), "--out-dir", str(self.tmp / "s"),
                               "--shader", "--variants", "mono=monochrome_1bit"])
        self.assertEqual(code, 0, res2)
        self.assertNotIn("files", res2)
        self.assertEqual(res2["shader"]["colors"], len(_colors(Image.open(src / "hero_idle.png")) - {(0, 0, 0)}))
        code, err = _run_cli(["recolor", str(src), "--out-dir", str(self.tmp / "e")])
        self.assertEqual(code, 2)  # InputError
        code, err = _run_cli(["recolor", str(src), "--out-dir", str(self.tmp / "e"), "--shader", "--variants", "bad"])
        self.assertEqual(code, 2)  # InputError


# ---------------------------------------------------------------------------
# VFX frame kit
# ---------------------------------------------------------------------------

def _fx_contour_tones(kind: str, palette: str | None) -> set[tuple[int, int, int]]:
    """The tones a standalone effect outlines itself with by default (`outline="ramp"`, D5): the contour level of
    each of its material ramps on `palette` (the darkest tone of the ramp the contour surrounds)."""
    tones = fx._Tones(kind, palette)
    return {tones.colors[tones.contour(r)] for r in range(1, len(tones.colors))}


def _assert_clean_frame(test: unittest.TestCase, im: Image.Image, palette: str | None, label: str,
                        outlined: bool | set = False) -> None:
    """`outlined`: True = a #000000 contour, or the set of contour colors (round 2: the effect's ramp tones)."""
    a = np.asarray(im)
    test.assertEqual(im.mode, "RGBA", label)
    test.assertTrue(set(np.unique(a[..., 3]).tolist()) <= {0, 255}, label)
    test.assertTrue((a[..., 3] == 255).any(), f"{label}: empty frame")
    rep = lint_image(im, palette=palette)
    test.assertTrue(rep["pass"], f"{label}: {rep['errors']}")
    if palette is not None:
        test.assertTrue(_colors(im) <= load_palette_set(palette) | {(0, 0, 0)}, label)
    if outlined:
        contour = {(0, 0, 0)} if outlined is True else set(outlined)
        key = (a[..., 0].astype(np.int64) << 16) | (a[..., 1].astype(np.int64) << 8) | a[..., 2]
        op = a[..., 3] > 0
        is_contour = op & np.isin(key, [(r << 16) | (g << 8) | b for r, g, b in contour])
        body = op & ~is_contour
        p = np.pad(~op, 1, constant_values=True)
        touches = p[:-2, 1:-1] | p[2:, 1:-1] | p[1:-1, :-2] | p[1:-1, 2:]
        h, w = op.shape
        exposed = []
        for y, x in zip(*np.nonzero(body & touches)):
            # Round 2 (T4): fx._dechecker removes a [stroke, contour / contour, stroke] 2x2 checker (P3) by giving
            # one contour corner to the stroke, so the tip of a 1 px diagonal stroke may touch transparency. Only
            # that corner is allowed: a 2x2 block of three stroke pixels and the contour pixel diagonal to it.
            corner = any(0 <= y + dy < h and 0 <= x + dx < w and is_contour[y + dy, x + dx]
                         and key[y + dy, x] == key[y, x] == key[y, x + dx] and op[y + dy, x] and op[y, x + dx]
                         for dy in (-1, 1) for dx in (-1, 1))
            if not corner:
                exposed.append((int(y), int(x)))
        test.assertEqual(exposed, [], f"{label}: interior color touches transparency (no outline)")


class TestFxFrames(unittest.TestCase):
    PALETTES = (CRIMSON, NEON, MONO)

    def test_kind_tuples(self) -> None:
        self.assertEqual(fx.FX_KINDS, fx.SPRITE_FX_KINDS + fx.STANDALONE_FX_KINDS)
        self.assertEqual(len(fx.SPRITE_FX_KINDS), 6)
        # Round 2 (T4): three more standalone effects, keyed on 8 frames by default (sprite effects on 6).
        self.assertEqual(len(fx.STANDALONE_FX_KINDS), 8)
        self.assertEqual({k: fx.FX_DEFAULT_SIZES[k] for k in ("dust_puff", "heal", "pickup")},
                         {"dust_puff": (32, 16), "heal": (24, 32), "pickup": (24, 24)})
        self.assertEqual(set(fx.FX_DEFAULT_SIZES), set(fx.STANDALONE_FX_KINDS))
        self.assertEqual({fx.default_frames(k) for k in fx.STANDALONE_FX_KINDS}, {8})
        self.assertEqual({fx.default_frames(k) for k in fx.SPRITE_FX_KINDS}, {6})

    def test_sprite_fx_all_palettes_lint_clean(self) -> None:
        for pal in self.PALETTES:
            src = _sprite(pal)
            for kind in fx.SPRITE_FX_KINDS:
                frames, meta = fx.generate_fx_frames(kind, src=src, palette_path=pal, frames=6, seed=2)
                self.assertEqual(list(frames), [f"{kind}_{i:02d}" for i in range(6)])
                self.assertEqual(meta["size"], list(src.size))
                json.dumps(meta)
                for name, im in frames.items():
                    self.assertEqual(im.size, src.size)
                    _assert_clean_frame(self, im, pal, f"{Path(pal).stem}/{name}")

    def test_sprite_fx_without_palette_reuses_sprite_colors(self) -> None:
        src = _sprite(NEON)
        allowed = _colors(src) | {(0, 0, 0)}
        for kind in fx.SPRITE_FX_KINDS:
            frames, _ = fx.generate_fx_frames(kind, src=src, frames=4)
            for name, im in frames.items():
                self.assertTrue(_colors(im) <= allowed, name)
                self.assertTrue(lint_image(im, palette=allowed)["pass"], name)

    def test_dissolve_spawn_shatter_semantics(self) -> None:
        src = _sprite(CRIMSON)
        s = np.asarray(src)
        dis, _ = fx.generate_fx_frames("dissolve", src=src, frames=6)
        counts = [int((np.asarray(im)[..., 3] > 0).sum()) for im in dis.values()]
        np.testing.assert_array_equal(np.asarray(dis["dissolve_00"]), s)
        self.assertTrue(all(a >= b for a, b in zip(counts, counts[1:])), counts)
        self.assertLess(counts[-1], counts[0] * 0.2)
        spawn, _ = fx.generate_fx_frames("spawn", src=src, frames=6)
        np.testing.assert_array_equal(np.asarray(spawn["spawn_05"]), s)
        for i in range(6):
            np.testing.assert_array_equal(np.asarray(spawn[f"spawn_{i:02d}"]), np.asarray(dis[f"dissolve_{5 - i:02d}"]))
        sh1, _ = fx.generate_fx_frames("shatter", src=src, frames=5, seed=1)
        sh1b, _ = fx.generate_fx_frames("shatter", src=src, frames=5, seed=1)
        sh2, _ = fx.generate_fx_frames("shatter", src=src, frames=5, seed=2)
        np.testing.assert_array_equal(np.asarray(sh1["shatter_00"]), s)
        self.assertTrue(all(np.array_equal(np.asarray(sh1[k]), np.asarray(sh1b[k])) for k in sh1))
        self.assertFalse(np.array_equal(np.asarray(sh1["shatter_03"]), np.asarray(sh2["shatter_03"])))

    def test_hitflash_afterimage_outline_pulse_semantics(self) -> None:
        src = _sprite(CRIMSON)
        s = np.asarray(src)
        body = (s[..., 3] > 0) & ~(s[..., :3] == 0).all(-1)
        hf, _ = fx.generate_fx_frames("hitflash", src=src, palette_path=CRIMSON, frames=6)
        f0 = np.asarray(hf["hitflash_00"])
        self.assertEqual(len({tuple(c) for c in f0[body][:, :3]}), 1)  # crisp one-color silhouette
        np.testing.assert_array_equal(f0[..., 3], s[..., 3])
        np.testing.assert_array_equal(np.asarray(hf["hitflash_05"]), s)  # settles back to the master
        ai, meta = fx.generate_fx_frames("afterimage", src=src, palette_path=CRIMSON, frames=4)
        self.assertTrue(meta["animation"]["loop"])
        a0 = np.asarray(ai["afterimage_00"])
        np.testing.assert_array_equal(a0[s[..., 3] > 0], s[s[..., 3] > 0])  # crisp master on top
        self.assertGreater(int((a0[..., 3] > 0).sum()), int((s[..., 3] > 0).sum()))  # plus a trail
        op, _ = fx.generate_fx_frames("outline_pulse", src=src, palette_path=CRIMSON, frames=6)
        outline_cols = []
        for im in op.values():
            a = np.asarray(im)
            np.testing.assert_array_equal(a[..., 3], s[..., 3])
            np.testing.assert_array_equal(a[body], s[body])
            outline_cols.append(tuple(int(v) for v in a[~body & (s[..., 3] > 0)][0, :3]))
        self.assertEqual(outline_cols[0], (0, 0, 0))
        self.assertGreater(len(set(outline_cols)), 2)

    def test_standalone_fx_all_palettes(self) -> None:
        for pal in self.PALETTES + (None,):
            for kind in fx.STANDALONE_FX_KINDS:
                with self.subTest(palette=pal and Path(pal).stem, kind=kind):
                    # Round 2 (T4): 8 keyed frames by default, outlined in the effect's darkest ramp tone.
                    frames, meta = fx.generate_fx_frames(kind, palette_path=pal, seed=4)
                    self.assertEqual(meta["size"], list(fx.FX_DEFAULT_SIZES[kind]))
                    self.assertEqual(len(frames), 8)
                    self.assertEqual(meta["outline"], "ramp")
                    contour = _fx_contour_tones(kind, pal)
                    self.assertNotIn((0, 0, 0), contour)
                    for name, im in frames.items():
                        self.assertEqual(im.size, fx.FX_DEFAULT_SIZES[kind])
                        self.assertNotIn((0, 0, 0), _colors(im), name)  # no #000000 left anywhere
                        _assert_clean_frame(self, im, pal, f"{pal and Path(pal).stem}/{name}", outlined=contour)
                    again, _ = fx.generate_fx_frames(kind, palette_path=pal, seed=4)
                    self.assertTrue(all(np.array_equal(np.asarray(frames[k]), np.asarray(again[k])) for k in frames))
                    # frames actually animate (sparkle grows then shrinks symmetrically: at least 3 distinct)
                    self.assertGreaterEqual(len({np.asarray(im).tobytes() for im in frames.values()}), 3, kind)

    def test_standalone_custom_size_frames_and_errors(self) -> None:
        frames, meta = fx.generate_fx_frames("explosion", palette_path=GOTHIC, frames=8, size=(48, 40))
        self.assertEqual(meta["size"], [48, 40])
        self.assertEqual(len(frames), 8)
        contour = _fx_contour_tones("explosion", GOTHIC)
        for name, im in frames.items():
            _assert_clean_frame(self, im, GOTHIC, name, outlined=contour)
        # outline="black" restores the round-1 #000000 contour on the same silhouette
        black, meta_b = fx.generate_fx_frames("explosion", palette_path=GOTHIC, frames=8, size=(48, 40), outline="black")
        self.assertEqual(meta_b["outline"], "black")
        for name, im in black.items():
            _assert_clean_frame(self, im, GOTHIC, name, outlined=True)
            np.testing.assert_array_equal(np.asarray(im)[..., 3], np.asarray(frames[name])[..., 3])
        one, _ = fx.generate_fx_frames("sparkle", frames=1)
        self.assertEqual(list(one), ["sparkle_00"])
        with self.assertRaises(ValueError):
            fx.generate_fx_frames("laser")
        with self.assertRaises(ValueError):
            fx.generate_fx_frames("dissolve")
        with self.assertRaises(ValueError):
            fx.generate_fx_frames("impact", frames=0)
        with self.assertRaises(ValueError):
            fx.generate_fx_frames("impact", size=(3, 3))


class TestGenerateFx(_TmpCase):
    def test_generate_fx_files_report_sheet_and_export(self) -> None:
        src = self.tmp / "hero.png"
        _sprite(NEON).save(src)
        out = self.tmp / "fx"
        sheet = self.tmp / "fx_sheet.png"
        res = fx.generate_fx(["dissolve", "sparkle"], str(out), source=str(src), palette="cyberpunk_neon",
                             frame_count=4, prefix="hero", sheet=str(sheet))
        json.dumps(res)
        self.assertEqual(res["kinds"], ["dissolve", "sparkle"])
        self.assertEqual(len(res["files"]), 8)
        self.assertEqual(Path(res["files"][0]).name, "hero_dissolve_00.png")
        self.assertEqual(res["frame_names"][:2], ["dissolve_00", "dissolve_01"])
        self.assertEqual(res["animations"]["sparkle"]["frames"], [f"sparkle_{i:02d}" for i in range(4)])
        self.assertTrue(res["animations"]["sparkle"]["loop"])
        self.assertFalse(res["animations"]["dissolve"]["loop"])
        self.assertEqual(res["sheet"], str(sheet))
        self.assertTrue(sheet.exists())
        for f in res["files"]:
            self.assertTrue(lint_sprite(f, palette=NEON)["pass"], f)
        # the fx prefix is the export name, so `hero_dissolve_00.png` -> frame `dissolve_00`
        exp = export.export_sprites(str(out), str(self.tmp / "exp"), name="hero", formats=["atlas", "godot"])
        self.assertEqual(set(exp["animations"]), {"dissolve", "sparkle"})
        # no prefix + comma string
        res2 = fx.generate_fx("impact, smoke_puff", str(self.tmp / "fx2"))
        self.assertEqual(Path(res2["files"][0]).name, "impact_00.png")
        self.assertIsNone(res2["sheet"])
        with self.assertRaises(ValueError):
            fx.generate_fx("hitflash", str(self.tmp / "fx3"))
        with self.assertRaises(ValueError):
            fx.generate_fx("impact,boom", str(self.tmp / "fx3"))

    def test_cli_fx(self) -> None:
        src = self.tmp / "m.png"
        _sprite(MONO).save(src)
        code, res = _run_cli(["fx", "--kinds", "hitflash,outline_pulse,slash_arc", "--out-dir", str(self.tmp / "o"),
                              "--source", str(src), "--palette", "monochrome_1bit", "--frame-count", "3", "--seed", "7",
                              "--prefix", "m", "--sheet", str(self.tmp / "s.png")])
        self.assertEqual(code, 0, res)
        self.assertEqual(len(res["files"]), 9)
        self.assertTrue((self.tmp / "s.png").exists())
        for f in res["files"]:
            self.assertTrue(lint_sprite(f, palette=MONO)["pass"], f)
        code, res = _run_cli(["fx", "--kinds", "sparkle", "--out-dir", str(self.tmp / "o2"), "--size", "20x20"])
        self.assertEqual(code, 0, res)
        with Image.open(res["files"][0]) as im:
            self.assertEqual(im.size, (20, 20))
        code, res = _run_cli(["fx", "--kinds", "dissolve", "--out-dir", str(self.tmp / "o3")])
        self.assertEqual(code, 2)  # InputError
        with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()), \
                self.assertRaises(SystemExit):
            cli.main(["fx", "--kinds", "impact", "--out-dir", str(self.tmp / "o4"), "--frames", "0"])


class TestVerifyCheckAnimCli(_TmpCase):
    def test_check_anim_flag_passes_through(self) -> None:
        d = self.tmp / "assets"
        res = fx.generate_fx("sparkle", str(d), frame_count=4, prefix="spark")
        self.assertEqual(len(res["files"]), 4)
        code, out = _run_cli(["verify", "--assets-dir", str(d), "--check-anim", "--include-root"])
        self.assertIn(code, (0, 1))
        self.assertIn("pass", out)
        code, out = _run_cli(["verify", "--assets-dir", str(d), "--check-anim"])  # flat folder: nothing compared
        self.assertEqual(code, 2, out)
        self.assertEqual(out["error"]["param"], "include_root")
        code2, out2 = _run_cli(["verify", "--assets-dir", str(d)])
        self.assertEqual(code2, 0, out2)


# ---------------------------------------------------------------------------
# v0.6.0 review regressions
# ---------------------------------------------------------------------------

class TestRecolorHardening(_TmpCase):
    def setUp(self) -> None:
        super().setUp()
        self.a = self.tmp / "a"
        self.b = self.tmp / "b"
        for d in (self.a, self.b):
            d.mkdir()
            _sprite(CRIMSON).save(d / "hero.png")

    def test_name_must_be_safe(self) -> None:
        for bad in ("../x", "a/b", "..", "x..y", "-lead", "", " sp", "new\nline"):
            with self.subTest(name=bad), self.assertRaises(ValueError):
                recolor.recolor_sprites(str(self.a), str(self.tmp / "o"), target_palette=COBALT, name=bad)
        res = recolor.recolor_sprites(str(self.a), str(self.tmp / "o"), target_palette=COBALT, name="blue.v2")
        self.assertEqual([Path(f).name for f in res["files"]], ["hero_blue.v2.png"])

    def test_output_collisions_and_input_clobber_rejected_before_writing(self) -> None:
        out = self.tmp / "out"
        with self.assertRaisesRegex(ValueError, "collide"):
            recolor.recolor_sprites([str(self.a / "hero.png"), str(self.b / "hero.png")], str(out),
                                    target_palette=COBALT)
        self.assertFalse(out.exists() and any(out.iterdir()))
        # Output of one input would overwrite a *different* input: refuse, write nothing.
        (self.a / "hero_blue.png").write_bytes((self.a / "hero.png").read_bytes())
        before = (self.a / "hero_blue.png").read_bytes()
        with self.assertRaisesRegex(ValueError, "overwrite"):
            recolor.recolor_sprites([str(self.a / "hero.png"), str(self.a / "hero_blue.png")], str(self.a),
                                    target_palette=COBALT, name="blue")
        self.assertEqual((self.a / "hero_blue.png").read_bytes(), before)
        self.assertFalse((self.a / "hero_blue_blue.png").exists())

    def test_parse_rgb_strict(self) -> None:
        self.assertEqual(recolor._parse_rgb("#0A141e"), (10, 20, 30))
        self.assertEqual(recolor._parse_rgb([1, 2, 3]), (1, 2, 3))
        self.assertEqual(recolor._parse_rgb(np.array([4, 5, 6], dtype=np.uint8)), (4, 5, 6))
        for bad in ("#12345", "red", [1, 2], [1, 2, 3, 4], [1.5, 2, 3], [True, 0, 0], [256, 0, 0], [-1, 0, 0],
                    5, None, b"abc"):
            with self.subTest(val=bad), self.assertRaises(ValueError):
                recolor._parse_rgb(bad)
        with self.assertRaises(ValueError):
            recolor.load_color_map({"#000001": [300, 0, 0]})
        with self.assertRaises(ValueError):
            recolor.load_color_map({(1.0, 2.0, 3.0): "#ffffff"})
        im = Image.new("RGBA", (2, 1), (10, 20, 30, 255))
        with self.assertRaises(ValueError):
            recolor.apply_color_map(im, {"#0a141e": [0, 0, 999]})
        out = recolor.apply_color_map(im, {(10, 20, 30): (1, 2, 3)})
        self.assertEqual(out.getpixel((0, 0)), (1, 2, 3, 255))

    def test_shader_prefix_validation_and_tight_tolerance(self) -> None:
        for bad in ("assets", "res://x\n[resource]", "res://a\rb", "res://a\x00", "/abs"):
            with self.subTest(prefix=bad), self.assertRaises(ValueError):
                recolor.export_palette_shader(CRIMSON, {"blue": COBALT}, str(self.tmp / "g"), godot_res_prefix=bad)
        res = recolor.export_palette_shader(CRIMSON, {"blue": COBALT}, str(self.tmp / "g"),
                                            godot_res_prefix="res://art/sprites/")
        mat = Path(res["material"]).read_text()
        self.assertIn('path="res://art/sprites/sprite_palette_swap.gdshader"', mat)
        self.assertIn("match_tolerance = 0.002", mat)
        shader = Path(res["shader"]).read_text()
        self.assertIn("uniform float match_tolerance = 0.002;", shader)
        tol = float(re.search(r"match_tolerance = ([0-9.]+);", shader).group(1))
        self.assertLess(tol, 1 / 255)  # colors one 8-bit step apart stay distinct
        self.assertGreater(tol, 0.0)


class TestFxHardening(_TmpCase):
    def test_prefix_validated(self) -> None:
        for bad in ("../evil", "a/b", "x..y", ".hidden", "-x", "a b"):
            with self.subTest(prefix=bad), self.assertRaises(ValueError):
                fx.generate_fx("sparkle", str(self.tmp / "o"), frame_count=1, prefix=bad)
        self.assertFalse(any(self.tmp.rglob("*evil*")))
        res = fx.generate_fx("sparkle", str(self.tmp / "o"), frame_count=1, prefix="hero.fx-1")
        self.assertEqual(Path(res["files"][0]).name, "hero.fx-1_sparkle_00.png")

    def test_frames_and_size_caps(self) -> None:
        self.assertEqual((fx.FX_MAX_FRAMES, fx.FX_MAX_SIDE), (64, 512))
        with self.assertRaisesRegex(ValueError, "64"):
            fx.generate_fx_frames("sparkle", frames=65)
        with self.assertRaisesRegex(ValueError, "512"):
            fx.generate_fx_frames("impact", frames=1, size=(513, 16))
        with self.assertRaisesRegex(ValueError, "512"):
            fx.generate_fx_frames("hitflash", src=Image.new("RGBA", (600, 8), (200, 0, 0, 255)), frames=1)
        with self.assertRaises(ValueError):
            fx.generate_fx("sparkle", str(self.tmp / "o2"), frame_count=1000)
        self.assertFalse((self.tmp / "o2").exists())
        frames, _ = fx.generate_fx_frames("sparkle", frames=64, size=(8, 8))
        self.assertEqual(len(frames), 64)


class TestKeyValidationAndCue(_KeyGenCase):
    def test_dark_key_colliding_with_outline_rejected_before_comfy(self) -> None:
        with self.assertRaisesRegex(ValueError, "outline"):
            self._gen(CRIMSON, key_color="#202020")
        with self.assertRaisesRegex(ValueError, "outline"):
            self._gen(CRIMSON, key_color="#300000", key_tol=48)
        self.assertEqual(self.comfy.prompts, {})

    def test_close_key_warns(self) -> None:
        pal = load_palette(CRIMSON)
        near = tuple(int(v) for v in pal[np.argmax(pal.sum(axis=1))])  # brightest palette color
        res = self._gen(CRIMSON, key_color="#%02x%02x%02x" % near)
        self.assertTrue(any("OKLab margin" in w for w in res["warnings"]), res["warnings"])
        self.assertTrue(any("within key_tol" in w for w in res["warnings"]), res["warnings"])
        clean = self._gen(CRIMSON)
        self.assertFalse(any("key_tol" in w or "OKLab margin" in w for w in clean["warnings"]), clean["warnings"])

    def test_bare_color_word_does_not_suppress_background_cue(self) -> None:
        txt = gen._prepare_prompt("knight with a green cape", "kleinedit", key_rgb=(0, 255, 0), key_name="green")
        self.assertIn("bright green #00ff00 background", txt)
        mag = gen._prepare_prompt("magenta-haired witch", "kleinedit")
        self.assertIn("bright magenta #ff00ff background", mag)
        for already in ("witch on a magenta background", "witch on #ff00ff", "witch, key FF00FF"):
            with self.subTest(prompt=already):
                # An explicit key cue is kept as the only background cue: BC5 wraps the subject in the repaint
                # instruction and adds no second "Keep the flat ... background" sentence.
                self.assertEqual(gen._prepare_prompt(already, "kleinedit"),
                                 gen.REPAINT_TEMPLATE.format(style="pixel art game sprite", subject=already))
                self.assertEqual(gen._prepare_prompt(already, "kleinedit", prompt_mode="raw"), already)


if __name__ == "__main__":
    unittest.main()
