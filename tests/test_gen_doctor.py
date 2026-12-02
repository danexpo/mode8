"""Offline tests for mode8.gen / doctor / verify plus in-memory pixelize & lint APIs.

A real local `http.server` instance stands in for ComfyUI so the full HTTP round-trip
(upload, queue, history polling, image download, object_info) is exercised without a GPU.
"""
from __future__ import annotations

import argparse
import functools
import io
import json
import os
import shutil
import signal
import socket
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import numpy as np
from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from timeouts import TestTimeout  # noqa: E402
from mode8.errors import InputError  # noqa: E402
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
PALETTES_DIR = REPO_ROOT / "mode8" / "palettes"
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
        # a short poll interval: close() (server.shutdown) waits up to one interval (default 0.5 s per test)
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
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


class _HardTimeLimit:
    """Per-test watchdog: mock ComfyUI / subprocess tests must fail, never hang the suite (POSIX; a no-op elsewhere).

    Like ``timeouts.TimeLimitMixin`` (SIGALRM raises :class:`TestTimeout` after ``time_limit`` seconds), but the
    alarm keeps firing every second for as long as the test method is still running: generate_asset's best-effort
    probes (``except Exception`` around GET /queue, /system_stats, /history?max_items=1) can swallow one
    TestTimeout and go on polling until ``timeout_s``; they cannot swallow them all. setUp / tearDown only get
    the first alarm (a repeated one there could fire inside unittest's own bookkeeping)."""

    time_limit: float = 60

    def run(self, result=None):  # type: ignore[override]
        if not (hasattr(signal, "SIGALRM") and threading.current_thread() is threading.main_thread()):
            return super().run(result)  # type: ignore[misc]
        name = self._testMethodName  # type: ignore[attr-defined]
        method = getattr(self, name)
        state = {"fired": False, "in_test": False}

        @functools.wraps(method)
        def guarded(*args, **kwargs):
            state["in_test"] = True
            try:
                return method(*args, **kwargs)
            finally:
                state["in_test"] = False

        def on_alarm(signum, frame) -> None:  # noqa: ARG001
            if state["in_test"] or not state["fired"]:
                state["fired"] = True
                raise TestTimeout(f"{self.id()} ran longer than {self.time_limit:g} s "  # type: ignore[attr-defined]
                                  "(the mock ComfyUI or a subprocess never answered?)")

        setattr(self, name, guarded)
        previous = signal.signal(signal.SIGALRM, on_alarm)
        signal.setitimer(signal.ITIMER_REAL, float(self.time_limit), 1.0)
        try:
            return super().run(result)  # type: ignore[misc]
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, previous)
            delattr(self, name)


class _TmpCase(_HardTimeLimit, unittest.TestCase):
    time_limit = 60  # every generate_asset call below also bounds each render (timeout_s, see _GenCase._gen)

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()


class _GenCase(_TmpCase):
    """generate_asset against the mock ComfyUI. Draft-guided runs render two passes per candidate by default
    (T1-1, BC19: the repaint, then the grid-locked clean-up), so they queue two prompts per candidate."""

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
        # timeout_s / backend_wait_s bound every wait on the mock (per render), so no call can block for long
        args = dict(prompt="crimson knight", out_path=str(self.tmp / "out.png"), palette_path=CRIMSON,
                    draft_path=str(self.draft), n=2, seed=7, poll_interval=0.01, timeout_s=10, backend_wait_s=2)
        args.update(kw)
        return gen.generate_asset(**args)

    def _graphs(self) -> list[dict]:
        return [self.comfy.prompts[f"p{i}"] for i in range(len(self.comfy.prompts))]


