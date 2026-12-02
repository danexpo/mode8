"""Generation quality gate and robustness (round 1 quality push, T1-2 .. T1-9).

* The measured rules of the quality bar fail what v1.0 shipped, each with a named rule, and pass what the
  grid-aware pipeline makes from the same renders (tests/quality/fixtures).
* Candidates are rendered one at a time: a backend that dies mid-run keeps the finished candidates.
"""
from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import numpy as np
from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from timeouts import TimeLimitMixin  # noqa: E402

from mode8 import gen  # noqa: E402
from mode8.lint import GATE_PROFILES, lint_image  # noqa: E402
from mode8.pixelize import pixelize_image, pixelize_render  # noqa: E402
from mode8.quality import fidelity  # noqa: E402

FIX = Path(__file__).resolve().parent / "quality" / "fixtures"
if not FIX.is_dir():  # tests/quality is pruned from the sdist
    raise unittest.SkipTest("tests/quality/fixtures is not available (sdist)")
MANIFEST = json.loads((FIX / "manifest.json").read_text())


def _raw(name: str) -> Image.Image:
    with Image.open(FIX / "raws" / f"{name}.webp") as im:
        return im.convert("RGB")


def _today(name: str) -> Image.Image:
    with Image.open(FIX / "today" / f"{name}.png") as im:
        return im.convert("RGBA")


