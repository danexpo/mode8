"""Background ComfyUI generation / inpaint jobs for ``mode8 studio``.

Jobs run in worker threads (ComfyUI calls are blocking HTTP) and report progress through an
``on_event(event: dict)`` callback. When an asyncio loop is bound with :meth:`JobManager.bind_loop`
the callback is scheduled on that loop thread-safely (coroutine functions are awaited there), so a
Starlette app can broadcast job events to its WebSocket clients.

Every job keeps its candidates under ``<project>/.mode8/candidates/<job_id>/`` (already git-ignored
by ``init_project``). A candidate only becomes the asset master when it is explicitly accepted
(:meth:`JobManager.accept_candidate`), which re-applies the asset's pinned pixels and goes through
the journaled :meth:`Mode8Project.save_master`, so acceptance is undoable like any other edit.
"""
from __future__ import annotations

import asyncio
import copy
import inspect
import json
import os
import threading
import time
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import numpy as np
from PIL import Image

from .. import gen
from ..inpaint import INPAINT_PRESETS, inpaint_region, region_mask_array
from ..lint import lint_image
from ..parts import apply_pinned_pixels, pin_array
from ..pixelize import load_palette, resolve_palette
from ..project import Mode8Project

JOB_KINDS = ("gen", "inpaint")
JOB_STATUSES = ("queued", "running", "completed", "failed", "cancelled")
TERMINAL_STATUSES = frozenset({"completed", "failed", "cancelled"})
MAX_CANDIDATES = 8

EventFn = Callable[[dict], Any]