class TestGenerate(_GenCase):
    def test_kleinedit_seed_candidates_keep_and_one_at_a_time_submission(self) -> None:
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

        self.assertEqual((res["passes"], res["passes_requested"]), (2, 2))  # T1-1: two passes with a draft

        cands = res["candidates"]
        self.assertEqual([c["index"] for c in cands], [1, 2, 3])
        self.assertEqual([c["seed"] for c in cands], [1234, 1235, 1236])
        for c in cands:
            self.assertEqual(set(c) >= {"index", "seed", "score", "pass", "colors_used", "draft_iou",
                                        "draft_iou_mirrored", "file"}, True)
            self.assertEqual(c["passes"], 2)
            self.assertTrue(Path(c["file"]).exists())
            self.assertTrue(Path(c["raw_file"]).exists())
            self.assertTrue(Path(c["raw2_file"]).exists())  # the second (clean-up) render is kept too
        self.assertEqual(sorted(os.listdir(keep)), ["cand_1.png", "cand_2.png", "cand_3.png",
                                                    "raw2_1.png", "raw2_2.png", "raw2_3.png",
                                                    "raw_1.png", "raw_2.png", "raw_3.png"])

        # BC9: one render at a time (T1-1: two per candidate) -- each prompt is queued only after the previous
        # one was collected.
        order = [(k, pid) for k, pid in self.comfy.events]
        self.assertEqual([pid for k, pid in order if k == "prompt"], [f"p{i}" for i in range(6)])
        for i in range(1, 6):
            queued = order.index(("prompt", f"p{i}"))
            self.assertTrue(all(pid != f"p{i}" for _, pid in order[:queued]))
            self.assertIn(("history", f"p{i - 1}"), order[:queued])
            self.assertFalse(any(k == "history" and pid == f"p{i - 1}" for k, pid in order[queued:]))

        graphs = self._graphs()
        # both passes of a candidate use its seed
        self.assertEqual([g["noise"]["inputs"]["noise_seed"] for g in graphs], [1234, 1234, 1235, 1235, 1236, 1236])
        # pass 2 repaints the reduced pass-1 sprite (a new upload) on the fixed clean-up canvas with the refine text
        for g1, g2 in zip(graphs[0::2], graphs[1::2]):
            self.assertEqual(g1["img0"]["inputs"]["image"], "upload_0.png")
            self.assertNotEqual(g2["img0"]["inputs"]["image"], "upload_0.png")
            self.assertEqual(g2["pos0"]["inputs"]["text"], gen.refine_prompt("crimson knight"))
            self.assertEqual((g2["latent"]["inputs"]["width"], g2["latent"]["inputs"]["height"]),
                             (gen.KLEIN_CANVAS, gen.KLEIN_CANVAS))
        g = graphs[0]
        self.assertEqual(g["unet"]["inputs"]["unet_name"], "flux-2-klein-4b-fp8.safetensors")
        self.assertEqual(g["clip"]["inputs"]["clip_name"], "qwen_3_4b.safetensors")
        self.assertEqual(g["vae"]["inputs"]["vae_name"], "flux2-vae.safetensors")
        # BC5: the draft-guided prompt is the blockout-repaint instruction around the subject
        self.assertTrue(g["pos0"]["inputs"]["text"].startswith(
            gen.REPAINT_TEMPLATE.format(style="pixel art game sprite", subject="crimson knight")))
        self.assertIn("#ff00ff", g["pos0"]["inputs"]["text"])
        self.assertIsInstance(g["latent"]["inputs"]["width"], int)
        # No --ref: optional reference nodes are bypassed and the guider is rewired to the draft chain.
        for nid in ("img1", "enc1", "rp1", "rn1"):
            self.assertNotIn(nid, g)
        self.assertEqual(g["guider"]["inputs"]["positive"], ["rp0", 0])
        self.assertEqual(g["guider"]["inputs"]["negative"], ["rn0", 0])
        self.assertNotIn("{{", json.dumps(g))

        names = [e["event"] for e in events]
        self.assertEqual(names.count("submitted"), 6)  # two renders per candidate
        self.assertEqual(names.count("rendered"), 6)
        self.assertEqual(names.count("scored"), 3)
        # submitted / rendered (pass 1, then pass 2) / scored alternate per candidate (BC9: a crash keeps the
        # finished ones); render events carry the pass number, `scored` carries the verdict under "pass"
        per = [(e["event"], e["index"], e["pass"] if e["event"] != "scored" else None)
               for e in events if e["event"] in ("submitted", "rendered", "scored")]
        self.assertEqual(per, [step for i in (1, 2, 3) for step in (
            ("submitted", i, 1), ("rendered", i, 1), ("submitted", i, 2), ("rendered", i, 2), ("scored", i, None))])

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
            self._gen(n=1, preset="style", draft_path=None, size=(16, 16))
        k1, k2, s = self._graphs()  # the draft-guided candidate renders twice (T1-1), the style one once
        for k in (k1, k2):
            self.assertEqual((k["unet"]["inputs"]["unet_name"], k["clip"]["inputs"]["clip_name"],
                              k["vae"]["inputs"]["vae_name"]),
                             ("k_unet.safetensors", "k_clip.safetensors", "k_vae.safetensors"))
        self.assertEqual((s["unet"]["inputs"]["unet_name"], s["clip"]["inputs"]["clip_name"], s["vae"]["inputs"]["vae_name"]),
                         ("z_unet.safetensors", "z_clip.safetensors", "z_vae.safetensors"))
        self.assertEqual(s["lora"]["inputs"]["lora_name"], "z_lora.safetensors")
        self.assertNotIn("z_cn.safetensors", json.dumps([k1, k2, s]))  # BC8: no preset loads the ControlNet

    def test_zctrl_removed_and_unused_option_warnings(self) -> None:
        # BC8: zctrl is gone (an unknown preset is an InputError before anything is queued) ...
        with self.assertRaisesRegex(InputError, "unknown preset 'zctrl'"):
            self._gen(preset="zctrl")
        self.assertEqual(self.comfy.prompts, {})
        # ... and kleinedit warns about the options it ignores, --strength included (no preset uses it now).
        res = self._gen(strength=0.5, midnight_sky=True, res=768)
        joined = " ".join(res["warnings"])
        self.assertIn("--strength 0.5 is ignored", joined)
        self.assertIn("--midnight-sky", joined)
        # T1-1: --res is no longer ignored by kleinedit: it is the first-pass canvas (the draft upload and the
        # pass-1 latent); the clean-up pass keeps its fixed canvas
        self.assertNotIn("--res", joined)
        graphs = self._graphs()
        self.assertEqual((graphs[0]["latent"]["inputs"]["width"], graphs[0]["latent"]["inputs"]["height"]), (768, 768))
        self.assertEqual(Image.open(io.BytesIO(self.comfy.uploads["upload_0.png"])).size, (768, 768))
        self.assertEqual((graphs[1]["latent"]["inputs"]["width"], graphs[1]["latent"]["inputs"]["height"]),
                         (gen.KLEIN_CANVAS, gen.KLEIN_CANVAS))
        self.assertEqual(self._graphs()[0]["noise"]["inputs"]["noise_seed"], 7)
        self.assertTrue(res["pass"], res)
        self.assertNotIn("--strength", " ".join(self._gen(n=1)["warnings"]))  # the default is not a request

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
        # BC9: a candidate ComfyUI fails is retried once (the server still answers); one that fails twice is
        # reported in failed_candidates while the other candidates complete. (T1-1: a candidate renders twice,
        # p0/p1 is candidate 1's repaint and clean-up; a candidate whose first render fails gets no second pass.)
        self.comfy.fail_prompts = {"p2", "p3"}  # candidate 2's first render and its retry
        events: list[dict] = []
        res = self._gen(n=3, on_progress=events.append)
        self.assertEqual(sorted(c["index"] for c in res["candidates"]), [1, 3])
        self.assertEqual(res["failed_candidates"], [{"index": 2, "failure": {
            "type": "CandidateFailed", "msg": "ComfyUI reported an error on candidate 2"}}])
        self.assertTrue(any("candidate 2" in w for w in res["warnings"]))
        self.assertIn(res["chosen_index"], (1, 3))
        self.assertEqual([e["index"] for e in events if e["event"] == "retry"], [2])
        self.assertTrue(any(e["event"] == "failed" and e["index"] == 2 for e in events))
        # 2 finished candidates x 2 passes + candidate 2's failed render and its 1 retry
        self.assertEqual(list(self.comfy.prompts), [f"p{i}" for i in range(6)])
        self.assertEqual(self.comfy.deleted, [])

        # A single failure is healed by the retry: every candidate completes, nothing is reported failed.
        self.comfy.fail_prompts = {"p6"}
        healed = self._gen(n=2, on_progress=events.append)
        self.assertEqual(sorted(c["index"] for c in healed["candidates"]), [1, 2])
        self.assertEqual(healed["failed_candidates"], [])

    def test_all_candidates_failing_raises(self) -> None:
        # BC9: every candidate failing (each after its one retry) is a BackendError with a next step.
        self.comfy.fail_prompts = {"p0", "p1", "p2", "p3"}
        with self.assertRaisesRegex(gen.BackendError, "ComfyUI failed every candidate") as cm:
            self._gen(n=2)
        self.assertIsInstance(cm.exception, RuntimeError)  # exit 3 (RUNTIME) through the CLI
        self.assertIn("mode8 doctor", cm.exception.hint)
        self.assertEqual(len(self.comfy.prompts), 4)

    def test_transient_history_errors_are_retried(self) -> None:
        self.comfy.history_errors = 2  # < HISTORY_RETRIES consecutive failures for p0
        res = self._gen(n=1)
        self.assertEqual(res["failed_candidates"], [])
        self.assertEqual(len(res["candidates"]), 1)

    def test_persistent_history_errors_fail_only_that_candidate(self) -> None:
        # BC9: a candidate whose /history stays unreachable while ComfyUI itself answers is retried once ...
        self.comfy.history_errors = gen.HISTORY_RETRIES  # all of p0's polls fail
        events: list[dict] = []
        healed = self._gen(n=1, on_progress=events.append)
        self.assertEqual([c["index"] for c in healed["candidates"]], [1])
        self.assertEqual([e["index"] for e in events if e["event"] == "retry"], [1])
        self.assertIn("unreachable", next(e["reason"] for e in events if e["event"] == "retry"))
        # ... a candidate that fails both times fails alone; the others still render
        self.comfy.history_errors = 2 * gen.HISTORY_RETRIES
        res = self._gen(n=2)
        self.assertEqual([c["index"] for c in res["candidates"]], [2])
        self.assertEqual([f["index"] for f in res["failed_candidates"]], [1])
        self.assertIn("unreachable", res["failed_candidates"][0]["failure"]["msg"])
        # ... and when it is the only one, the run is a BackendError naming the cause
        self.comfy.history_errors = 2 * gen.HISTORY_RETRIES
        with self.assertRaisesRegex(gen.BackendError, "unreachable"):
            self._gen(n=1)

    def test_timeout_deletes_pending_prompts_from_queue(self) -> None:
        # BC9: `timeout_s` is per candidate; a timed-out candidate is dropped from the queue and failed (a
        # timeout is never retried), then the next one is submitted. Every candidate timing out is a
        # BackendError (exit 3) whose message names each timeout.
        self.comfy.pending_polls = 10**6  # never finishes
        events: list[dict] = []
        with self.assertRaises(gen.BackendError) as cm:
            self._gen(n=2, timeout_s=0.05, on_progress=events.append)
        self.assertIn("candidate 1: timed out", str(cm.exception))
        self.assertIn("candidate 2: timed out", str(cm.exception))
        self.assertTrue(cm.exception.hint)
        self.assertEqual(self.comfy.deleted, ["p0", "p1"])  # each deleted when it timed out
        self.assertEqual(list(self.comfy.prompts), ["p0", "p1"])  # no retry of a timeout
        self.assertFalse(any(e["event"] == "retry" for e in events))
        self.assertEqual([e["index"] for e in events if e["event"] == "failed"], [1, 2])
        # one at a time: candidate 2 was submitted only after candidate 1 timed out
        kinds = [k for k, pid in self.comfy.events if (k, pid) in (("prompt", "p1"), ("history", "p0"))]
        self.assertEqual(kinds[-1], "prompt")
        self.assertEqual(kinds[0], "history")

    def test_should_cancel_stops_polling_and_dequeues(self) -> None:
        self.comfy.pending_polls = 10**6  # would otherwise poll until the timeout
        polls = {"n": 0}

        def should_cancel() -> bool:
            polls["n"] += 1
            return polls["n"] > 2

        with self.assertRaises(gen.GenerationCancelled):
            self._gen(n=2, should_cancel=should_cancel, timeout_s=10)  # 10 s: the cancel, not the timeout, ends it
        # BC9: only the candidate in flight was ever queued; cancel drops it and queues nothing else
        self.assertEqual(list(self.comfy.prompts), ["p0"])
        self.assertEqual(self.comfy.deleted, ["p0"])

    def test_cancel_from_progress_callback_deletes_pending_prompts(self) -> None:
        # BC9: renders are submitted one at a time (T1-1: two per draft-guided candidate, the repaint and the
        # clean-up pass). An exception escaping the progress callback (a UI cancel, Ctrl-C) stops the run at
        # once: nothing more is submitted and the render in flight is dropped from ComfyUI's queue, so the GPU
        # is not left rendering for nobody. Every wait is bounded (a small timeout_s here, the class watchdog),
        # so an ignored cancel fails this test instead of blocking it.
        class Stop(Exception):
            pass

        def stop_at(event: str, index: int, pass_no: int):
            def on_progress(ev: dict) -> None:
                if ev["event"] == event and ev.get("index") == index and ev.get("pass") == pass_no:
                    raise Stop()
            return on_progress

        # raised as candidate 2's first render is submitted: candidate 1 (p0 + its clean-up p1) had finished
        with self.assertRaises(Stop):
            self._gen(n=3, on_progress=stop_at("submitted", 2, 1), timeout_s=3)
        self.assertEqual(list(self.comfy.prompts), ["p0", "p1", "p2"])  # candidate 3 never queued
        self.assertEqual(self.comfy.deleted, ["p2"])  # the in-flight prompt, not the finished ones

        # raised as candidate 1's clean-up pass is submitted: that render is dropped, nothing else is queued
        self.comfy.deleted.clear()
        with self.assertRaises(Stop):
            self._gen(n=3, on_progress=stop_at("submitted", 1, 2), timeout_s=3)
        self.assertEqual(list(self.comfy.prompts)[3:], ["p3", "p4"])
        self.assertEqual(self.comfy.deleted, ["p4"])

        # raised while candidate 1 is still rendering (it never finishes): stops promptly, not at timeout_s
        self.comfy.pending_polls = 10**6
        self.comfy.deleted.clear()
        start = len(self.comfy.prompts)

        def stop_while_rendering(ev: dict) -> None:
            if ev["event"] == "progress" and ev.get("prompt_id"):
                raise Stop()

        t0 = time.monotonic()
        with self.assertRaises(Stop):
            self._gen(n=3, on_progress=stop_while_rendering, timeout_s=5)
        self.assertLess(time.monotonic() - t0, 5)
        self.assertEqual(list(self.comfy.prompts)[start:], [f"p{start}"])
        self.assertEqual(self.comfy.deleted, [f"p{start}"])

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


