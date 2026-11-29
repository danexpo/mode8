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
import urllib.error
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import numpy as np
from PIL import Image

from ..errors import InputError, NotFoundError, failure_info
from .. import gen
from ..inpaint import INPAINT_PRESETS, inpaint_region, region_mask_array
from ..lint import lint_image
from ..parts import apply_pinned_pixels, pin_array
from ..pixelize import DITHERS, METRICS, load_palette, resolve_palette
from ..project import ConflictError, Mode8Project, atomic_write_bytes, sha256_file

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
    return resolve_palette(stem)


def auto_palette_gpl(colors: list[tuple[int, int, int]], title: str) -> bytes:
    """A GIMP ``.gpl`` palette of `colors` (``#000000`` stays the implicit outline color)."""
    safe_title = "".join(ch if ch.isprintable() else " " for ch in title)
    lines = ["GIMP Palette", f"Name: {safe_title}", "Columns: 0",
             "# Derived from an accepted Auto Colors candidate (#000000 reserved for the outline)."]
    lines += [f"{r:3d} {g:3d} {b:3d}\tColor {i + 1}" for i, (r, g, b) in enumerate(colors)]
    return ("\n".join(lines) + "\n").encode("utf-8")


def asset_palette_path(project: Mode8Project, asset: str) -> str | None:
    sidecar = project._read_sidecar(asset)
    pal = sidecar.get("palette") or project.load_config().get("default_palette")
    try:
        return project_palette_path(project, pal)
    except ValueError:
        return None