def _draft_region(raw_size: tuple[int, int], draft_size: tuple[int, int]) -> tuple[int, int, int, int]:
    side = max(draft_size)
    k = max(1, round(1024 / side))
    ox, oy = ((side - draft_size[0]) // 2) * k, ((side - draft_size[1]) // 2) * k
    sc = raw_size[0] / (side * k)
    return tuple(int(round(v * sc)) for v in (ox, oy, ox + draft_size[0] * k, oy + draft_size[1] * k))


# --------------------------------------------------------------------------- T1-8: the gate


class TestQualityGate(unittest.TestCase):
    def test_v1_outputs_fail_with_a_named_rule(self) -> None:
        for name, art_type in MANIFEST["today_fail"].items():
            with self.subTest(output=name):
                rep = lint_image(_today(name), art_type=art_type)
                self.assertFalse(rep["pass"], rep["metrics"])
                rules = {e["rule"] for e in rep["errors"]}
                self.assertTrue(rules)
                # round 2 (T1-2/T1-3) added detail_loss, sharpness, value_structure and bg_shape to the gate
                self.assertTrue(rules <= {"grid", "fidelity", "palette_fit", "orphan_ratio", "dither", "color_budget",
                                          "key_residue", "frame_border", "double_outline", "subject_fill",
                                          "ground_shadow", "detail_loss", "sharpness", "value_structure",
                                          "bg_shape"}, rules)

    def test_expected_rules_name_the_defect(self) -> None:
        expect = {"icon": "frame_border", "style_knight": "ground_shadow", "tile_cobble": "orphan_ratio",
                  "tile_grass": "orphan_ratio", "scene": "dither", "portrait": "dither"}
        for name, rule in expect.items():
            with self.subTest(output=name):
                rep = lint_image(_today(name), art_type=MANIFEST["today_fail"][name])
                self.assertIn(rule, {e["rule"] for e in rep["errors"]})

    def test_repaint_knight_repixelized_passes(self) -> None:
        raw = _raw("repaint_knight")
        with Image.open(FIX / "knight_right_64x72_draft.png") as d:
            draft = d.convert("RGBA")
        im, info, ref = pixelize_render(raw, (64, 72), fit="region", region=_draft_region(raw.size, (64, 72)),
                                        transparent=True, key_color=(0, 0, 255), colors=16, outline="auto",
                                        return_reference=True)
        rep = lint_image(im, size=(64, 72), draft=draft, max_colors=17, art_type="sprite", reference=ref,
                         key_measured=info["bg_color"])
        self.assertTrue(rep["pass"], rep["errors"])
        self.assertGreater(rep["metrics"]["fidelity"], 0.7)
        # v1.0's own output of the same render failed the old IoU gate and now fails a named rule
        self.assertFalse(lint_image(_today("repaint_knight"), art_type="sprite")["pass"])

    def test_pose_match_is_advisory_unless_asked(self) -> None:
        with Image.open(FIX / "knight_right_64x72_draft.png") as d:
            draft = d.convert("RGBA")
        shifted = Image.new("RGBA", draft.size)
        shifted.paste(draft, (12, 0))
        rep = lint_image(shifted, draft=draft)
        self.assertTrue(rep["pass"], rep["errors"])
        self.assertLess(rep["metrics"]["pose_match"], 0.6)
        gated = lint_image(shifted, draft=draft, min_pose_match=0.6)
        self.assertEqual([e["rule"] for e in gated["errors"]], ["pose_match"])

    def test_gate_profiles_cover_every_art_type(self) -> None:
        # every gen art type has a gate profile; lint keeps the `tile` profile for procedural tiles
        # (`mode8 lint --art-type tile`) although `gen --art-type tile` was removed (BC20)
        self.assertEqual(set(GATE_PROFILES), set(gen.ART_TYPES) | set(gen.REMOVED_ART_TYPES))
        self.assertEqual(set(gen.REMOVED_ART_TYPES), {"tile"})


# --------------------------------------------------------------------------- T1-1 / T1-6: better than v1.0


class TestBeatsToday(unittest.TestCase):
    """New outputs beat today's on fidelity for the five calibration raws (same geometry as today's)."""

    def _today_for(self, name: str, raw: Image.Image) -> Image.Image:
        if MANIFEST["raws"][name]["today"]:
            return _today(MANIFEST["raws"][name]["today"])
        m = MANIFEST["raws"][name]
        out, _ = pixelize_image(raw, size=tuple(m["today_size"]), palette=m["today_palette"], metric="oklab",
                                dither=m["today_dither"])
        return out

    def test_fidelity_beats_today_on_the_calibration_raws(self) -> None:
        for name in ("portrait", "iso", "scene", "style_knight", "repaint_knight"):
            with self.subTest(raw=name):
                m = MANIFEST["raws"][name]
                raw = _raw(name)
                size = tuple(m["today_size"])
                draft = "draft" in m
                region = _draft_region(raw.size, size) if draft else None
                fit = "region" if draft else "canvas"
                transparent = m["art_type"] in ("sprite", "isometric")
                key = tuple(m["key"]) if "key" in m else None
                # the reference is today's geometry: whole render (or draft area) onto today's size
                _, _, ref = pixelize_render(raw, size, fit=fit, region=region, transparent=transparent, key_color=key,
                                            crop_frame=False, return_reference=True)
                f_today = fidelity(self._today_for(name, raw), ref)
                fit_new = fit if (draft or not transparent) else "subject"
                new, _, ref_new = pixelize_render(raw, size, fit=fit_new, region=region, transparent=transparent,
                                                  key_color=key, crop_frame=False, colors=16 if transparent else 32,
                                                  outline="auto" if transparent else "none", return_reference=True)
                self.assertGreater(fidelity(new, ref_new), f_today)


# --------------------------------------------------------------------------- profiles, prompts, sizes


class TestProfiles(unittest.TestCase):
    def test_no_dither_by_default(self) -> None:  # BC1 (pc98 intentionally uses ordered Bayer dither)
        for key, prof in gen.ART_TYPES.items():
            self.assertEqual(prof["dither"], "bayer4" if key == "pc98" else "none", key)

    def test_default_sizes_and_colors(self) -> None:  # BC3, BC4
        want = {"sprite": (64, 72), "topdown": (48, 48), "portrait": (96, 96), "isometric": (96, 96),
                "icon": (32, 32), "scene": (240, 135), "pc98": (256, 160), "vn_bust": (128, 160)}
        self.assertEqual(set(gen.ART_TYPES), set(want))  # `tile` was removed (BC20): terrain is `mode8 tile`
        self.assertIn("mode8 tile", gen.REMOVED_ART_TYPES["tile"])
        for key, size in want.items():
            self.assertEqual(tuple(gen.ART_TYPES[key]["default_size"]), size)
            self.assertEqual(gen.ART_TYPES[key]["metric"], "oklab")
            self.assertGreaterEqual(gen.ART_TYPES[key]["colors"], 16)

    def test_matched_render_size_gives_about_seven_render_pixels_per_art_pixel(self) -> None:  # BC2
        self.assertEqual(gen._matched_render_size(96, 96, False), (672, 672))
        w, h = gen._matched_render_size(240, 135, False)
        self.assertGreaterEqual(w / 240, 6.8)
        w, h = gen._matched_render_size(32, 32, True)
        self.assertLessEqual(w, 320)

    def test_draft_prompt_is_a_repaint_instruction(self) -> None:  # BC5
        p = gen._prepare_prompt("an armored knight", "kleinedit", "sprite", key_rgb=(255, 0, 255), key_name="magenta")
        self.assertTrue(p.startswith("Image 1 is a rough color blockout. Redraw it as a polished, professionally "
                                     "shaded pixel art game sprite of an armored knight: replace every flat color "
                                     "block"))
        self.assertIn("Keep the exact same pose, proportions and facing", p)
        self.assertIn("#ff00ff", p)
        self.assertNotIn("matching the reference pose", p)
        self.assertEqual(gen._prepare_prompt("literal text", "kleinedit", "sprite", prompt_mode="raw"), "literal text")
        own = gen._prepare_prompt("Redraw image 1 as a sketch", "kleinedit", "sprite")
        self.assertTrue(own.startswith("Redraw image 1 as a sketch."))

    def test_style_prompts_ask_for_no_frame_and_a_named_key(self) -> None:  # BC5
        icon = gen._prepare_prompt("blue potion", "style", "icon", key_rgb=(255, 0, 255), key_name="magenta")
        for cue in ("no frame", "no sticker backing", "no text", "plain flat bright magenta #ff00ff background"):
            self.assertIn(cue, icon)
        self.assertNotIn("solid flat background", icon)
        portrait = gen._prepare_prompt("innkeeper", "style", "portrait", transparent=False)
        self.assertIn("no border", portrait)


# --------------------------------------------------------------------------- T1-9: one candidate at a time


class _Comfy:
    """Fake ComfyUI that renders a keyed sprite and can die after `die_after` finished prompts."""

    def __init__(self, die_after: int | None = None, error_first: bool = False) -> None:
        self.die_after = die_after
        self.error_first = error_first
        self.done = 0
        self.prompts: dict[str, dict] = {}
        self.uploads: dict[str, bytes] = {}
        self.polls: dict[str, int] = {}
        fake = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a) -> None:
                pass

            def _send(self, body: bytes, ctype: str = "application/json", code: int = 200) -> None:
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:  # noqa: N802
                url = urllib.parse.urlparse(self.path)
                if url.path == "/system_stats":
                    return self._send(b'{"system": {}}')
                if url.path.startswith("/history/"):
                    pid = url.path.rsplit("/", 1)[-1]
                    n = fake.polls.get(pid, 0)
                    fake.polls[pid] = n + 1
                    if n < 1:
                        return self._send(b"{}")
                    if fake.error_first and pid == "p0":
                        err = {pid: {"status": {"status_str": "error", "messages": [["execution_error", {
                            "exception_message": "HIP out of memory\nTraceback ..."}]]}, "outputs": {}}}
                        return self._send(json.dumps(err).encode())
                    body = {pid: {"status": {"status_str": "success"},
                                  "outputs": {"save": {"images": [{"filename": f"{pid}.png"}]}}}}
                    return self._send(json.dumps(body).encode())
                if url.path == "/view":
                    pid = urllib.parse.parse_qs(url.query)["filename"][0][:-4]
                    self._send(fake.render(pid), "image/png")
                    fake.done += 1
                    if fake.die_after is not None and fake.done >= fake.die_after:
                        threading.Thread(target=fake.kill, daemon=True).start()
                    return None
                if url.path == "/queue":
                    return self._send(b'{"queue_running": [], "queue_pending": []}')
                return self._send(b"{}", code=404)

            def do_POST(self) -> None:  # noqa: N802
                body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                if self.path == "/upload/image":
                    start = body.index(b"\r\n\r\n") + 4
                    end = body.index(b"\r\n--", start)
                    name = f"u{len(fake.uploads)}.png"
                    fake.uploads[name] = body[start:end]
                    return self._send(json.dumps({"name": name}).encode())
                if self.path == "/prompt":
                    pid = f"p{len(fake.prompts)}"
                    fake.prompts[pid] = json.loads(body)["prompt"]
                    return self._send(json.dumps({"prompt_id": pid}).encode())
                return self._send(b"{}")

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def render(self, pid: str) -> bytes:
        g = self.prompts[pid]
        lat = next(n for n in g.values() if n["class_type"].startswith("Empty"))
        w, h = lat["inputs"]["width"], lat["inputs"]["height"]
        arr = np.zeros((h, w, 3), np.uint8)
        arr[:] = (255, 0, 255)
        arr[h // 6: h - h // 10, w // 3: 2 * w // 3] = (40, 30, 30)
        arr[h // 6 + 8: h - h // 10 - 8, w // 3 + 8: 2 * w // 3 - 8] = (190, 70, 60)
        buf = io.BytesIO()
        Image.fromarray(arr).save(buf, "PNG")
        return buf.getvalue()

    def kill(self) -> None:
        self.server.shutdown()
        self.server.server_close()


class TestSequentialCandidates(TimeLimitMixin, unittest.TestCase):
    # mock ComfyUI tests must fail, never hang: a per-test limit, and every render below is bounded by timeout_s
    time_limit = 60

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _gen(self, comfy: _Comfy, **kw) -> dict:
        env = {k: v for k, v in os.environ.items() if not k.startswith("MODE8_")}
        env["COMFY_URL"] = comfy.url
        with mock.patch.dict(os.environ, env, clear=True):
            return gen.generate_asset("a potion", str(self.tmp / "out.png"), art_type="icon", n=3, seed=5,
                                      poll_interval=0.01, backend_wait_s=0.3, timeout_s=10,
                                      keep_candidates=str(self.tmp / "keep"), **kw)

    def test_backend_dies_after_one_candidate(self) -> None:
        comfy = _Comfy(die_after=1)
        events: list[dict] = []
        res = self._gen(comfy, on_progress=events.append)
        self.assertEqual([c["index"] for c in res["candidates"]], [1])
        self.assertTrue((self.tmp / "keep" / "cand_1.png").exists())
        self.assertTrue(any("kept 1 finished candidate" in w for w in res["warnings"]), res["warnings"])
        self.assertEqual([f["index"] for f in res["failed_candidates"]], [2, 3])
        self.assertTrue(Path(res["out"]).exists())
        names = [e["event"] for e in events]
        self.assertIn("failed", names)
        self.assertNotIn("retry", names)  # the backend never answered again
        self.assertIn("waiting_for_backend", {e.get("stage") for e in events})
        progress = [e for e in events if e["event"] == "progress"]
        self.assertTrue(progress and all("stage" in e and "elapsed" in e for e in progress))

    def test_backend_dead_before_any_candidate(self) -> None:
        comfy = _Comfy(die_after=0)
        comfy.kill()
        with self.assertRaises(gen.BackendError) as cm:
            self._gen(comfy)
        msg = str(cm.exception)
        self.assertIn("not reachable", msg)
        self.assertNotIn("Errno", msg)
        self.assertNotIn("urlopen", msg)
        self.assertTrue(cm.exception.hint)
        self.assertTrue(cm.exception.start_command)

    def test_an_errored_candidate_is_retried_once(self) -> None:
        comfy = _Comfy(error_first=True)
        events: list[dict] = []
        res = self._gen(comfy, on_progress=events.append)
        self.assertEqual([c["index"] for c in res["candidates"]], [1, 2, 3])
        retry = [e for e in events if e["event"] == "retry"]
        self.assertEqual(len(retry), 1)
        self.assertIn("HIP out of memory", retry[0]["reason"])
        self.assertNotIn("Traceback", retry[0]["reason"])
        self.assertEqual(res["failed_candidates"], [])
        comfy.kill()

    def test_candidates_are_submitted_one_at_a_time(self) -> None:
        comfy = _Comfy()
        order: list[str] = []
        res = self._gen(comfy, on_progress=lambda e: order.append(e["event"]))
        self.assertEqual(len(res["candidates"]), 3)
        firsts = [i for i, e in enumerate(order) if e == "submitted"]
        rendered = [i for i, e in enumerate(order) if e == "rendered"]
        self.assertTrue(all(r < s for r, s in zip(rendered, firsts[1:])))  # submit n+1 only after n rendered
        self.assertTrue(all(k in res for k in ("native_size", "block", "reduction", "palette_fit", "fidelity")))
        comfy.kill()


class TestReviewSet(unittest.TestCase):
    """T1-12: the offline generation section of the review set runs in CI (sections 1 to 3 and 5 belong to the
    procedural-art tracks and run with `tests/quality/review_set.py --out DIR`)."""

    def test_offline_generation_sheets(self) -> None:
        import importlib.util

        spec = importlib.util.spec_from_file_location("review_set", Path(__file__).parent / "quality" / "review_set.py")
        mod = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(mod)
        with tempfile.TemporaryDirectory() as td:
            self.assertEqual(mod.main(["--out", td, "--sections", "4"]), 0)
            index = json.loads((Path(td) / "index.json").read_text())
            sheets = index["sections"]["generation_offline"]["sheets"]
            self.assertEqual(len(sheets), len(MANIFEST["raws"]))
            self.assertTrue(all(Path(p).is_file() for p in sheets))


if __name__ == "__main__":
    unittest.main()
