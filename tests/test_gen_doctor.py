"""Offline tests for mode8.gen / doctor / verify plus in-memory pixelize & lint APIs.

A real local `http.server` instance stands in for ComfyUI so the full HTTP round-trip
(upload, queue, history polling, image download, object_info) is exercised without a GPU.
"""
from __future__ import annotations

import argparse
import io
import json
import os
import shutil
import socket
import tempfile
import threading
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import numpy as np
from PIL import Image

from mode8.errors import InputError
from mode8 import cli, doctor, gen, verify
from mode8.drafts import make_draft
from mode8.lint import add_outer_outline, clean_stray_islands, fix_sprite_image, lint_image
from mode8.pixelize import (
    corner_alpha,
    kmeans_centroids,
    load_palette,
    nearest_palette,
    pixelize,
    pixelize_image,
    resolve_palette,
    srgb_to_oklab,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
PALETTES_DIR = REPO_ROOT / "artkit" / "palettes"
CRIMSON = str(PALETTES_DIR / "nes_crimson_hero.gpl")


def _all_object_info(drop: set[str] | None = None) -> dict:
    """Build an /object_info payload containing every required node and the default model files."""
    drop = drop or set()
    nodes = sorted({n for ns in doctor.REQUIRED_NODES.values() for n in ns})
    info: dict = {n: {"input": {"required": {}}} for n in nodes}
    choices: dict[tuple[str, str], list[str]] = {}
    for m in doctor.MODEL_MANIFEST:
        if m["filename"] in drop:
            continue
        choices.setdefault(tuple(m["loader"]), []).append(m["filename"])
    for (cls, field), files in choices.items():
        info[cls]["input"]["required"][field] = [sorted(set(files)), {}]
    return info


class MockComfy:
    """Minimal ComfyUI API: /system_stats /object_info /upload/image /prompt /history/<id> /view."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.events: list[tuple[str, str]] = []
        self.prompts: dict[str, dict] = {}
        self.uploads: dict[str, bytes] = {}
        self.object_info = _all_object_info()
        self.pending_polls = 1  # each prompt reports "not done" once before completing
        self._polls: dict[str, int] = {}
        self.fail_prompts: set[str] = set()  # these prompt ids report a ComfyUI execution error
        self.history_errors = 0  # next N /history requests answer HTTP 500 (transient URLError)
        self.deleted: list[str] = []  # prompt ids removed via POST /queue {"delete": [...]}
        mc = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a) -> None:  # silence
                pass

            def _send(self, body: bytes, ctype: str = "application/json", code: int = 200) -> None:
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _json(self, obj) -> None:
                self._send(json.dumps(obj).encode())

            def do_GET(self) -> None:  # noqa: N802
                url = urllib.parse.urlparse(self.path)
                if url.path == "/system_stats":
                    return self._json({"system": {"comfyui_version": "0.0-mock"}, "devices": [{"name": "mock-gpu"}]})
                if url.path == "/object_info":
                    return self._json(mc.object_info)
                if url.path.startswith("/history/"):
                    pid = url.path.rsplit("/", 1)[-1]
                    with mc.lock:
                        mc.events.append(("history", pid))
                        if mc.history_errors > 0:
                            mc.history_errors -= 1
                            return self._send(b"{}", code=500)
                        n = mc._polls.get(pid, 0)
                        mc._polls[pid] = n + 1
                    if pid not in mc.prompts or n < mc.pending_polls:
                        return self._json({})
                    if pid in mc.fail_prompts:
                        return self._json({pid: {"status": {"status_str": "error", "messages": ["oom"]},
                                                 "outputs": {}}})
                    return self._json({pid: {
                        "status": {"status_str": "success"},
                        "outputs": {"save": {"images": [{"filename": f"{pid}.png", "subfolder": "", "type": "output"}]}},
                    }})
                if url.path == "/view":
                    pid = urllib.parse.parse_qs(url.query)["filename"][0][:-4]
                    return self._send(mc.render(mc.prompts[pid]), "image/png")
                return self._send(b"{}", code=404)

            def do_POST(self) -> None:  # noqa: N802
                body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                if self.path == "/upload/image":
                    start = body.index(b"\r\n\r\n") + 4
                    end = body.index(b"\r\n--", start)
                    name = f"upload_{len(mc.uploads)}.png"
                    with mc.lock:
                        mc.uploads[name] = body[start:end]
                    return self._json({"name": name, "subfolder": "", "type": "input"})
                if self.path == "/prompt":
                    graph = json.loads(body)["prompt"]
                    with mc.lock:
                        pid = f"p{len(mc.prompts)}"
                        mc.prompts[pid] = graph
                        mc.events.append(("prompt", pid))
                    return self._json({"prompt_id": pid, "number": len(mc.prompts)})
                if self.path == "/queue":
                    with mc.lock:
                        mc.deleted.extend(json.loads(body or b"{}").get("delete") or [])
                    return self._json({})
                return self._send(b"{}", code=404)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def render(self, graph: dict) -> bytes:
        """Echo the uploaded draft canvas for draft presets; paint a backdrop for text-to-image."""
        images = [n["inputs"]["image"] for n in graph.values() if n["class_type"] == "LoadImage"]
        if images:
            return self.uploads[images[0]]
        latent = next(n for n in graph.values() if n["class_type"].startswith("Empty"))
        w, h = latent["inputs"]["width"], latent["inputs"]["height"]
        arr = np.zeros((h, w, 3), dtype=np.uint8)
        arr[: h // 2] = (68, 12, 24)
        arr[h // 2 :] = (224, 48, 40)
        buf = io.BytesIO()
        Image.fromarray(arr, "RGB").save(buf, "PNG")
        return buf.getvalue()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class _TmpCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()


class TestGenerate(_TmpCase):
    def setUp(self) -> None:
        super().setUp()
        self.comfy = MockComfy()
        clean_env = {k: v for k, v in os.environ.items() if not k.startswith("MODE8_")}
        clean_env["COMFY_URL"] = self.comfy.url
        self._env = mock.patch.dict(os.environ, clean_env, clear=True)
        self._env.start()
        self.draft = self.tmp / "draft.png"
        make_draft("humanoid_right", str(self.draft), palette_path=CRIMSON)

    def tearDown(self) -> None:
        self._env.stop()
        self.comfy.close()
        super().tearDown()

    def _gen(self, **kw) -> dict:
        args = dict(prompt="crimson knight", out_path=str(self.tmp / "out.png"), palette_path=CRIMSON,
                    draft_path=str(self.draft), n=2, seed=7, poll_interval=0.01)
        args.update(kw)
        return gen.generate_asset(**args)

    def _graphs(self) -> list[dict]:
        return [self.comfy.prompts[f"p{i}"] for i in range(len(self.comfy.prompts))]

    def test_kleinedit_seed_candidates_keep_and_upfront_submission(self) -> None:
        keep = self.tmp / "keep"
        events: list[dict] = []
        res = self._gen(n=3, seed=1234, keep_candidates=str(keep), on_progress=events.append,
                        sheet_path=str(self.tmp / "sheet.png"))
        self.assertEqual(res["seed"], 1234)
        self.assertEqual(res["preset"], "kleinedit")
        self.assertTrue(res["pass"], res)
        self.assertEqual(res["warnings"], [])
        self.assertEqual(res["key_tol"], 55)
        self.assertTrue(Path(res["out"]).exists())
        self.assertTrue((self.tmp / "sheet.png").exists())
        self.assertGreater(res["draft_iou"], 0.9)

        cands = res["candidates"]
        self.assertEqual([c["index"] for c in cands], [1, 2, 3])
        self.assertEqual([c["seed"] for c in cands], [1234, 1235, 1236])
        for c in cands:
            self.assertEqual(set(c) >= {"index", "seed", "score", "pass", "colors_used", "draft_iou",
                                        "draft_iou_mirrored", "file"}, True)
            self.assertTrue(Path(c["file"]).exists())
            self.assertTrue(Path(c["raw_file"]).exists())
        self.assertEqual(sorted(os.listdir(keep)), ["cand_1.png", "cand_2.png", "cand_3.png",
                                                    "raw_1.png", "raw_2.png", "raw_3.png"])

        # All prompts were queued before any /history poll.
        kinds = [k for k, _ in self.comfy.events]
        self.assertEqual(kinds[:3], ["prompt"] * 3)
        self.assertNotIn("prompt", kinds[3:])

        graphs = self._graphs()
        self.assertEqual([g["noise"]["inputs"]["noise_seed"] for g in graphs], [1234, 1235, 1236])
        g = graphs[0]
        self.assertEqual(g["unet"]["inputs"]["unet_name"], "flux-2-klein-4b-fp8.safetensors")
        self.assertEqual(g["clip"]["inputs"]["clip_name"], "qwen_3_4b.safetensors")
        self.assertEqual(g["vae"]["inputs"]["vae_name"], "flux2-vae.safetensors")
        self.assertTrue(g["pos0"]["inputs"]["text"].startswith("crimson knight"))
        self.assertIn("#ff00ff", g["pos0"]["inputs"]["text"])
        self.assertIsInstance(g["latent"]["inputs"]["width"], int)
        # No --ref: optional reference nodes are bypassed and the guider is rewired to the draft chain.
        for nid in ("img1", "enc1", "rp1", "rn1"):
            self.assertNotIn(nid, g)
        self.assertEqual(g["guider"]["inputs"]["positive"], ["rp0", 0])
        self.assertEqual(g["guider"]["inputs"]["negative"], ["rn0", 0])
        self.assertNotIn("{{", json.dumps(g))

        names = [e["event"] for e in events]
        self.assertEqual(names.count("submitted"), 3)
        self.assertEqual(names.count("rendered"), 3)
        self.assertEqual(names.count("scored"), 3)
        self.assertLess(max(i for i, n in enumerate(names) if n == "submitted"), names.index("rendered"))

    def test_kleinedit_with_ref_keeps_reference_chain(self) -> None:
        ref = self.tmp / "ref.png"
        make_draft("humanoid_right", str(ref), palette_path=CRIMSON)
        self._gen(n=1, ref_path=str(ref))
        g = self._graphs()[0]
        self.assertEqual(g["img1"]["inputs"]["image"], "upload_1.png")
        self.assertEqual(g["guider"]["inputs"]["positive"], ["rp1", 0])
        self.assertNotIn("mode8_optional", json.dumps(g))

    def test_mode8_env_overrides(self) -> None:
        env = {
            "MODE8_KLEIN_UNET": "k_unet.safetensors", "MODE8_KLEIN_CLIP": "k_clip.safetensors",
            "MODE8_KLEIN_VAE": "k_vae.safetensors", "MODE8_ZIMAGE_UNET": "z_unet.safetensors",
            "MODE8_ZIMAGE_CLIP": "z_clip.safetensors", "MODE8_ZIMAGE_VAE": "z_vae.safetensors",
            "MODE8_ZIMAGE_CN": "z_cn.safetensors", "MODE8_ZIMAGE_LORA": "z_lora.safetensors",
        }
        with mock.patch.dict(os.environ, env):
            self._gen(n=1)
            self._gen(n=1, preset="zctrl")
            self._gen(n=1, preset="style", draft_path=None, size=(16, 16))
        k, z, s = self._graphs()
        self.assertEqual((k["unet"]["inputs"]["unet_name"], k["clip"]["inputs"]["clip_name"], k["vae"]["inputs"]["vae_name"]),
                         ("k_unet.safetensors", "k_clip.safetensors", "k_vae.safetensors"))
        self.assertEqual(z["unet"]["inputs"]["unet_name"], "z_unet.safetensors")
        self.assertEqual(z["clip"]["inputs"]["clip_name"], "z_clip.safetensors")
        self.assertEqual(z["vae"]["inputs"]["vae_name"], "z_vae.safetensors")
        self.assertEqual(z["patch"]["inputs"]["name"], "z_cn.safetensors")
        self.assertEqual(z["lora"]["inputs"]["lora_name"], "z_lora.safetensors")
        self.assertEqual(s["lora"]["inputs"]["lora_name"], "z_lora.safetensors")
        self.assertEqual(s["unet"]["inputs"]["unet_name"], "z_unet.safetensors")

    def test_zctrl_strength_and_warnings(self) -> None:
        res = self._gen(preset="zctrl", strength=0.5, midnight_sky=True, res=768)
        g = self._graphs()[0]
        self.assertEqual(g["ctrl"]["inputs"]["strength"], 0.5)
        self.assertEqual(g["sample"]["inputs"]["seed"], 7)
        self.assertTrue(g["pos"]["inputs"]["text"].startswith("Pixel art style. crimson knight"))
        self.assertIn("#ff00ff", g["pos"]["inputs"]["text"])
        self.assertEqual(g["lora"]["inputs"]["lora_name"], "pixel_art_style_z_image_turbo.safetensors")
        self.assertEqual(g["patch"]["inputs"]["name"], "Z-Image-Turbo-Fun-Controlnet-Union.safetensors")
        joined = " ".join(res["warnings"])
        self.assertIn("--midnight-sky", joined)
        self.assertIn("--res", joined)
        self.assertNotIn("--strength", joined)
        self.assertTrue(res["pass"], res)

    def test_style_res_and_unused_option_warnings(self) -> None:
        res = self._gen(preset="style", draft_path=None, size=(16, 16), res=256, strength=0.4, midnight_sky=True)
        g = self._graphs()[0]
        self.assertEqual((g["latent"]["inputs"]["width"], g["latent"]["inputs"]["height"]), (256, 256))
        self.assertNotIn("draft", g)
        self.assertEqual(res["size"], [16, 16])
        self.assertTrue(any("--strength" in w for w in res["warnings"]))
        self.assertFalse(any("--midnight-sky" in w for w in res["warnings"]))  # opaque backdrop uses it
        self.assertEqual(len(res["candidates"]), 2)

    def test_custom_workflow_path(self) -> None:
        custom = json.loads((REPO_ROOT / "mode8" / "workflows" / "style.json").read_text())
        custom["sample"]["inputs"]["steps"] = 3
        custom["sample"]["inputs"]["seed"] = 99  # no {{seed}} slot -> warning
        wf = self.tmp / "custom.json"
        wf.write_text(json.dumps(custom))
        res = self._gen(preset="style", draft_path=None, size=(16, 16), workflow_path=str(wf))
        g = self._graphs()[0]
        self.assertEqual(g["sample"]["inputs"]["steps"], 3)
        self.assertEqual(res["workflow"], str(wf))
        self.assertTrue(any("{{seed}}" in w for w in res["warnings"]))

    def test_unknown_slot_and_missing_draft_raise(self) -> None:
        with self.assertRaises(ValueError):
            gen.fill_workflow({"a": {"class_type": "X", "inputs": {"v": "{{nope}}"}}}, {"seed": 1})
        with self.assertRaises(ValueError):
            self._gen(draft_path=None, size=(16, 16))
        self.assertEqual(self.comfy.prompts, {})

    # -- per-candidate fault tolerance (regressions) --------------------------------
    def test_one_failed_candidate_does_not_abort_batch(self) -> None:
        self.comfy.fail_prompts = {"p1"}
        events: list[dict] = []
        res = self._gen(n=3, on_progress=events.append)
        self.assertEqual(sorted(c["index"] for c in res["candidates"]), [1, 3])
        self.assertEqual([f["index"] for f in res["failed_candidates"]], [2])
        self.assertIn("ComfyUI error on candidate 2", res["failed_candidates"][0]["failure"]["msg"])
        self.assertTrue(any("candidate 2" in w for w in res["warnings"]))
        self.assertIn(res["chosen_index"], (1, 3))
        self.assertTrue(any(e["event"] == "failed" and e["index"] == 2 for e in events))
        self.assertEqual(self.comfy.deleted, [])

    def test_all_candidates_failing_raises(self) -> None:
        self.comfy.fail_prompts = {"p0", "p1"}
        with self.assertRaisesRegex(RuntimeError, "all 2 candidate"):
            self._gen(n=2)

    def test_transient_history_errors_are_retried(self) -> None:
        self.comfy.history_errors = 2  # < HISTORY_RETRIES consecutive failures for p0
        res = self._gen(n=1)
        self.assertEqual(res["failed_candidates"], [])
        self.assertEqual(len(res["candidates"]), 1)

    def test_persistent_history_errors_fail_only_that_candidate(self) -> None:
        self.comfy.history_errors = gen.HISTORY_RETRIES  # all of p0's polls fail
        with self.assertRaisesRegex(RuntimeError, "unreachable"):
            self._gen(n=1)

    def test_timeout_deletes_pending_prompts_from_queue(self) -> None:
        self.comfy.pending_polls = 10**6  # never finishes
        with self.assertRaises(TimeoutError):
            self._gen(n=2, timeout_s=0.05)
        self.assertEqual(sorted(self.comfy.deleted), ["p0", "p1"])

    def test_should_cancel_stops_polling_and_dequeues(self) -> None:
        self.comfy.pending_polls = 10**6  # would otherwise poll until the timeout
        polls = {"n": 0}

        def should_cancel() -> bool:
            polls["n"] += 1
            return polls["n"] > 2

        with self.assertRaises(gen.GenerationCancelled):
            self._gen(n=2, should_cancel=should_cancel, timeout_s=60)
        self.assertEqual(sorted(self.comfy.deleted), ["p0", "p1"])

    def test_cancel_from_progress_callback_deletes_pending_prompts(self) -> None:
        self.comfy.pending_polls = 10**6

        class Stop(Exception):
            pass

        def on_progress(ev: dict) -> None:
            if ev["event"] == "submitted" and ev["index"] == 2:
                raise Stop()

        with self.assertRaises(Stop):
            self._gen(n=3, on_progress=on_progress)
        self.assertEqual(sorted(self.comfy.deleted), ["p0", "p1"])

    def test_default_auto_key_reports_and_keeps_magenta_for_crimson(self) -> None:
        res = self._gen(n=1)
        self.assertEqual(res["key_color"], "#ff00ff")
        self.assertEqual(res["key_name"], "magenta")
        self.assertGreater(res["key_margin"], 0.14)
        self.assertTrue(res["despill"])
        self.assertEqual(res["key_fringe_pixels"], 0)
        raw = next(iter(self.comfy.uploads.values()))
        self.assertEqual(Image.open(io.BytesIO(raw)).convert("RGB").getpixel((0, 0)), (255, 0, 255))
        self.assertIn("bright magenta #ff00ff", json.dumps(self._graphs()[0]))

    def test_outline_colliding_key_rejected_and_close_key_warns(self) -> None:
        with self.assertRaisesRegex(ValueError, "#000000 outline"):
            self._gen(n=1, key_color="#103020")
        with self.assertRaisesRegex(ValueError, "key_tol"):
            self._gen(n=1, key_color="#404040", key_tol=64)
        self.assertEqual(self.comfy.prompts, {})
        res = self._gen(n=1, key_color="#404040", key_tol=40)  # just outside the tolerance: allowed
        self.assertEqual(res["key_color"], "#404040")
        self.assertTrue(any("OKLab margin" in w for w in res["warnings"]), res["warnings"])
        self.assertEqual(self._gen(n=1)["warnings"], [])  # safe auto key: no key warnings

    def test_explicit_key_paints_canvas_and_prompt(self) -> None:
        res = self._gen(n=1, key_color="yellow")
        self.assertEqual((res["key_name"], res["key_color"]), ("yellow", "#ffff00"))
        raw = next(iter(self.comfy.uploads.values()))
        self.assertEqual(Image.open(io.BytesIO(raw)).convert("RGB").getpixel((0, 0)), (255, 255, 0))
        graph = json.dumps(self._graphs()[0])
        self.assertIn("#ffff00", graph)
        self.assertNotIn("magenta", graph)
        self.assertTrue(res["pass"], res["lint_errors"])


def _gradient_png(w: int, h: int, bright: bool = False) -> bytes:
    """A smooth, deliberately non-periodic RGB render (hard seams at both wrap boundaries)."""
    y, x = np.mgrid[0:h, 0:w]
    base = 120 if bright else 0
    arr = np.dstack([base + x * (255 - base) // max(1, w - 1), base + y * (255 - base) // max(1, h - 1),
                     np.full_like(x, 90 if not bright else 220)]).astype(np.uint8)
    buf = io.BytesIO()
    Image.fromarray(arr, "RGB").save(buf, "PNG")
    return buf.getvalue()


def _latent_render(fn):
    """Wrap a (w, h) -> PNG renderer into a MockComfy.render replacement for text-to-image graphs."""
    def render(graph: dict) -> bytes:
        latent = next(n for n in graph.values() if n["class_type"].startswith("Empty"))
        return fn(latent["inputs"]["width"], latent["inputs"]["height"])
    return render


class TestRenderSizeAndProfiles(unittest.TestCase):
    def test_aspect_render_size_matches_target_aspect(self) -> None:
        cases = {(320, 180): 16 / 9, (320, 240): 4 / 3, (256, 128): 2.0, (480, 270): 16 / 9}
        for (tw, th), aspect in cases.items():
            rw, rh = gen._aspect_render_size(tw, th)
            self.assertEqual((rw % 16, rh % 16), (0, 0), (tw, th))
            self.assertLess(abs(rw / rh - aspect) / aspect, 0.01, (tw, th, rw, rh))
            self.assertLess(abs(rw * rh - 1024 * 1024) / (1024 * 1024), 0.06, (tw, th, rw, rh))
            self.assertTrue(512 <= rw <= 1536 and 512 <= rh <= 1536, (rw, rh))
        self.assertEqual(gen._aspect_render_size(320, 180), (1360, 768))
        self.assertEqual(gen._aspect_render_size(64, 64), (1024, 1024))
        self.assertEqual(gen._aspect_render_size(16, 16, 256), (256, 256))
        self.assertEqual(gen._aspect_render_size(180, 320)[::-1], gen._aspect_render_size(320, 180))
        rw, rh = gen._aspect_render_size(1, 8)  # extreme aspect stays clamped
        self.assertTrue(512 <= rw <= 1536 and 512 <= rh <= 1536)
        with self.assertRaises(ValueError):
            gen._aspect_render_size(0, 10)

    def test_style_workflow_uses_width_height_slots(self) -> None:
        wf = json.loads((REPO_ROOT / "mode8" / "workflows" / "style.json").read_text())
        self.assertEqual(wf["latent"]["inputs"]["width"], "{{width}}")
        self.assertEqual(wf["latent"]["inputs"]["height"], "{{height}}")

    def test_art_type_catalog_shape(self) -> None:
        cat = gen.art_type_catalog()
        self.assertEqual([c["id"] for c in cat], list(gen.ART_TYPE_ORDER))
        self.assertEqual(set(gen.ART_TYPE_ORDER), set(gen.ART_TYPES))
        self.assertEqual(json.loads(json.dumps(cat)), cat)
        by = {c["id"]: c for c in cat}
        self.assertEqual(by["sprite"], {"id": "sprite", "label": "Sprite", "preset": "kleinedit",
                                        "default_size": [32, 36], "transparent": True, "outline_black": True,
                                        "metric": "redmean", "dither": "none", "tile_x": False, "tile_y": False})
        self.assertEqual(by["scene"]["default_size"], [320, 180])
        self.assertEqual((by["portrait"]["dither"], by["portrait"]["transparent"]), ("bayer4", False))
        self.assertEqual((by["tile"]["tile_x"], by["tile"]["tile_y"]), (True, True))
        self.assertEqual((by["icon"]["default_size"], by["icon"]["outline_black"]), ([24, 24], True))
        self.assertEqual(by["topdown"]["preset"], "kleinedit")
        self.assertEqual(by["isometric"]["metric"], "oklab")
        for c in cat:
            self.assertIn(c["metric"], ("redmean", "oklab"))
            self.assertIn(c["dither"], ("none", "bayer2", "bayer4", "checker"))
            self.assertIn(c["preset"], gen.PRESETS)

    def test_prepare_prompt_hints_and_seamless_cue(self) -> None:
        self.assertEqual(gen._prepare_prompt("castle at dusk", "style"), "castle at dusk")
        self.assertEqual(gen._prepare_prompt("knight", "kleinedit", "sprite")[:6], "knight")
        p = gen._prepare_prompt("old wizard", "style", "portrait")
        self.assertTrue(p.startswith(gen.ART_TYPES["portrait"]["prompt_hint"]))
        self.assertIn("old wizard", p)
        # Already-present hint is not duplicated.
        self.assertEqual(gen._prepare_prompt(p, "style", "portrait"), p)
        td = gen._prepare_prompt("ranger", "kleinedit", "topdown")
        self.assertTrue(td.startswith("3/4 top-down"))
        self.assertIn("#ff00ff", td)
        tile = gen._prepare_prompt("mossy cobblestone", "style", "tile", True, True)
        self.assertEqual(tile.lower().count("seamless"), 1)
        cue = gen._prepare_prompt("brick wall", "style", None, True, False)
        self.assertIn(gen.SEAMLESS_CUE, cue)
        with self.assertRaises(ValueError):
            gen._prepare_prompt("x", "style", "nope")

    def test_prepare_prompt_bg_cue_needs_explicit_background_or_hex(self) -> None:
        # A bare key color word in the subject ("green cape") must not drop the flat-background cue.
        g = gen._prepare_prompt("ranger in a green cape", "kleinedit", key_rgb=(0, 255, 0), key_name="green")
        self.assertIn("Keep the exact solid flat bright green #00ff00 background", g)
        m = gen._prepare_prompt("magenta wizard", "kleinedit")
        self.assertIn("bright magenta #ff00ff background", m)
        for kept in ("knight on a flat magenta background", "knight on #FF00FF", "knight, bg ff00ff"):
            self.assertEqual(gen._prepare_prompt(kept, "kleinedit"), kept)
        gb = "ranger on a green background"
        self.assertEqual(gen._prepare_prompt(gb, "kleinedit", key_rgb=(0, 255, 0), key_name="green"), gb)
        # Custom keys only match on the hex.
        c = gen._prepare_prompt("custom background knight", "kleinedit", key_rgb=(18, 52, 86), key_name="custom")
        self.assertIn("chroma-key #123456", c)

    def test_make_seamless_wraps_both_axes(self) -> None:
        raw = Image.open(io.BytesIO(_gradient_png(512, 384)))
        self.assertIs(gen._make_seamless(raw, False, False), raw)
        a0 = np.asarray(raw, dtype=float)
        self.assertGreater(np.abs(a0[:, 0] - a0[:, -1]).mean(), 50)
        fixed = np.asarray(gen._make_seamless(raw, True, True), dtype=float)
        self.assertEqual(fixed.shape, a0.shape)
        interior = np.abs(np.diff(fixed, axis=1)).mean() + np.abs(np.diff(fixed, axis=0)).mean()
        self.assertLess(np.abs(fixed[:, 0] - fixed[:, -1]).mean(), 3 * interior + 1)
        self.assertLess(np.abs(fixed[0] - fixed[-1]).mean(), 3 * interior + 1)
        # Content away from the wrap band is untouched (composition preserved).
        self.assertTrue(np.array_equal(fixed[192, 256], a0[192, 256]))
        only_x = np.asarray(gen._make_seamless(raw, True, False), dtype=float)
        self.assertLess(np.abs(only_x[:, 0] - only_x[:, -1]).mean(), 3)
        self.assertGreater(np.abs(only_x[0] - only_x[-1]).mean(), 50)
        again = np.asarray(gen._make_seamless(raw, True, True), dtype=float)
        self.assertTrue(np.array_equal(fixed, again))  # deterministic

    def test_neutral_score_does_not_favor_dark_scenes(self) -> None:
        def img(lo: int, hi: int) -> Image.Image:
            arr = np.full((32, 32, 4), 255, dtype=np.uint8)
            arr[..., :3] = lo
            arr[::2, :, :3] = hi
            return Image.fromarray(arr, "RGBA")

        dark, bright = img(10, 90), img(160, 240)
        s_dark = gen._neutral_score(dark, True, 2, 8)
        s_bright = gen._neutral_score(bright, True, 2, 8)
        self.assertAlmostEqual(s_dark, s_bright, places=6)
        flat = gen._neutral_score(img(200, 200), True, 1, 8)
        self.assertLess(flat, s_bright)
        self.assertGreater(gen._neutral_score(bright, True, 8, 8), s_bright)  # richer palette helps
        self.assertLess(gen._neutral_score(bright, False, 2, 8), s_bright - 4.9)  # lint failure dominates


class TestGenerateArtTypes(TestGenerate):
    """Asset-type profiles, auto palettes, aspect-matched rendering and seamless tiling (mock ComfyUI)."""

    def _style(self, **kw) -> dict:
        kw.setdefault("draft_path", None)
        kw.setdefault("n", 1)
        return self._gen(**kw)

    def test_scene_renders_aspect_matched_latent(self) -> None:
        res = self._style(art_type="scene")
        g = self._graphs()[0]
        self.assertEqual((g["latent"]["inputs"]["width"], g["latent"]["inputs"]["height"]), (1360, 768))
        self.assertEqual(res["render_size"], [1360, 768])
        self.assertEqual(res["size"], [320, 180])
        self.assertEqual((res["preset"], res["art_type"], res["metric"], res["dither"]),
                         ("style", "scene", "oklab", "bayer4"))
        self.assertFalse(res["transparent"])
        self.assertFalse(res["outline_black"])
        self.assertTrue(g["pos"]["inputs"]["text"].startswith("Pixel art style. detailed 16-bit pixel art scene"))
        with Image.open(res["out"]) as im:
            self.assertEqual(im.size, (320, 180))
            self.assertTrue((np.asarray(im.convert("RGBA"))[..., 3] == 255).all())

    def test_other_aspects_reach_workflow(self) -> None:
        for size in ((320, 240), (256, 128), (64, 64)):
            self._style(preset="style", size=size)
        got = [(g["latent"]["inputs"]["width"], g["latent"]["inputs"]["height"]) for g in self._graphs()]
        self.assertEqual(got, [gen._aspect_render_size(*s) for s in ((320, 240), (256, 128), (64, 64))])
        self.assertEqual(got[2], (1024, 1024))
        self.assertAlmostEqual(got[0][0] / got[0][1], 4 / 3, delta=0.02)
        self.assertEqual(got[1][0], 2 * got[1][1])

    def test_custom_workflow_res_slot_still_supported(self) -> None:
        custom = json.loads((REPO_ROOT / "mode8" / "workflows" / "style.json").read_text())
        custom["latent"]["inputs"]["width"] = "{{res}}"
        custom["latent"]["inputs"]["height"] = "{{res}}"
        wf = self.tmp / "legacy.json"
        wf.write_text(json.dumps(custom))
        self._style(preset="style", size=(320, 180), res=768, workflow_path=str(wf))
        g = self._graphs()[0]
        self.assertEqual((g["latent"]["inputs"]["width"], g["latent"]["inputs"]["height"]), (768, 768))

    def test_profiles_apply_defaults(self) -> None:
        expect = {
            "portrait": ((64, 64), "oklab", "bayer4", False, False, "none"),
            "isometric": ((64, 64), "oklab", "none", True, True, "corners"),
            "icon": ((24, 24), "oklab", "none", True, True, "corners"),
            "tile": ((64, 64), "oklab", "none", False, False, "none"),
        }
        for art, (size, metric, dither, transparent, outline, bg) in expect.items():
            res = self._style(art_type=art)
            self.assertEqual(res["size"], list(size), art)
            self.assertEqual((res["metric"], res["dither"], res["transparent"], res["outline_black"], res["bg"]),
                             (metric, dither, transparent, outline, bg), art)
            self.assertEqual(res["preset"], "style", art)
            self.assertEqual((res["tile_x"], res["tile_y"]), (art == "tile", art == "tile"), art)
            self.assertEqual("seam_diff" in res["candidates"][0], art == "tile", art)
        texts = [g["pos"]["inputs"]["text"] for g in self._graphs()]
        for art, text in zip(expect, texts):
            self.assertIn(gen.ART_TYPES[art]["prompt_hint"], text)
        sprite = self._gen(art_type="sprite", n=1)
        self.assertEqual((sprite["preset"], sprite["metric"], sprite["outline_black"]), ("kleinedit", "redmean", True))
        self.assertTrue(sprite["transparent"])
        self.assertTrue(sprite["pass"], sprite)
        self.assertTrue(self._graphs()[-1]["pos0"]["inputs"]["text"].startswith("crimson knight"))
        topdown = self._gen(art_type="topdown", n=1)
        self.assertEqual((topdown["preset"], topdown["metric"]), ("kleinedit", "oklab"))
        self.assertEqual(topdown["size"], [32, 36])  # the draft size wins over the profile default
        self.assertTrue(self._graphs()[-1]["pos0"]["inputs"]["text"].startswith("3/4 top-down"))

    def test_explicit_options_override_profile(self) -> None:
        res = self._style(art_type="portrait", metric="redmean", dither="none", size=(48, 40), outline_black=True,
                          bg="corners", tile_x=True)
        self.assertEqual((res["metric"], res["dither"], res["size"]), ("redmean", "none", [48, 40]))
        self.assertTrue(res["transparent"])
        self.assertTrue(res["outline_black"])
        self.assertEqual((res["tile_x"], res["tile_y"]), (True, False))
        self.assertTrue(any("transparent" in w for w in res["warnings"]))
        iso = self._style(art_type="isometric", bg="opaque", outline_black=False)
        self.assertFalse(iso["transparent"])
        self.assertFalse(iso["outline_black"])
        with Image.open(iso["out"]) as im:
            self.assertTrue((np.asarray(im.convert("RGBA"))[..., 3] == 255).all())
        tile = self._style(art_type="tile", tile_x=False, tile_y=False)
        self.assertNotIn("seam_diff", tile["candidates"][0])
        self.assertIsNone(tile["seam_diff"])
        # An explicit preset overrides the profile preset too.
        z = self._gen(art_type="portrait", preset="zctrl", n=1)
        self.assertEqual(z["preset"], "zctrl")

    def test_legacy_defaults_unchanged_without_art_type(self) -> None:
        res = self._style(preset="style", size=(16, 16))
        self.assertEqual((res["art_type"], res["metric"], res["dither"], res["bg"]), (None, "redmean", "none", "none"))
        self.assertEqual((res["tile_x"], res["tile_y"], res["outline_black"]), (False, False, False))
        self.assertEqual(res["palette"], CRIMSON)
        k = self._gen(n=1)
        self.assertEqual((k["preset"], k["outline_black"]), ("kleinedit", False))

    def test_auto_palette_oklab_bayer4(self) -> None:
        self.comfy.render = _latent_render(_gradient_png)
        res = self._style(palette_path=None, colors=16, preset="style", size=(64, 64), metric="oklab",
                          dither="bayer4", n=2)
        self.assertIsNone(res["palette"])
        self.assertEqual((res["colors"], res["metric"], res["dither"]), (16, "oklab", "bayer4"))
        self.assertTrue(res["pass"], res)
        with Image.open(res["out"]) as im:
            rgb = np.asarray(im.convert("RGB")).reshape(-1, 3)
        n_cols = len(np.unique(rgb, axis=0))
        self.assertLessEqual(n_cols, 16)
        self.assertGreater(n_cols, 4)
        self.assertEqual(res["colors_used"], n_cols)
        # Palette wins when both are given (with a warning).
        both = self._style(colors=4, preset="style", size=(16, 16))
        self.assertEqual(both["palette"], CRIMSON)
        self.assertIsNone(both["colors"])
        self.assertTrue(any("--colors" in w for w in both["warnings"]))
        # Auto palette with chroma-keyed kleinedit + art_type defaults (draft echo render).
        del self.comfy.render
        keyed = self._gen(palette_path=None, colors=6, art_type="sprite", n=1)
        self.assertTrue(keyed["pass"], keyed)
        self.assertLessEqual(keyed["colors_used"], 7)  # 6 auto colors + black outline

    def test_validation_errors(self) -> None:
        bad = [dict(palette_path=None), dict(palette_path=None, colors=0), dict(art_type="nope"),
               dict(metric="cie76"), dict(dither="floyd"), dict(bg="sky")]
        for kw in bad:
            with self.assertRaises(ValueError, msg=kw):
                self._style(preset="style", size=(16, 16), **kw)
        self.assertEqual(self.comfy.prompts, {})

    def test_tile_profile_produces_seamless_palette_locked_texture(self) -> None:
        self.comfy.render = _latent_render(_gradient_png)
        res = self._style(art_type="tile", n=2)
        self.assertEqual((res["tile_x"], res["tile_y"]), (True, True))
        self.assertTrue(res["pass"], res)
        for c in res["candidates"]:
            self.assertIn("seam_diff", c)
        with Image.open(res["out"]) as im:
            out = im.convert("RGBA")
        self.assertEqual(out.size, (64, 64))
        self.assertAlmostEqual(res["seam_diff"], gen._seam_diff(out, True, True), places=2)
        pal = {tuple(int(v) for v in c) for c in load_palette(CRIMSON)}
        used = {tuple(int(v) for v in c) for c in np.asarray(out)[..., :3].reshape(-1, 3)}
        self.assertTrue(used <= pal, used - pal)
        plain = self._style(preset="style", size=(64, 64), metric="oklab", out_path=str(self.tmp / "plain.png"))
        with Image.open(plain["out"]) as im:
            plain_seam = gen._seam_diff(im, True, True)
        self.assertLess(res["seam_diff"], 12.0)
        self.assertGreater(plain_seam, 3 * res["seam_diff"] + 20)

    def test_bright_scene_scores_well(self) -> None:
        self.comfy.render = _latent_render(lambda w, h: _gradient_png(w, h, bright=True))
        bright = self._style(art_type="scene", colors=12, palette_path=None)
        self.comfy.render = _latent_render(_gradient_png)
        dark = self._style(art_type="scene", colors=12, palette_path=None, out_path=str(self.tmp / "d.png"))
        self.assertTrue(bright["pass"] and dark["pass"])
        self.assertGreater(bright["score"], 7.0)
        self.assertLess(abs(bright["score"] - dark["score"]), 1.0)

    def test_cli_gen_art_type_and_auto_palette(self) -> None:
        self.comfy.render = _latent_render(_gradient_png)
        out = self.tmp / "cli_tile.png"
        buf = io.StringIO()
        with mock.patch("sys.stdout", buf):
            code = cli.main(["gen", "stone floor", "--out", str(out), "--art-type", "tile", "--colors", "8",
                             "--n", "1", "--seed", "3", "--dither", "bayer2"])
        rep = json.loads(buf.getvalue())
        self.assertEqual(code, 0, rep)
        self.assertEqual((rep["art_type"], rep["colors"], rep["dither"], rep["metric"]), ("tile", 8, "bayer2", "oklab"))
        self.assertTrue(rep["tile_x"] and rep["tile_y"])
        self.assertTrue(out.exists())
        buf = io.StringIO()
        with mock.patch("sys.stdout", buf):
            code = cli.main(["gen", "x", "--out", str(self.tmp / "n.png"), "--preset", "style", "--size", "8x8"])
        self.assertEqual(code, 2)  # InputError
        self.assertIn("--colors", json.loads(buf.getvalue())["error"]["msg"])
        ns = cli._build_parser().parse_args(["gen", "p", "--out", "o.png", "--palette", "x"])
        self.assertEqual((ns.outline_black, ns.art_type, ns.tile_x, ns.bg, ns.preset), (None, None, None, None, None))
        ns = cli._build_parser().parse_args(["gen", "p", "--out", "o.png", "--colors", "4", "--no-outline-black",
                                             "--tile-x", "--bg", "opaque"])
        self.assertEqual((ns.outline_black, ns.tile_x, ns.tile_y, ns.bg), (False, True, None, "opaque"))
        self.assertTrue(cli._build_parser().parse_args(["gen", "p", "--out", "o", "--outline-black"]).outline_black)
        ns = cli._build_parser().parse_args(["gen", "p", "--out", "o", "--no-tile-x", "--no-tile-y"])
        self.assertEqual((ns.tile_x, ns.tile_y), (False, False))
        with mock.patch("sys.stderr", io.StringIO()), mock.patch("sys.stdout", io.StringIO()), \
                self.assertRaises(SystemExit):
            cli._build_parser().parse_args(["gen", "p", "--out", "o", "--tile-x", "--no-tile-x"])
        with mock.patch("sys.stderr", io.StringIO()), mock.patch("sys.stdout", io.StringIO()), \
                self.assertRaises(SystemExit):
            cli._build_parser().parse_args(["gen", "p", "--out", "o", "--outline-black", "--no-outline-black"])
        with mock.patch("sys.stderr", io.StringIO()), mock.patch("sys.stdout", io.StringIO()), \
                self.assertRaises(SystemExit):
            cli._build_parser().parse_args(["gen", "p", "--out", "o", "--colors", "0"])

    def test_style_with_draft_skips_draft_upload_and_iou_and_crops_extreme_aspect(self) -> None:
        from mode8.inpaint import _default_rig

        self.assertEqual(_default_rig("adventurer_right"), "humanoid")
        self.assertEqual(_default_rig("topdown_hero"), "topdown")
        self.assertEqual(_default_rig("mech_left"), "mech")
        self.assertEqual(_default_rig("starfighter"), "vehicle")

        self.comfy.render = _latent_render(_gradient_png)
        res = self._style(art_type="portrait", draft_path=str(self.draft), size=(64, 48))
        self.assertTrue(res["pass"], res["lint_errors"])
        self.assertIsNone(res["draft_iou"])
        self.assertEqual(self.comfy.uploads, {})
        self.assertEqual(res["render_size"], list(gen._aspect_render_size(64, 48, 1024)))

        # Extreme 8:1 aspect ratio renders at clamped 3:1 and center-crops cleanly to 8:1.
        banner = self._style(art_type="scene", size=(256, 32), colors=8, palette_path=None,
                             out_path=str(self.tmp / "banner.png"))
        self.assertTrue(banner["pass"])
        self.assertEqual(banner["size"], [256, 32])
        self.assertEqual(banner["render_size"], [1536, 512])

        # Opaque kleinedit skips the flat-magenta background cue.
        txt = gen._prepare_prompt("stone wall", "kleinedit", transparent=False)
        self.assertNotIn("magenta", txt.lower())


class TestDoctor(_TmpCase):
    def setUp(self) -> None:
        super().setUp()
        self.comfy = MockComfy()
        self._env = mock.patch.dict(os.environ, {k: v for k, v in os.environ.items() if not k.startswith("MODE8_")}, clear=True)
        self._env.start()

    def tearDown(self) -> None:
        self._env.stop()
        self.comfy.close()
        super().tearDown()

    def test_manifest_shape(self) -> None:
        envs = {m["env_var"] for m in doctor.MODEL_MANIFEST}
        self.assertEqual(envs, set(gen.MODEL_DEFAULTS))
        for m in doctor.MODEL_MANIFEST:
            self.assertEqual(m["license"], "Apache-2.0")
            self.assertTrue(m["url"].startswith("https://huggingface.co/"))
            self.assertTrue(m["url"].endswith(m["filename"]))
            self.assertTrue(set(m["presets"]) <= set(gen.PRESETS))

    def test_reachable_and_ready(self) -> None:
        rep = doctor.run_doctor(self.comfy.url)
        self.assertTrue(rep["reachable"])
        self.assertEqual(rep["comfy_url"], self.comfy.url)
        self.assertEqual(rep["presets"], {"kleinedit": True, "zctrl": True, "style": True})
        self.assertEqual(rep["missing_models"], [])
        self.assertEqual(rep["missing_nodes"], {})
        json.dumps(rep)

    def test_missing_models_and_nodes(self) -> None:
        self.comfy.object_info = _all_object_info(drop={"pixel_art_style_z_image_turbo.safetensors"})
        del self.comfy.object_info["Canny"]
        rep = doctor.run_doctor(self.comfy.url)
        self.assertEqual(rep["presets"], {"kleinedit": True, "zctrl": False, "style": False})
        self.assertEqual([m["filename"] for m in rep["missing_models"]], ["pixel_art_style_z_image_turbo.safetensors"])
        self.assertEqual(rep["missing_models"][0]["presets"], ["zctrl", "style"])
        self.assertEqual(rep["missing_models"][0]["subfolder"], "loras")
        self.assertEqual(rep["missing_nodes"], {"zctrl": ["Canny"]})
        self.assertTrue(rep["hints"])

    def test_env_override_reported_missing(self) -> None:
        with mock.patch.dict(os.environ, {"MODE8_KLEIN_UNET": "custom_klein.safetensors"}):
            rep = doctor.run_doctor(self.comfy.url, preset="kleinedit")
        self.assertEqual(rep["presets"], {"kleinedit": False})
        self.assertEqual(rep["missing_models"][0]["filename"], "custom_klein.safetensors")

    def test_unreachable(self) -> None:
        rep = doctor.run_doctor(f"http://127.0.0.1:{_free_port()}")
        self.assertFalse(rep["reachable"])
        self.assertFalse(any(rep["presets"].values()))
        self.assertNotIn("error", rep)  # `error` is reserved for the failure envelope
        self.assertEqual(set(rep["failure"]), {"type", "msg"})
        self.assertIs(rep["pass"], False)
        self.assertTrue(rep["hints"])

    def test_setup_models_dry_run(self) -> None:
        comfy_dir = self.tmp / "ComfyUI"
        existing = comfy_dir / "models" / "vae" / "flux2-vae.safetensors"
        existing.parent.mkdir(parents=True)
        existing.write_bytes(b"x")
        empty = comfy_dir / "models" / "text_encoders" / "qwen_3_4b.safetensors"
        empty.parent.mkdir(parents=True)
        empty.write_bytes(b"")
        rep = doctor.setup_models(str(comfy_dir), preset="kleinedit", dry_run=True)
        status = {Path(f["path"]).name: f["status"] for f in rep["files"]}
        self.assertEqual(status, {
            "flux-2-klein-4b-fp8.safetensors": "would_download",
            "qwen_3_4b.safetensors": "would_download",
            "flux2-vae.safetensors": "exists",
        })
        self.assertFalse((comfy_dir / "models" / "diffusion_models").exists())
        all_rep = doctor.setup_models(str(comfy_dir), preset="all", dry_run=True)
        paths = [f["path"] for f in all_rep["files"]]
        self.assertEqual(len(paths), len(set(paths)))  # shared text encoder listed once
        self.assertEqual(len(paths), 7)

    def test_setup_models_downloads_atomically(self) -> None:
        comfy_dir = self.tmp / "ComfyUI"

        class FakeResp(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        with mock.patch.object(doctor.urllib.request, "urlopen", lambda req, timeout=0: FakeResp(b"weights")):
            rep = doctor.setup_models(str(comfy_dir), preset="style")
        self.assertTrue(rep["pass"])
        self.assertTrue(all(f["status"] == "downloaded" for f in rep["files"]))
        lora = comfy_dir / "models" / "loras" / "pixel_art_style_z_image_turbo.safetensors"
        self.assertEqual(lora.read_bytes(), b"weights")
        self.assertEqual(list(comfy_dir.rglob("*.part")), [])


class TestPixelizeImage(_TmpCase):
    def test_oklab_conversion_and_metric(self) -> None:
        lab = srgb_to_oklab(np.array([[255, 255, 255], [0, 0, 0]]))
        np.testing.assert_allclose(lab[0], [1.0, 0.0, 0.0], atol=1e-3)
        np.testing.assert_allclose(lab[1], [0.0, 0.0, 0.0], atol=1e-6)
        pal = load_palette(CRIMSON)
        rng = np.random.default_rng(1)
        arr = rng.integers(0, 256, (16, 16, 3), dtype=np.uint8)
        out, info = pixelize_image(Image.fromarray(arr, "RGB"), size=(16, 16), palette=pal, metric="oklab")
        self.assertEqual(info["metric"], "oklab")
        used = {tuple(int(v) for v in p) for p in np.asarray(out)[..., :3].reshape(-1, 3)}
        self.assertTrue(used <= {tuple(int(v) for v in c) for c in pal})
        # Same nearest color for exact palette members under both metrics.
        np.testing.assert_array_equal(nearest_palette(pal, pal, "oklab"), pal)
        with self.assertRaises(ValueError):
            pixelize_image(Image.fromarray(arr, "RGB"), size=(16, 16), palette=pal, metric="cie76")

    def test_bayer4_dither_only_on_opaque(self) -> None:
        pal = np.array([[0, 0, 0], [255, 255, 255]], dtype=np.uint8)
        arr = np.full((8, 8, 4), (128, 128, 128, 255), dtype=np.uint8)
        arr[:, :2, 3] = 0
        im = Image.fromarray(arr, "RGBA")
        flat, _ = pixelize_image(im, size=(8, 8), palette=pal)
        dith, info = pixelize_image(im, size=(8, 8), palette=pal, dither="bayer4")
        self.assertEqual(info["dither"], "bayer4")
        f, d = np.asarray(flat), np.asarray(dith)
        self.assertEqual(len(np.unique(f[:, 2:, :3].reshape(-1, 3), axis=0)), 1)
        self.assertEqual(len(np.unique(d[:, 2:, :3].reshape(-1, 3), axis=0)), 2)
        self.assertTrue((d[:, :2] == 0).all())  # transparent stays transparent & black-zeroed
        for mode in ("bayer2", "checker"):
            out, _ = pixelize_image(im, size=(8, 8), palette=pal, dither=mode)
            self.assertEqual(len(np.unique(np.asarray(out)[:, 2:, :3].reshape(-1, 3), axis=0)), 2)

    def test_corner_alpha_gradient_does_not_leak(self) -> None:
        w = 40
        row = np.linspace(230, 30, w).astype(np.uint8)  # ~5 levels per pixel: chained flood would eat it all
        rgb = np.repeat(np.repeat(row[None, :, None], 3, axis=2), 6, axis=0)
        alpha = np.full(rgb.shape[:2], 255, dtype=np.uint8)
        out_a = corner_alpha(rgb, alpha, tol=18)
        self.assertTrue((out_a[:, :2] == 0).all())
        self.assertTrue((out_a[:, -2:] == 0).all())
        self.assertTrue((out_a[:, 8:32] == 255).all(), out_a[0])

    def test_pixelize_file_wrapper_compat(self) -> None:
        src = self.tmp / "src.png"
        arr = np.zeros((32, 32, 4), dtype=np.uint8)
        arr[..., :3] = (255, 0, 255)
        arr[..., 3] = 255
        arr[8:24, 8:24, :3] = (224, 48, 40)
        Image.fromarray(arr, "RGBA").save(src)
        info = pixelize(str(src), str(self.tmp / "o.png"), size=(16, 16), palette=load_palette(CRIMSON),
                        key_color=(255, 0, 255), key_tol=55, preview=2, dither="none", metric="oklab")
        self.assertEqual(info["out"], str(self.tmp / "o.png"))
        self.assertEqual(info["size"], [16, 16])
        self.assertTrue(Path(info["preview"]).exists())
        o = np.asarray(Image.open(info["out"]))
        self.assertEqual(int(o[0, 0, 3]), 0)
        self.assertEqual(int(o[8, 8, 3]), 255)

    def test_rejects_nonpositive_size_and_colors(self) -> None:
        im = Image.new("RGB", (16, 16), (200, 30, 30))
        for bad in ((0, 8), (8, 0), (-1, 8)):
            with self.assertRaises(ValueError, msg=bad):
                pixelize_image(im, size=bad)
        for bad in (0, -3):
            with self.assertRaises(ValueError, msg=bad):
                pixelize_image(im, size=(8, 8), colors=bad)
        out, _ = pixelize_image(im, size=(8, 8), colors=1)
        self.assertEqual(out.size, (8, 8))
        with self.assertRaises(ValueError):
            kmeans_centroids(np.zeros((4, 4, 3), dtype=np.uint8), 0)

    def test_cli_rejects_nonpositive_size_and_colors(self) -> None:
        src = self.tmp / "src.png"
        Image.new("RGB", (16, 16), (200, 30, 30)).save(src)
        for args in (["--size", "0x8"], ["--size", "8x-2"], ["--size", "axb"], ["--colors", "0"], ["--colors", "-1"]):
            out = io.StringIO()
            with self.subTest(args=args), mock.patch("sys.stderr", io.StringIO()), mock.patch("sys.stdout", out):
                with self.assertRaises(SystemExit) as cm:
                    cli.main(["pixelize", str(src), "--out", str(self.tmp / "o.png"), *args])
                self.assertEqual(cm.exception.code, 2)
                self.assertEqual(json.loads(out.getvalue())["error"]["type"], "UsageError")
        with self.assertRaises(argparse.ArgumentTypeError):
            cli._parse_size("0x0")
        self.assertEqual(cli._parse_size("4X6"), (4, 6))

    def test_resolve_palette(self) -> None:
        self.assertEqual(Path(resolve_palette("nes_crimson_hero")).resolve(), Path(CRIMSON).resolve())
        self.assertEqual(Path(resolve_palette("nes_crimson_hero.gpl")).resolve(), Path(CRIMSON).resolve())
        self.assertEqual(resolve_palette(CRIMSON), CRIMSON)
        with self.assertRaises(InputError):
            resolve_palette("does_not_exist_palette")


class TestLintImage(_TmpCase):
    def test_outline_vectorized_matches_reference(self) -> None:
        rng = np.random.default_rng(3)
        for _ in range(5):
            arr = np.zeros((20, 20, 4), dtype=np.uint8)
            arr[rng.random((20, 20)) > 0.6] = (224, 48, 40, 255)
            arr[5:15, 5:15] = (224, 48, 40, 255)
            base = clean_stray_islands(Image.fromarray(arr, "RGBA"))
            ref = np.array(base)
            b = np.array(base)
            for y in range(20):
                for x in range(20):
                    if b[y, x, 3] < 128 and any(
                        0 <= y + dy < 20 and 0 <= x + dx < 20 and b[y + dy, x + dx, 3] >= 128
                        for dy, dx in ((1, 0), (-1, 0), (0, 1), (0, -1))
                    ):
                        ref[y, x] = (0, 0, 0, 255)
            np.testing.assert_array_equal(np.array(add_outer_outline(Image.fromarray(arr, "RGBA"))), ref)

    def test_structured_pixels(self) -> None:
        arr = np.zeros((12, 12, 4), dtype=np.uint8)
        arr[3:9, 3:9] = (224, 48, 40, 255)
        arr[4, 7] = (224, 48, 40, 100)
        arr[3, 5] = (224, 48, 40, 128)
        arr[6, 6] = (1, 2, 3, 255)
        arr[0, 0] = arr[0, 11] = arr[11, 0] = (224, 48, 40, 255)
        res = lint_image(Image.fromarray(arr, "RGBA"), palette=CRIMSON)
        self.assertEqual(res["file"], "<memory>")
        by = {e["rule"]: e for e in res["errors"]}
        self.assertEqual(by["alpha"]["pixels"], [[5, 3], [7, 4]])
        self.assertEqual(by["alpha"]["pixel_count"], 2)
        self.assertEqual(by["palette"]["pixels"], [[6, 6]])
        self.assertEqual(by["stray"]["pixels"], [[0, 0], [11, 0], [0, 11]])
        self.assertIn("msg", by["stray"])

    def test_pixels_capped(self) -> None:
        arr = np.full((60, 60, 4), (224, 48, 40, 77), dtype=np.uint8)
        arr[0, 0, 3] = 255
        res = lint_image(Image.fromarray(arr, "RGBA"))
        alpha = next(e for e in res["errors"] if e["rule"] == "alpha")
        self.assertEqual(alpha["pixel_count"], 3599)
        self.assertEqual(len(alpha["pixels"]), 2000)

    def test_interior_black(self) -> None:
        arr = np.zeros((12, 12, 4), dtype=np.uint8)
        arr[3:9, 3:9] = (224, 48, 40, 255)
        im = add_outer_outline(Image.fromarray(arr, "RGBA"))
        a = np.array(im)
        a[5, 6] = (0, 0, 0, 255)
        res_off = lint_image(Image.fromarray(a, "RGBA"))
        self.assertTrue(res_off["pass"], res_off)
        res = lint_image(Image.fromarray(a, "RGBA"), check_interior_black=True)
        self.assertFalse(res["pass"])
        err = next(e for e in res["errors"] if e["rule"] == "interior_black")
        self.assertEqual(err["pixels"], [[6, 5]])
        self.assertEqual(res["metrics"]["interior_black_pixels"], 1)
        # Outline-only sprite has no interior black.
        self.assertTrue(lint_image(im, check_interior_black=True)["pass"])

    def test_fix_sprite_image(self) -> None:
        arr = np.zeros((16, 16, 4), dtype=np.uint8)
        arr[4:12, 4:12] = (224, 48, 40, 255)
        arr[5, 5, 3] = 200
        arr[4, 11, 3] = 40  # corner pixel too transparent -> dropped
        arr[8, 8] = (10, 200, 10, 255)
        arr[0, 0] = (224, 48, 40, 255)
        fixed, rep = fix_sprite_image(Image.fromarray(arr, "RGBA"), palette=CRIMSON, outline_black=True)
        self.assertEqual(rep["alpha_binarized"], 2)
        self.assertEqual(rep["stray_removed"], 1)
        self.assertEqual(rep["palette_snapped"], 1)
        self.assertEqual(rep["outline_added"], 31)  # 8x8 ring (32) minus 2 corner-adjacent + 1 at dropped corner
        res = lint_image(fixed, palette=CRIMSON, check_interior_black=True)
        self.assertTrue(res["pass"], res)
        f = np.asarray(fixed)
        self.assertEqual(int(f[0, 0, 3]), 0)
        self.assertEqual(tuple(int(v) for v in f[4, 11]), (0, 0, 0, 255))


class TestVerify(_TmpCase):
    def test_verify_assets_and_run_verify(self) -> None:
        assets = self.tmp / "assets"
        assets.mkdir()
        make_draft("humanoid_right", str(assets / "good.png"), palette_path=CRIMSON)
        bad = np.array(Image.open(assets / "good.png").convert("RGBA"))
        ys, xs = np.nonzero(bad[..., 3])
        bad[ys[0], xs[0], 3] = 90
        Image.fromarray(bad, "RGBA").save(assets / "bad.png")
        rep = verify.verify_assets(assets, palette="nes_crimson_hero")
        self.assertEqual(rep["assets_checked"], 2)
        self.assertFalse(rep["assets_pass"])
        self.assertEqual([r["file"] for r in rep["failed_assets"]], ["bad.png"])
        self.assertEqual(rep["failed_assets"][0]["errors"][0]["rule"], "alpha")

        (assets / "bad.png").unlink()
        full = verify.run_verify(assets_dir=str(assets), palette=CRIMSON, check_interior_black=True)
        self.assertTrue(full["pass"], full)
        with self.assertRaises(ValueError):
            verify.run_verify()

    def test_godot_probe_missing_binary(self) -> None:
        rep = verify.verify_godot_probe(self.tmp, "res://probe.tscn", godot_bin=str(self.tmp / "no-godot"))
        self.assertFalse(rep["pass"])
        self.assertEqual(rep["failure"]["type"], "GodotNotFound")

    def test_godot_probe_parses_sync(self) -> None:
        fake = self.tmp / "fake_godot"
        fake.write_text("#!/bin/sh\necho 'SYNC_CHECK frame=1 dx=0.5'\necho 'SYNC_CHECK frame=2 dx=1.75'\n")
        fake.chmod(0o755)
        with mock.patch.dict(os.environ, {"DISPLAY": ":0"}):
            rep = verify.verify_godot_probe(self.tmp, "res://probe.tscn", godot_bin=str(fake))
        self.assertTrue(rep["pass"], rep)
        self.assertEqual(rep["sync_samples"], 2)
        self.assertEqual(rep["max_dx"], 1.75)


if __name__ == "__main__":
    unittest.main()