def _close_http_error(exc: BaseException) -> None:
    """Close the response body an ``HTTPError`` carries (avoids a ResourceWarning leak)."""
    if isinstance(exc, urllib.error.HTTPError):
        exc.close()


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

    def _transition(self, job_id: str, allowed_from: tuple[str, ...] | frozenset[str] | set[str],
                    **fields: Any) -> bool:
        """Atomically update a job only if its current status is in ``allowed_from``.

        Every status change goes through here, so e.g. a late cancel can never
        overwrite ``completed`` and a worker can never flip ``cancelled`` back to
        ``running``. Returns whether the update was applied.
        """
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None or job["status"] not in allowed_from:
                return False
            job.update(fields)
            job["updated_at"] = _now()
            return True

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
            raise InputError("prompt must be a non-empty string")
        if preset not in presets:
            raise InputError(f"unknown preset {preset!r}; expected one of {presets}")
        n = int(n)
        if not 1 <= n <= MAX_CANDIDATES:
            raise InputError(f"n must be in 1..{MAX_CANDIDATES}, got {n}")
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
            "failure": None,
            "params": params,
            "candidates_dir": project.rel(cand_dir),
            "created_at": _now(),
            "updated_at": _now(),
        }
        with self._lock:
            self._jobs[job_id] = job
            self._private[job_id] = {"project": project, "dir": cand_dir, "files": {},
                                     "prompt_ids": [], "finished_prompt_ids": set()}
        return job_id

    def start_gen_job(
        self,
        project: Mode8Project,
        asset_name: str,
        prompt: str,
        preset: str | None = "kleinedit",
        n: int = 3,
        seed: int | None = None,
        outline_black: bool | None = True,
        use_draft: bool = True,
        ref_asset: str | None = None,
        art_type: str | None = None,
        colors: int | None = None,
        metric: str | None = None,
        dither: str | None = None,
        tile_x: bool | None = None,
        tile_y: bool | None = None,
        bg: str | None = None,
    ) -> dict:
        prof = gen._art_profile(art_type or None)
        if not preset:
            preset = prof["preset"] if prof else "kleinedit"
        n = self._validate_common(project, asset_name, prompt, preset, n, gen.PRESETS)
        if colors is not None:
            if isinstance(colors, bool) or int(colors) < 1:
                raise InputError(f"colors must be >= 1, got {colors!r}")
            colors = int(colors)
        if metric is not None and metric not in METRICS:
            raise InputError(f"unknown metric {metric!r}; expected one of {METRICS}")
        if dither is not None and dither not in DITHERS:
            raise InputError(f"unknown dither {dither!r}; expected one of {DITHERS}")
        if bg is not None and bg not in gen.BG_MODES:
            raise InputError(f"unknown bg {bg!r}; expected one of {gen.BG_MODES}")
        if colors is None and asset_palette_path(project, asset_name) is None:
            raise InputError(f"asset {asset_name!r} has no resolvable palette; pass colors=N for an auto palette")
        draft_p = project.resolve_path(f"assets/{asset_name}/draft.png")
        draft = draft_p if use_draft and preset in ("kleinedit", "zctrl") and draft_p.is_file() else None
        if draft is None and preset in ("kleinedit", "zctrl"):
            with Image.open(project.resolve_path(f"assets/{asset_name}/master.png")) as im:
                master = im.convert("RGBA")
            if not (np.asarray(master)[..., 3] >= 128).any():
                raise InputError(f"preset {preset!r} needs a pose draft: the asset has no draft.png and an empty master")
        ref = None
        if ref_asset:
            project._require_asset(ref_asset)
            ref = project.resolve_path(f"assets/{ref_asset}/master.png")
        params = {"prompt": prompt, "preset": preset, "n": n, "seed": None if seed is None else int(seed),
                  "outline_black": None if outline_black is None else bool(outline_black),
                  "use_draft": bool(use_draft), "ref_asset": ref_asset, "art_type": art_type or None,
                  "colors": colors, "metric": metric, "dither": dither,
                  "tile_x": None if tile_x is None else bool(tile_x),
                  "tile_y": None if tile_y is None else bool(tile_y), "bg": bg}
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
        with Image.open(project.resolve_path(f"assets/{asset_name}/master.png")) as im:
            size = im.size
        mask = region_mask_array(mask_im, size)
        if not mask.any():
            raise InputError("mask is empty: paint the region to regenerate")
        if respect_pins:
            pins_path = project.resolve_path(f"assets/{asset_name}/pins.png")
            if pins_path.is_file():
                with Image.open(pins_path) as pm:
                    pins_im = pm.convert("RGBA")
                if pins_im.size == size:
                    pins = pin_array(pins_im, size)
                    if pins is not None and not (mask & ~pins).any():
                        raise InputError("every masked pixel is pinned")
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
        if not self._transition(job_id, ("queued",), status="running", message="starting", progress=0.01):
            return  # cancelled (or shut down) before the worker picked it up
        self._event("job_progress", job_id)
        try:
            if self.comfy_url:
                os.environ["COMFY_URL"] = self.comfy_url
            result = work(job_id, *args)
        except (JobCancelled, gen.GenerationCancelled):
            return
        except Exception as exc:  # noqa: BLE001 - surfaced to the client as job_error
            if self._transition(job_id, ("running",), status="failed",
                                failure=failure_info(exc), message="failed"):
                self._event("job_error", job_id)
            return
        if self._transition(job_id, ("running",), status="completed", progress=1.0, message="completed",
                            result=result):
            self._event("job_complete", job_id)

    def _progress_fn(self, job_id: str, total_steps: int) -> Callable[[dict], None]:
        done = [0]

        def on_progress(ev: dict) -> None:
            name = ev.get("event", "progress")
            pid = ev.get("prompt_id")
            if isinstance(pid, str) and pid:
                # Record before the cancel check: a just-submitted prompt must be
                # known so a cancel can still dequeue it.
                with self._lock:
                    priv = self._private.get(job_id)
                    if priv is not None:
                        if name == "submitted":
                            if pid not in priv["prompt_ids"]:
                                priv["prompt_ids"].append(pid)
                        elif name in ("rendered", "failed"):
                            priv["finished_prompt_ids"].add(pid)
            done[0] += 1
            frac = min(0.97, 0.02 + 0.95 * done[0] / max(1, total_steps))
            idx = ev.get("index")
            msg = f"{name} candidate {idx}" if idx is not None else name
            if not self._transition(job_id, ("running",), progress=round(frac, 4), message=msg):
                raise JobCancelled(job_id)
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
        master_path = project.resolve_path(f"assets/{asset}/master.png")
        with Image.open(master_path) as im:
            size = im.size
        draft_path = str(draft) if draft is not None else None
        tmp_draft = None
        if draft_path is None and p["preset"] in ("kleinedit", "zctrl"):
            from ..anim import _strip_outline

            tmp_draft = cdir / "draft_from_master.png"
            with Image.open(master_path) as im:
                _strip_outline(im.convert("RGBA")).save(tmp_draft)
            draft_path = str(tmp_draft)
        colors = p.get("colors")
        palette = None if colors is not None else asset_palette_path(project, asset)
        if palette is None and colors is None:
            raise InputError(f"asset {asset!r} has no resolvable palette")
        res = gen.generate_asset(
            p["prompt"], str(cdir / "best.png"), palette, preset=p["preset"], draft_path=draft_path,
            ref_path=str(ref) if ref is not None else None, size=size, n=p["n"], seed=p["seed"],
            outline_black=p["outline_black"], keep_candidates=str(cdir),
            on_progress=self._progress_fn(job_id, 3 * p["n"]),
            timeout_s=self.timeout_s, poll_interval=self.poll_interval,
            should_cancel=lambda: self._is_cancelled(job_id),
            art_type=p.get("art_type"), colors=colors, metric=p.get("metric"), dither=p.get("dither"),
            tile_x=p.get("tile_x"), tile_y=p.get("tile_y"), bg=p.get("bg"),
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
        with Image.open(project.resolve_path(f"assets/{asset}/master.png")) as im:
            master = im.convert("RGBA")
        pins = None
        pins_path = project.resolve_path(f"assets/{asset}/pins.png")
        if p["respect_pins"] and pins_path.is_file():
            with Image.open(pins_path) as pm:
                pins = pm.convert("RGBA")
            if pins.size != master.size:
                pins = None
        palette = asset_palette_path(project, asset)
        if palette is None:
            raise InputError(f"asset {asset!r} has no resolvable palette")
        res = inpaint_region(
            master, mask, p["prompt"], palette, out_path=str(cdir / "best.png"), pin_mask=pins,
            preset=p["preset"], n=p["n"], seed=p["seed"], outline_black=p["outline_black"],
            keep_candidates=str(cdir), timeout_s=self.timeout_s, poll_interval=self.poll_interval,
            on_progress=self._progress_fn(job_id, 4 * p["n"]),
            should_cancel=lambda: self._is_cancelled(job_id),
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
        """Cancel a queued/running job, then dequeue (and only if needed interrupt) its ComfyUI prompts.

        The status flips to ``cancelled`` atomically *first*, so a worker that
        finishes concurrently can no longer mark the job completed. Only this
        job's still-pending prompts are deleted from the ComfyUI queue, and
        ``/interrupt`` is sent only when ComfyUI is currently executing one of
        *this* job's prompts, so a concurrent job is never killed.
        """
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                raise NotFoundError(f"unknown job {job_id!r}", job_id=job_id)
            prior = job["status"]
            if not self._transition(job_id, ("queued", "running"), status="cancelled", message="cancelled",
                                    failure=None):
                return copy.deepcopy(job)
            priv = self._private.get(job_id) or {}
            own = list(priv.get("prompt_ids", []))
            pending = [pid for pid in own if pid not in priv.get("finished_prompt_ids", set())]
        dequeued = False
        interrupted = False
        if pending:
            dequeued = self._comfy_post("/queue", {"delete": pending})
        if prior == "running" and pending:
            running = self._comfy_running_prompt_ids()
            if running & set(pending):
                interrupted = self._comfy_post("/interrupt", {})
        self._update(job_id, result={"interrupted": interrupted, "dequeued": pending if dequeued else []})
        self._event("job_progress", job_id)
        return self.get_job(job_id)

    def _comfy_base(self) -> str:
        return (self.comfy_url or os.environ.get("COMFY_URL") or "http://127.0.0.1:8188").rstrip("/")

    def _comfy_post(self, path: str, body: dict) -> bool:
        try:
            req = urllib.request.Request(self._comfy_base() + path, json.dumps(body).encode("utf-8"),
                                         {"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=3) as resp:
                resp.read()
            return True
        except Exception as exc:  # noqa: BLE001 - best effort only
            _close_http_error(exc)
            return False

    def _comfy_running_prompt_ids(self) -> set[str]:
        """Prompt ids ComfyUI is executing right now (``GET /queue`` ``queue_running``)."""
        try:
            with urllib.request.urlopen(self._comfy_base() + "/queue", timeout=3) as resp:
                data = json.loads(resp.read())
        except Exception as exc:  # noqa: BLE001 - unknown -> assume none of ours
            _close_http_error(exc)
            return set()
        out: set[str] = set()
        for item in (data or {}).get("queue_running") or []:
            if isinstance(item, (list, tuple)) and len(item) > 1 and isinstance(item[1], str):
                out.add(item[1])
            elif isinstance(item, dict) and isinstance(item.get("prompt_id"), str):
                out.add(item["prompt_id"])
        return out

    def accept_candidate(
        self,
        job_id: str,
        index: int | None = None,
        expected_sha256: str | None = None,
        actor: str = "human",
        respect_pins: bool | None = None,
        on_layers: str = "error",
    ) -> dict:
        """Promote a candidate to ``master.png`` (pinned pixels re-applied), journaled & undoable.

        ``respect_pins`` defaults to the job's own ``respect_pins`` parameter
        (``True`` if it had none); ``False`` accepts the candidate verbatim. The
        current master and pin mask are read under the project lock and the
        write is guarded by the master's sha256 at that moment (or by the
        caller's ``expected_sha256``), so a concurrent edit raises
        :class:`ConflictError` instead of being silently overwritten.
        """
        job = self.get_job(job_id)
        if job is None:
            raise NotFoundError(f"unknown job {job_id!r}", job_id=job_id)
        if job["status"] != "completed":
            raise InputError(f"job {job_id} is {job['status']}, only completed jobs can be accepted")
        if index is None:
            index = (job.get("result") or {}).get("chosen_index")
        if index is None:
            raise InputError("no candidate index given and the job has no chosen candidate")
        index = int(index)
        path = self.candidate_path(job_id, index)
        if path is None:
            raise NotFoundError(f"candidate {index} of job {job_id} not found")
        project: Mode8Project = self._priv(job_id)["project"]
        asset = job["asset"]
        p = job["params"]
        if respect_pins is None:
            respect_pins = bool(p.get("respect_pins", True))
        with Image.open(path) as im:
            cand = im.convert("RGBA")
        cmeta = next((c for c in job["candidates"] if c.get("index") == index), {})
        patch = {"prompt": p["prompt"], "preset": p["preset"], "seed": cmeta.get("seed", p.get("seed")),
                 "job": {"job_id": job_id, "kind": job["kind"], "index": index}}
        pinned_preserved = 0
        with project._locked():
            project._require_asset(asset)
            mpath = project.resolve_path(f"assets/{asset}/master.png")
            cur_sha = sha256_file(mpath)
            if expected_sha256 is not None and expected_sha256 != cur_sha:
                raise ConflictError(project.rel(mpath), expected_sha256, cur_sha)
            ppath = project.resolve_path(f"assets/{asset}/pins.png")
            if respect_pins and ppath.is_file():
                with Image.open(mpath) as im:
                    current = im.convert("RGBA")
                with Image.open(ppath) as pm:
                    pins_im = pm.convert("RGBA")
                if cand.size == current.size and pins_im.size == cand.size:
                    cand = apply_pinned_pixels(cand, current, pins_im)
                    pinned_preserved = int(pin_array(pins_im, cand.size).sum())
            auto_colors: list[tuple[int, int, int]] = []
            if p.get("colors"):
                # Auto Colors job (no locked .gpl): lock the accepted candidate's own colors into a
                # project palette so lint, Auto-Fix and the Shade brush agree with the new master.
                from ..recolor import sprite_colors

                auto_colors = sprite_colors([cand])
                if auto_colors:
                    patch["palette"] = f"{asset}_auto"
            saved = project.save_master(asset, cand, expected_sha256=expected_sha256 or cur_sha, actor=actor,
                                        op=f"accept_{job['kind']}", provenance_patch=patch, on_layers=on_layers)
            if auto_colors:
                atomic_write_bytes(project.resolve_path(f"palettes/{asset}_auto.gpl"),
                                   auto_palette_gpl(auto_colors, f"{asset} auto"))
        palette = asset_palette_path(project, asset)
        lint = lint_image(cand, palette=load_palette(palette) if palette else None, file_label="master.png")
        self._update(job_id, message=f"accepted candidate {index}", accepted_index=index)
        self._event("job_progress", job_id)
        return {"ok": True, "job_id": job_id, "index": index, "sha256": saved["sha256"],
                "previous_sha256": saved["previous_sha256"], "pinned_pixels_preserved": pinned_preserved,
                "respect_pins": bool(respect_pins), "lint": lint,
                **({"palette": f"{asset}_auto", "palette_colors": len(auto_colors)} if auto_colors else {})}

    def shutdown(self, wait: bool = False) -> None:
        with self._lock:
            active = [j for j, job in self._jobs.items() if job["status"] not in TERMINAL_STATUSES]
        for j in active:
            self._transition(j, ("queued", "running"), status="cancelled", message="server shutting down")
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