def _blob_png(w: int, h: int, colors=None, block: int = 7, seed: int = 5) -> bytes:
    """A pixel-art-like render: about a dozen large flat shapes drawn on a `block`-pixel grid (what the style
    preset paints, ~7 render pixels per art pixel), in `colors` (default: five nes_crimson_hero colors).
    Non-periodic, so its wrap seams are hard."""
    rng = np.random.default_rng(seed)
    gw, gh = w // block + 1, h // block + 1
    y, x = np.mgrid[0:gh, 0:gw].astype(float)
    field = np.zeros((gh, gw))
    for _ in range(5):
        fx, fy, ph = rng.uniform(0.05, 0.25), rng.uniform(0.05, 0.25), rng.uniform(0, 6.28)
        field += np.sin((x * fx + y * fy) * 6.28 / 3 + ph)
    if colors is None:
        colors = load_palette(CRIMSON)[[1, 3, 5, 7, 9]]
    cols = np.array(colors, dtype=np.uint8)
    q = np.digitize(field, np.quantile(field, np.linspace(0, 1, len(cols) + 1)[1:-1]))
    arr = np.repeat(np.repeat(cols[q], block, 0), block, 1)[:h, :w]
    buf = io.BytesIO()
    Image.fromarray(arr, "RGB").save(buf, "PNG")
    return buf.getvalue()


