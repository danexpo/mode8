"""Background ComfyUI generation / inpaint jobs for ``mode8 studio``.

Jobs run in worker threads (ComfyUI calls are blocking HTTP) and report progress through an
``on_event(event: dict)`` callback. When an asyncio loop is bound with :meth:`JobManager.bind_loop`
the callback is scheduled on that loop thread-safely (coroutine functions are awaited there), so a
Starlette app can broadcast job events to its WebSocket clients.

Every job keeps its candidates under ``<project>/.mode8/candidates/<job_id>/`` (already git-ignored
by ``init_project``). A candidate only becomes the asset master when it is explicitly accepted
(:meth:`JobManager.accept_candidate`), which re-applies the asset's pinned pixels and goes through
the journaled :meth:`Mode8Project.save_master`, so acceptance is undoable like any other edit.

Progress (v1.1): a job reports a closed ``stage`` (:data:`JOB_STAGES`), a plain-words ``stage_label``,
the candidate in work, the sampler ``step`` / ``steps`` when the backend reports them, ``elapsed_s``
and a rough ``eta_s``. While a job runs, a heartbeat re-emits ``job_progress`` at least every
``heartbeat_s`` seconds, and asks ComfyUI's queue whether this job's prompt is rendering or waiting
behind someone else's. Candidates are published as soon as each is scored. A failed job's
``failure`` carries a plain ``title`` and ``hint`` (:func:`describe_failure`) beside the technical
``msg``; :meth:`JobManager.retry_job` re-runs a finished job with the same parameters.
"""
from __future__ import annotations

import asyncio
import copy
import inspect
import json
import os
import re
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

from ..errors import InputError, NotFoundError, clip, failure_info
from .. import gen
from ..inpaint import INPAINT_PRESETS, inpaint_region, region_mask_array
from ..lint import lint_image
from ..parts import apply_pinned_pixels, pin_array
from ..pixelize import DITHERS, METRICS, load_palette, resolve_palette
from ..project import ConflictError, Mode8Project, atomic_write_bytes, sha256_file

JOB_KINDS = ("gen", "inpaint", "animate")
JOB_STATUSES = ("queued", "running", "completed", "failed", "cancelled")
TERMINAL_STATUSES = frozenset({"completed", "failed", "cancelled"})
MAX_CANDIDATES = 8
# `stage` of a job: waiting = ComfyUI is busy with an earlier prompt (or reconnecting);
# processing = pixelize + lint + score of a rendered candidate.
JOB_STAGES = ("queued", "starting", "waiting", "rendering", "processing", "done", "failed", "cancelled")
FAILURE_CODES = ("backend_unreachable", "backend_failed", "timeout", "out_of_memory", "missing_model",
                 "invalid_input", "internal")
HEARTBEAT_S = 1.0
QUEUE_PROBE_S = 2.0  # at most one ComfyUI /queue probe per this many seconds per manager

EventFn = Callable[[dict], Any]

_KEEP = object()  # retry_job(seed=...) sentinel: keep the original job's seed

# Free-form stage names a backend may report (gen / inpaint `on_progress` "stage") -> JOB_STAGES. Names not
# listed (gen's "waiting" means "not found in ComfyUI's queue right now": unknown) keep the derived stage.
_STAGE_ALIASES = {
    **dict.fromkeys(("queued", "pending", "busy"), "waiting"),
    **dict.fromkeys(("retry", "retrying", "reconnect", "reconnecting", "backend_wait", "waiting_for_backend"),
                    "waiting"),
    **dict.fromkeys(("start", "starting", "prepare", "preparing", "upload", "uploading", "submit", "submitting",
                     "submitted"), "starting"),
    **dict.fromkeys(("render", "rendering", "sample", "sampling", "sampler", "step", "executing", "running",
                     "load", "loading", "decode", "decoding", "download", "downloading", "collect", "collecting",
                     "save", "saving", "finishing", "rendered", "pass2", "second_pass", "refine", "refining",
                     "cleanup", "repaint", "repainting"), "rendering"),
    **dict.fromkeys(("process", "processing", "postprocess", "pixelize", "pixelizing", "key", "keying", "lint",
                     "linting", "score", "scoring", "scored", "composite", "compositing", "finish", "pose", "posing",
                     "copy_back", "settle"), "processing"),
}
_RECONNECT_STAGES = frozenset({"retry", "retrying", "reconnect", "reconnecting", "backend_wait",
                               "waiting_for_backend"})
# Plain-words detail appended to "Rendering candidate i of n" for these backend stages.
_RENDER_DETAIL = {"load": "loading models", "loading": "loading models", "decode": "decoding",
                  "decoding": "decoding", "download": "downloading", "downloading": "downloading",
                  "save": "saving", "saving": "saving", "finishing": "finishing"}


# Gate rules (gen candidate ``failed_rules``, T1-2 / T1-3) -> the job's ``advice`` entry. ``params`` are the
# POST /api/jobs/{id}/retry fields that act on the advice; ``{"seed": None}`` = try again with a fresh seed.
ADVICE_RULES = {
    "detail_loss": "soft", "sharpness": "soft", "key_residue": "key_residue", "value_structure": "values",
    "bg_shape": "background",
}
ADVICE_ORDER = ("soft", "values", "key_residue", "background")
_ADVICE_TEXT = {
    "soft": "Came out soft. Regenerate sharper.",
    "soft_again": "Came out soft even with the sharper pass. Try again with a new seed, or simplify the prompt.",
    "values": "The shading came out flat or too dark. Try again with a new seed.",
    "key_residue": "Some background color is left on the edges. Try again, or paint over those pixels.",
    "background": "A backdrop shape was kept behind the subject. Try again with a new seed.",
}
PASSES_CHOICES = (1, 2)


def candidate_advice(failed_rules: Any, passes_used: Any) -> list[dict]:
    """``[{"code", "text", "params"}]`` for a candidate (or job) that failed `failed_rules` (plain words, no CLI
    flags). ``soft`` offers the sharper second pass (``{"passes": 2}``) unless the run already used it."""
    if not isinstance(failed_rules, (list, tuple)):
        return []
    codes = {ADVICE_RULES[r] for r in failed_rules if isinstance(r, str) and r in ADVICE_RULES}
    out = []
    for code in ADVICE_ORDER:
        if code not in codes:
            continue
        if code == "soft" and passes_used != 2:
            out.append({"code": "soft", "text": _ADVICE_TEXT["soft"], "params": {"passes": 2}})
        elif code == "soft":
            out.append({"code": "soft", "text": _ADVICE_TEXT["soft_again"], "params": {"seed": None}})
        else:
            out.append({"code": code, "text": _ADVICE_TEXT[code], "params": {"seed": None}})
    return out


