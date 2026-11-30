"""Round-1 (v1.1) Studio tests.

Offline (Starlette TestClient + the mock ComfyUI of ``tests/test_studio.py``): the server's additive shapes --
ST-1 undo state (``next_undo_op`` ... and the ``keep_asset`` guard), ST-5 job progress (stage, candidate,
step, elapsed, heartbeat, ComfyUI-queue waiting, streamed candidates, plain warnings, the error card fields and
``POST /api/jobs/{id}/retry``), ST-7 ``lint.state`` and ST-8 ``pins_count``.

In headless Chromium (skipped without a browser): the round's GUI acceptance checks ST-1 to ST-8 from the
quality plan (section 4.8), driven through real pointer and keyboard events on a live Studio server.
"""
from __future__ import annotations

import base64
import io
import json
import os
import shutil
import socket
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
import urllib.request
from pathlib import Path
from unittest import mock

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent))
try:  # shared Studio test harness
    from tests import test_studio as ts
except ImportError:  # pragma: no cover - run from inside tests/
    import test_studio as ts  # type: ignore[no-redef]
from browser_harness import CTRL, BrowserSession, find_browser, skip_without_browser  # noqa: E402

from mode8.errors import InputError  # noqa: E402
from mode8.project import Mode8Project, init_project  # noqa: E402

if ts.HAVE_STUDIO:
    from starlette.testclient import TestClient

    from mode8.studio import create_app
    from mode8.studio.jobs import JOB_STAGES, JobManager, describe_failure
    try:
        import uvicorn
        from uvicorn.config import WS_PROTOCOLS
        HAVE_UVICORN = True
    except ImportError:  # pragma: no cover
        HAVE_UVICORN = False
else:  # pragma: no cover
    HAVE_UVICORN = False

H = ts.H
TOKEN = ts.TOKEN
UNDO_KEYS = ("can_undo", "can_redo", "next_undo_op", "next_redo_op", "undo_deletes_asset", "next_undo_label",
             "next_redo_label")
JOB_KEYS = ("stage", "stage_label", "candidate", "candidates_total", "candidates_done", "step", "steps", "elapsed_s",
            "eta_s", "started_at", "finished_at", "warnings", "retry_of")
EXCEPTION_MARKERS = ("Errno", "Traceback", "urlopen", "Error:", "Exception", "<", "Connection refused")


def _pins_image(w: int, h: int, pts: list[tuple[int, int]]) -> Image.Image:
    arr = np.zeros((h, w, 4), dtype=np.uint8)
    for x, y in pts:
        arr[y, x] = (255, 255, 255, 255)
    return Image.fromarray(arr, "RGBA")


def _files(root: Path) -> list[str]:
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())


_STARTERS: dict[str, Path] = {}
_STARTER_TMP: list[tempfile.TemporaryDirectory] = []


def starter_copy(dest: Path, template: str = "platformer") -> None:
    """A fresh ``template`` starter project at ``dest``: scaffolded once per module run (2-4 s each) and
    copied per test (byte-identical, journal included). For tests that use a starter, not ones that check
    the scaffold itself. The pristine scaffold skips fsync: durability is not what these tests check."""
    src = _STARTERS.get(template)
    if src is None:
        from mode8.starters import scaffold_project

        if not _STARTER_TMP:
            _STARTER_TMP.append(tempfile.TemporaryDirectory(prefix="mode8-starter-"))
        src = Path(_STARTER_TMP[0].name) / template
        try:
            with mock.patch("os.fsync", lambda fd: None):
                scaffold_project(src, template)
        except BaseException:
            shutil.rmtree(src, ignore_errors=True)
            raise
        _STARTERS[template] = src
    shutil.copytree(src, dest, symlinks=True)


def tearDownModule() -> None:  # noqa: N802 - unittest hook
    _STARTERS.clear()
    while _STARTER_TMP:
        _STARTER_TMP.pop().cleanup()


# ---------------------------------------------------------------------------
# ST-1: undo state + guard
# ---------------------------------------------------------------------------

class TestUndoState(ts._StudioCase):
    with_comfy = False

    def ok(self, r, status: int = 200) -> dict:
        self.assertEqual(r.status_code, status, r.text)
        return r.json()

    def test_fresh_asset_reports_its_creation_as_the_next_undo(self) -> None:
        d = self.create()
        for k in UNDO_KEYS:
            self.assertIn(k, d)
        self.assertEqual(d["next_undo_op"], "create_asset")
        self.assertTrue(d["undo_deletes_asset"])
        self.assertEqual(d["next_undo_label"], "Create asset")
        self.assertIsNone(d["next_redo_op"])
        self.assertIsNone(d["next_redo_label"])
        self.assertTrue(d["can_undo"])
        self.assertFalse(d["can_redo"])
        detail = self.ok(self.get("/api/assets/hero"))
        self.assertEqual(detail["next_undo_op"], "create_asset")

    def test_guarded_undo_stops_at_creation_and_keeps_every_file(self) -> None:
        self.create()
        arr = self.master()
        arr[1, 1] = (10, 20, 30, 255)
        put = self.ok(self.put_master(arr))
        self.assertEqual(put["next_undo_op"], "studio_edit")
        self.assertFalse(put["undo_deletes_asset"])
        self.assertEqual(put["next_undo_label"], "Paint")
        before = _files(self.root / "assets" / "hero")
        u = self.ok(self.post("/api/assets/hero/undo", {"keep_asset": True}))
        self.assertTrue(u["exists"])
        self.assertEqual(u["undoes"] and u["op"], "studio_edit")
        self.assertEqual(u["next_undo_op"], "create_asset")
        self.assertTrue(u["undo_deletes_asset"])
        self.assertEqual(u["next_redo_op"], "studio_edit")
        self.assertEqual(u["next_redo_label"], "Paint")
        for _ in range(3):
            r = self.post("/api/assets/hero/undo", {"keep_asset": True})
            self.assertEqual(r.status_code, 400, r.text)
            err = r.json()["error"]
            self.assertEqual(err["type"], "NothingToUndoError")
            self.assertIs(err["guarded"], True)
            self.assertEqual(err["asset"], "hero")
            self.assertEqual(err["next_undo_op"], "create_asset")
            self.assertTrue(err["undo_deletes_asset"])
        self.assertEqual(_files(self.root / "assets" / "hero"), before)
        # the guarded refusals wrote nothing to the journal: redo still re-applies the paint
        r = self.ok(self.post("/api/assets/hero/redo", {}))
        self.assertEqual(r["op"], "studio_edit")
        self.assertEqual(r["next_undo_op"], "studio_edit")

    def test_unguarded_undo_still_deletes_and_redo_restores(self) -> None:
        self.create()
        u = self.ok(self.post("/api/assets/hero/undo", {}))
        self.assertFalse(u["exists"])
        self.assertIsNone(u["summary"])
        self.assertEqual(u["next_redo_op"], "create_asset")
        self.assertEqual(u["next_redo_label"], "Create asset")
        self.assertFalse(u["can_undo"])
        self.assertIsNone(u["next_undo_op"])
        self.assertFalse((self.root / "assets" / "hero" / "master.png").exists())
        r = self.ok(self.post("/api/assets/hero/redo", {}))
        self.assertTrue(r["exists"])
        self.assertEqual(r["next_undo_op"], "create_asset")
        self.assertTrue((self.root / "assets" / "hero" / "master.png").is_file())

    def test_keep_asset_must_be_boolean(self) -> None:
        self.create()
        r = self.post("/api/assets/hero/undo", {"keep_asset": "yes"})
        self.assertEqual(r.status_code, 400, r.text)
        self.assertEqual(r.json()["error"]["param"], "keep_asset")
        self.assertEqual(self.post("/api/assets/hero/redo", {"keep_asset": True}).status_code, 400)

    def test_every_write_surface_carries_the_undo_state(self) -> None:
        self.create()
        w, h = self.master().shape[1], self.master().shape[0]
        pins = self.ok(self.put("/api/assets/hero/pixels/pins",
                                {"width": w, "height": h, "rgba_b64": ts._rgba_b64(_pins_image(w, h, [(1, 1)]))}))
        self.assertEqual(pins["next_undo_op"], "studio_edit_pins")
        self.assertEqual(pins["next_undo_label"], "Edit pins")
        out = self.ok(self.post("/api/assets/hero/outline", {}))
        for k in UNDO_KEYS:
            self.assertIn(k, out)
        hist = self.ok(self.get("/api/assets/hero/history"))
        self.assertEqual(hist["next_undo_op"], hist["entries"][-1]["op"])
        lay = self.post("/api/assets/hero/layers", {})
        self.assertLess(lay.status_code, 300, lay.text)
        lay = lay.json()
        self.assertTrue(lay["next_undo_op"].startswith("layer"), lay["next_undo_op"])
        listing = self.ok(self.get("/api/assets/hero/layers"))
        self.assertEqual(listing["next_undo_op"], lay["next_undo_op"])
        self.assertTrue(listing["next_undo_label"])

    def test_draft_edited_follows_the_journal(self) -> None:
        d = self.create()
        self.assertFalse(d["draft_edited"])
        r = self.get("/api/assets/hero/pixels/draft").json()
        arr = ts._decode_pixels(r)
        arr[0, 0] = (200, 10, 10, 255)
        put = self.put("/api/assets/hero/pixels/draft", {"width": r["width"], "height": r["height"],
                                                         "rgba_b64": ts._rgba_b64(Image.fromarray(arr))})
        self.assertEqual(put.status_code, 200, put.text)
        self.assertTrue(self.get("/api/assets/hero").json()["draft_edited"])
        self.ok(self.post("/api/assets/hero/draft", {"archetype": "knight_right"}))
        self.assertFalse(self.get("/api/assets/hero").json()["draft_edited"])
        self.ok(self.post("/api/assets/hero/undo", {"keep_asset": True}))
        self.assertTrue(self.get("/api/assets/hero").json()["draft_edited"])
        blank = self.create("blank", archetype=None, size=[8, 8])
        self.assertFalse(blank["draft_edited"])

    def test_unknown_ops_get_readable_labels(self) -> None:
        from mode8.studio.app import op_label

        self.assertIsNone(op_label(None))
        self.assertEqual(op_label("accept_gen"), "Accept AI candidate")
        self.assertEqual(op_label("some_future_op"), "Some future op")