class JobCancelled(Exception):
    """Raised inside a worker (via the progress callback) once its job was cancelled."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _new_job_id() -> str:
    return f"{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S')}-{uuid.uuid4().hex[:10]}"


def project_palette_path(project: Mode8Project, palette: str | None) -> str | None:
    """Resolve a palette name/path: project ``palettes/<name>.gpl`` first, then bundled palettes."""
    if not palette:
        return None
    stem = os.path.basename(str(palette))
    stem = stem[:-4] if stem.lower().endswith(".gpl") else stem
    local = project.root / "palettes" / f"{stem}.gpl"
    try:
        if local.is_file() and project.resolve_path(f"palettes/{stem}.gpl") == local.resolve():
            return str(local)
    except ValueError:
        pass
    try:
        return resolve_palette(stem)
    except FileNotFoundError as exc:
        raise ValueError(str(exc)) from None


def asset_palette_path(project: Mode8Project, asset: str) -> str | None:
    sidecar = project._read_sidecar(asset)
    pal = sidecar.get("palette") or project.load_config().get("default_palette")
    try:
        return project_palette_path(project, pal)
    except ValueError:
        return None


class JobManager:
    """Thread-pooled ComfyUI ``gen`` / ``inpaint`` jobs with event callbacks."""

    def __init__(
        self,
        on_event: EventFn | None = None,
        comfy_url: str | None = None,
        max_workers: int = 2,
        timeout_s: float = 600.0,
        poll_interval: float = 1.0,
        loop: asyncio.AbstractEventLoop | None = None,
    ) -> None:
        self.on_event = on_event
        self.comfy_url = comfy_url.rstrip("/") if comfy_url else None
        self.timeout_s = float(timeout_s)
        self.poll_interval = float(poll_interval)
        self._loop = loop
        self._lock = threading.RLock()
        self._jobs: dict[str, dict] = {}
        self._private: dict[str, dict] = {}
        self._pool = ThreadPoolExecutor(max_workers=max(1, int(max_workers)), thread_name_prefix="mode8-job")

    # -- events ------------------------------------------------------------
    def bind_loop(self, loop: asyncio.AbstractEventLoop | None) -> None:
        self._loop = loop

    def _emit(self, event: dict) -> None:
        cb = self.on_event
        if cb is None:
            return
        loop = self._loop
        try:
            if loop is not None and not loop.is_closed() and loop.is_running():
                if inspect.iscoroutinefunction(cb):
                    asyncio.run_coroutine_threadsafe(cb(event), loop)
                else:
                    loop.call_soon_threadsafe(cb, event)
            elif not inspect.iscoroutinefunction(cb):
                cb(event)
        except Exception:  # noqa: BLE001 - an event sink must never break a job
            pass

    def _event(self, etype: str, job_id: str) -> None:
        job = self.get_job(job_id)
        if job is not None:
            self._emit({"type": etype, "job_id": job_id, "job": job})

    # -- bookkeeping ------------------------------------------------------------
    def _update(self, job_id: str, **fields: Any) -> dict:
        with self._lock:
            job = self._jobs[job_id]
            job.update(fields)
            job["updated_at"] = _now()
            return copy.deepcopy(job)

    def get_job(self, job_id: str) -> dict | None:
        with self._lock:
            job = self._jobs.get(job_id)
            return copy.deepcopy(job) if job is not None else None

    def list_jobs(self) -> list[dict]:
        with self._lock:
            return [copy.deepcopy(j) for j in sorted(self._jobs.values(), key=lambda j: j["created_at"])]

    def candidate_path(self, job_id: str, index: int) -> Path | None:
        with self._lock:
            priv = self._private.get(job_id)
            if priv is None:
                return None
            p = priv["files"].get(int(index))
        return p if p is not None and p.is_file() else None

    def _is_cancelled(self, job_id: str) -> bool:
        with self._lock:
            return self._jobs[job_id]["status"] == "cancelled"

    # -- job creation --------------------------------------------------------------
    def _validate_common(self, project: Mode8Project, asset_name: str, prompt: str, preset: str,
                         n: int, presets: tuple[str, ...]) -> int:
        project._require_asset(asset_name)
        if not isinstance(prompt, str) or not prompt.strip():
            raise ValueError("prompt must be a non-empty string")
        if preset not in presets:
            raise ValueError(f"unknown preset {preset!r}; expected one of {presets}")
        n = int(n)
        if not 1 <= n <= MAX_CANDIDATES:
            raise ValueError(f"n must be in 1..{MAX_CANDIDATES}, got {n}")
        return n

    def _register(self, project: Mode8Project, kind: str, asset_name: str, params: dict) -> str:
        job_id = _new_job_id()
        cand_dir = project.candidate_dir(job_id)
        job = {
            "job_id": job_id,
            "kind": kind,
            "asset": asset_name,
            "status": "queued",
            "progress": 0.0,
            "message": "queued",
            "candidates": [],
            "result": None,
            "error": None,
            "params": params,
            "candidates_dir": project.rel(cand_dir),
            "created_at": _now(),
            "updated_at": _now(),
        }
        with self._lock:
            self._jobs[job_id] = job
            self._private[job_id] = {"project": project, "dir": cand_dir, "files": {}}
        return job_id

    def start_gen_job(
        self,
        project: Mode8Project,
        asset_name: str,
        prompt: str,
        preset: str = "kleinedit",
        n: int = 3,
        seed: int | None = None,
        outline_black: bool = True,
        use_draft: bool = True,
        ref_asset: str | None = None,
    ) -> dict:
        n = self._validate_common(project, asset_name, prompt, preset, n, gen.PRESETS)
        d = project.asset_dir(asset_name)
        draft = d / "draft.png" if use_draft and (d / "draft.png").is_file() else None
        if draft is None and preset in ("kleinedit", "zctrl"):
            master = Image.open(d / "master.png").convert("RGBA")
            if not (np.asarray(master)[..., 3] >= 128).any():
                raise ValueError(f"preset {preset!r} needs a pose draft: the asset has no draft.png and an empty master")
        ref = None
        if ref_asset:
            ref = project._require_asset(ref_asset) / "master.png"
        params = {"prompt": prompt, "preset": preset, "n": n, "seed": None if seed is None else int(seed),
                  "outline_black": bool(outline_black), "use_draft": bool(use_draft), "ref_asset": ref_asset}
        job_id = self._register(project, "gen", asset_name, params)
        self._pool.submit(self._run, job_id, self._work_gen, draft, ref)
        self._event("job_progress", job_id)
        return self.get_job(job_id)

    def start_inpaint_job(
        self,
        project: Mode8Project,
        asset_name: str,
        prompt: str,
        mask_im: Image.Image | np.ndarray,
        preset: str = "kleinedit",
        n: int = 3,
        seed: int | None = None,
        respect_pins: bool = True,
        outline_black: bool = True,
    ) -> dict:
        n = self._validate_common(project, asset_name, prompt, preset, n, INPAINT_PRESETS)
        d = project.asset_dir(asset_name)
        with Image.open(d / "master.png") as im:
            size = im.size
        mask = region_mask_array(mask_im, size)
        if not mask.any():
            raise ValueError("mask is empty: paint the region to regenerate")
        params = {"prompt": prompt, "preset": preset, "n": n, "seed": None if seed is None else int(seed),
                  "respect_pins": bool(respect_pins), "outline_black": bool(outline_black),
                  "masked_pixels": int(mask.sum())}
        job_id = self._register(project, "inpaint", asset_name, params)
        mask_path = self._private[job_id]["dir"] / "mask.png"
        mask_img = np.zeros((size[1], size[0]), dtype=np.uint8)
        mask_img[mask] = 255
        Image.fromarray(mask_img, "L").save(mask_path)
        self._pool.submit(self._run, job_id, self._work_inpaint, mask)
        self._event("job_progress", job_id)
        return self.get_job(job_id)

    # -- workers -----------------------------------------------------------------
    def _run(self, job_id: str, work: Callable, *args: Any) -> None:
        if self._is_cancelled(job_id):
            return
        self._update(job_id, status="running", message="starting", progress=0.01)
        self._event("job_progress", job_id)
        try:
            if self.comfy_url:
                os.environ["COMFY_URL"] = self.comfy_url
            result = work(job_id, *args)
        except JobCancelled:
            return
        except Exception as exc:  # noqa: BLE001 - surfaced to the client as job_error
            if self._is_cancelled(job_id):
                return
            self._update(job_id, status="failed", error=f"{type(exc).__name__}: {exc}", message="failed")
            self._event("job_error", job_id)
            return
        if self._is_cancelled(job_id):
            return
        self._update(job_id, status="completed", progress=1.0, message="completed", result=result)
        self._event("job_complete", job_id)

    def _progress_fn(self, job_id: str, total_steps: int) -> Callable[[dict], None]:
        done = [0]

        def on_progress(ev: dict) -> None:
            if self._is_cancelled(job_id):
                raise JobCancelled(job_id)
            done[0] += 1
            frac = min(0.97, 0.02 + 0.95 * done[0] / max(1, total_steps))
            name = ev.get("event", "progress")
            idx = ev.get("index")
            msg = f"{name} candidate {idx}" if idx is not None else name
            self._update(job_id, progress=round(frac, 4), message=msg)
            self._event("job_progress", job_id)

        return on_progress

    def _priv(self, job_id: str) -> dict:
        with self._lock:
            return self._private[job_id]

    def _work_gen(self, job_id: str, draft: Path | None, ref: Path | None) -> dict:
        job = self.get_job(job_id)
        priv = self._priv(job_id)
        project: Mode8Project = priv["project"]
        cdir: Path = priv["dir"]
        p = job["params"]
        asset = job["asset"]
        master_path = project.asset_dir(asset) / "master.png"
        with Image.open(master_path) as im:
            size = im.size
        draft_path = str(draft) if draft is not None else None
        tmp_draft = None
        if draft_path is None and p["preset"] in ("kleinedit", "zctrl"):
            from ..anim import _strip_outline

            tmp_draft = cdir / "draft_from_master.png"
            _strip_outline(Image.open(master_path)).save(tmp_draft)
            draft_path = str(tmp_draft)
        palette = asset_palette_path(project, asset)
        if palette is None:
            raise ValueError(f"asset {asset!r} has no resolvable palette")
        res = gen.generate_asset(
            p["prompt"], str(cdir / "best.png"), palette, preset=p["preset"], draft_path=draft_path,
            ref_path=str(ref) if ref is not None else None, size=size, n=p["n"], seed=p["seed"],
            outline_black=p["outline_black"], keep_candidates=str(cdir),
            on_progress=self._progress_fn(job_id, 3 * p["n"]),
            timeout_s=self.timeout_s, poll_interval=self.poll_interval,
        )
        cands = []
        for c in res["candidates"]:
            idx = int(c["index"])
            path = cdir / f"cand_{idx}.png"
            with self._lock:
                priv["files"][idx] = path
            cands.append(self._cand_entry(job_id, c, idx))
        self._update(job_id, candidates=cands)
        return self._summarize(project, res, cdir)

    def _work_inpaint(self, job_id: str, mask: np.ndarray) -> dict:
        job = self.get_job(job_id)
        priv = self._priv(job_id)
        project: Mode8Project = priv["project"]
        cdir: Path = priv["dir"]
        p = job["params"]
        asset = job["asset"]
        d = project.asset_dir(asset)
        master = Image.open(d / "master.png").convert("RGBA")
        pins = None
        if p["respect_pins"] and (d / "pins.png").is_file():
            pins = Image.open(d / "pins.png").convert("RGBA")
            if pins.size != master.size:
                pins = None
        palette = asset_palette_path(project, asset)
        if palette is None:
            raise ValueError(f"asset {asset!r} has no resolvable palette")
        res = inpaint_region(
            master, mask, p["prompt"], palette, out_path=str(cdir / "best.png"), pin_mask=pins,
            preset=p["preset"], n=p["n"], seed=p["seed"], outline_black=p["outline_black"],
            keep_candidates=str(cdir), timeout_s=self.timeout_s, poll_interval=self.poll_interval,
            on_progress=self._progress_fn(job_id, 4 * p["n"]),
        )
        cands = []
        for c in res["candidates"]:
            idx = int(c["index"])
            path = cdir / f"inpaint_{idx}.png"
            with self._lock:
                priv["files"][idx] = path
            cands.append(self._cand_entry(job_id, c, idx))
        self._update(job_id, candidates=cands)
        return self._summarize(project, res, cdir)

    def _cand_entry(self, job_id: str, c: dict, idx: int) -> dict:
        entry = {k: v for k, v in c.items() if k not in ("file", "raw_file")}
        entry["index"] = idx
        entry["url"] = f"/api/jobs/{job_id}/candidate/{idx}"
        return entry

    @staticmethod
    def _summarize(project: Mode8Project, res: dict, cdir: Path) -> dict:
        def _rel(v: Any) -> Any:
            if isinstance(v, str) and v:
                try:
                    return project.rel(Path(v))
                except ValueError:
                    return None
            return v

        out = {}
        for k, v in res.items():
            if k == "candidates":
                continue
            if k in ("out", "keep_candidates", "sheet", "workflow", "palette"):
                out[k] = _rel(v) if k != "workflow" else (os.path.basename(v) if v else v)
            else:
                out[k] = v
        out["candidates_dir"] = project.rel(cdir)
        json.dumps(out)  # must stay JSON-serializable
        return out

    # -- control -------------------------------------------------------------------
    def cancel_job(self, job_id: str) -> dict:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                raise LookupError(f"unknown job {job_id!r}")
            if job["status"] in TERMINAL_STATUSES:
                return copy.deepcopy(job)
            was_running = job["status"] == "running"
        interrupted = False
        if was_running:
            interrupted = self._interrupt_comfy()
        self._update(job_id, status="cancelled", message="cancelled", error=None,
                     result={"interrupted": interrupted})
        self._event("job_progress", job_id)
        return self.get_job(job_id)

    def _interrupt_comfy(self) -> bool:
        url = (self.comfy_url or os.environ.get("COMFY_URL") or "http://127.0.0.1:8188").rstrip("/")
        try:
            req = urllib.request.Request(url + "/interrupt", b"{}", {"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=3) as resp:
                resp.read()
            return True
        except Exception:  # noqa: BLE001 - best effort only
            return False

    def accept_candidate(
        self,
        job_id: str,
        index: int | None = None,
        expected_sha256: str | None = None,
        actor: str = "human",
    ) -> dict:
        """Promote a candidate to ``master.png`` (pinned pixels re-applied), journaled & undoable."""
        job = self.get_job(job_id)
        if job is None:
            raise LookupError(f"unknown job {job_id!r}")
        if job["status"] != "completed":
            raise ValueError(f"job {job_id} is {job['status']}, only completed jobs can be accepted")
        if index is None:
            index = (job.get("result") or {}).get("chosen_index")
        if index is None:
            raise ValueError("no candidate index given and the job has no chosen candidate")
        index = int(index)
        path = self.candidate_path(job_id, index)
        if path is None:
            raise FileNotFoundError(f"candidate {index} of job {job_id} not found")
        project: Mode8Project = self._priv(job_id)["project"]
        asset = job["asset"]
        d = project.asset_dir(asset)
        with Image.open(path) as im:
            cand = im.convert("RGBA")
        current = Image.open(d / "master.png").convert("RGBA")
        pinned_preserved = 0
        if (d / "pins.png").is_file() and cand.size == current.size:
            with Image.open(d / "pins.png") as pm:
                pins_im = pm.convert("RGBA")
            if pins_im.size == cand.size:
                cand = apply_pinned_pixels(cand, current, pins_im)
                pinned_preserved = int(pin_array(pins_im, cand.size).sum())
        cmeta = next((c for c in job["candidates"] if c.get("index") == index), {})
        p = job["params"]
        patch = {"prompt": p["prompt"], "preset": p["preset"], "seed": cmeta.get("seed", p.get("seed")),
                 "job": {"job_id": job_id, "kind": job["kind"], "index": index}}
        saved = project.save_master(asset, cand, expected_sha256=expected_sha256, actor=actor,
                                    op=f"accept_{job['kind']}", provenance_patch=patch)
        palette = asset_palette_path(project, asset)
        lint = lint_image(cand, palette=load_palette(palette) if palette else None, file_label="master.png")
        self._update(job_id, message=f"accepted candidate {index}", accepted_index=index)
        self._event("job_progress", job_id)
        return {"ok": True, "job_id": job_id, "index": index, "sha256": saved["sha256"],
                "previous_sha256": saved["previous_sha256"], "pinned_pixels_preserved": pinned_preserved,
                "lint": lint}

    def shutdown(self, wait: bool = False) -> None:
        with self._lock:
            active = [j for j, job in self._jobs.items() if job["status"] not in TERMINAL_STATUSES]
        for j in active:
            with self._lock:
                self._jobs[j]["status"] = "cancelled"
                self._jobs[j]["message"] = "server shutting down"
        self._pool.shutdown(wait=wait, cancel_futures=True)


def wait_for_job(manager: JobManager, job_id: str, timeout: float = 30.0, interval: float = 0.02) -> dict:
    """Block until a job reaches a terminal status (testing / scripting helper)."""
    deadline = time.monotonic() + timeout
    while True:
        job = manager.get_job(job_id)
        if job is None:
            raise LookupError(job_id)
        if job["status"] in TERMINAL_STATUSES:
            return job
        if time.monotonic() > deadline:
            raise TimeoutError(f"job {job_id} still {job['status']} after {timeout}s")
        time.sleep(interval)