class JobCancelled(Exception):
    """Raised inside a worker (via the progress callback) once its job was cancelled."""


def _int_or_none(v: Any) -> int | None:
    if isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v
    if isinstance(v, float) and v.is_integer():
        return int(v)
    return None


def _first_sentence(text: str, limit: int = 160) -> str:
    text = " ".join(str(text).split())
    m = re.match(r"(.+?[.!?])(\s|$)", text)
    out = m.group(1) if m else text
    return out if len(out) <= limit else out[: limit - 1].rstrip() + "…"


def _exc_chain(exc: BaseException) -> list[BaseException]:
    out: list[BaseException] = []
    cur: BaseException | None = exc
    while cur is not None and cur not in out and len(out) < 6:
        out.append(cur)
        cur = cur.__cause__ or cur.__context__
    return out


def describe_failure(exc: BaseException) -> dict:
    """``failure_info(exc)`` (``{type, msg}``: the technical text) plus the plain-words error card fields.

    ``title`` is one sentence with no exception text, ``hint`` says what to do next, ``code`` is one of
    :data:`FAILURE_CODES`, ``retryable`` / ``recheck`` say whether Retry / Recheck (re-run the doctor)
    can help. A backend error's own ``hint`` / ``log_path`` / ``start_command`` (attributes, or the
    ``extra`` dict of an :class:`~mode8.errors.InputError`-style exception) are passed through, except
    that a backend's own ``hint`` (written for the CLI) stays in ``msg``: the card's hint is Studio's.
    ``log_path`` falls back to ``$MODE8_COMFY_LOG`` for backend failures.
    """
    info = failure_info(exc)
    chain = _exc_chain(exc)
    names = {type(e).__name__ for e in chain}
    text = " ".join(str(e) for e in chain).lower()
    extra: dict = {}
    for e in chain:
        ex = getattr(e, "extra", None)
        if isinstance(ex, dict):
            extra = {**ex, **extra}
        for key in ("hint", "log_path", "start_command"):
            v = getattr(e, key, None)
            if isinstance(v, str) and v and key not in extra:
                extra[key] = v
    unreachable = ("not reachable" in text or "connection refused" in text or "unreachable" in text
                   or "failed to establish" in text or "name or service not known" in text
                   or "no route to host" in text or bool(names & {"ConnectionRefusedError", "ConnectionError",
                                                                    "URLError", "RemoteDisconnected"}))
    if isinstance(exc, InputError):
        code = "invalid_input"
        title = _first_sentence(str(exc)) or "This job could not start."
        title = title[:1].upper() + title[1:]
        hint = "Change the settings and try again."
        retryable, recheck = False, False
    elif "out of memory" in text or "outofmemory" in text or "oom" in re.findall(r"[a-z]+", text):
        code = "out_of_memory"
        title = "The GPU ran out of memory."
        hint = "Close other programs that use the GPU or ask for fewer candidates, then press Retry."
        retryable, recheck = True, False
    elif ("value_not_in_list" in text or "missing model" in text or "missing_models" in text
          or ("model" in text and "not found" in text)):
        code = "missing_model"
        title = "A model this preset needs is missing in ComfyUI."
        hint = "Press Recheck to see which file is missing; `mode8 setup` downloads it."
        retryable, recheck = False, True
    elif "BackendError" in names and not unreachable:
        code = "backend_failed"
        title = "The image generator stopped before it finished."
        hint = "Check that ComfyUI is still running, then press Retry."
        retryable, recheck = True, True
    elif unreachable:
        code = "backend_unreachable"
        title = "Can't reach the image generator (ComfyUI)."
        hint = "Start ComfyUI, or check comfy_url in mode8.toml, then press Recheck."
        retryable, recheck = True, True
    elif "TimeoutError" in names or "timed out" in text or "timeout" in text:
        code = "timeout"
        title = "The image generator took too long to answer."
        hint = "ComfyUI may be busy or stuck; check its window or log, then press Retry."
        retryable, recheck = True, True
    elif "comfyui error" in text or "candidate(s) failed" in text or "comfyui" in text:
        code = "backend_failed"
        title = "The image generator reported an error."
        hint = "Open Details for ComfyUI's message, or press Recheck to test the setup."
        retryable, recheck = True, True
    else:
        code = "internal"
        title = "Something went wrong while generating."
        hint = "Press Retry. If it happens again, the Details text helps a bug report."
        retryable, recheck = True, False
    if code == "invalid_input" and isinstance(extra.get("hint"), str) and extra["hint"].strip():
        hint = clip(extra["hint"].strip())  # an input error's own hint names the field to change
    # (a backend's own hint is written for the CLI; it stays readable in `msg`, under Details)
    log_path = extra.get("log_path") if isinstance(extra.get("log_path"), str) else None
    if log_path is None and code in ("backend_unreachable", "backend_failed", "timeout", "out_of_memory"):
        log_path = os.environ.get("MODE8_COMFY_LOG") or None
    return {**info, "title": title, "hint": hint, "code": code, "retryable": retryable, "recheck": recheck,
            "log_path": log_path,
            "start_command": extra.get("start_command") if isinstance(extra.get("start_command"), str) else None}


