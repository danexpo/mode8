"""Round 2, track T1 (generation core): two-pass draft-guided generation, key-hue cleanup, new gate rules,
model-family switching and opt-in restarts.

Fixtures in tests/quality/fixtures/r2 come from the round-1 gate review (raws, what the pipeline chose for them,
and the site masters the gate marked PASS); see its manifest.json.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from timeouts import TimeLimitMixin  # noqa: E402
from test_gen_doctor import CRIMSON, MockComfy  # noqa: E402
from mode8 import gen, quality as Q  # noqa: E402
from mode8.drafts import make_draft  # noqa: E402
from mode8.errors import InputError  # noqa: E402
from mode8.lint import lint_image  # noqa: E402
from mode8.pixelize import key_hue_fringe, pixelize_render, srgb_to_oklab  # noqa: E402

FIX = Path(__file__).resolve().parent / "quality" / "fixtures"
R2 = FIX / "r2"
MAN = json.loads((R2 / "manifest.json").read_text())
MAN1 = json.loads((FIX / "manifest.json").read_text())


def _img(name: str, mode: str = "RGBA") -> Image.Image:
    with Image.open(R2 / name) as im:
        return im.convert(mode)


def _region_v1(raw_size: tuple[int, int], size: tuple[int, int]) -> tuple[int, int, int, int]:
    """Where round 1 put a draft of `size` on a raw of `raw_size` (round(1024 / side) px per art pixel)."""
    side = max(size)
    k = max(1, round(1024 / side))
    ox, oy = ((side - size[0]) // 2) * k, ((side - size[1]) // 2) * k
    sc = raw_size[0] / (side * k)
    return tuple(int(round(v * sc)) for v in (ox, oy, ox + size[0] * k, oy + size[1] * k))


def _key_hued(im: Image.Image, key) -> int:
    return int(Q.key_hue_mask(im, key).sum())


def _rules(rep: dict) -> set[str]:
    return {e["rule"] for e in rep["errors"]}


# --------------------------------------------------------------------------- T1-1 two passes (mock ComfyUI)


class _GenCase(TimeLimitMixin, unittest.TestCase):
    """generate_asset against the mock ComfyUI of test_gen_doctor (draft-guided renders echo the upload)."""

    time_limit = 120

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.comfy = MockComfy()
        env = {k: v for k, v in os.environ.items() if not k.startswith("MODE8_")}
        env["COMFY_URL"] = self.comfy.url
        self._env = mock.patch.dict(os.environ, env, clear=True)
        self._env.start()
        self.draft = self.tmp / "draft.png"
        make_draft("humanoid_right", str(self.draft), palette_path=CRIMSON)

    def tearDown(self) -> None:
        self._env.stop()
        self.comfy.close()
        self._tmp.cleanup()

    def _gen(self, **kw) -> dict:
        args = dict(prompt="crimson knight with a kite shield", out_path=str(self.tmp / "out.png"),
                    draft_path=str(self.draft), n=2, seed=7, poll_interval=0.01, art_type="sprite")
        args.update(kw)
        return gen.generate_asset(**args)

    def _graphs(self) -> list[dict]:
        return [self.comfy.prompts[f"p{i}"] for i in range(len(self.comfy.prompts))]



class TestTwoPassGeneration(_GenCase):
    @staticmethod
    def _latent(graph: dict) -> tuple[int, int]:
        node = next(n for n in graph.values() if n["class_type"].startswith("Empty"))
        return node["inputs"]["width"], node["inputs"]["height"]

    @staticmethod
    def _text(graph: dict) -> str:
        return next(n for n in graph.values() if n["class_type"] == "CLIPTextEncode")["inputs"]["text"]

    def test_draft_guided_runs_two_passes_by_default(self) -> None:
        events: list[dict] = []
        res = self._gen(keep_candidates=str(self.tmp / "keep"), on_progress=events.append)
        graphs = self._graphs()
        self.assertEqual(len(graphs), 4)  # two candidates, two renders each
        # pass 1 on the small canvas, pass 2 on the full one with the clean-up instruction, same seed
        self.assertEqual(self._latent(graphs[0]), (512, 512))
        self.assertEqual(self._latent(graphs[1]), (1024, 1024))
        self.assertTrue(self._text(graphs[0]).startswith("Image 1 is a rough color blockout"))
        self.assertTrue(self._text(graphs[1]).startswith("Redraw image 1 as crisp, clean, professional pixel art "
                                                         "of crimson knight with a kite shield"))
        self.assertIn("keep every emblem", self._text(graphs[1]))
        seeds = [g["noise"]["inputs"]["noise_seed"] for g in graphs]
        self.assertEqual(seeds, [7, 7, 8, 8])
        self.assertEqual((res["passes"], res["passes_requested"]), (2, 2))
        self.assertEqual(res["reduction"], 1.0)  # the second pass is drawn on the target grid
        self.assertEqual(res["block"], 12.0)
        self.assertIsNotNone(res["pass1"])
        for cand in res["candidates"]:
            self.assertEqual(cand["passes"], 2)
            self.assertTrue(os.path.isfile(cand["raw2_file"]))
        passes = [(e["index"], e["pass"]) for e in events if e["event"] == "submitted"]
        self.assertEqual(passes, [(1, 1), (1, 2), (2, 1), (2, 2)])
        self.assertTrue(all("pass" in e for e in events if e["event"] == "rendered"))

    def test_one_pass_on_request_and_text_to_image(self) -> None:
        res = self._gen(passes=1, n=1)
        self.assertEqual(len(self._graphs()), 1)
        self.assertEqual((res["passes"], res["pass1"]), (1, None))
        res = self._gen(preset="style", draft_path=None, size=(32, 32), n=1, art_type="icon", passes=2)
        self.assertEqual(res["passes"], 1)
        self.assertIn("--passes 2 needs a draft-guided preset", " ".join(res["warnings"]))

    def test_bad_passes_is_an_input_error(self) -> None:
        for bad in (0, 3, True, "2"):
            with self.subTest(passes=bad), self.assertRaises(InputError):
                self._gen(passes=bad)
        self.assertEqual(self.comfy.prompts, {})

    def test_failed_second_pass_keeps_the_first(self) -> None:
        self.comfy.fail_prompts = {"p1", "p2"}  # candidate 1, pass 2 and its one retry
        res = self._gen(n=1)
        self.assertEqual(res["passes"], 1)
        self.assertIn("second pass failed", res["candidates"][0]["pass2_note"])
        self.assertTrue(any("kept the first pass" in w for w in res["warnings"]))

    def test_res_sets_the_first_pass_canvas(self) -> None:
        res = self._gen(n=1, res=768)
        self.assertEqual(self._latent(self._graphs()[0]), (768, 768))
        self.assertNotIn("--res 768 is ignored", " ".join(res["warnings"]))


class TestCanvas(unittest.TestCase):
    def test_draft_canvas_pads_and_centers(self) -> None:
        k, c, ox, oy = gen.draft_canvas((64, 72))
        self.assertEqual((k, c), (12, 1024))  # 72 + 2 * 6 px of margin = 84 art pixels -> 12 px blocks
        self.assertEqual((ox, oy), ((1024 - 64 * 12) // 2, (1024 - 72 * 12) // 2))
        self.assertGreaterEqual(oy, round(72 * gen.DRAFT_PAD) * k)  # the key margin T2 asked for

    def test_pass1_canvas_is_one_of_three_sizes(self) -> None:
        self.assertEqual(gen.pass1_canvas((64, 72)), 512)
        self.assertEqual(gen.pass1_canvas((48, 48)), 512)
        self.assertEqual(gen.pass1_canvas((96, 96)), 768)
        self.assertEqual(gen.pass1_canvas((256, 256)), 1024)
        for size in ((16, 16), (32, 36), (80, 56), (128, 96), (200, 200)):
            self.assertIn(gen.pass1_canvas(size), gen.PASS1_CANVASES)

    def test_uploads_are_content_addressed(self) -> None:
        seen = []

        class Resp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return b'{"name": "x.png"}'

        def fake(req, timeout=60):
            seen.append(req.data)
            return Resp()

        im = Image.new("RGBA", (8, 8), (10, 20, 30, 255))
        with mock.patch("urllib.request.urlopen", fake):
            gen._upload_draft(im)
            gen._upload_draft(im.copy())
        names = [d.split(b'filename="', 1)[1].split(b'"', 1)[0] for d in seen]
        self.assertEqual(names[0], names[1])
        self.assertTrue(names[0].startswith(b"mode8_"))


# --------------------------------------------------------------------------- T1-5 backgrounds


class TestBackgrounds(_GenCase):
    def test_old_bg_values_name_the_new_one(self) -> None:
        for old, new in (("corners", 'bg="transparent"'), ("opaque", 'bg="keep"'), ("none", "omit bg")):
            with self.subTest(bg=old), self.assertRaisesRegex(InputError, new):
                self._gen(bg=old)
        with self.assertRaises(InputError):
            self._gen(bg="sky")

    def test_portrait_defaults_to_fill_on_the_exact_canvas(self) -> None:
        res = self._gen(preset=None, draft_path=None, art_type="portrait", n=2)
        self.assertEqual((res["bg"], res["transparent"], res["size"]), ("fill", False, [96, 96]))
        self.assertIsNotNone(res["bg_fill"])
        with Image.open(res["out"]) as im:
            a = np.asarray(im.convert("RGBA"))
        self.assertEqual(a.shape[:2], (96, 96))
        self.assertTrue((a[..., 3] == 255).all())

    def test_tile_art_type_is_removed_with_a_pointer(self) -> None:  # T1-7, BC20
        with self.assertRaisesRegex(InputError, "mode8 tile"):
            self._gen(preset=None, draft_path=None, art_type="tile")
        self.assertNotIn("tile", gen.ART_TYPE_ORDER)
        self.assertEqual(self.comfy.prompts, {})

    def test_scene_keeps_its_backdrop(self) -> None:
        res = self._gen(preset=None, draft_path=None, art_type="scene", n=1)
        self.assertEqual((res["bg"], res["transparent"]), ("keep", False))

    def test_fill_background_picks_one_dark_neutral(self) -> None:
        a = np.zeros((10, 10, 4), dtype=np.uint8)
        a[2:8, 2:8] = (200, 120, 60, 255)
        a[4, 4] = (30, 30, 34, 255)
        im, color = gen.fill_background(Image.fromarray(a, "RGBA"))
        self.assertEqual(color, (30, 30, 34))
        out = np.asarray(im)
        self.assertTrue((out[..., 3] == 255).all())
        self.assertEqual(tuple(out[0, 0, :3]), (30, 30, 34))
        pal = np.array([[250, 250, 250], [40, 40, 48], [10, 12, 16], [200, 30, 30]], dtype=np.uint8)
        self.assertEqual(gen.fill_background(Image.fromarray(a, "RGBA"), pal)[1], (10, 12, 16))
        # the same backdrop is reused when given
        self.assertEqual(gen.fill_background(Image.fromarray(a, "RGBA"), None, (1, 2, 3))[1], (1, 2, 3))


# --------------------------------------------------------------------------- T1-6 icon sets


class TestIconSet(_GenCase):
    def test_one_call_makes_a_set_from_the_first_icon(self) -> None:
        res = gen.generate_icon_set(["blue mana potion", "steel short sword", "golden key"], str(self.tmp / "set"),
                                    n=1, seed=5, sheet_path=str(self.tmp / "row.png"), poll_interval=0.01)
        self.assertEqual(len(res["icons"]), 3)
        for ic in res["icons"]:
            self.assertTrue(os.path.isfile(ic["out"]))
            self.assertEqual(ic["size"], [32, 32])
        self.assertTrue(os.path.isfile(res["sheet"]))
        graphs = [self.comfy.prompts[f"p{i}"] for i in range(len(self.comfy.prompts))]
        kinds = ["lora" in g for g in graphs]
        self.assertEqual(kinds, [True, False, False])  # Z-Image for the anchor, then Klein on its grid
        text = next(n for n in graphs[1].values() if n["class_type"] == "CLIPTextEncode")["inputs"]["text"]
        self.assertTrue(text.startswith("Redraw image 1 as a different item: steel short sword."))
        self.assertEqual(len(graphs), 3)  # one pass each: the anchor already fixes the grid

    def test_bad_items(self) -> None:
        for bad in ([], [""], "potion", ["x"] * 17):
            with self.subTest(items=bad), self.assertRaises(InputError):
                gen.generate_icon_set(bad, str(self.tmp / "set"))


class TestIconContour(unittest.TestCase):
    def test_one_contour_in_one_color(self) -> None:
        a = np.zeros((16, 16, 4), dtype=np.uint8)
        a[3:13, 3:13] = (20, 20, 30, 255)  # a 2 px dark outline ...
        a[4:12, 4:12] = (40, 30, 50, 255)
        a[5:11, 5:11] = (200, 60, 60, 255)  # ... around a red body
        a[6:8, 6:8] = (240, 140, 130, 255)
        from mode8.pixelize import icon_contour

        out = np.asarray(icon_contour(Image.fromarray(a, "RGBA")))
        op = out[..., 3] >= 128
        p = np.pad(~op, 1, constant_values=True)
        edge = op & (p[:-2, 1:-1] | p[2:, 1:-1] | p[1:-1, :-2] | p[1:-1, 2:])
        self.assertEqual(len({tuple(c) for c in out[..., :3][edge]}), 1)
        self.assertFalse(op[3, 3])  # the outer layer of the doubled outline is gone


# --------------------------------------------------------------------------- T1-8 model families and restarts


class TestBackendFamilies(unittest.TestCase):
    def test_free_only_when_the_other_family_ran_last(self) -> None:
        calls: list[tuple[str, object]] = []
        last = {"unet": gen.model_name("MODE8_ZIMAGE_UNET")}

        def fake_http(path, body=None, timeout=30, base_url=None):
            calls.append((path, body))
            if path.startswith("/history"):
                graph = {"u": {"class_type": "UNETLoader", "inputs": {"unet_name": last["unet"]}}}
                return json.dumps({"pid": {"prompt": [1, "pid", graph, {}, []]}}).encode()
            return b"{}"

        with mock.patch.object(gen, "_http", fake_http):
            self.assertTrue(gen.prepare_model_family("kleinedit"))
            self.assertIn(("/free", {"unload_models": True, "free_memory": True}), calls)
            calls.clear()
            last["unet"] = gen.model_name("MODE8_KLEIN_UNET")
            self.assertFalse(gen.prepare_model_family("kleinedit"))
            self.assertNotIn("/free", [c[0] for c in calls])

    def test_start_command_is_opt_in(self) -> None:
        env = {k: v for k, v in os.environ.items() if k != "MODE8_COMFY_START"}
        with tempfile.TemporaryDirectory() as td, mock.patch.dict(os.environ, env, clear=True):
            cwd = os.getcwd()
            os.chdir(td)
            try:
                self.assertIsNone(gen.comfy_start_command())
                Path(td, "mode8.toml").write_text('name = "x"\nversion = 1\ncomfy_start = "start-comfy --gpu 1"\n')
                self.assertEqual(gen.comfy_start_command(), "start-comfy --gpu 1")
                with mock.patch.dict(os.environ, {"MODE8_COMFY_START": "art-gpu start"}):
                    self.assertEqual(gen.comfy_start_command(), "art-gpu start")
            finally:
                os.chdir(cwd)

    def test_start_backend_runs_the_command_detached_and_waits(self) -> None:
        with mock.patch("subprocess.Popen") as popen, mock.patch.object(gen, "_wait_backend", return_value=True) as wait:
            self.assertTrue(gen.start_backend("art-gpu start", wait_s=5))
        popen.assert_called_once()
        self.assertTrue(popen.call_args.kwargs.get("start_new_session"))
        wait.assert_called_once()


class TestRestartDuringRun(_GenCase):
    def test_a_dead_backend_is_restarted_once_and_the_render_retried(self) -> None:
        calls = {"render": 0, "start": 0}
        real = gen._render_one

        def flaky(*a, **k):
            calls["render"] += 1
            if calls["render"] == 1:
                raise gen._BackendDown("ComfyUI stopped answering while rendering candidate 1")
            return real(*a, **k)

        def start(cmd, wait_s=0, on_progress=None, index=0, t0=None):
            calls["start"] += 1
            self.assertEqual(cmd, "art-gpu start")
            return True

        with mock.patch.dict(os.environ, {"MODE8_COMFY_START": "art-gpu start"}), \
                mock.patch.object(gen, "_render_one", flaky), \
                mock.patch.object(gen, "_wait_backend", return_value=False), \
                mock.patch.object(gen, "start_backend", start):
            res = self._gen(n=1, passes=1)
        self.assertEqual(calls["start"], 1)
        self.assertTrue(res["backend_restarted"])
        self.assertEqual(len(res["candidates"]), 1)

    def test_without_a_start_command_it_stops_with_the_hint(self) -> None:
        def dead(*a, **k):
            raise gen._BackendDown("ComfyUI stopped answering while rendering candidate 1")

        with mock.patch.object(gen, "_render_one", dead), mock.patch.object(gen, "_wait_backend", return_value=False), \
                mock.patch.object(gen, "start_backend") as start:
            with self.assertRaises(gen.BackendError):
                self._gen(n=1, passes=1)
        start.assert_not_called()


# --------------------------------------------------------------------------- T1-2 key-hued residue


class TestKeyHue(unittest.TestCase):
    def test_wolf_raw_keeps_no_key_hued_pixel(self) -> None:
        raw = _img("wolf_gate_raw.webp", "RGB")
        size = _img("wolf_gate_draft.png").size
        im, info = pixelize_render(raw, size, fit="region", region=_region_v1(raw.size, size), transparent=True,
                                   key_color=(255, 0, 255), colors=16, outline="auto")
        key = tuple(int(info["bg_color"][i:i + 2], 16) for i in (1, 3, 5))
        self.assertEqual(_key_hued(im, key), 0)
        self.assertEqual(_key_hued(im, (255, 0, 255)), 0)
        rep = lint_image(im, art_type="sprite", key_measured=info["bg_color"])
        self.assertNotIn("key_residue", _rules(rep))

    def test_icon_key_raw_keeps_no_key_hued_pixel(self) -> None:
        raw = _img("icon_key_raw.webp", "RGB")
        im, info = pixelize_render(raw, (32, 32), fit="subject", anchor="center", transparent=True,
                                   key_color=(255, 0, 255), colors=16, outline="auto")
        key = tuple(int(info["bg_color"][i:i + 2], 16) for i in (1, 3, 5))
        self.assertEqual(_key_hued(im, key), 0)
        self.assertNotIn("key_residue", _rules(lint_image(im, art_type="icon", key_measured=info["bg_color"])))

    def test_todays_outputs_fail_key_residue(self) -> None:
        wolf = lint_image(_img("wolf_gate_today.png"), art_type="sprite", key_measured="#ff00ff")
        self.assertIn("key_residue", _rules(wolf))
        self.assertGreaterEqual(wolf["metrics"]["key_hue_pixels"], 10)
        icon = lint_image(_img("icon_key_today.png"), art_type="icon", key_measured="#e6008f")
        self.assertIn("key_residue", _rules(icon))

    def test_a_purple_subject_is_not_fringe(self) -> None:
        # a violet cloak on a magenta key: its own pixels and its dark outline vouch for nothing
        a = np.zeros((20, 20, 4), dtype=np.uint8)
        a[3:17, 3:17] = (30, 20, 40, 255)
        a[4:16, 4:16] = (150, 60, 190, 255)
        a[8:12, 8:12] = (190, 110, 230, 255)
        lab = srgb_to_oklab(a[..., :3].astype(float))
        fringe, keyed, _ = key_hue_fringe(lab, a[..., 3] >= 128, (255, 0, 255))
        self.assertTrue(keyed.any())
        self.assertFalse(fringe.any())

    def test_requested_key_plate_is_keyed(self) -> None:
        raw = _img("cottage_hexagon_raw.webp", "RGB")
        im, info = pixelize_render(raw, tuple(MAN["cottage"]["size"]), fit="subject", anchor="center",
                                   transparent=True, key_color=(255, 0, 255), colors=24, outline="auto")
        self.assertGreater(info.get("key_plate_px", 0), 1000)
        rep = lint_image(im, art_type="isometric", key_measured=info["bg_color"])
        self.assertFalse(Q.bg_shape(im)["found"])
        self.assertNotIn("bg_shape", _rules(rep))
        self.assertEqual(_key_hued(im, (255, 0, 255)), 0)


# --------------------------------------------------------------------------- T1-3 gate rules


class TestGateRulesR2(unittest.TestCase):
    def _offline(self, name: str, size: tuple[int, int]):
        m = MAN1["raws"][name]
        with Image.open(FIX / "raws" / f"{name}.webp") as r:
            raw = r.convert("RGB")
        kw: dict = {"transparent": True, "colors": 16, "outline": "auto"}
        if m.get("draft"):
            kw.update(fit="region", region=_region_v1(raw.size, size), key_color=tuple(m.get("key") or (255, 0, 255)))
        else:
            kw.update(fit="subject", anchor="bottom")
        im, info, ref = pixelize_render(raw, size, return_reference=True, **kw)
        return im, info, ref

    def test_the_gate_evidence_fails_with_a_named_rule(self) -> None:
        # style knight: armor crushed to black (G/crops/style_knight_new.png)
        im, info, ref = self._offline("style_knight", (32, 36))
        rules = _rules(lint_image(im, art_type="sprite", reference=ref, reduction=info["reduction"]))
        self.assertTrue({"value_structure", "detail_loss"} & rules, rules)
        # wolf at 40x28: legs are black blocks (G/review/4_gen_offline_wolf.png)
        im, info, ref = self._offline("wolf", (40, 28))
        self.assertIn("detail_loss", _rules(lint_image(im, art_type="sprite", reference=ref,
                                                       reduction=info["reduction"])))
        # GPU scene reduced 1.4:1 (G/crops/gpu_scene_out_x6.png)
        scene = lint_image(_img("scene_gate_today.png"), art_type="scene",
                           reduction=MAN["scene_gate"]["reduction"], grid_reliable=True)
        self.assertIn("grid", _rules(scene))
        # the Studio job: mush reduced 4:1 to 6:1 in one pass (G/crops/studio_real_cands.png)
        for i in ("1", "2"):
            rep = lint_image(_img(f"studio_today_{i}.png"), art_type="sprite", reference=_img(f"studio_ref_{i}.png"),
                             reduction=MAN["studio"][i]["reduction"])
            self.assertIn("detail_loss", _rules(rep))

    def test_the_same_reduction_passes_after_the_second_pass(self) -> None:
        rep = lint_image(_img("studio_today_1.png"), art_type="sprite", reduction=1.0, refined=True)
        self.assertNotIn("detail_loss", _rules(rep))
        rep = lint_image(_img("studio_today_1.png"), art_type="sprite", reduction=4.2, refined=True)
        self.assertNotIn("detail_loss", _rules(rep))

    def test_site_masters_pass(self) -> None:
        for name, art in (("knight", "sprite"), ("wolf", "sprite"), ("slime", "sprite"), ("ranger", "topdown"),
                          ("portrait", "portrait")):
            with self.subTest(site=name):
                rep = lint_image(_img(f"site_{name}.png"), art_type=art)
                self.assertTrue(rep["pass"], rep["errors"])

    def test_mech_candidates_no_longer_all_fail(self) -> None:
        reps = [lint_image(_img(f"mech_cand_{i}.png"), art_type="sprite") for i in (1, 2, 3, 4)]
        self.assertTrue(any(r["pass"] for r in reps), [r["errors"] for r in reps])
        self.assertFalse(any("ground_shadow" in _rules(r) for r in reps))

    def test_ground_shadow_still_found_on_a_baked_bar(self) -> None:
        with Image.open(FIX / "today" / "style_knight.png") as im:
            self.assertTrue(Q.ground_shadow_band(im.convert("RGBA"))["found"])

    def test_bg_shape_finds_the_hexagon_and_spares_flat_icons(self) -> None:
        rep = lint_image(_img("cottage_hexagon_today.png"), art_type="isometric")
        self.assertIn("bg_shape", _rules(rep))
        heart = np.zeros((24, 24, 4), dtype=np.uint8)
        heart[4:20, 4:20] = (210, 10, 20, 255)
        heart[6:8, 6:8] = (255, 200, 200, 255)
        self.assertFalse(Q.bg_shape(Image.fromarray(heart, "RGBA"))["found"])

    def test_value_structure_flags_flat_groups_and_crushed_blacks(self) -> None:
        a = np.zeros((40, 40, 4), dtype=np.uint8)
        a[2:38, 2:38] = (20, 20, 30, 255)
        a[3:37, 3:37] = (200, 40, 40, 255)  # one flat red: a cut-out
        rep = lint_image(Image.fromarray(a, "RGBA"), art_type="sprite")
        self.assertIn("value_structure", _rules(rep))
        b = a.copy()
        b[3:37, 3:37] = (25, 22, 30, 255)  # all near-black
        b[5:10, 5:35] = (200, 60, 60, 255)
        b[12:14, 5:35] = (230, 120, 110, 255)
        b[15:17, 5:35] = (140, 30, 40, 255)
        vs = Q.value_structure(Image.fromarray(b, "RGBA"))
        self.assertGreater(vs["dark_share"], Q.VALUE_DARK_SHARE)
        self.assertIn("value_structure", _rules(lint_image(Image.fromarray(b, "RGBA"), art_type="sprite")))
        # ... unless the render is just as dark
        ref = Image.fromarray(b, "RGBA")
        self.assertNotIn("near-black", " ".join(e["msg"] for e in
                                                lint_image(Image.fromarray(b, "RGBA"), art_type="sprite",
                                                           reference=ref)["errors"]))

    def test_sharpness_drops_when_edges_are_averaged(self) -> None:
        rng = np.random.default_rng(1)
        a = np.zeros((32, 32, 4), dtype=np.uint8)
        a[..., 3] = 255
        a[..., :3] = 120
        a[8:24, 8:24, :3] = 230
        a[14:18, :, :3] = 30
        crisp = Image.fromarray(a, "RGBA")
        soft = Image.fromarray(np.dstack([np.full((32, 32, 3), 140, np.uint8) + rng.integers(0, 3, (32, 32, 3)).astype(np.uint8),
                                          np.full((32, 32), 255, np.uint8)]), "RGBA")
        self.assertGreater(Q.sharpness(crisp, crisp), 0.99)
        self.assertLess(Q.sharpness(soft, crisp), 0.3)

    def test_palette_mapping_keeps_steel_grey_and_ignores_ink(self) -> None:
        from mode8.pixelize import map_clusters_to_palette, pixelize_render

        pal = np.array([[16, 24, 52], [107, 116, 139], [147, 159, 177], [206, 217, 229], [255, 241, 204],
                        [194, 40, 35], [134, 16, 31]], dtype=np.uint8)
        steel = srgb_to_oklab(np.array([[245, 245, 248], [150, 152, 158], [180, 181, 188]], dtype=float))
        a, _ = map_clusters_to_palette(steel, np.ones(3), pal)
        self.assertNotIn(4, a.tolist())  # never the warm cream for a grey highlight
        self.assertGreaterEqual(len(set(a.tolist())), 2)  # value steps survive
        # a black-outlined sprite on a palette whose darkest color is navy: the outline is not a misfit
        im = np.zeros((40, 40, 3), dtype=np.uint8) + np.array([255, 0, 255], dtype=np.uint8)
        im[6:34, 6:34] = (0, 0, 0)
        im[8:32, 8:32] = (150, 152, 158)
        im[10:20, 10:30] = (200, 40, 40)
        _, info = pixelize_render(Image.fromarray(im), (40, 40), fit="canvas", transparent=True,
                                  key_color=(255, 0, 255), palette=pal, colors=8)
        self.assertLess(info["palette_fit"], 0.06)

    def test_scene_grid_snap_never_merges_fractionally(self) -> None:
        # a 300x170 pixel-art picture drawn at 5 px per art pixel, asked for at 240x135 (1.25:1)
        rng = np.random.default_rng(3)
        art = rng.integers(0, 4, (34, 60))
        cols = np.array([[30, 40, 90], [240, 140, 80], [250, 200, 120], [40, 120, 60]], dtype=np.uint8)
        raw = Image.fromarray(np.kron(cols[art], np.ones((5, 5, 1), dtype=np.uint8)).astype(np.uint8))
        im, info = pixelize_render(raw, (48, 27), fit="canvas", colors=4, grid_snap=True)
        self.assertTrue(info["grid_reliable"])
        self.assertEqual(info["output_size"], [60, 34])  # 1.25:1 -> kept on its own grid, said so
        self.assertEqual(im.size, (60, 34))
        self.assertTrue(any("own grid" in w for w in info["warnings"]))
        im2, info2 = pixelize_render(raw, (30, 17), fit="canvas", colors=4, grid_snap=True)
        self.assertEqual(info2["output_size"], [30, 17])  # 2:1 exactly

    def test_merge_short_runs_clears_sky_dashes(self) -> None:
        from mode8.pixelize import merge_short_runs

        sky = np.zeros((7, 30), dtype=np.int32)
        sky[3, 4:9] = 1   # a 5 px dash across a flat band
        sky[1, 20] = 2    # a speck
        sky[6, :] = 3     # a horizon (different color below): kept
        pal = srgb_to_oklab(np.array([[240, 140, 80], [30, 40, 120], [255, 255, 255], [20, 60, 30]], dtype=float))
        out = merge_short_runs(sky, pal)
        self.assertTrue((out[3] == 0).all())
        self.assertEqual(out[1, 20], 0)
        self.assertTrue((out[6] == 3).all())

    def test_new_rules_are_listed(self) -> None:
        from mode8.lint import GATE_RULES

        for rule in ("detail_loss", "sharpness", "value_structure", "bg_shape"):
            self.assertIn(rule, GATE_RULES)


if __name__ == "__main__":
    unittest.main()