@unittest.skipUnless(ts.HAVE_STUDIO, 'needs pip install "mode8[studio]"')
class TestStarterUndoGuard(unittest.TestCase):
    """ST-1 at the API level: a fresh platformer project, ten guarded undos per asset, every file survives."""

    def test_ten_guarded_undos_on_every_starter_asset(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "plat"
            starter_copy(root, "platformer")
            before = _files(root / "assets")
            app = create_app(root, allowed_hosts=ts.TEST_HOSTS, token=TOKEN, enable_watcher=False,
                             comfy_url="http://127.0.0.1:9")
            try:
                with TestClient(app) as client:
                    names = [a["name"] for a in client.get("/api/assets", headers=H).json()["assets"]]
                    self.assertTrue(names)
                    for name in names:
                        d = client.get(f"/api/assets/{name}", headers=H).json()
                        for _ in range(10):
                            if d.get("undo_deletes_asset") or not d.get("can_undo"):
                                break
                            d = client.post(f"/api/assets/{name}/undo", headers=H, json={"keep_asset": True}).json()
                        r = client.post(f"/api/assets/{name}/undo", headers=H, json={"keep_asset": True})
                        self.assertEqual(r.status_code, 400, (name, r.text))
                        self.assertTrue(r.json()["error"]["guarded"], name)
            finally:
                app.state.studio.jobs.shutdown(wait=True)
            after = _files(root / "assets")
            self.assertEqual(sorted(set(before) - set(after)), [])


# ---------------------------------------------------------------------------
# ST-5: job progress, heartbeat, error card, retry
# ---------------------------------------------------------------------------

class TestJobProgress(ts._StudioCase):
    def start(self, n: int = 1, **extra) -> dict:
        r = self.post("/api/jobs/gen", {"asset": "hero", "prompt": "knight", "n": n, **extra})
        self.assertEqual(r.status_code, 202, r.text)
        return r.json()

    def poll(self, job_id: str, pred, timeout: float = 15.0) -> dict:
        deadline = time.monotonic() + timeout
        while True:
            job = self.get(f"/api/jobs/{job_id}").json()
            if pred(job):
                return job
            if time.monotonic() > deadline:
                self.fail(f"job never matched; last: {json.dumps({k: job.get(k) for k in JOB_KEYS})}")
            time.sleep(0.03)

    def test_new_keys_and_done_state(self) -> None:
        self.create()
        job = self.start(n=2)
        for k in JOB_KEYS:
            self.assertIn(k, job)
        self.assertIn(job["stage"], ("queued", "starting", "rendering"))
        self.assertEqual(job["candidates_total"], 2)
        self.assertEqual(job["warnings"], [])
        self.assertIsNone(job["retry_of"])
        done = self.wait_job(job["job_id"])
        self.assertEqual(done["status"], "completed")
        self.assertEqual(done["stage"], "done")
        self.assertEqual(done["stage_label"], "Done: 2 candidates")
        self.assertEqual(done["message"], "completed")  # v1 text kept for old clients and tests
        self.assertEqual(done["candidates_done"], 2)
        self.assertEqual(done["progress"], 1.0)
        self.assertIsNotNone(done["started_at"])
        self.assertIsNotNone(done["finished_at"])
        self.assertGreaterEqual(done["elapsed_s"], 0.0)
        self.assertIsNone(done["eta_s"])
        self.assertIsNone(done["candidate"])
        self.assertTrue(set(j["stage"] for j in self.get("/api/jobs").json()["jobs"]) <= set(JOB_STAGES))

    def test_heartbeat_ticks_while_comfy_renders(self) -> None:
        self.create()
        self.app.state.studio.jobs.heartbeat_s = 0.1
        self.comfy.hold.set()  # the prompt is "executing" (first in queue_running) until released
        with TestClient(self.app) as client:
            with client.websocket_connect(f"/ws?token={TOKEN}") as ws:
                self.assertEqual(ts._ws_recv(ws)["type"], "hello")
                jid = client.post("/api/jobs/gen", headers=H, json={"asset": "hero", "prompt": "x", "n": 1}).json()["job_id"]
                ticks: list[dict] = []
                t_end = time.monotonic() + 1.5
                while time.monotonic() < t_end:
                    msg = ts._ws_recv(ws, timeout=5)
                    if msg.get("type") == "job_progress" and msg.get("job_id") == jid:
                        ticks.append(msg["job"])
                self.comfy.hold.clear()
                ts._ws_until(ws, lambda m: m.get("type") in ("job_complete", "job_error") and m.get("job_id") == jid)
        rendering = [j for j in ticks if j["stage"] == "rendering"]
        self.assertGreaterEqual(len(rendering), 6, [j["stage_label"] for j in ticks])
        # T1-1 (round 2): a draft-guided job renders in two passes by default; the label names the pass
        self.assertRegex(rendering[-1]["stage_label"], r"^Rendering( \(pass [12] of 2\))?$")
        self.assertEqual(rendering[-1]["candidate"], 1)
        elapsed = [j["elapsed_s"] for j in rendering]
        self.assertGreater(elapsed[-1], elapsed[0])
        self.assertEqual(elapsed, sorted(elapsed))

    def test_waiting_behind_someone_elses_prompt(self) -> None:
        self.create()
        self.app.state.studio.jobs.heartbeat_s = 0.1
        self.comfy.hold.set()
        self.comfy.running_override = ["someone-elses-prompt"]
        job = self.start(n=1)
        waiting = self.poll(job["job_id"], lambda j: j["stage"] == "waiting" and "ahead" in j["stage_label"])
        self.assertEqual(waiting["stage_label"], "Waiting for the GPU (1 job ahead)")
        self.assertIsNone(waiting["step"])
        self.comfy.running_override = None
        self.comfy.hold.clear()
        self.assertEqual(self.wait_job(job["job_id"])["status"], "completed")

    def test_failed_candidate_becomes_a_plain_warning(self) -> None:
        self.create()
        # the second candidate's prompt reports a ComfyUI execution error, and so does gen's one retry of it
        # (one pass per candidate, so the mock's prompt ids are p0, p1 and the retry p2)
        self.comfy.fail_prompts = {"p1", "p2"}
        done = self.wait_job(self.start(n=2, passes=1)["job_id"])
        self.assertEqual(done["status"], "completed")
        self.assertEqual(len(done["candidates"]), 1)
        self.assertEqual(done["warnings"], ["Candidate 2 failed: the image generator reported an error."])
        self.assertEqual(done["stage_label"], "Done: 1 of 2 candidates (1 failed)")
        self.assertEqual(done["candidates_done"], 2)

    def test_unreachable_backend_error_card(self) -> None:
        self.create()
        self.comfy.close()
        try:
            done = self.wait_job(self.start(n=1)["job_id"])
        finally:
            self.comfy = ts.MockComfy()
        self.assertEqual(done["status"], "failed")
        self.assertEqual(done["stage"], "failed")
        f = done["failure"]
        self.assertIn("reachable", f["msg"])  # technical text stays in msg (Details)
        self.assertEqual(f["code"], "backend_unreachable")
        self.assertEqual(f["title"], "Can't reach the image generator (ComfyUI).")
        self.assertTrue(f["retryable"])
        self.assertTrue(f["recheck"])
        self.assertEqual(done["stage_label"], f["title"])
        for text in (f["title"], f["hint"], done["stage_label"]):
            for marker in EXCEPTION_MARKERS:
                self.assertNotIn(marker, text)

    def test_retry(self) -> None:
        self.create()
        self.comfy.close()
        try:
            failed = self.wait_job(self.start(n=2, seed=41)["job_id"])
        finally:
            self.comfy = ts.MockComfy()
            self.app.state.studio.jobs.comfy_url = self.comfy.url
        self.assertEqual(failed["status"], "failed")
        r = self.post(f"/api/jobs/{failed['job_id']}/retry", {})
        self.assertEqual(r.status_code, 202, r.text)
        again = r.json()
        self.assertEqual(again["retry_of"], failed["job_id"])
        self.assertNotEqual(again["job_id"], failed["job_id"])
        self.assertEqual(again["params"], failed["params"])
        done = self.wait_job(again["job_id"])
        self.assertEqual(done["status"], "completed", done.get("failure"))
        self.assertEqual(done["params"]["seed"], 41)
        pinned = self.post(f"/api/jobs/{done['job_id']}/retry", {"seed": 7})
        self.assertEqual(pinned.status_code, 202, pinned.text)
        self.assertEqual(pinned.json()["params"]["seed"], 7)
        self.wait_job(pinned.json()["job_id"])
        fresh = self.post(f"/api/jobs/{done['job_id']}/retry", {"seed": None}).json()
        self.assertIsNone(fresh["params"]["seed"])
        self.wait_job(fresh["job_id"])
        self.assertEqual(self.post(f"/api/jobs/{done['job_id']}/retry", {"seed": "x"}).status_code, 400)
        self.assertEqual(self.post(f"/api/jobs/{done['job_id']}/retry", {"prompt": "y"}).status_code, 400)
        self.assertEqual(self.post("/api/jobs/nope/retry", {}).status_code, 404)
        self.comfy.hold.set()
        running = self.start(n=1)
        r = self.post(f"/api/jobs/{running['job_id']}/retry", {})
        self.assertEqual(r.status_code, 400, r.text)
        self.comfy.hold.clear()
        self.wait_job(running["job_id"])

    def test_retry_inpaint_reuses_the_saved_mask(self) -> None:
        self.create()
        r = self.post("/api/jobs/inpaint", {"asset": "hero", "prompt": "helmet", "n": 1, "mask_rect": [4, 2, 20, 10]})
        self.assertEqual(r.status_code, 202, r.text)
        first = self.wait_job(r.json()["job_id"])
        self.assertEqual(first["status"], "completed", first.get("failure"))
        again = self.post(f"/api/jobs/{first['job_id']}/retry", {})
        self.assertEqual(again.status_code, 202, again.text)
        self.assertEqual(again.json()["kind"], "inpaint")
        self.assertEqual(again.json()["params"]["masked_pixels"], first["params"]["masked_pixels"])
        self.assertEqual(self.wait_job(again.json()["job_id"])["status"], "completed")

    def test_cancel_reports_the_cancelled_stage(self) -> None:
        self.create()
        self.comfy.hold.set()
        job = self.start(n=1)
        self.poll(job["job_id"], lambda j: j["stage"] in ("rendering", "waiting"))
        c = self.post(f"/api/jobs/{job['job_id']}/cancel").json()
        self.assertEqual(c["stage"], "cancelled")
        self.assertEqual(c["stage_label"], "Cancelled")
        self.assertIsNotNone(c["finished_at"])
        self.comfy.hold.clear()


@unittest.skipUnless(ts.HAVE_STUDIO, 'needs pip install "mode8[studio]"')
class TestProgressEventMapping(unittest.TestCase):
    """T1-style progress events (stage, sampler step) folded into the job, one event at a time (no threads)."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name) / "p"
        init_project(root)
        self.project = Mode8Project(root)
        self.project.create_asset("hero", size=(8, 8), actor="human")
        self.jm = JobManager(heartbeat_s=60)
        self.addCleanup(self.jm.shutdown)

    def begin(self, n: int, kind: str = "gen") -> tuple[str, callable]:
        jid = self.jm._register(self.project, kind, "hero", {"prompt": "x", "preset": "kleinedit", "n": n})
        with self.jm._lock:
            self.assertTrue(self.jm._transition(jid, ("queued",), status="running", stage="starting"))
            self.jm._private[jid]["t0"] = time.monotonic()
        return jid, self.jm._progress_fn(jid)

    def job(self, jid: str) -> dict:
        return self.jm.get_job(jid)

    def test_sequential_events_with_sampler_steps(self) -> None:
        jid, cb = self.begin(2)
        cb({"event": "submitted", "index": 1, "prompt_id": "a", "seed": 1})
        j = self.job(jid)
        self.assertEqual((j["stage"], j["candidate"], j["stage_label"]), ("rendering", 1, "Rendering candidate 1 of 2"))
        cb({"event": "progress", "stage": "sampling", "index": 1, "step": 7, "steps": 28, "elapsed": 3.2})
        j = self.job(jid)
        self.assertEqual((j["step"], j["steps"]), (7, 28))
        self.assertEqual(j["stage_label"], "Rendering candidate 1 of 2 (step 7 of 28)")
        p1 = j["progress"]
        cb({"event": "progress", "stage": "sampling", "index": 1, "step": 21, "steps": 28})
        self.assertGreater(self.job(jid)["progress"], p1)
        cb({"event": "rendered", "index": 1, "prompt_id": "a", "remaining": 0})
        j = self.job(jid)
        self.assertEqual((j["stage"], j["stage_label"], j["step"]), ("processing", "Pixelizing candidate 1 of 2", None))
        cdir = self.project.candidate_dir(jid)
        cdir.mkdir(parents=True, exist_ok=True)
        Image.new("RGBA", (8, 8), (255, 0, 0, 255)).save(cdir / "cand_1.png")
        cb({"event": "scored", "index": 1, "seed": 1, "score": 3.0, "pass": True, "file": str(cdir / "cand_1.png"),
            "raw_file": str(cdir / "raw_1.png")})
        j = self.job(jid)
        self.assertEqual(j["candidates_done"], 1)
        self.assertEqual([c["index"] for c in j["candidates"]], [1])  # published while the job still runs
        self.assertEqual(j["candidates"][0]["url"], f"/api/jobs/{jid}/candidate/1")
        self.assertNotIn("file", j["candidates"][0])
        self.assertIsNotNone(self.jm.candidate_path(jid, 1))
        self.assertEqual((j["stage"], j["candidate"]), ("rendering", 2))  # the next candidate is up
        cb({"event": "progress", "stage": "reconnecting", "index": 2})
        j = self.job(jid)
        self.assertEqual((j["stage"], j["stage_label"]), ("waiting", "Waiting for the image generator to come back"))
        cb({"event": "failed", "index": 2, "prompt_id": "b", "failure": {"type": "CandidateFailed",
                                                                        "msg": "candidate 2: timed out after 600s"}})
        j = self.job(jid)
        self.assertEqual(j["warnings"], ["Candidate 2 failed: the image generator took too long."])
        self.assertEqual((j["stage"], j["candidate"], j["stage_label"]), ("processing", None, "Finishing"))
        self.assertLessEqual(j["progress"], 0.99)
        self.jm.cancel_job(jid)
        with self.assertRaises(Exception):  # a cancelled job's callback stops the worker
            cb({"event": "submitted", "index": 3, "prompt_id": "c"})

    def test_gen_stage_names(self) -> None:
        """The stage vocabulary of mode8.gen's one-candidate-at-a-time loop (T1-9)."""
        jid, cb = self.begin(2)
        cb({"event": "submitted", "index": 1, "prompt_id": "a", "seed": 1, "attempt": 1, "of": 2})
        cb({"event": "progress", "index": 1, "prompt_id": "a", "stage": "queued", "step": None, "steps": None})
        self.assertEqual(self.job(jid)["stage_label"], "Waiting for the GPU")
        cb({"event": "progress", "index": 1, "prompt_id": "a", "stage": "loading", "step": None, "steps": None})
        self.assertEqual(self.job(jid)["stage_label"], "Rendering candidate 1 of 2 (loading models)")
        cb({"event": "progress", "index": 1, "prompt_id": "a", "stage": "waiting", "step": None, "steps": None})
        self.assertEqual(self.job(jid)["stage"], "rendering")  # gen's "waiting" = not in the queue view: unknown
        cb({"event": "progress", "index": 1, "prompt_id": "a", "stage": "sampling", "step": 3, "steps": 8})
        self.assertEqual(self.job(jid)["stage_label"], "Rendering candidate 1 of 2 (step 3 of 8)")
        cb({"event": "progress", "index": 1, "prompt_id": "a", "stage": "downloading", "step": None, "steps": None})
        self.assertEqual(self.job(jid)["stage_label"], "Rendering candidate 1 of 2 (downloading)")
        cb({"event": "rendered", "index": 1, "elapsed": 4.0, "remaining": 1})
        self.assertIn("a", self.jm._private[jid]["finished_prompt_ids"])  # no prompt_id on the event
        cb({"event": "progress", "index": 1, "stage": "pixelizing", "step": None, "steps": None})
        self.assertEqual(self.job(jid)["stage_label"], "Pixelizing candidate 1 of 2")
        cb({"event": "scored", "index": 1, "seed": 1})
        cb({"event": "submitted", "index": 2, "prompt_id": "b", "seed": 2, "attempt": 1, "of": 2})
        cb({"event": "progress", "index": 2, "stage": "waiting_for_backend", "step": None, "steps": None})
        self.assertEqual(self.job(jid)["stage_label"], "Waiting for the image generator to come back")
        cb({"event": "retry", "index": 2, "reason": "ComfyUI stopped answering while rendering candidate 2"})
        cb({"event": "submitted", "index": 2, "prompt_id": "c", "seed": 2, "attempt": 2, "of": 2})
        j = self.job(jid)
        self.assertEqual((j["stage"], j["stage_label"]), ("rendering", "Retrying candidate 2 of 2"))
        self.assertEqual(self.jm._private[jid]["finished_prompt_ids"], {"a", "b"})
        cb({"event": "failed", "index": 2, "failure": {"type": "BackendError", "msg": (
            "ComfyUI stopped answering while rendering candidate 2; it did not answer again within 60s")}})
        j = self.job(jid)
        self.assertEqual(j["warnings"], ["Candidate 2 failed: the image generator stopped responding."])
        self.assertEqual(self.jm._private[jid]["finished_prompt_ids"], {"a", "b", "c"})

    def test_batch_events_follow_the_render_order(self) -> None:
        jid, cb = self.begin(3)
        for i, pid in enumerate("abc", 1):
            cb({"event": "submitted", "index": i, "prompt_id": pid})
        self.assertEqual(self.job(jid)["candidate"], 1)
        cb({"event": "rendered", "index": 1, "prompt_id": "a"})
        j = self.job(jid)
        self.assertEqual((j["stage"], j["candidate"]), ("rendering", 2))  # 2 and 3 are still on the GPU
        cb({"event": "rendered", "index": 2, "prompt_id": "b"})
        cb({"event": "rendered", "index": 3, "prompt_id": "c"})
        j = self.job(jid)
        self.assertEqual((j["stage"], j["candidate"]), ("processing", 1))
        progress = [self.job(jid)["progress"]]
        for i in (1, 2, 3):
            cb({"event": "scored", "index": i, "seed": i})
            progress.append(self.job(jid)["progress"])
        self.assertEqual(progress, sorted(progress))
        self.assertEqual(self.job(jid)["candidates"], [])  # no file named: nothing is published early

    def test_inpaint_publishes_on_composite(self) -> None:
        jid, cb = self.begin(1, kind="inpaint")
        cdir = self.project.candidate_dir(jid)
        cdir.mkdir(parents=True, exist_ok=True)
        Image.new("RGBA", (8, 8), (0, 0, 255, 255)).save(cdir / "inpaint_1.png")
        cb({"event": "submitted", "index": 1, "prompt_id": "a"})
        cb({"event": "rendered", "index": 1, "prompt_id": "a"})
        cb({"event": "scored", "index": 1, "file": str(cdir / "gen" / "cand_1.png")})
        j = self.job(jid)
        self.assertEqual((j["stage"], j["stage_label"], j["candidates"]), ("processing", "Blending", []))
        cb({"event": "composited", "index": 1, "file": str(cdir / "inpaint_1.png"), "lint_errors": ["x"]})
        j = self.job(jid)
        self.assertEqual([c["index"] for c in j["candidates"]], [1])
        self.assertNotIn("lint_errors", j["candidates"][0])

    def test_files_outside_the_job_folder_are_never_published(self) -> None:
        jid, cb = self.begin(1)
        outside = Path(self._tmp.name) / "evil.png"
        Image.new("RGBA", (8, 8)).save(outside)
        cb({"event": "scored", "index": 1, "file": str(outside)})
        self.assertEqual(self.job(jid)["candidates"], [])
        self.assertIsNone(self.jm.candidate_path(jid, 1))


class TestDescribeFailure(unittest.TestCase):
    def test_codes(self) -> None:
        class BackendError(RuntimeError):
            def __init__(self, msg: str, hint: str | None = None, log_path: str | None = None,
                         start_command: str | None = None):
                super().__init__(msg)
                self.hint, self.log_path, self.start_command = hint, log_path, start_command

        cases = [
            (BackendError("ComfyUI stopped answering after candidate 1", hint="Start it with `art-gpu start`.",
                          log_path="/tmp/comfy.log", start_command="art-gpu start"), "backend_failed"),
            (BackendError("ComfyUI not reachable at http://x (Connection refused)"), "backend_unreachable"),
            (TimeoutError("ComfyUI timed out after 600s with 1 candidate(s) pending"), "timeout"),
            (RuntimeError("HIP out of memory. Tried to allocate 2.00 GiB"), "out_of_memory"),
            (RuntimeError('ComfyUI rejected the prompt: value_not_in_list: unet_name "flux.safetensors"'),
             "missing_model"),
            (RuntimeError("all 3 candidate(s) failed: ComfyUI error on candidate 1: boom"), "backend_failed"),
            (InputError("asset 'hero' has no resolvable palette; pass colors=N"), "invalid_input"),
            (ValueError("weird internal state"), "internal"),
        ]
        for exc, code in cases:
            with self.subTest(code=code):
                f = describe_failure(exc)
                self.assertEqual(f["code"], code)
                self.assertEqual(f["type"], type(exc).__name__)
                self.assertEqual(f["msg"], str(exc))
                self.assertTrue(f["title"] and f["hint"])
                self.assertIsInstance(f["retryable"], bool)
                self.assertIsInstance(f["recheck"], bool)
                if code != "invalid_input":
                    for marker in EXCEPTION_MARKERS:
                        self.assertNotIn(marker, f["title"])
        first = describe_failure(cases[0][0])
        self.assertEqual(first["hint"], "Check that ComfyUI is still running, then press Retry.")  # Studio words
        self.assertEqual(first["log_path"], "/tmp/comfy.log")
        self.assertEqual(first["start_command"], "art-gpu start")
        self.assertEqual(describe_failure(cases[6][0])["title"], "Asset 'hero' has no resolvable palette; pass colors=N")

    def test_input_error_hint_and_comfy_log(self) -> None:
        self.assertEqual(describe_failure(InputError("bad colors", hint="Use 2 to 64 colors."))["hint"],
                         "Use 2 to 64 colors.")
        with mock.patch.dict(os.environ, {"MODE8_COMFY_LOG": "/var/log/comfy.log"}):
            self.assertEqual(describe_failure(TimeoutError("timed out"))["log_path"], "/var/log/comfy.log")
            self.assertIsNone(describe_failure(ValueError("x"))["log_path"])

    def test_real_backend_error(self) -> None:
        from mode8 import gen

        if not hasattr(gen, "BackendError"):
            self.skipTest("mode8.gen has no BackendError yet")
        f = describe_failure(gen.BackendError("ComfyUI is not reachable at http://127.0.0.1:9.", hint="Start it."))
        self.assertEqual((f["type"], f["code"]), ("BackendError", "backend_unreachable"))
        self.assertIn("Start it.", f["msg"])

    def test_wrapped_connection_error(self) -> None:
        try:
            try:
                raise ConnectionRefusedError(111, "Connection refused")
            except OSError as inner:
                raise RuntimeError("submit failed") from inner
        except RuntimeError as exc:
            self.assertEqual(describe_failure(exc)["code"], "backend_unreachable")


# ---------------------------------------------------------------------------
# ST-7 lint state, ST-8 pins count, export folder
# ---------------------------------------------------------------------------

class TestLintStateAndPins(ts._StudioCase):
    with_comfy = False

    def test_blank_asset_lint_is_empty(self) -> None:
        d = self.create("blank", archetype=None, size=[16, 16])
        self.assertEqual(d["lint"]["state"], "empty")
        self.assertFalse(d["lint"]["has_draft"])
        self.assertEqual(d["pins_count"], 0)
        r = self.get("/api/assets/blank/lint").json()
        self.assertEqual(r["lint"]["state"], "empty")

    def test_drawn_asset_lint_state_follows_pass(self) -> None:
        d = self.create()
        self.assertTrue(d["lint"]["has_draft"])
        self.assertEqual(d["lint"]["state"], "ready" if d["lint"]["pass"] else "attention")
        arr = self.master()
        arr[0, 0] = (1, 2, 3, 255)  # an off-palette pixel
        put = self.put_master(arr).json()
        self.assertEqual(put["lint"]["state"], "ready" if put["lint"]["pass"] else "attention")
        self.assertIn(put["lint"]["state"], ("ready", "attention"))

    def test_pins_count(self) -> None:
        self.create()
        h, w = self.master().shape[:2]
        pts = [(1, 1), (2, 1), (3, 4), (5, 5), (6, 7)]
        r = self.put("/api/assets/hero/pixels/pins", {"width": w, "height": h,
                                                      "rgba_b64": ts._rgba_b64(_pins_image(w, h, pts))})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["pins_count"], 5)
        self.assertEqual(self.get("/api/assets/hero").json()["pins_count"], 5)

    def test_export_reports_the_absolute_folder(self) -> None:
        self.create()
        r = self.post("/api/assets/hero/export", {"formats": ["atlas"]})
        self.assertEqual(r.status_code, 200, r.text)
        out = r.json()
        self.assertTrue(os.path.isabs(out["out_dir_abs"]))
        self.assertEqual(Path(out["out_dir_abs"]), (self.root / out["out_dir"]).resolve())