def _sky_scene_png(w: int, h: int, block: int = 7) -> bytes:
    """A pixel-art scene on a `block`-px grid: a smooth sky gradient (art-pixel steps, hundreds of colors) over
    `_blob_png`'s flat, hard-edged shapes. The shapes give the render a measurable grid (round 2's gate fails a
    render with none: detail_loss), the sky gives an auto palette many colors to cluster and dither."""
    arr = np.asarray(Image.open(io.BytesIO(_blob_png(w, h, block=block))).convert("RGB")).copy()
    gw, gh = w // block + 1, h // block + 1
    top = gh // 2
    y, x = np.mgrid[0:gh, 0:gw]
    sky = np.dstack([40 + x * 120 // max(1, gw - 1), 60 + y * 150 // max(1, top), np.full_like(x, 200)])
    sky = np.repeat(np.repeat(sky.astype(np.uint8), block, 0), block, 1)[:h, :w]
    arr[: top * block] = sky[: top * block]
    buf = io.BytesIO()
    Image.fromarray(arr, "RGB").save(buf, "PNG")
    return buf.getvalue()


def _bust_png(w: int, h: int, block: int = 7, key=(255, 0, 255)) -> bytes:
    """A keyed portrait render (what the style preset paints for bg="fill", T1-5): a hooded head-and-shoulders
    bust drawn on a `block`-px grid in nes_crimson_hero colors, lit from the top left (three values; the face
    two), outlined, standing on the bottom edge of a flat key backdrop."""
    cloth = [(68, 12, 24), (152, 24, 32), (224, 48, 40)]
    skin = [(168, 96, 60), (236, 180, 132)]
    gw, gh = w // block + 1, h // block + 1
    art = np.zeros((gh, gw, 3), np.uint8)
    art[:] = key
    y, x = np.mgrid[0:gh, 0:gw].astype(float)
    bw, bh = 0.62 * gw, 0.74 * min(gh, gw)  # the bust's box in art pixels (smaller than the target), centered
    cx, top = gw / 2, gh - bh

    def paint(mask, ramp, cy, rx, ry, cuts) -> None:
        band = np.digitize((x - cx) / rx + (y - cy) / ry, cuts)  # 0 = lit (top left)
        art[mask] = np.array(ramp[::-1], np.uint8)[np.minimum(band, len(ramp) - 1)][mask]

    sh_top = top + 0.55 * bh
    shoulders = ((x - cx) / (bw / 2)) ** 2 + ((y - gh) / (gh - sh_top)) ** 2 <= 1.0
    paint(shoulders, cloth, gh - (gh - sh_top) / 2, bw / 2, gh - sh_top, [-0.35, 0.45])
    hr, hcy = 0.26 * bw, top + 0.34 * bh
    head = ((x - cx) / hr) ** 2 + ((y - hcy) / (0.36 * bh)) ** 2 <= 1.0
    paint(head, cloth, hcy, hr, 0.36 * bh, [-0.35, 0.45])
    face = head & (abs(x - cx) <= 0.5 * hr) & (abs(y - hcy - 0.06 * bh) <= 0.14 * bh)
    paint(face, skin, hcy + 0.06 * bh, 0.5 * hr, 0.14 * bh, [0.3])
    subject = shoulders | head
    out = np.pad(~subject, 1, constant_values=True)
    edge = subject & (out[:-2, 1:-1] | out[2:, 1:-1] | out[1:-1, :-2] | out[1:-1, 2:])
    edge[-1] = False  # the frame's bottom edge cuts the bust: no outline there
    art[edge] = cloth[0]
    arr = np.repeat(np.repeat(art, block, 0), block, 1)[:h, :w]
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
        # BC3 sizes (what the models can fill), BC4 auto-palette sizes + oklab everywhere, BC1 no dither.
        self.assertEqual(by["sprite"], {"id": "sprite", "label": "Sprite", "preset": "kleinedit",
                                        "default_size": [64, 72], "transparent": True, "outline_black": True,
                                        "metric": "oklab", "dither": "none", "tile_x": False, "tile_y": False,
                                        "colors": 16})
        self.assertEqual({c["id"]: c["default_size"] for c in cat},
                         {"sprite": [64, 72], "portrait": [96, 96], "isometric": [96, 96], "topdown": [48, 48],
                          "scene": [240, 135], "icon": [32, 32], "pc98": [256, 160], "vn_bust": [128, 160]})
        self.assertEqual({c["id"]: c["colors"] for c in cat},
                         {"sprite": 16, "portrait": 32, "isometric": 24, "topdown": 16, "scene": 48, "icon": 16,
                          "pc98": 16, "vn_bust": 24})
        self.assertEqual((by["portrait"]["dither"], by["portrait"]["transparent"]), ("none", False))
        # BC20: the `tile` art type is gone (terrain is `mode8 tile`, procedural), so no profile tiles by default
        self.assertNotIn("tile", by)
        self.assertIn("mode8 tile", gen.REMOVED_ART_TYPES["tile"])
        self.assertEqual({(c["tile_x"], c["tile_y"]) for c in cat}, {(False, False)})
        self.assertTrue(by["icon"]["outline_black"])
        self.assertEqual(by["topdown"]["preset"], "kleinedit")
        for c in cat:
            self.assertEqual((c["metric"], c["dither"]), ("oklab", "bayer4" if c["id"] == "pc98" else "none"), c["id"])
            self.assertIn(c["preset"], gen.PRESETS)

    def test_prepare_prompt_hints_and_seamless_cue(self) -> None:
        # An opaque text-to-image render without an art type sends the subject as written (one sentence).
        self.assertEqual(gen._prepare_prompt("castle at dusk", "style", transparent=False), "castle at dusk.")
        # BC5: a draft-guided render wraps the subject in the blockout-repaint instruction ...
        k = gen._prepare_prompt("knight", "kleinedit", "sprite")
        self.assertTrue(k.startswith(gen.REPAINT_TEMPLATE.format(style="pixel art game sprite", subject="knight")))
        self.assertIn("#ff00ff", k)
        # ... unless --prompt-mode raw, or the prompt already says how to repaint.
        self.assertEqual(gen._prepare_prompt("knight", "kleinedit", "sprite", prompt_mode="raw"), "knight")
        self.assertTrue(gen._prepare_prompt("Redraw the knight in gold", "kleinedit").startswith(
            "Redraw the knight in gold. Keep the flat"))
        with self.assertRaises(ValueError):
            gen._prepare_prompt("knight", "kleinedit", prompt_mode="fancy")
        p = gen._prepare_prompt("old wizard", "style", "portrait", transparent=False)
        self.assertTrue(p.startswith(gen.ART_TYPES["portrait"]["prompt_hint"]))
        self.assertIn("no frame", p)  # BC5: style cues forbid frames
        self.assertIn("old wizard", p)
        # Already-present hint is not duplicated.
        self.assertEqual(gen._prepare_prompt(p, "style", "portrait", transparent=False), p)
        td = gen._prepare_prompt("ranger", "kleinedit", "topdown")
        self.assertIn("3/4 top-down RPG pixel art game sprite of ranger", td)
        self.assertIn("#ff00ff", td)
        # BC20: the tile art type (and its surface cue) is gone; asking for it names the procedural tools.
        with self.assertRaisesRegex(InputError, "mode8 tile"):
            gen._prepare_prompt("mossy cobblestone", "style", "tile", True, True, transparent=False)
        # Explicit tiling without an art type still adds the seamless cue once.
        cue = gen._prepare_prompt("brick wall", "style", None, True, False, transparent=False)
        self.assertIn(gen.SEAMLESS_CUE, cue)
        self.assertEqual(cue.lower().count("seamless"), 1)
        # A transparent style render names the background to key and forbids floor/shadow.
        icon = gen._prepare_prompt("red potion", "style", "icon")
        self.assertIn("no sticker backing", icon)
        self.assertTrue(icon.endswith("Isolated on a plain flat bright magenta #ff00ff background, no floor, "
                                      "no ground shadow, no scenery."))
        with self.assertRaises(ValueError):
            gen._prepare_prompt("x", "style", "nope")

    def test_prepare_prompt_bg_cue_needs_explicit_background_or_hex(self) -> None:
        # A bare key color word in the subject ("green cape") must not drop the flat-background cue.
        g = gen._prepare_prompt("ranger in a green cape", "kleinedit", key_rgb=(0, 255, 0), key_name="green")
        self.assertIn("Keep the flat bright green #00ff00 background empty", g)
        m = gen._prepare_prompt("magenta wizard", "kleinedit")
        self.assertIn("bright magenta #ff00ff background", m)
        # An explicit background cue in the prompt is kept as the only one (the repaint wrapper adds none).
        for kept in ("knight on a flat magenta background", "knight on #FF00FF", "knight, bg ff00ff"):
            self.assertEqual(gen._prepare_prompt(kept, "kleinedit"),
                             gen.REPAINT_TEMPLATE.format(style="pixel art game sprite", subject=kept))
        gb = "ranger on a green background"
        self.assertEqual(gen._prepare_prompt(gb, "kleinedit", key_rgb=(0, 255, 0), key_name="green"),
                         gen.REPAINT_TEMPLATE.format(style="pixel art game sprite", subject=gb))
        # Custom keys only match on the hex.
        c = gen._prepare_prompt("custom background knight", "kleinedit", key_rgb=(18, 52, 86), key_name="custom")
        self.assertIn("chroma-key #123456", c)

    def test_make_tileable_wraps_both_axes(self) -> None:
        # T1-11: tiles wrap AFTER pixelization by minimum-error cuts between the art and its half-shifted
        # copy: no crossfade, so no new (off-palette) color can appear.
        raw = Image.open(io.BytesIO(_gradient_png(64, 48))).convert("RGBA")
        arr = np.asarray(raw).copy()
        arr[..., :3] = (arr[..., :3] // 32) * 32  # posterized: a pixel-art-like image with hard wrap seams
        im = Image.fromarray(arr, "RGBA")
        before = gen._seam_diff(im, True, True)
        self.assertGreater(before, 50)
        fixed = gen.make_tileable(im, True, True)
        self.assertEqual(fixed.size, im.size)
        self.assertLess(gen._seam_diff(fixed, True, True), before / 4)
        colors = {tuple(c) for c in arr.reshape(-1, 4)}
        self.assertLessEqual({tuple(c) for c in np.asarray(fixed).reshape(-1, 4)}, colors)  # nothing new
        only_x = gen.make_tileable(im, True, False)
        self.assertLess(gen._seam_diff(only_x, True, False), before / 4)
        self.assertEqual(gen._seam_diff(only_x, False, True), gen._seam_diff(im, False, True))  # y untouched
        np.testing.assert_array_equal(np.asarray(gen.make_tileable(im, False, False)), arr)
        np.testing.assert_array_equal(np.asarray(gen.make_tileable(im, True, True)), np.asarray(fixed))

    def test_candidate_score_ranks_on_the_gate(self) -> None:
        # BC6: candidates rank on the measured gate (pass, fidelity, orphans, palette fit, subject fill); the
        # draft pose match only counts when there is a draft. The score reads lint metrics only, never the
        # image's brightness, so dark scenes are not favored.
        def lint(passed: bool, errors: int = 0, **metrics) -> dict:
            return {"pass": passed, "errors": [{"rule": f"r{i}"} for i in range(errors)], "metrics": metrics}

        score = gen.candidate_score
        self.assertGreater(score(lint(True, fidelity=0.6), False), score(lint(False, 1, fidelity=0.99), False))
        self.assertAlmostEqual(score(lint(False, 1, fidelity=0.7), False) - score(lint(False, 3, fidelity=0.7), False),
                               2.0)  # each failed rule costs a point
        self.assertGreater(score(lint(True, fidelity=0.8), False), score(lint(True, fidelity=0.7), False))
        self.assertGreater(score(lint(True, fidelity=0.7, orphan_ratio=0.0, orphan_limit=0.1), False),
                           score(lint(True, fidelity=0.7, orphan_ratio=0.05, orphan_limit=0.1), False))
        self.assertGreater(score(lint(True, fidelity=0.7, palette_fit=0.0), False),
                           score(lint(True, fidelity=0.7, palette_fit=0.05), False))
        with_pose = lint(True, fidelity=0.7, pose_match=0.9)
        self.assertEqual(score(with_pose, False), score(lint(True, fidelity=0.7), False))  # no draft: ignored
        self.assertGreater(score(with_pose, True), score(lint(True, fidelity=0.7, pose_match=0.2), True))


class TestGenerateArtTypes(_GenCase):
    """Asset-type profiles, auto palettes, aspect-matched rendering and seamless tiling (mock ComfyUI).

    (It shares TestGenerate's fixture through _GenCase; it used to subclass TestGenerate, which ran every
    TestGenerate test a second time on the identical fixture.)"""

    def _style(self, **kw) -> dict:
        kw.setdefault("draft_path", None)
        kw.setdefault("n", 1)
        return self._gen(**kw)

    def test_scene_renders_aspect_matched_latent(self) -> None:
        # BC2/BC3: a 240x135 scene renders at a size whose ~7 px art grid matches the target (no --res).
        res = self._style(art_type="scene")
        g = self._graphs()[0]
        self.assertEqual((g["latent"]["inputs"]["width"], g["latent"]["inputs"]["height"]), (1680, 944))
        self.assertEqual(gen._matched_render_size(240, 135, False), (1680, 944))
        self.assertEqual(res["render_size"], [1680, 944])
        self.assertEqual(res["size"], [240, 135])
        self.assertEqual((res["preset"], res["art_type"], res["metric"], res["dither"]),
                         ("style", "scene", "oklab", "none"))
        self.assertFalse(res["transparent"])
        self.assertFalse(res["outline_black"])
        self.assertTrue(g["pos"]["inputs"]["text"].startswith("Pixel art style. detailed 16-bit pixel art scene"))
        with Image.open(res["out"]) as im:
            self.assertEqual(im.size, (240, 135))
            self.assertTrue((np.asarray(im.convert("RGBA"))[..., 3] == 255).all())

    def test_other_aspects_reach_workflow(self) -> None:
        sizes = ((320, 240), (256, 128), (64, 64))
        for size in sizes:
            self._style(preset="style", size=size)
        got = [(g["latent"]["inputs"]["width"], g["latent"]["inputs"]["height"]) for g in self._graphs()]
        # BC2: no --res = the matched size (STYLE_BLOCK render px per art pixel), keeping the aspect
        self.assertEqual(got, [gen._matched_render_size(*s, False) for s in sizes])
        self.assertEqual(got[2], (448, 448))
        self.assertAlmostEqual(got[0][0] / got[0][1], 4 / 3, delta=0.02)
        self.assertEqual(got[1][0], 2 * got[1][1])
        # an explicit --res keeps the ~res x res aspect render
        self._style(preset="style", size=(320, 240), res=1024)
        last = self._graphs()[-1]["latent"]["inputs"]
        self.assertEqual((last["width"], last["height"]), gen._aspect_render_size(320, 240, 1024))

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
        expect = {  # BC1 (no dither), BC3 (sizes), BC4 (oklab), T1-5 bg (portrait: fill, keyed sprites: transparent)
            "portrait": ((96, 96), "oklab", "none", False, False, "fill"),
            "isometric": ((96, 96), "oklab", "none", True, True, "transparent"),
            "icon": ((32, 32), "oklab", "none", True, True, "transparent"),
        }
        for art, (size, metric, dither, transparent, outline, bg) in expect.items():
            res = self._style(art_type=art)
            self.assertEqual(res["size"], list(size), art)
            self.assertEqual((res["metric"], res["dither"], res["transparent"], res["outline_black"], res["bg"]),
                             (metric, dither, transparent, outline, bg), art)
            self.assertEqual(res["preset"], "style", art)
            self.assertEqual(res["outline"], "auto" if outline else "none", art)  # BC7: outline only if missing
            self.assertEqual((res["tile_x"], res["tile_y"]), (False, False), art)  # BC20: no profile tiles
            self.assertNotIn("seam_diff", res["candidates"][0], art)
        texts = [g["pos"]["inputs"]["text"] for g in self._graphs()]
        for art, text in zip(expect, texts):
            self.assertIn(gen.ART_TYPES[art]["prompt_hint"], text)
        # BC20: the tile profile was removed; asking for it names the procedural tools and queues nothing
        queued = len(self.comfy.prompts)
        with self.assertRaisesRegex(InputError, "mode8 tile"):
            self._style(art_type="tile")
        self.assertEqual(len(self.comfy.prompts), queued)
        sprite = self._gen(art_type="sprite", n=1)
        self.assertEqual((sprite["preset"], sprite["metric"], sprite["outline_black"], sprite["outline"]),
                         ("kleinedit", "oklab", True, "auto"))
        self.assertTrue(sprite["transparent"])
        self.assertTrue(sprite["pass"], sprite)
        # graphs[-2] is the candidate's first (repaint) render, graphs[-1] its clean-up pass (T1-1)
        self.assertTrue(self._graphs()[-2]["pos0"]["inputs"]["text"].startswith(
            gen.REPAINT_TEMPLATE.format(style="pixel art game sprite", subject="crimson knight")))
        topdown = self._gen(art_type="topdown", n=1)
        self.assertEqual((topdown["preset"], topdown["metric"]), ("kleinedit", "oklab"))
        self.assertEqual(topdown["size"], [64, 72])  # the draft size (BC10 humanoid 64x72) wins over 48x48
        self.assertIn("3/4 top-down RPG pixel art game sprite of crimson knight",
                      self._graphs()[-2]["pos0"]["inputs"]["text"])

    def test_explicit_options_override_profile(self) -> None:
        # T1-5 (BC-T1a): bg values are transparent | fill | keep (were corners | none | opaque)
        res = self._style(art_type="portrait", metric="redmean", dither="none", size=(48, 40), outline_black=True,
                          bg="transparent", tile_x=True)
        self.assertEqual((res["metric"], res["dither"], res["size"]), ("redmean", "none", [48, 40]))
        self.assertTrue(res["transparent"])
        self.assertTrue(res["outline_black"])
        self.assertEqual((res["tile_x"], res["tile_y"]), (True, False))
        self.assertTrue(any("transparent" in w for w in res["warnings"]))
        iso = self._style(art_type="isometric", bg="keep", outline_black=False)
        self.assertFalse(iso["transparent"])
        self.assertFalse(iso["outline_black"])
        with Image.open(iso["out"]) as im:
            self.assertTrue((np.asarray(im.convert("RGBA"))[..., 3] == 255).all())
        # explicit tiling beats a profile that does not tile, on both axes (BC20: no profile tiles any more)
        tiled = self._style(art_type="scene", size=(64, 64), tile_x=True, tile_y=True)
        self.assertEqual((tiled["tile_x"], tiled["tile_y"]), (True, True))
        self.assertIn("seam_diff", tiled["candidates"][0])
        self.assertIsNotNone(tiled["seam_diff"])
        # An explicit preset overrides the profile preset too (portrait defaults to style).
        k = self._gen(art_type="portrait", preset="kleinedit", n=1)
        self.assertEqual((k["preset"], k["art_type"]), ("kleinedit", "portrait"))
        self.assertIn("pos0", self._graphs()[-1])  # the kleinedit (draft-guided) graph was sent

    def test_legacy_defaults_unchanged_without_art_type(self) -> None:
        res = self._style(preset="style", size=(16, 16))
        # BC4: oklab is the default metric with or without an art type; T1-5: an opaque render keeps its backdrop
        self.assertEqual((res["art_type"], res["metric"], res["dither"], res["bg"]), (None, "oklab", "none", "keep"))
        self.assertEqual((res["tile_x"], res["tile_y"], res["outline_black"]), (False, False, False))
        self.assertEqual(res["palette"], CRIMSON)
        k = self._gen(n=1)
        self.assertEqual((k["preset"], k["outline_black"], k["outline"]), ("kleinedit", False, "none"))

    def test_auto_palette_oklab_bayer4(self) -> None:
        # a many-colored render on the style preset's 7 px grid (a bare smooth gradient has no art grid and now
        # fails detail_loss, T1-2)
        self.comfy.render = _latent_render(_sky_scene_png)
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
        # BC4: with a palette, colors is the cluster count and the clusters map onto the palette.
        both = self._style(colors=4, preset="style", size=(16, 16))
        self.assertEqual(both["palette"], CRIMSON)
        self.assertIsNone(both["colors"])
        self.assertLessEqual(both["colors_used"], 4)
        self.assertFalse(any("--colors" in w for w in both["warnings"]))
        with Image.open(both["out"]) as im:
            used = {tuple(int(v) for v in c) for c in np.asarray(im.convert("RGB")).reshape(-1, 3)}
        self.assertLessEqual(used, {tuple(int(v) for v in c) for c in load_palette(CRIMSON)})
        self.assertIsNotNone(both["palette_fit"])
        # Auto palette with chroma-keyed kleinedit + art_type defaults (draft echo render).
        del self.comfy.render
        keyed = self._gen(palette_path=None, colors=6, art_type="sprite", n=1)
        self.assertTrue(keyed["pass"], keyed)
        self.assertLessEqual(keyed["colors_used"], 7)  # 6 auto colors + black outline

    def test_validation_errors(self) -> None:
        bad = [dict(palette_path=None, colors=0), dict(colors=-2), dict(art_type="nope"), dict(metric="cie76"),
               dict(dither="floyd"), dict(bg="sky"), dict(prompt_mode="fancy"), dict(min_pose_match=1.5),
               dict(res=0), dict(preset="zctrl")]
        for kw in bad:
            with self.assertRaises(ValueError, msg=kw):
                self._style(preset="style", size=(16, 16), **kw) if "preset" not in kw else \
                    self._style(size=(16, 16), **kw)
        self.assertEqual(self.comfy.prompts, {})
        # BC4: no palette and no colors is an auto palette of the default size, not an error
        auto = self._style(preset="style", size=(16, 16), palette_path=None)
        self.assertEqual((auto["palette"], auto["colors"]), (None, gen.DEFAULT_COLORS))

    def test_tile_profile_produces_seamless_palette_locked_texture(self) -> None:
        # A texture-like render (large flat shapes on the 7 px grid, non-periodic, colors the palette holds).
        self.comfy.render = _latent_render(_blob_png)
        # BC20 (T1-7): the experimental `tile` profile was removed (terrain is `mode8 tile`, procedural) ...
        with self.assertRaisesRegex(InputError, "mode8 tile"):
            self._style(art_type="tile", n=2)
        self.assertEqual(self.comfy.prompts, {})
        # ... a seamless gen texture is the explicit tiling flags on an opaque render, at the size asked for
        res = self._style(preset="style", size=(64, 64), tile_x=True, tile_y=True, n=2)
        self.assertEqual((res["tile_x"], res["tile_y"]), (True, True))
        self.assertEqual(res["grid_fit"], "native")
        self.assertNotIn("tile_seam", [e["rule"] for e in res["lint_errors"]])
        self.assertTrue(res["pass"], res["lint_errors"])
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
        self.assertLess(res["seam_diff"], plain_seam / 3)
        self.assertGreater(plain_seam, 50)

    def test_bright_scene_scores_well(self) -> None:
        # The same scene in a bright and in a dark range of colors ranks the same (BC6: the score reads the
        # gate's metrics, not the image's brightness).
        bright_cols = [(124, 140, 176), (168, 196, 224), (204, 216, 236), (236, 180, 132), (252, 248, 232)]
        dark_cols = [(20, 12, 24), (52, 60, 92), (68, 12, 24), (86, 50, 40), (40, 70, 60)]
        self.comfy.render = _latent_render(lambda w, h: _blob_png(w, h, bright_cols))
        bright = self._style(art_type="scene", colors=12, palette_path=None)
        self.comfy.render = _latent_render(lambda w, h: _blob_png(w, h, dark_cols))
        dark = self._style(art_type="scene", colors=12, palette_path=None, out_path=str(self.tmp / "d.png"))
        self.assertTrue(bright["pass"] and dark["pass"], (bright["lint_errors"], dark["lint_errors"]))
        self.assertGreater(bright["score"], 7.0)
        self.assertLess(abs(bright["score"] - dark["score"]), 1.0)

    def test_cli_gen_art_type_and_auto_palette(self) -> None:
        self.comfy.render = _latent_render(_blob_png)
        out = self.tmp / "cli_tile.png"
        # BC20: --art-type tile is a usage error (exit 2) that points at the procedural tools; nothing is queued
        buf = io.StringIO()
        with mock.patch("sys.stdout", buf), mock.patch("sys.stderr", io.StringIO()):
            try:
                code = cli.main(["gen", "stone floor", "--out", str(out), "--art-type", "tile", "--n", "1"])
            except SystemExit as exc:
                code = exc.code
        err = json.loads(buf.getvalue())["error"]
        self.assertEqual(code, 2, err)
        self.assertIn("mode8 tile", f"{err['msg']} {err.get('hint') or ''}")
        self.assertEqual(self.comfy.prompts, {})
        # an opaque art type with an auto palette, a dither and the explicit tiling flags reaches gen
        buf = io.StringIO()
        with mock.patch("sys.stdout", buf):
            code = cli.main(["gen", "stone floor", "--out", str(out), "--art-type", "scene", "--size", "64x64",
                             "--colors", "8", "--n", "1", "--seed", "3", "--dither", "bayer2", "--tile-x", "--tile-y"])
        rep = json.loads(buf.getvalue())
        self.assertEqual(code, 0, rep)
        self.assertEqual((rep["art_type"], rep["colors"], rep["dither"], rep["metric"]), ("scene", 8, "bayer2", "oklab"))
        self.assertTrue(rep["tile_x"] and rep["tile_y"])
        self.assertTrue(out.exists())
        # BC4: no --palette and no --colors is the art type's auto palette (was a usage error)
        buf = io.StringIO()
        with mock.patch("sys.stdout", buf):
            code = cli.main(["gen", "x", "--out", str(self.tmp / "n.png"), "--preset", "style", "--size", "16x16",
                             "--n", "1"])
        rep = json.loads(buf.getvalue())
        self.assertIn(code, (0, 1), rep)  # ran (0 pass / 1 gate failed), not a usage error
        self.assertEqual((rep["palette"], rep["colors"]), (None, gen.DEFAULT_COLORS))
        ns = cli._build_parser().parse_args(["gen", "p", "--out", "o.png", "--palette", "x"])
        self.assertEqual((ns.outline_black, ns.art_type, ns.tile_x, ns.bg, ns.preset), (None, None, None, None, None))
        ns = cli._build_parser().parse_args(["gen", "p", "--out", "o.png", "--colors", "4", "--no-outline-black",
                                             "--tile-x", "--bg", "keep"])  # T1-5: was --bg opaque
        self.assertEqual((ns.outline_black, ns.tile_x, ns.tile_y, ns.bg), (False, True, None, "keep"))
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

        # A keyed bust on the 7 px grid: what the style preset paints for a portrait now that portraits default to
        # bg="fill" (T1-5: keyed, then put on a backdrop at exactly the requested size). A bare gradient has no
        # art grid and fails detail_loss (T1-2).
        self.comfy.render = _latent_render(_bust_png)
        # (auto palette: BC4 makes a fixed palette that cannot hold the render's colors fail palette_fit)
        res = self._style(art_type="portrait", draft_path=str(self.draft), size=(64, 48), palette_path=None)
        self.assertTrue(res["pass"], res["lint_errors"])
        self.assertIsNone(res["draft_iou"])
        self.assertIsNone(res["pose_match"])
        self.assertEqual(self.comfy.uploads, {})
        # the keyed render is sized for a subject that fills SUBJECT_FILL of it (T1-5: fill renders keyed)
        self.assertEqual(res["render_size"], list(gen._matched_render_size(64, 48, True)))
        self.assertEqual((res["bg"], res["size"]), ("fill", [64, 48]))

        # Extreme 8:1 aspect ratio renders at the clamped 7:1 matched size and center-crops cleanly to 8:1.
        self.comfy.render = _latent_render(_blob_png)
        banner = self._style(art_type="scene", size=(256, 32), colors=8, palette_path=None,
                             out_path=str(self.tmp / "banner.png"))
        self.assertTrue(banner["pass"], banner["lint_errors"])
        self.assertEqual(banner["size"], [256, 32])
        self.assertEqual(banner["render_size"], [1792, 256])
        with Image.open(banner["out"]) as im:
            self.assertEqual(im.size, (256, 32))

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
        # BC8: zctrl and its ControlNet are gone; MODE8_ZIMAGE_CN stays in MODEL_DEFAULTS only for imports.
        self.assertEqual(envs, set(gen.MODEL_DEFAULTS) - {"MODE8_ZIMAGE_CN"})
        self.assertEqual(set(doctor.REQUIRED_NODES), set(gen.PRESETS))
        self.assertNotIn("zctrl", gen.PRESETS)
        self.assertEqual({p for m in doctor.MODEL_MANIFEST for p in m["presets"]}, set(gen.PRESETS))
        for m in doctor.MODEL_MANIFEST:
            self.assertEqual(m["license"], "Apache-2.0")
            self.assertTrue(m["url"].startswith("https://huggingface.co/"))
            self.assertTrue(m["url"].endswith(m["filename"]))
            self.assertTrue(set(m["presets"]) <= set(gen.PRESETS))

    def test_reachable_and_ready(self) -> None:
        rep = doctor.run_doctor(self.comfy.url)
        self.assertTrue(rep["reachable"])
        self.assertEqual(rep["comfy_url"], self.comfy.url)
        self.assertEqual(rep["presets"], {"kleinedit": True, "style": True})
        self.assertEqual(rep["missing_models"], [])
        self.assertEqual(rep["missing_nodes"], {})
        json.dumps(rep)

    def test_missing_models_and_nodes(self) -> None:
        self.comfy.object_info = _all_object_info(drop={"pixel_art_style_z_image_turbo.safetensors"})
        del self.comfy.object_info["ModelSamplingAuraFlow"]  # a node only the style workflow uses
        rep = doctor.run_doctor(self.comfy.url)
        self.assertEqual(rep["presets"], {"kleinedit": True, "style": False})
        self.assertEqual([m["filename"] for m in rep["missing_models"]], ["pixel_art_style_z_image_turbo.safetensors"])
        self.assertEqual(rep["missing_models"][0]["presets"], ["style"])
        self.assertEqual(rep["missing_models"][0]["subfolder"], "loras")
        self.assertEqual(rep["missing_nodes"], {"style": ["ModelSamplingAuraFlow"]})
        self.assertTrue(rep["hints"])
        self.assertTrue(any("--preset style" in c for c in rep["setup_commands"]), rep["setup_commands"])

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
        self.assertEqual(len(paths), 6)  # BC8: no ControlNet model since zctrl was removed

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