def _candidate_failure_sentence(idx: int | None, failure: Any) -> str:
    """A plain sentence for one failed candidate (the job itself still completes)."""
    msg = failure.get("msg") if isinstance(failure, dict) else failure
    text = str(msg or "").lower()
    if "out of memory" in text:
        why = "the GPU ran out of memory."
    elif ("unreachable" in text or "refused" in text or "not reachable" in text or "stopped answering" in text
          or "did not answer" in text):
        why = "the image generator stopped responding."
    elif "timed out" in text or "timeout" in text:
        why = "the image generator took too long."
    elif "comfyui error" in text or "reported an error" in text:
        why = "the image generator reported an error."
    else:
        why = "it could not be rendered."
    return f"Candidate {idx} failed: {why}" if idx is not None else f"A candidate failed: {why}"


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
        heartbeat_s: float = HEARTBEAT_S,
    ) -> None:
        self.on_event = on_event
        self.comfy_url = comfy_url.rstrip("/") if comfy_url else None
        self.timeout_s = float(timeout_s)
        self.poll_interval = float(poll_interval)
        self.heartbeat_s = max(0.05, float(heartbeat_s))
        self._loop = loop
        self._lock = threading.RLock()
        self._jobs: dict[str, dict] = {}
        self._private: dict[str, dict] = {}
        self._pool = ThreadPoolExecutor(max_workers=max(1, int(max_workers)), thread_name_prefix="mode8-job")
        self._ticker: threading.Thread | None = None
        self._closed = threading.Event()
        self._queue_cache: tuple[float, tuple[list[str], list[str]] | None] = (0.0, None)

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

    def _register(self, project: Mode8Project, kind: str, asset_name: str, params: dict,
                  retry_of: str | None = None) -> str:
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
            # v1.1 progress keys (see JOB_STAGES and describe_failure)
            "stage": "queued",
            "stage_label": "Queued",
            "candidate": None,
            "candidates_total": int(params.get("n") or 1),
            "candidates_done": 0,
            "step": None,
            "steps": None,
            "elapsed_s": 0.0,
            "eta_s": None,
            "started_at": None,
            "finished_at": None,
            "warnings": [],
            "retry_of": retry_of,
            "advice": [],  # round 2: [{"code", "text", "params"}] once the job completes (see candidate_advice)
        }
        with self._lock:
            self._jobs[job_id] = job
            self._private[job_id] = {"project": project, "dir": cand_dir, "files": {},
                                     "prompt_ids": [], "finished_prompt_ids": set(),
                                     # progress bookkeeping (never serialized)
                                     "t0": None, "frac": {}, "done": set(), "failed": set(), "pid_idx": {},
                                     "raw_stage": None, "ahead": None, "last_step_at": 0.0}
        return job_id

    def start_gen_job(
        self,
        project: Mode8Project,
        asset_name: str,
        prompt: str,
        preset: str | None = "kleinedit",
        n: int = 3,
        seed: int | None = None,
        outline_black: bool | None = None,
        use_draft: bool = True,
        ref_asset: str | None = None,
        art_type: str | None = None,
        colors: int | None = None,
        metric: str | None = None,
        dither: str | None = None,
        tile_x: bool | None = None,
        tile_y: bool | None = None,
        bg: str | None = None,
        *,
        prompt_mode: str = "auto",
        min_pose_match: float | None = None,
        passes: int | None = None,
        retry_of: str | None = None,
    ) -> dict:
        prof = gen._art_profile(art_type or None)
        if passes is not None and (isinstance(passes, bool) or passes not in PASSES_CHOICES):
            raise InputError(f"passes must be 1, 2 or null (automatic), got {passes!r}", param="passes")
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
        if prompt_mode not in gen.PROMPT_MODES:
            raise InputError(f"unknown prompt_mode {prompt_mode!r}; expected one of {gen.PROMPT_MODES}",
                             param="prompt_mode")
        if min_pose_match is not None:
            if isinstance(min_pose_match, bool) or not 0 <= float(min_pose_match) <= 1:
                raise InputError(f"min_pose_match must be a number 0..1, got {min_pose_match!r}",
                                 param="min_pose_match")
            min_pose_match = float(min_pose_match)
        # No palette and no colors: gen clusters an auto palette of the art type's count (BC4); accepting a
        # candidate then locks its colors into palettes/<asset>_auto.gpl, as with colors=N.
        auto_palette = colors is not None or asset_palette_path(project, asset_name) is None
        draft_p = project.resolve_path(f"assets/{asset_name}/draft.png")
        draft = draft_p if use_draft and preset == "kleinedit" and draft_p.is_file() else None
        if draft is None and preset == "kleinedit":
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
                  "tile_y": None if tile_y is None else bool(tile_y), "bg": bg,
                  "prompt_mode": prompt_mode, "min_pose_match": min_pose_match, "auto_palette": auto_palette,
                  "passes": passes}
        job_id = self._register(project, "gen", asset_name, params, retry_of=retry_of)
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
        *,
        retry_of: str | None = None,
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
        job_id = self._register(project, "inpaint", asset_name, params, retry_of=retry_of)
        mask_path = self._private[job_id]["dir"] / "mask.png"
        mask_img = np.zeros((size[1], size[0]), dtype=np.uint8)
        mask_img[mask] = 255
        Image.fromarray(mask_img, "L").save(mask_path)
        self._pool.submit(self._run, job_id, self._work_inpaint, mask)
        self._event("job_progress", job_id)
        return self.get_job(job_id)

    def start_animate_job(
        self,
        project: Mode8Project,
        asset_name: str,
        animation: str,
        prompt: str | None = None,
        preset: str | None = None,
        n: int = 1,
        seed: int | None = None,
        fps: float | None = None,
        passes: int | None = None,
        *,
        retry_of: str | None = None,
    ) -> dict:
        """ST-15 "Animate with AI": repaint T2's posed blockout of every frame of `animation` with the master
        as the reference (``gen.generate_asset`` per frame), streaming each frame as it finishes.

        Needs an asset started from an archetype (the keyframe poses are the archetype's). Accepting the job
        (:func:`mode8.studio.assets_api.accept_animation`) writes every frame plus the animation's timing in
        one journal entry. ``n`` candidates per frame (the best is kept); ``seed`` + frame index per frame.
        """
        try:
            from .. import keyframes
        except ImportError:  # pragma: no cover - T2's module ships with the package
            keyframes = None
        if keyframes is None or not callable(getattr(keyframes, "keyframe_drafts", None)):
            raise InputError("Animate with AI is not available in this version", unavailable=True)
        from ..anim import RIG_ANIMATIONS
        from ..drafts import ARCHETYPE_INFO

        project._require_asset(asset_name)
        sc = project._read_sidecar(asset_name)
        archetype = sc.get("archetype")
        if not isinstance(archetype, str) or archetype not in ARCHETYPE_INFO:
            raise InputError("Animate with AI needs an asset started from a pose draft (it has no archetype); make a "
                             "draft first", param="asset", unavailable=False)
        if not isinstance(animation, str) or not animation:
            raise InputError("animation must be the name of one of the rig's animations", param="animation")
        if prompt is None or (isinstance(prompt, str) and not prompt.strip()):
            prompt = sc.get("prompt") if isinstance(sc.get("prompt"), str) and sc["prompt"].strip() else None
        if prompt is None:
            raise InputError("describe the character (prompt): the asset has no generation prompt to reuse",
                             param="prompt")
        preset = preset or "kleinedit"
        n = self._validate_common(project, asset_name, prompt, preset, n, gen.PRESETS)
        if passes is not None and (isinstance(passes, bool) or passes not in PASSES_CHOICES):
            raise InputError(f"passes must be 1, 2 or null (automatic), got {passes!r}", param="passes")
        rig = ARCHETYPE_INFO[archetype].get("rig")
        timing = (RIG_ANIMATIONS.get(rig or "") or {}).get(animation) or {}
        with Image.open(project.resolve_path(f"assets/{asset_name}/master.png")) as im:
            size = im.size
        drafts = keyframes.keyframe_drafts(archetype, animation, palette=asset_palette_path(project, asset_name),
                                           size=size)
        if not drafts:
            raise InputError(f"{archetype} has no keyframe poses for {animation!r} yet", param="animation")
        names = list(drafts)
        if fps is not None:
            if isinstance(fps, bool) or not isinstance(fps, (int, float)) or not 0 < float(fps) <= 60:
                raise InputError(f"fps must be a number in (0, 60], got {fps!r}", param="fps")
        a_fps = fps if fps is not None else timing.get("fps", 8)
        durs = timing.get("durations") if isinstance(timing.get("durations"), list) else None
        durs = [int(d) for d in durs] if durs and len(durs) == len(names) else [1] * len(names)
        params = {"prompt": prompt, "preset": preset, "n": n, "seed": None if seed is None else int(seed),
                  "animation": animation, "archetype": archetype, "rig": rig, "frames": names, "fps": a_fps,
                  "loop": bool(timing.get("loop", True)), "durations": durs, "passes": passes,
                  "outline_black": None}
        job_id = self._register(project, "animate", asset_name, params, retry_of=retry_of)
        cdir: Path = self._private[job_id]["dir"]
        for i, fname in enumerate(names, 1):
            drafts[fname].save(cdir / f"pose_{i}.png")
        with self._lock:
            self._jobs[job_id].update({
                "candidates_total": len(names), "animation": animation, "frames_total": len(names), "frames_done": 0,
                "frame": None, "frame_name": None,
                "frames": [{"index": i, "name": f, "url": None, "ticks": durs[i - 1],
                            "duration_ms": int(round(durs[i - 1] * 1000 / a_fps)), "status": "pending"}
                           for i, f in enumerate(names, 1)]})
        self._pool.submit(self._run, job_id, self._work_animate)
        self._event("job_progress", job_id)
        return self.get_job(job_id)

    def _work_animate(self, job_id: str) -> dict:
        job = self.get_job(job_id)
        priv = self._priv(job_id)
        project: Mode8Project = priv["project"]
        cdir: Path = priv["dir"]
        p = job["params"]
        asset = job["asset"]
        master_path = project.resolve_path(f"assets/{asset}/master.png")
        with Image.open(master_path) as im:
            size = im.size
        palette = asset_palette_path(project, asset)
        progress = self._progress_fn(job_id)
        newer: dict = {}
        if p.get("passes") is not None and "passes" in inspect.signature(gen.generate_asset).parameters:
            newer["passes"] = p["passes"]
        from .. import keyframes

        finish = getattr(keyframes, "finish_frame", None)  # T2: copy unmoved regions back from the master
        warnings: list[str] = []
        for i, fname in enumerate(p["frames"], 1):
            progress({"event": "posing", "index": i, "stage": "posing"})

            def inner(ev: dict, i: int = i) -> None:
                if not isinstance(ev, dict):
                    return
                name = ev.get("event")
                e = {k: ev[k] for k in ("prompt_id", "step", "steps", "total", "max", "elapsed") if k in ev}
                e["event"] = name if name in ("submitted", "retry") else "progress"
                if name in ("rendered", "scored", "failed"):
                    e["stage"] = "copy_back"  # processing: "Cleaning up frame i of n"
                elif isinstance(ev.get("stage"), str):
                    e["stage"] = ev["stage"]
                e["index"] = i
                progress(e)

            out = cdir / f"frame_{i}.png"
            fdir = cdir / f"frame_{i}"
            fdir.mkdir(exist_ok=True)
            res = gen.generate_asset(
                p["prompt"], str(out), palette, preset=p["preset"], draft_path=str(cdir / f"pose_{i}.png"),
                ref_path=str(master_path), size=size, n=p["n"],
                seed=None if p.get("seed") is None else int(p["seed"]) + i - 1, outline_black=None,
                keep_candidates=str(fdir), on_progress=inner, timeout_s=self.timeout_s,
                poll_interval=self.poll_interval, should_cancel=lambda: self._is_cancelled(job_id), **newer)
            progress({"event": "progress", "index": i, "stage": "copy_back"})
            with Image.open(out) as im:
                frame = im.convert("RGBA")
            if callable(finish):
                with Image.open(master_path) as im:
                    master = im.convert("RGBA")
                frame = finish(master, frame, archetype=p["archetype"], pose=fname, palette=palette)
            if frame.size != size:
                raise RuntimeError(f"frame {fname} came back {frame.width}x{frame.height}, master is "
                                   f"{size[0]}x{size[1]}")
            frame.save(out)
            if not res.get("pass", True):
                warnings.append(f"Frame {i} ({fname}) did not pass every check; look it over before accepting.")
            progress({"event": "frame_done", "index": i, "file": str(out), "name": fname, "seed": res.get("seed"),
                      "pass": res.get("pass"), "failed_rules": (res.get("lint_errors") and
                                                                [e.get("rule") for e in res["lint_errors"]]) or []})
        return {"animation": p["animation"], "frames": list(p["frames"]), "fps": p["fps"], "loop": p["loop"],
                "durations": list(p["durations"]), "warnings": warnings, "candidates_dir": project.rel(cdir)}

    # -- workers -----------------------------------------------------------------
    def _run(self, job_id: str, work: Callable, *args: Any) -> None:
        with self._lock:
            if not self._transition(job_id, ("queued",), status="running", message="starting", progress=0.01,
                                    stage="starting", started_at=_now()):
                return  # cancelled (or shut down) before the worker picked it up
            self._private[job_id]["t0"] = time.monotonic()
            self._relabel(job_id)
        self._ensure_ticker()
        self._event("job_progress", job_id)
        try:
            # This manager's ComfyUI URL for this worker thread only (no process-wide COMFY_URL mutation, so
            # two Studios / a CLI call in the same process never redirect each other's requests).
            with gen.use_comfy_url(self.comfy_url):
                result = work(job_id, *args)
        except (JobCancelled, gen.GenerationCancelled):
            return
        except Exception as exc:  # noqa: BLE001 - surfaced to the client as job_error
            failure = describe_failure(exc)
            with self._lock:
                applied = self._transition(job_id, ("running",), status="failed", failure=failure, message="failed",
                                           **self._final_fields(job_id, "failed"))
                if applied:
                    self._relabel(job_id)
            if applied:
                self._event("job_error", job_id)
            return
        with self._lock:
            applied = self._transition(job_id, ("running",), status="completed", progress=1.0, message="completed",
                                       result=result, warnings=self._merged_warnings(job_id, result),
                                       advice=self._job_advice(job_id, result), **self._final_fields(job_id, "done"))
            if applied:
                self._relabel(job_id)
        if applied:
            self._event("job_complete", job_id)

    # -- progress ----------------------------------------------------------------
    def _progress_fn(self, job_id: str, total_steps: int | None = None) -> Callable[[dict], None]:
        """The ``on_progress`` callback of one job (``total_steps`` is accepted for compatibility, unused).

        Records prompt ids (so a cancel can dequeue them), maps each event onto the job's
        ``stage`` / ``candidate`` / ``step`` / ``progress`` and publishes a candidate as soon as its
        final event (``scored`` for gen, ``composited`` for inpaint) names its file. Raises
        :class:`JobCancelled` once the job is no longer running.
        """
        with self._lock:
            final_event = {"inpaint": "composited", "animate": "frame_done"}.get(self._jobs[job_id]["kind"], "scored")

        def on_progress(ev: dict) -> None:
            if not isinstance(ev, dict):
                return
            name = str(ev.get("event") or "progress")
            pid = ev.get("prompt_id")
            idx = _int_or_none(ev.get("index"))
            with self._lock:
                priv = self._private.get(job_id)
                job = self._jobs.get(job_id)
                if priv is not None and isinstance(pid, str) and pid:
                    # Record before the cancel check: a just-submitted prompt must be
                    # known so a cancel can still dequeue it.
                    if name == "submitted":
                        if pid not in priv["prompt_ids"]:
                            priv["prompt_ids"].append(pid)
                        if idx is not None:
                            priv["pid_idx"][pid] = idx
                    elif name in ("rendered", "failed"):
                        priv["finished_prompt_ids"].add(pid)
                if priv is not None and idx is not None and name in ("rendered", "failed", "retry"):
                    # newer backends name only the candidate: every prompt submitted for it is finished
                    priv["finished_prompt_ids"].update(p for p, i in priv["pid_idx"].items() if i == idx)
                running = job is not None and priv is not None and job["status"] == "running"
                if running:
                    self._apply_event(job, priv, name, idx, ev, final_event)
            if not running:
                raise JobCancelled(job_id)
            self._event("job_progress", job_id)

        return on_progress

    def _apply_event(self, job: dict, priv: dict, name: str, idx: int | None, ev: dict, final_event: str) -> None:
        """Fold one backend progress event into `job` (caller holds the lock)."""
        now = time.monotonic()
        total = max(1, int(job.get("candidates_total") or 1))
        if name != "progress":  # v1 `message` names milestones only (the frequent progress ticks are new)
            job["message"] = f"{name} candidate {idx}" if idx is not None else name
        step = _int_or_none(ev.get("step"))
        steps = next((v for v in (_int_or_none(ev.get(k)) for k in ("steps", "total", "max")) if v), None)
        if step is not None and (steps is None or steps < 1):
            step = None
        sets = priv.setdefault("sets", {"submitted": set(), "rendered": set()})
        retrying = priv.setdefault("retrying", set())
        if idx is not None and name == "retry":
            retrying.add(idx)
        elif idx is not None and name in ("rendered", "failed", final_event):
            retrying.discard(idx)
        if idx is not None and 1 <= idx <= MAX_CANDIDATES:
            frac = priv["frac"]
            cur = frac.get(idx, 0.0)
            new = cur
            if name == "submitted":
                sets["submitted"].add(idx)
                new = 0.03
            if step is not None:
                sets["submitted"].add(idx)
                new = 0.05 + 0.75 * min(step, steps) / steps
            if name == "rendered":
                sets["rendered"].add(idx)
                new = 0.82
            elif name == "scored" and final_event != "scored":
                sets["rendered"].add(idx)
                new = 0.92
            elif name in (final_event, "failed"):
                sets["rendered"].add(idx)
                priv["done"].add(idx)
                new = 1.0
            frac[idx] = max(cur, new)
            if name == "failed" and idx not in priv["failed"]:
                priv["failed"].add(idx)
                job["warnings"] = [*job.get("warnings", []), _candidate_failure_sentence(idx, ev.get("failure"))]
            if name == final_event:
                self._publish_candidate(job, priv, idx, ev)
        # stage + candidate: an explicit backend stage wins, else derived from what was submitted/rendered/done
        raw = ev.get("stage")
        raw = raw.strip().lower() if isinstance(raw, str) and raw.strip() else None
        derived_stage, derived_cand = self._derive_stage(priv, total)
        stage = _STAGE_ALIASES.get(raw) if raw else None
        priv["raw_stage"] = raw if stage is not None else None
        priv["detail"] = _RENDER_DETAIL.get(raw) if stage == "rendering" and raw else None
        if stage is None:
            stage = "rendering" if step is not None else derived_stage
        cand = idx if (idx is not None and (stage == "rendering" and step is not None or raw)) else derived_cand
        pnum = _int_or_none(ev.get("pass"))
        if pnum is not None and pnum >= 1:
            pall = _int_or_none(ev.get("passes")) or _int_or_none((job.get("params") or {}).get("passes")) or 2
            priv["pass"] = (pnum, max(pnum, pall))
        elif name == "submitted" or (cand is not None and cand != job.get("candidate")):
            priv["pass"] = None  # T1-1 second pass: reported per candidate
        if (name == "submitted" or stage != "rendering" or (raw and step is None)
                or (cand is not None and cand != job.get("candidate"))):
            job["step"] = job["steps"] = None  # a step count only describes the sampling it came with
        if step is not None:
            job["step"], job["steps"] = step, steps
            priv["last_step_at"] = now
        job["stage"] = stage
        if stage != "waiting":
            priv["ahead"] = None
        job["candidate"] = cand
        job["candidates_done"] = len(priv["done"])
        if job.get("kind") == "animate":
            priv["anim_sub"] = "posing" if raw in ("pose", "posing") else ("cleaning" if stage == "processing" else None)
            names = (job.get("params") or {}).get("frames") or []
            job["frame"] = cand
            job["frame_name"] = names[cand - 1] if cand and 0 < cand <= len(names) else None
            job["frames_done"] = job["candidates_done"]
        work = sum(min(1.0, f) for f in priv["frac"].values()) / total
        job["progress"] = round(min(0.99, max(float(job.get("progress") or 0.0), 0.02 + 0.96 * work)), 4)
        self._refresh_time(job, priv, now)
        self._relabel(job["job_id"])
        job["updated_at"] = _now()

    @staticmethod
    def _derive_stage(priv: dict, total: int) -> tuple[str, int | None]:
        sets = priv.get("sets") or {"submitted": set(), "rendered": set()}
        done = priv["done"]
        rendering = sorted(i for i in sets["submitted"] if i not in sets["rendered"] and i not in done)
        processing = sorted(i for i in sets["rendered"] if i not in done)
        if processing and not rendering:
            return "processing", processing[0]
        if rendering:
            return "rendering", rendering[0]
        left = [i for i in range(1, total + 1) if i not in done]
        if left:
            return "rendering", left[0]
        return "processing", None  # every candidate finished: review sheet / choosing the best

    def _publish_candidate(self, job: dict, priv: dict, idx: int, ev: dict) -> None:
        """Expose a finished candidate while the job still runs (caller holds the lock)."""
        f = ev.get("file")
        if not isinstance(f, str) or not f:
            return
        path = Path(f)
        try:
            if path.resolve().parent != Path(priv["dir"]).resolve() or not path.is_file():
                return
        except OSError:
            return
        priv["files"][idx] = path
        entry = self._cand_entry(job["job_id"], {k: v for k, v in ev.items()
                                                 if k not in ("event", "prompt_id", "lint_errors", "stage")}, idx)
        cands = [c for c in job.get("candidates", []) if c.get("index") != idx] + [entry]
        job["candidates"] = sorted(cands, key=lambda c: c.get("index", 0))
        if job.get("kind") == "animate":
            for fr in job.get("frames") or []:
                if fr.get("index") == idx:
                    fr.update(status="done", url=entry["url"])

    @staticmethod
    def _refresh_time(job: dict, priv: dict, now: float) -> None:
        t0 = priv.get("t0")
        if t0 is None:
            return
        elapsed = max(0.0, now - t0)
        job["elapsed_s"] = round(elapsed, 1)
        work = (float(job.get("progress") or 0.0) - 0.02) / 0.96
        job["eta_s"] = round(elapsed * (1 - work) / work, 1) if elapsed >= 2.0 and 0.08 <= work < 1 else None

    def _relabel(self, job_id: str) -> None:
        """Recompute ``stage_label`` (caller holds the lock)."""
        job = self._jobs.get(job_id)
        priv = self._private.get(job_id)
        if job is None or priv is None:
            return
        job["stage_label"] = self._label(job, priv)

    @staticmethod
    def _label(job: dict, priv: dict) -> str:
        st = job.get("stage")
        n = int(job.get("candidates_total") or 1)
        c = job.get("candidate")
        of = f" {c} of {n}" if n > 1 and c else ""
        if job.get("kind") == "animate" and st in ("rendering", "processing", "done"):
            fof = f" {c} of {n}" if c else ""
            if st == "rendering":
                bits = [f"step {job['step']} of {job['steps']}"] if job.get("step") and job.get("steps") else []
                if not bits and priv.get("detail"):
                    bits = [priv["detail"]]
                return f"Repainting frame{fof}" + (f" ({', '.join(bits)})" if bits else "")
            if st == "processing":
                if c is None:
                    return "Finishing"
                return f"{'Posing' if priv.get('anim_sub') == 'posing' else 'Cleaning up'} frame{fof}"
            ok = len(job.get("candidates") or [])
            return f"Done: {ok} {'frame' if ok == 1 else 'frames'}"
        if st == "queued":
            return "Queued"
        if st == "starting":
            return "Starting"
        if st == "waiting":
            if priv.get("raw_stage") in _RECONNECT_STAGES:
                return "Waiting for the image generator to come back"
            ahead = priv.get("ahead")
            if ahead:
                return f"Waiting for the GPU ({ahead} {'job' if ahead == 1 else 'jobs'} ahead)"
            return "Waiting for the GPU"
        if st == "rendering":
            verb = "Retrying" if c is not None and c in (priv.get("retrying") or ()) else "Rendering"
            label = f"{verb} candidate{of}" if of else verb
            bits = []
            pinfo = priv.get("pass")
            if pinfo and pinfo[1] > 1:
                bits.append(f"pass {pinfo[0]} of {pinfo[1]}")
            if job.get("step") and job.get("steps"):
                bits.append(f"step {job['step']} of {job['steps']}")
            elif priv.get("detail"):
                bits.append(priv["detail"])
            return f"{label} ({', '.join(bits)})" if bits else label
        if st == "processing":
            if c is None:
                return "Finishing"
            verb = "Blending" if job.get("kind") == "inpaint" else "Pixelizing"
            return f"{verb} candidate{of}" if of else verb
        if st == "done":
            ok = len(job.get("candidates") or [])
            failed = len(priv.get("failed") or ())
            noun = "candidate" if ok == 1 else "candidates"
            return f"Done: {ok} of {n} candidates ({failed} failed)" if failed else f"Done: {ok} {noun}"
        if st == "failed":
            failure = job.get("failure") or {}
            return failure.get("title") or "Failed"
        if st == "cancelled":
            return "Cancelled"
        return str(st or "")

    def _final_fields(self, job_id: str, stage: str) -> dict:
        """The progress keys of a job entering a terminal stage (caller holds the lock)."""
        job = self._jobs.get(job_id) or {}
        priv = self._private.get(job_id) or {}
        t0 = priv.get("t0")
        out = {"stage": stage, "finished_at": _now(), "eta_s": None, "step": None, "steps": None, "candidate": None}
        if t0 is not None:
            out["elapsed_s"] = round(max(0.0, time.monotonic() - t0), 1)
        if stage == "done":
            out["candidates_done"] = max(len(priv.get("done") or ()), int(job.get("candidates_done") or 0))
        if job.get("kind") == "animate":
            out.update(frame=None, frame_name=None, frames_done=len(priv.get("done") or ()))
            if stage == "failed":
                out["frames"] = [dict(f, status="failed") if f.get("status") == "pending" else f
                                 for f in job.get("frames") or []]
        return out

    def _job_advice(self, job_id: str, result: Any) -> list[dict]:
        """The job's ``advice`` (caller holds the lock): what the chosen candidate failed (every candidate's
        failures when none was chosen), with the retry params that act on it."""
        job = self._jobs.get(job_id) or {}
        if not isinstance(result, dict) or job.get("kind") != "gen":
            return []
        cands = job.get("candidates") or []
        passes_used = result.get("passes", (job.get("params") or {}).get("passes"))
        chosen = next((c for c in cands if c.get("index") == result.get("chosen_index")), None)
        if chosen is not None:
            rules = chosen.get("failed_rules")
        elif cands:
            sets = [set(c.get("failed_rules") or ()) for c in cands]
            rules = sorted(set.intersection(*sets)) if sets else []
        else:
            rules = [e.get("rule") for e in result.get("lint_errors") or [] if isinstance(e, dict)]
        return candidate_advice(rules, passes_used)

    def _merged_warnings(self, job_id: str, result: Any) -> list[str]:
        """Plain per-candidate failure sentences + the backend's other warnings (caller holds the lock)."""
        job = self._jobs.get(job_id) or {}
        priv = self._private.get(job_id) or {}
        failed = priv.get("failed") or set()
        out = list(job.get("warnings") or [])
        backend = result.get("warnings") if isinstance(result, dict) else None
        for w in backend if isinstance(backend, list) else []:
            if not isinstance(w, str) or not w.strip():
                continue
            m = re.search(r"\bcandidate\s+#?(\d+)", w, re.IGNORECASE)
            if m and int(m.group(1)) in failed:
                continue  # already reported as a plain sentence
            if w not in out:
                out.append(w)
        return out

    # -- heartbeat ---------------------------------------------------------------
    def _ensure_ticker(self) -> None:
        with self._lock:
            if self._closed.is_set() or (self._ticker is not None and self._ticker.is_alive()):
                return
            self._ticker = threading.Thread(target=self._tick_loop, name="mode8-job-heartbeat", daemon=True)
            self._ticker.start()

    def _tick_loop(self) -> None:
        me = threading.current_thread()
        while not self._closed.wait(self.heartbeat_s):
            with self._lock:
                running = [jid for jid, j in self._jobs.items() if j["status"] == "running"]
                if not running:
                    if self._ticker is me:
                        self._ticker = None
                    return
            try:
                self._heartbeat(running)
            except Exception:  # noqa: BLE001 - a heartbeat must never die on one bad tick
                pass
        with self._lock:
            if self._ticker is me:
                self._ticker = None

    def _heartbeat(self, running: list[str]) -> None:
        """Refresh elapsed / eta / stage of every running job and emit ``job_progress`` for each."""
        now = time.monotonic()
        queue = self._queue_snapshot(running, now)
        for job_id in running:
            with self._lock:
                job = self._jobs.get(job_id)
                priv = self._private.get(job_id)
                if job is None or priv is None or job["status"] != "running":
                    continue
                if queue is not None:
                    self._apply_queue(job, priv, queue, now)
                self._refresh_time(job, priv, now)
                self._relabel(job_id)
                job["updated_at"] = _now()
            self._event("job_progress", job_id)

    def _wants_queue(self, job: dict, priv: dict, now: float) -> bool:
        if job["stage"] not in ("rendering", "waiting") or priv.get("raw_stage") in _RECONNECT_STAGES:
            return False
        if now - float(priv.get("last_step_at") or 0.0) < 2.5:
            return False  # the backend reports sampler steps: it is rendering
        return any(p not in priv["finished_prompt_ids"] for p in priv["prompt_ids"])

    def _queue_snapshot(self, running: list[str], now: float) -> tuple[list[str], list[str]] | None:
        with self._lock:
            want = any(self._wants_queue(self._jobs[j], self._private[j], now)
                       for j in running if j in self._jobs and j in self._private)
            cached_at, cached = self._queue_cache
        if not want:
            return None
        if now - cached_at < QUEUE_PROBE_S:
            return cached
        snap = self._comfy_queue()
        with self._lock:
            self._queue_cache = (now, snap)
        return snap

    def _apply_queue(self, job: dict, priv: dict, queue: tuple[list[str], list[str]], now: float) -> None:
        """Rendering vs waiting from ComfyUI's queue (caller holds the lock)."""
        if not self._wants_queue(job, priv, now):
            return
        own = [p for p in priv["prompt_ids"] if p not in priv["finished_prompt_ids"]]
        running_ids, pending_ids = queue
        mine = [p for p in own if p in running_ids]
        if mine:
            if job["stage"] == "waiting":
                job["step"] = job["steps"] = None
                priv["detail"] = None
            job["stage"] = "rendering"
            priv["ahead"] = None
            idx = priv["pid_idx"].get(mine[0])
            if idx is not None:
                job["candidate"] = idx
            return
        pos = [i for i, p in enumerate(pending_ids) if p in own]
        if pos:
            job["stage"] = "waiting"
            job["step"] = job["steps"] = None
            priv["detail"] = None
            priv["ahead"] = len(running_ids) + pos[0]
            idx = priv["pid_idx"].get(pending_ids[pos[0]])
            if idx is not None:
                job["candidate"] = idx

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
        if draft_path is None and p["preset"] == "kleinedit":
            from ..anim import _strip_outline

            tmp_draft = cdir / "draft_from_master.png"
            with Image.open(master_path) as im:
                _strip_outline(im.convert("RGBA")).save(tmp_draft)
            draft_path = str(tmp_draft)
        colors = p.get("colors")
        palette = None if (colors is not None or p.get("auto_palette")) else asset_palette_path(project, asset)
        accepted = inspect.signature(gen.generate_asset).parameters
        newer: dict = {}
        if p.get("passes") is not None:
            if "passes" in accepted:
                newer["passes"] = p["passes"]
            else:
                with self._lock:
                    job_ = self._jobs[job_id]
                    job_["warnings"] = [*job_.get("warnings", []),
                                        "The sharper second pass is not available in this version; ran one pass."]
        res = gen.generate_asset(
            p["prompt"], str(cdir / "best.png"), palette, preset=p["preset"], draft_path=draft_path,
            ref_path=str(ref) if ref is not None else None, size=size, n=p["n"], seed=p["seed"],
            outline_black=p["outline_black"], keep_candidates=str(cdir),
            on_progress=self._progress_fn(job_id, 3 * p["n"]),
            timeout_s=self.timeout_s, poll_interval=self.poll_interval,
            should_cancel=lambda: self._is_cancelled(job_id),
            art_type=p.get("art_type"), colors=colors, metric=p.get("metric"), dither=p.get("dither"),
            tile_x=p.get("tile_x"), tile_y=p.get("tile_y"), bg=p.get("bg"),
            prompt_mode=p.get("prompt_mode") or "auto", min_pose_match=p.get("min_pose_match"), **newer,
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
        if "failed_rules" in entry:
            with self._lock:
                params = (self._jobs.get(job_id) or {}).get("params") or {}
            entry["advice"] = candidate_advice(entry["failed_rules"], entry.get("passes", params.get("passes")))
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
                                    failure=None, **self._final_fields(job_id, "cancelled")):
                return copy.deepcopy(job)
            self._relabel(job_id)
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
        snap = self._comfy_queue(timeout=3)
        return set(snap[0]) if snap is not None else set()  # unknown -> assume none of ours

    @staticmethod
    def _queue_ids(items: Any) -> list[str]:
        """Prompt ids of a ComfyUI ``queue_running`` / ``queue_pending`` list, in execution order."""
        rows: list[tuple[float, int, str]] = []
        for i, item in enumerate(items if isinstance(items, list) else []):
            if isinstance(item, (list, tuple)) and len(item) > 1 and isinstance(item[1], str):
                num = item[0] if isinstance(item[0], (int, float)) and not isinstance(item[0], bool) else i
                rows.append((float(num), i, item[1]))
            elif isinstance(item, dict) and isinstance(item.get("prompt_id"), str):
                rows.append((float(i), i, item["prompt_id"]))
        return [pid for _, _, pid in sorted(rows)]

    def _comfy_queue(self, timeout: float = 1.0) -> tuple[list[str], list[str]] | None:
        """``(running ids, pending ids in order)`` from ComfyUI ``GET /queue``; None when unreachable."""
        try:
            with urllib.request.urlopen(self._comfy_base() + "/queue", timeout=timeout) as resp:
                data = json.loads(resp.read())
        except Exception as exc:  # noqa: BLE001 - best effort only
            _close_http_error(exc)
            return None
        if not isinstance(data, dict):
            return None
        return self._queue_ids(data.get("queue_running")), self._queue_ids(data.get("queue_pending"))

    def retry_job(self, job_id: str, seed: Any = _KEEP, passes: Any = _KEEP) -> dict:
        """Start a new job with the parameters of the finished job `job_id` (its ``retry_of`` names it).

        `seed`: omitted keeps the original seed (None there means a fresh random one), ``None`` asks
        for a fresh random seed, an int pins it. `passes` (gen jobs): omitted keeps the original, else 1, 2 or
        ``None`` (automatic) -- what the ``soft`` advice sends. Only failed / cancelled / completed jobs can be
        retried.
        """
        job = self.get_job(job_id)
        if job is None:
            raise NotFoundError(f"unknown job {job_id!r}", job_id=job_id)
        if job["status"] not in TERMINAL_STATUSES:
            raise InputError(f"job {job_id} is {job['status']}; only a finished, failed or cancelled job can be "
                             "retried", job_id=job_id)
        priv = self._priv(job_id)
        project: Mode8Project = priv["project"]
        p = dict(job["params"])
        if seed is not _KEEP:
            if seed is not None and (isinstance(seed, bool) or not isinstance(seed, int)):
                raise InputError(f"seed must be an integer or null, got {seed!r}", param="seed")
            p["seed"] = seed
        if passes is not _KEEP:
            if job["kind"] == "inpaint":
                raise InputError("passes only applies to a generation or animation job", param="passes")
            p["passes"] = passes
        if job["kind"] == "animate":
            return self.start_animate_job(
                project, job["asset"], p["animation"], prompt=p.get("prompt"), preset=p.get("preset"),
                n=p.get("n") or 1, seed=p.get("seed"), fps=p.get("fps"), passes=p.get("passes"), retry_of=job_id)
        if job["kind"] == "gen":
            return self.start_gen_job(
                project, job["asset"], p["prompt"], preset=p.get("preset"), n=p.get("n") or 3, seed=p.get("seed"),
                outline_black=p.get("outline_black"), use_draft=bool(p.get("use_draft", True)),
                ref_asset=p.get("ref_asset"), art_type=p.get("art_type"), colors=p.get("colors"),
                metric=p.get("metric"), dither=p.get("dither"), tile_x=p.get("tile_x"), tile_y=p.get("tile_y"),
                bg=p.get("bg"), prompt_mode=p.get("prompt_mode") or "auto", min_pose_match=p.get("min_pose_match"),
                passes=p.get("passes"), retry_of=job_id)
        mask_path = Path(priv["dir"]) / "mask.png"
        if not mask_path.is_file():
            raise NotFoundError(f"the mask of job {job_id} is gone; paint the region again", job_id=job_id)
        with Image.open(mask_path) as im:
            mask = np.asarray(im.convert("L")) >= 128
        return self.start_inpaint_job(
            project, job["asset"], p["prompt"], mask, preset=p.get("preset") or "kleinedit", n=p.get("n") or 3,
            seed=p.get("seed"), respect_pins=bool(p.get("respect_pins", True)),
            outline_black=bool(p.get("outline_black", True)), retry_of=job_id)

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
        if job["kind"] == "animate":
            raise InputError("an animation job is accepted through the Studio (all frames at once)", job_id=job_id)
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
            if p.get("colors") or p.get("auto_palette"):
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
        self._closed.set()  # stops the heartbeat
        for j in active:
            with self._lock:
                if self._transition(j, ("queued", "running"), status="cancelled", message="server shutting down",
                                    **self._final_fields(j, "cancelled")):
                    self._relabel(j)
        self._pool.shutdown(wait=wait, cancel_futures=True)
        ticker = self._ticker
        if wait and ticker is not None and ticker is not threading.current_thread():
            ticker.join(timeout=2)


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