# ---------------------------------------------------------------------------
# GUI acceptance (ST-1 .. ST-8) in headless Chromium
# ---------------------------------------------------------------------------

M = "window.__mode8"


class ReadyComfy(ts.MockComfy if ts.HAVE_STUDIO else object):
    """The mock ComfyUI, plus an ``/object_info`` that makes ``mode8 doctor`` report every preset ready."""

    def __init__(self) -> None:
        super().__init__()
        from mode8.doctor import REQUIRED_NODES, manifest_for

        info: dict = {}
        for nodes in REQUIRED_NODES.values():
            for node in nodes:
                info.setdefault(node, {"input": {"required": {}}})
        for m in manifest_for("all"):
            cls, field = m["loader"]
            req = info.setdefault(cls, {"input": {"required": {}}})["input"]["required"]
            req.setdefault(field, [[]])[0].append(m["filename"])
        body = json.dumps(info).encode()
        base = self.server.RequestHandlerClass

        class Handler(base):  # type: ignore[misc, valid-type]
            def do_GET(self) -> None:  # noqa: N802
                if urllib.parse.urlparse(self.path).path == "/object_info":
                    return self._send(body)
                return super().do_GET()

        self.server.RequestHandlerClass = Handler


class _Live:
    """A Studio served by uvicorn on an ephemeral loopback port (like ``test_studio_e2e.LiveStudio``)."""

    def __init__(self, root: Path, comfy_url: str = "http://127.0.0.1:9") -> None:
        self.app = create_app(root, token=TOKEN, enable_watcher=False, comfy_url=comfy_url, poll_interval=0.05)
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        ws = "websockets-sansio" if "websockets-sansio" in WS_PROTOCOLS else "auto"
        self.server = uvicorn.Server(uvicorn.Config(self.app, log_level="error", lifespan="on", ws=ws,
                                                    access_log=False))
        self.thread = threading.Thread(target=self.server.run, kwargs={"sockets": [self.sock]}, daemon=True)
        self.thread.start()
        deadline = time.monotonic() + 15
        while not self.server.started:
            if not self.thread.is_alive() or time.monotonic() > deadline:
                self.close()
                raise RuntimeError("the studio server did not start")
            time.sleep(0.02)

    def url(self, asset: str) -> str:
        return f"http://127.0.0.1:{self.port}/?token={TOKEN}&selftest=1&asset={asset}"

    def request(self, method: str, path: str, body: dict | None = None) -> dict:
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data=data, method=method,
                                     headers={"X-Mode8-Token": TOKEN, "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=15) as res:
            return json.loads(res.read())

    def close(self) -> None:
        self.server.should_exit = True
        self.thread.join(timeout=10)
        try:
            self.sock.close()
        except OSError:
            pass
        self.app.state.studio.jobs.shutdown(wait=False)


def _rel_lum(rgb) -> float:
    def f(v: float) -> float:
        v /= 255.0
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
    r, g, b = (f(float(c)) for c in rgb[:3])
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def _contrast(a, b) -> float:
    x, y = _rel_lum(a), _rel_lum(b)
    return (max(x, y) + 0.05) / (min(x, y) + 0.05)


REACHABLE_JS = r"""(() => {
  const bad = [];
  const hidden = (el) => {
    if (el.checkVisibility && !el.checkVisibility({checkOpacity: true, checkVisibilityCSS: true})) return true;
    const closed = el.closest('details:not([open])');
    if (closed && !el.closest('summary')) return true;
    for (let e = el; e; e = e.parentElement) { const s = getComputedStyle(e);
      if (s.display === 'none' || s.visibility === 'hidden' || e.hidden) return true; }
    return false; };
  for (const el of document.querySelectorAll('#app button, #app input, #app select, #app textarea, #app [role=tab]')) {
    if (el.type === 'hidden' || el.type === 'file' || hidden(el) || el.closest('dialog:not([open])')) continue;
    el.scrollIntoView({block: 'center', inline: 'center'});
    const r = el.getBoundingClientRect();
    if (r.width < 1 || r.height < 1) continue;
    const cx = r.left + r.width / 2, cy = r.top + r.height / 2;
    const inView = cx >= 0 && cy >= 0 && cx <= innerWidth && cy <= innerHeight;
    const top = inView ? document.elementFromPoint(cx, cy) : null;
    const lab = top && top.closest('label');
    const ok = top && (top === el || el.contains(top) || (lab && (lab.control === el || lab.contains(el))));
    if (!ok) bad.push((el.id ? '#' + el.id : el.tagName.toLowerCase() + '.' + (el.className || '')) +
                      ' @' + Math.round(cx) + ',' + Math.round(cy) + (top ? ' under ' + (top.id || top.tagName) : ' off-screen'));
  }
  return bad;
})()"""

RED_JS = r"""((sel) => {
  const out = [];
  const root = document.querySelector(sel);
  if (!root) return ['missing ' + sel];
  const red = (c) => { const m = /rgba?\(([^)]+)\)/.exec(c || ''); if (!m) return false;
    const p = m[1].split(/[ ,\/]+/).filter(Boolean).map(Number); const a = p.length > 3 ? p[3] : 1;
    return a > 0.3 && p[0] >= 170 && p[1] <= 110 && p[2] <= 110; };
  for (const el of [root, ...root.querySelectorAll('*')]) {
    if (el.checkVisibility && !el.checkVisibility({checkOpacity: true, checkVisibilityCSS: true})) continue;
    const r = el.getBoundingClientRect();
    if (r.width < 1 || r.height < 1) continue;
    const s = getComputedStyle(el);
    if (s.visibility === 'hidden' || s.display === 'none') continue;
    const text = [...el.childNodes].some((n) => n.nodeType === 3 && n.textContent.trim());
    if ((text && red(s.color)) || red(s.backgroundColor) || red(s.borderTopColor) && parseFloat(s.borderTopWidth) > 0)
      out.push((el.id || el.className || el.tagName) + ': ' + (el.textContent || '').trim().slice(0, 40));
  }
  return out;
})(%s)"""


@unittest.skipUnless(ts.HAVE_STUDIO and HAVE_UVICORN, "the studio extra (starlette, uvicorn) is not installed")
@unittest.skipUnless(find_browser(), "no Chromium/Chrome binary found (set CHROMIUM_BIN)")
@skip_without_browser
class StudioGuiAcceptanceTest(unittest.TestCase):
    """Plan section 4.8 acceptance, through the real DOM. Screens land in ``$MODE8_GUI_SHOTS`` when set."""

    @classmethod
    def setUpClass(cls) -> None:
        with mock.patch.dict(os.environ, {"DBUS_SESSION_BUS_ADDRESS": "disabled:"}):
            cls.b = BrowserSession(viewport=(1280, 800))

    @classmethod
    def tearDownClass(cls) -> None:
        cls.b.close()

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "proj"
        self.b.set_viewport(1280, 800)
        self.b.exceptions.clear()

    # -- helpers ---------------------------------------------------------------------
    def serve(self, comfy_url: str = "http://127.0.0.1:9", template: str | None = None) -> _Live:
        if template:
            starter_copy(self.root, template)
        elif not (self.root / "mode8.toml").is_file():
            init_project(self.root, name="gui")
        self.project = Mode8Project(self.root)
        live = _Live(self.root, comfy_url)
        self.addCleanup(live.close)
        self.live = live
        return live

    def open(self, asset: str) -> None:
        self.b.goto(self.live.url(asset))
        self.b.wait_for(f"!!{M}", timeout=15)
        self.b.evaluate(f"{M}.ready", timeout=30)
        self.assertEqual(self.b.evaluate(f"{M}.S.name"), asset)
        self.settle()

    def settle(self) -> None:
        self.b.evaluate(f"{M}.settle ? {M}.settle() : null", timeout=30)

    def shot(self, name: str) -> None:
        out = os.environ.get("MODE8_GUI_SHOTS")
        if out:
            os.makedirs(out, exist_ok=True)
            self.b.screenshot(os.path.join(out, f"{name}.png"))

    def screen(self) -> np.ndarray:
        return np.asarray(Image.open(io.BytesIO(self.b.screenshot())).convert("RGB"))

    def screen_px(self, img: np.ndarray, x: int, y: int) -> tuple[int, int, int]:
        cx, cy = self.b.evaluate(f"{M}.pixelToClient({x}, {y})")
        return tuple(int(v) for v in img[int(round(cy)), int(round(cx))])

    def paint(self, pts: list[tuple[int, int]]) -> None:
        client = [tuple(self.b.evaluate(f"{M}.pixelToClient({x}, {y})")) for x, y in pts]
        self.b.drag(client, steps=4)
        self.settle()

    def toasts(self) -> list[str]:
        return self.b.evaluate("[...document.querySelectorAll('#toasts > *')].filter((t) => !t.classList.contains('out'))"
                               ".map((t) => t.className + ': ' + t.textContent)")

    def assert_no_exception_text(self, text: str) -> None:
        for marker in ("Errno", "Traceback", "urlopen", "Exception", "Error:", "<urlopen"):
            self.assertNotIn(marker, text)

    # -- ST-1 ------------------------------------------------------------------------
    def test_st1_ctrl_z_ten_times_never_deletes_an_asset(self) -> None:
        self.serve(template="platformer")
        before = _files(self.root / "assets")
        self.open("coin")
        self.b.click_element("#canvas")
        for _ in range(10):
            self.b.key("z", CTRL)
            time.sleep(0.15)
            self.settle()
        self.shot("st1_after_ten_undos")
        self.assertEqual(sorted(set(before) - set(_files(self.root / "assets"))), [])
        self.assertEqual([t for t in self.toasts() if "error" in t], [])
        self.assertTrue(self.b.evaluate("document.querySelector('#btn-undo').disabled"))
        self.assertEqual(self.b.evaluate(f"{M}.S.name"), "coin")

    # -- ST-2 ------------------------------------------------------------------------
    def test_st2_first_stroke_is_visible_and_erase_shows_the_checker(self) -> None:
        self.serve()
        self.live.request("POST", "/api/assets", {"name": "blank", "size": [32, 32]})
        self.open("blank")
        before = self.screen()
        backdrop = {self.screen_px(before, x, y) for x, y in ((2, 2), (3, 2), (2, 3), (3, 3), (28, 28), (29, 28))}
        self.assertGreaterEqual(len(backdrop), 2, "the default backdrop is not a checkerboard")
        self.paint([(8, 10), (20, 10)])
        img = self.screen()
        self.shot("st2_first_stroke")
        ink = self.screen_px(img, 14, 10)
        worst = min(_contrast(ink, bg) for bg in backdrop)
        self.assertGreaterEqual(worst, 3.0, f"first stroke {ink} vs backdrop {sorted(backdrop)}: {worst:.2f}:1")
        self.b.key("e")
        cx, cy = self.b.evaluate(f"{M}.pixelToClient(14, 10)")
        self.b.click(cx, cy)
        self.settle()
        erased = self.screen_px(self.screen(), 14, 10)
        self.assertTrue(any(max(abs(a - b) for a, b in zip(erased, bg)) <= 6 for bg in backdrop),
                        f"erased pixel shows {erased}, backdrop is {sorted(backdrop)}")

    # -- ST-3 ------------------------------------------------------------------------
    def test_st3_layout_type_and_reach(self) -> None:
        self.serve()
        self.live.request("POST", "/api/assets", {"name": "hero", "archetype": "knight_right"})
        self.open("hero")
        x, y, w, h = self.b.rect("#stage")
        share = (w * h) / (1280 * 800)
        self.shot("st3_1280x800")
        self.assertGreaterEqual(share, 0.55, f"stage is {share:.0%} of 1280x800")
        audit = self.b.style_audit("#app")
        pairs = sorted((p[0], p[1]) for p in audit["pairs"])
        self.assertLessEqual(len(pairs), 4, f"font size/family pairs: {pairs}")
        self.assertEqual(audit["low_contrast"], [], "text under 4.5:1")
        self.b.set_viewport(1366, 657)
        time.sleep(0.3)
        self.shot("st3_1366x657")
        self.assertEqual(self.b.evaluate(REACHABLE_JS), [], "controls not reachable at 1366x657")

    # -- ST-4 ------------------------------------------------------------------------
    def test_st4_play_zoom_and_pan(self) -> None:
        self.serve(template="platformer")
        self.open("hero")
        self.b.click_element('#insp-tabs [data-tab="ai"]')
        self.b.evaluate("document.activeElement && document.activeElement.blur()")
        clip = tuple(self.b.rect("#canvas"))
        self.b.key("Enter")
        time.sleep(0.2)
        frames = set()
        for _ in range(6):
            frames.add(self.b.screenshot(clip=clip))
            time.sleep(0.15)
        self.b.key("Enter")
        self.assertGreater(len(frames), 1, "Enter with the AI tab active did not animate the canvas")
        self.b.click_element("#btn-zoom-in")
        zoom = self.b.evaluate(f"{M}.S.view.zoom")
        self.b.click_element("#canvas")
        for key in "12345":
            self.b.key(key)
            time.sleep(0.1)
            self.assertEqual(self.b.evaluate(f"{M}.S.view.zoom"), zoom, f"mode key {key} changed the zoom")
        cx, cy = self.b.evaluate(f"{M}.pixelToClient(0, 0)")
        for _ in range(12):
            self.b.wheel(cx, cy, 4000, 4000)
        time.sleep(0.2)
        sx, sy, sw, sh = self.b.rect("#stage")
        w, h = self.b.evaluate(f"[{M}.S.detail.size[0], {M}.S.detail.size[1]]")
        (ax, ay), (bx, by) = self.b.evaluate(f"[{M}.pixelToClient(0, 0), {M}.pixelToClient({w - 1}, {h - 1})]")
        self.assertTrue(ax < sx + sw and bx > sx and ay < sy + sh and by > sy, "the sprite was panned off the stage")

    # -- ST-5 ------------------------------------------------------------------------
    def test_st5_job_status_ticks_and_dead_comfy_card_is_plain(self) -> None:
        comfy = ReadyComfy()
        self.addCleanup(comfy.close)
        self.serve(comfy_url=comfy.url)
        self.live.request("POST", "/api/assets", {"name": "hero", "archetype": "knight_right"})
        self.open("hero")
        self.b.click_element('#insp-tabs [data-tab="ai"]')
        self.b.wait_for("!document.querySelector('#btn-generate').disabled || !!document.querySelector('#ai-prompt')",
                        timeout=10)
        self.b.click_element("#ai-prompt")
        self.b.type_text("armored knight")
        n1 = self.b.evaluate("(() => { const b = document.querySelector('#opt-ai-n [data-n=\"1\"], #opt-ai-n button');"
                             " if (b) { b.click(); return true; } return false; })()")
        self.assertTrue(n1)
        comfy.hold.set()
        self.b.wait_for("!document.querySelector('#btn-generate').disabled", timeout=15)
        self.b.click_element("#btn-generate")
        texts: list[tuple[float, str]] = []
        t0 = time.monotonic()
        while time.monotonic() - t0 < 6.0:
            texts.append((time.monotonic(), self.b.evaluate("document.querySelector('#job-card').innerText")))
            time.sleep(0.2)
        self.shot("st5_job_running")
        comfy.hold.clear()
        changes = [t for (t, s), (_, prev) in zip(texts[1:], texts) if s != prev]
        gaps = [b - a for a, b in zip([t0, *changes], [*changes, texts[-1][0]])]
        self.assertTrue(changes, "the job status never changed")
        self.assertLessEqual(max(gaps), 2.0, f"status frozen for {max(gaps):.1f}s: {[s for _, s in texts][:3]}")
        self.b.wait_for("[...document.querySelectorAll('#tray .cand, #tray > *')].length > 0", timeout=20)

        # a dead backend: the card is a plain sentence, the technical text only inside Details
        comfy.close()
        self.b.evaluate("(() => { const d = document.querySelector('#job-error-details'); if (d) d.open = false; })()")
        self.b.wait_for("!document.querySelector('#btn-generate').disabled", timeout=15)
        self.b.click_element("#btn-generate")
        self.b.wait_for("(() => { const e = document.querySelector('#job-error'); return e && !e.hidden &&"
                        " e.getBoundingClientRect().height > 0; })()", timeout=20)
        self.shot("st5_error_card")
        shown = self.b.evaluate("(() => { const e = document.querySelector('#job-card').cloneNode(true);"
                                " e.querySelectorAll('details:not([open]) > :not(summary)').forEach((n) => n.remove());"
                                " return e.innerText; })()")
        self.assert_no_exception_text(shown)
        self.assertTrue(self.b.evaluate("!!document.querySelector('#btn-job-retry') &&"
                                        " document.querySelector('#btn-job-retry').getBoundingClientRect().height > 0"))

    # -- ST-6 ------------------------------------------------------------------------
    def test_st6_keyboard(self) -> None:
        self.serve()
        self.live.request("POST", "/api/assets", {"name": "hero", "archetype": "knight_right"})
        self.open("hero")
        state = "(() => { const b = document.querySelector('#tg-mirror'); return [b.getAttribute('aria-pressed'), b.className]; })()"
        before = self.b.evaluate(state)
        view = self.b.evaluate(f"JSON.stringify({M}.S.view)")
        self.b.evaluate("document.querySelector('#tg-mirror').focus()")
        self.b.key(" ")
        time.sleep(0.2)
        self.assertNotEqual(self.b.evaluate(state), before, "Space on the focused Mirror toggle did nothing")
        self.assertEqual(self.b.evaluate(f"JSON.stringify({M}.S.view)"), view, "Space panned instead")
        self.b.click_element("#canvas")
        self.b.key("a", CTRL)
        time.sleep(0.2)
        self.assertEqual(self.b.evaluate("String(window.getSelection())"), "", "Ctrl+A selected page text")
        self.assertTrue(self.b.evaluate(f"!!{M}.S.sel"), "Ctrl+A did not select the canvas")
        self.b.key("Escape")
        for i in range(5):
            self.paint([(2 + i, 1)])
        self.b.click_element("#canvas")
        most = 0
        for _ in range(5):
            self.b.key("z", CTRL)
            time.sleep(0.05)
            most = max(most, len(self.toasts()))
        self.settle()
        most = max(most, len(self.toasts()))
        self.assertLessEqual(most, 1, "five Ctrl+Z showed more than one notice")

    # -- ST-7 ------------------------------------------------------------------------
    def test_st7_blank_asset_shows_no_red(self) -> None:
        self.serve()
        self.live.request("POST", "/api/assets", {"name": "blank", "size": [24, 24]})
        self.open("blank")
        self.b.click_element('#insp-tabs [data-tab="lint"]')
        time.sleep(0.3)
        self.shot("st7_blank_checks")
        self.assertEqual(self.b.evaluate("document.querySelector('#lint-badge').dataset.state"), "empty")
        self.assertEqual(self.b.evaluate(RED_JS % json.dumps("#pane-lint")), [])
        self.assertTrue(self.b.evaluate("(() => { const m = document.querySelector('#meter-iou');"
                                        " return !m || m.hidden || m.getBoundingClientRect().height === 0; })()"),
                        "pose meters shown for an asset without a draft")

    # -- review screens (plan section 8, item 7) ------------------------------------------
    @unittest.skipUnless(os.environ.get("MODE8_GUI_SHOTS"), "set MODE8_GUI_SHOTS=<dir> to write the review screens")
    def test_review_screens(self) -> None:
        """Landing, drawing, generate, error and export at 1280x800 and 1366x657, into $MODE8_GUI_SHOTS."""
        comfy = ReadyComfy()
        self.addCleanup(comfy.close)
        self.serve(comfy_url=comfy.url, template="platformer")
        studio = self.live.app.state.studio
        for vw, vh in ((1280, 800), (1366, 657)):
            tag = f"{vw}x{vh}"
            self.b.set_viewport(vw, vh)
            self.b.goto(f"http://127.0.0.1:{self.live.port}/?token={TOKEN}&selftest=1")
            self.b.wait_for(f"!!{M}", timeout=15)
            self.b.evaluate(f"{M}.ready", timeout=30)
            time.sleep(0.4)
            self.shot(f"review_{tag}_1_landing")
            self.open("hero")
            self.paint([(3, 30), (12, 30)])
            self.shot(f"review_{tag}_2_drawing")
            self.b.click_element('#insp-tabs [data-tab="ai"]')
            self.b.click_element("#ai-prompt")
            self.b.type_text("armored knight with a red plume")
            comfy.hold.set()
            self.b.wait_for("!document.querySelector('#btn-generate').disabled", timeout=15)
            self.b.click_element("#btn-generate")
            time.sleep(2.5)
            self.b.evaluate("document.querySelector('#job-card') && document.querySelector('#job-card')"
                            ".scrollIntoView({block: 'center'})")
            self.shot(f"review_{tag}_3_generate")
            comfy.hold.clear()
            try:
                self.b.wait_for("document.querySelectorAll('#tray .cand').length > 0", timeout=30)
            except Exception:  # noqa: BLE001 - still capture what the page shows
                pass
            self.shot(f"review_{tag}_3b_candidates")
            studio.jobs.comfy_url = studio.comfy_url = "http://127.0.0.1:9"  # the backend "dies"
            self.b.click_element("#btn-generate")
            try:
                self.b.wait_for("(() => { const e = document.querySelector('#job-error');"
                                " return e && !e.hidden && e.getBoundingClientRect().height > 0; })()", timeout=20)
            except Exception:  # noqa: BLE001 - still capture what the page shows
                pass
            self.b.evaluate("document.querySelector('#job-card') && document.querySelector('#job-card')"
                            ".scrollIntoView({block: 'center'})")
            self.shot(f"review_{tag}_4_error")
            studio.jobs.comfy_url = studio.comfy_url = comfy.url
            self.b.click_element('#insp-tabs [data-tab="export"]')
            self.b.click_element("#btn-export")
            try:
                self.b.wait_for("(() => { const e = document.querySelector('#export-out');"
                                " return e && !e.hidden && e.textContent.trim().length > 0; })()", timeout=30)
            except Exception:  # noqa: BLE001
                pass
            self.shot(f"review_{tag}_5_export")

    # -- ST-8 ------------------------------------------------------------------------
    def test_st8_tray_shows_the_pin_count_before_accept(self) -> None:
        comfy = ReadyComfy()
        self.addCleanup(comfy.close)
        self.serve(comfy_url=comfy.url)
        d = self.live.request("POST", "/api/assets", {"name": "hero", "archetype": "knight_right"})
        w, h = d["size"]
        pts = [(x, 3) for x in range(4, 11)]
        self.live.request("PUT", "/api/assets/hero/pixels/pins", {
            "width": w, "height": h, "rgba_b64": base64.b64encode(_pins_image(w, h, pts).tobytes()).decode()})
        self.open("hero")
        self.b.click_element('#insp-tabs [data-tab="ai"]')
        self.b.click_element("#ai-prompt")
        self.b.type_text("armored knight")
        self.b.wait_for("!document.querySelector('#btn-generate').disabled", timeout=15)
        self.b.click_element("#btn-generate")
        self.b.wait_for("document.querySelectorAll('#tray .cand').length > 0", timeout=30)
        self.shot("st8_tray")
        text = self.b.evaluate("[...document.querySelectorAll('#tray .cand-pins')].map((e) => e.textContent).join(' | ')")
        self.assertIn(str(len(pts)), text, f"tray pin note: {text!r}")
        self.assertTrue(self.b.evaluate("!!document.querySelector('#tray .cand-clear-pins')"))


if __name__ == "__main__":
    unittest.main()
