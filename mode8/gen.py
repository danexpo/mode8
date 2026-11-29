"""mode8.gen: Offline ComfyUI draft-guided pixel-art generator.

Supports open-weight local ComfyUI workflows (AMD ROCm or NVIDIA CUDA):
  - kleinedit (recommended for characters/enemies/bosses): FLUX.2 Klein 4B edit locked to --draft (+ optional --ref)
  - zctrl: Z-Image-Turbo + Fun ControlNet Union (Canny) + pixel LoRA locked to --draft
  - style: Z-Image-Turbo + pixel LoRA for parallax backdrops & environments

Workflows are ComfyUI API-format JSON templates in `mode8/workflows/` (or a user `workflow_path`)
with `{{slot}}` placeholders. Model filenames can be overridden via `MODE8_*` environment variables.
Configure ComfyUI address via COMFY_URL (default: http://127.0.0.1:8188).
"""
from __future__ import annotations

import copy
import json
import os
import random
import re
import shutil
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from typing import Any, Callable

import numpy as np
from PIL import Image

from .errors import InputError
from .limits import MAX_CANDIDATES, MAX_RENDER_RES, check_int, check_size
from .lint import add_outer_outline, clean_stray_islands, lint_image
from .pixelize import (
    DITHERS,
    KEY_CANDIDATES,
    METRICS,
    key_hex,
    load_palette,
    load_palette_set,
    parse_key_color,
    pixelize_image,
    resolve_palette,
)

KEY_MAGENTA = (255, 0, 255)
PRESETS = ("kleinedit", "zctrl", "style")
WORKFLOWS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "workflows")

DEFAULT_STRENGTH = 0.78
DEFAULT_RES = 1024
RENDER_MIN = 512
RENDER_MAX = 1536
BG_MODES = ("none", "corners", "opaque")

SEAMLESS_CUE = "seamless tileable texture, edges wrap perfectly with no visible seam"

# Asset-type profiles: per-genre defaults for preset, target size, alpha, outline, quantization and prompt cue.
ART_TYPES: dict[str, dict] = {
    "sprite": {
        "label": "Sprite", "preset": "kleinedit", "default_size": (32, 36), "transparent": True,
        "outline_black": True, "metric": "redmean", "dither": "none", "tile_x": False, "tile_y": False,
        "prompt_hint": "",
    },
    "portrait": {
        "label": "Portrait / Bust", "preset": "style", "default_size": (64, 64), "transparent": False,
        "outline_black": False, "metric": "oklab", "dither": "bayer4", "tile_x": False, "tile_y": False,
        "prompt_hint": "pixel art character portrait bust, expressive face, head and shoulders framing, "
                       "clean crisp pixel clusters",
    },
    "isometric": {
        "label": "Isometric Asset", "preset": "style", "default_size": (64, 64), "transparent": True,
        "outline_black": True, "metric": "oklab", "dither": "none", "tile_x": False, "tile_y": False,
        "prompt_hint": "2:1 dimetric isometric pixel art game asset, centered on solid flat background, "
                       "crisp pixel edges, clean top-left lighting",
    },
    "topdown": {
        "label": "Top-Down RPG", "preset": "kleinedit", "default_size": (32, 32), "transparent": True,
        "outline_black": True, "metric": "oklab", "dither": "none", "tile_x": False, "tile_y": False,
        "prompt_hint": "3/4 top-down 16-bit RPG pixel art sprite, crisp readable silhouette",
    },
    "scene": {
        "label": "Scene / Cutscene / Title", "preset": "style", "default_size": (320, 180), "transparent": False,
        "outline_black": False, "metric": "oklab", "dither": "bayer4", "tile_x": False, "tile_y": False,
        "prompt_hint": "detailed 16-bit pixel art scene illustration, rich composition, crisp pixel clusters, "
                       "clean atmospheric lighting",
    },
    "icon": {
        "label": "Inventory Icon", "preset": "style", "default_size": (24, 24), "transparent": True,
        "outline_black": True, "metric": "oklab", "dither": "none", "tile_x": False, "tile_y": False,
        "prompt_hint": "crisp centered pixel art game inventory icon, bold readable silhouette, clean shading, "
                       "solid flat background",
    },
    "tile": {
        "label": "Seamless Tile / Texture", "preset": "style", "default_size": (64, 64), "transparent": False,
        "outline_black": False, "metric": "oklab", "dither": "none", "tile_x": True, "tile_y": True,
        "prompt_hint": "seamless repeating tileable pixel art texture, flat even overhead lighting, no border, "
                       "no vignette",
    },
}
ART_TYPE_ORDER: tuple[str, ...] = ("sprite", "portrait", "isometric", "topdown", "scene", "icon", "tile")

_CATALOG_KEYS = ("label", "preset", "transparent", "outline_black", "metric", "dither", "tile_x", "tile_y")


def art_type_catalog() -> list[dict]:
    """JSON-safe metadata for every asset-type profile, in display order."""
    out = []
    for key in ART_TYPE_ORDER:
        prof = ART_TYPES[key]
        entry = {"id": key, **{k: prof[k] for k in _CATALOG_KEYS}}
        entry["default_size"] = [int(v) for v in prof["default_size"]]
        out.append(entry)
    return out


def _art_profile(art_type: str | None) -> dict | None:
    if art_type is None:
        return None
    if art_type not in ART_TYPES:
        raise InputError(f"unknown art_type {art_type!r}; expected one of {ART_TYPE_ORDER}")
    return ART_TYPES[art_type]


def _align(v: float, align: int) -> int:
    return max(align, int(round(v / align)) * align)


def _aspect_render_size(tw: int, th: int, base_res: int = DEFAULT_RES, align: int = 16) -> tuple[int, int]:
    """Native render size matching the target aspect with ~``base_res**2`` pixels.

    Each side is a multiple of ``align`` and clamped to ``[RENDER_MIN, RENDER_MAX]`` (widened to include
    ``base_res`` itself so a small/large explicit ``--res`` is honored). Square targets render square.
    """
    tw, th = int(tw), int(th)
    if tw <= 0 or th <= 0:
        raise InputError(f"target size must be positive, got {tw}x{th}")
    base = _align(base_res, align)
    if tw == th:
        return base, base
    lo, hi = min(RENDER_MIN, _align(base / 2, align)), max(RENDER_MAX, base)
    aspect = tw / th
    area = float(base_res) * float(base_res)
    ideal_w, ideal_h = (area * aspect) ** 0.5, (area / aspect) ** 0.5
    if ideal_w > hi:
        ideal_w, ideal_h = hi, hi / aspect
    elif ideal_h > hi:
        ideal_w, ideal_h = hi * aspect, hi

    def clamp(v: float) -> int:
        return min(hi - hi % align, max(lo + (-lo) % align, _align(v, align)))

    # Prefer sizes within 1% of the target aspect, then the closest pixel area; else the closest aspect.
    best: tuple[int, float, float, int, int] | None = None
    h0 = _align(ideal_h, align)
    for dh in range(-3, 4):
        rh = clamp(h0 + dh * align)
        rw = clamp(rh * aspect)
        a_err = abs(rw / rh - aspect) / aspect
        key = (0 if a_err <= 0.01 else 1, abs(rw * rh - area) / area if a_err <= 0.01 else a_err, a_err, rw, rh)
        if best is None or key[:3] < best[:3]:
            best = key
    assert best is not None
    return best[3], best[4]


def _seam_band(n: int) -> int:
    return max(4, min(n // 4, int(n * 0.18)))


def _wrap_axis(arr: np.ndarray, axis: int) -> np.ndarray:
    """Make ``arr`` (H, W, C float) periodic along ``axis`` by offset-and-crossfade.

    The image is rolled by half its length so the original wrap seam lands in the middle, then a raised-cosine
    band around that seam is crossfaded back to the unrolled (seam-free) content, and the result is rolled
    back. Outside the band the pixels are untouched; the wrap boundary becomes a natural neighbor pair.
    """
    n = arr.shape[axis]
    if n < 8:
        return arr
    half = n // 2
    rolled = np.roll(arr, -half, axis=axis)  # rolled[i] = arr[(i + half) % n]; seam sits at i = n - half
    band = _seam_band(n)
    seam = n - half - 0.5
    d = np.abs(np.arange(n, dtype=np.float64) - seam)
    flat = max(1.0, band * 0.15)
    t = np.clip((d - flat) / max(1e-6, band - flat), 0.0, 1.0)
    w = 0.5 * (1.0 + np.cos(np.pi * t))  # 1 at the seam, 0 at the band edge
    shape = [1] * arr.ndim
    shape[axis] = n
    w = w.reshape(shape)
    fixed = rolled * (1.0 - w) + arr * w
    return np.roll(fixed, half, axis=axis)


def _make_seamless(raw_rgb: Image.Image, tile_x: bool, tile_y: bool) -> Image.Image:
    """Crossfade the horizontal and/or vertical wrap seam of a high-res render (pure NumPy, deterministic)."""
    if not (tile_x or tile_y):
        return raw_rgb
    arr = np.asarray(raw_rgb.convert("RGB"), dtype=np.float64)
    if tile_x:
        arr = _wrap_axis(arr, axis=1)
    if tile_y:
        arr = _wrap_axis(arr, axis=0)
    return Image.fromarray(np.clip(np.rint(arr), 0, 255).astype(np.uint8), "RGB")


def _seam_diff(im: Image.Image, tile_x: bool, tile_y: bool) -> float:
    """Mean RGB abs difference (0..255) between opposite edges along the tiled axes."""
    rgb = np.asarray(im.convert("RGB"), dtype=np.float64)
    diffs = []
    if tile_x:
        diffs.append(np.abs(rgb[:, 0] - rgb[:, -1]).mean())
    if tile_y:
        diffs.append(np.abs(rgb[0] - rgb[-1]).mean())
    return float(np.mean(diffs)) if diffs else 0.0

# Environment variable -> default ComfyUI model filename.
MODEL_DEFAULTS: dict[str, str] = {
    "MODE8_KLEIN_UNET": "flux-2-klein-4b-fp8.safetensors",
    "MODE8_KLEIN_CLIP": "qwen_3_4b.safetensors",
    "MODE8_KLEIN_VAE": "flux2-vae.safetensors",
    "MODE8_ZIMAGE_UNET": "z_image_turbo_bf16.safetensors",
    "MODE8_ZIMAGE_CLIP": "qwen_3_4b.safetensors",
    "MODE8_ZIMAGE_VAE": "ae.safetensors",
    "MODE8_ZIMAGE_CN": "Z-Image-Turbo-Fun-Controlnet-Union.safetensors",
    "MODE8_ZIMAGE_LORA": "pixel_art_style_z_image_turbo.safetensors",
}

# Workflow model slot -> environment variable, per preset.
PRESET_MODEL_SLOTS: dict[str, dict[str, str]] = {
    "kleinedit": {"unet": "MODE8_KLEIN_UNET", "clip": "MODE8_KLEIN_CLIP", "vae": "MODE8_KLEIN_VAE"},
    "zctrl": {
        "unet": "MODE8_ZIMAGE_UNET",
        "clip": "MODE8_ZIMAGE_CLIP",
        "vae": "MODE8_ZIMAGE_VAE",
        "controlnet": "MODE8_ZIMAGE_CN",
        "lora": "MODE8_ZIMAGE_LORA",
    },
    "style": {
        "unet": "MODE8_ZIMAGE_UNET",
        "clip": "MODE8_ZIMAGE_CLIP",
        "vae": "MODE8_ZIMAGE_VAE",
        "lora": "MODE8_ZIMAGE_LORA",
    },
}

_SLOT_RE = re.compile(r"\{\{\s*(\w+)\s*\}\}")
_FULL_SLOT_RE = re.compile(r"^\{\{\s*(\w+)\s*\}\}$")

ProgressFn = Callable[[dict], None]


def model_name(env_var: str) -> str:
    """Resolve a model filename from its MODE8_* environment override or the built-in default."""
    return os.environ.get(env_var) or MODEL_DEFAULTS[env_var]


def preset_models(preset: str) -> dict[str, str]:
    """Return {slot: filename} for the models a preset loads, honoring MODE8_* overrides."""
    return {slot: model_name(env) for slot, env in PRESET_MODEL_SLOTS[preset].items()}


def _comfy_url() -> str:
    return os.environ.get("COMFY_URL", "http://127.0.0.1:8188").rstrip("/")


def _http(path: str, body: dict | None = None, timeout: int = 30, base_url: str | None = None) -> bytes:
    url = (base_url or _comfy_url()).rstrip("/") + path
    data = json.dumps(body).encode() if body is not None else None
    headers = {"Content-Type": "application/json"} if body is not None else {}
    req = urllib.request.Request(url, data, headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read()
    except urllib.error.HTTPError as exc:
        # An HTTPError owns the (unread) response body; close it so a caught-and-retried error
        # does not leak the socket / temp file (ResourceWarning on garbage collection).
        exc.close()
        raise


def check_comfy() -> None:
    try:
        _http("/system_stats", timeout=3)
    except Exception as exc:
        raise RuntimeError(
            f"ComfyUI not reachable at {_comfy_url()} ({exc}). Start ComfyUI or set COMFY_URL."
        ) from exc


# ---------------------------------------------------------------------------
# Workflow templates
# ---------------------------------------------------------------------------

def workflow_template_path(preset: str) -> str:
    if preset not in PRESETS:
        raise InputError(f"unknown preset {preset!r}; expected one of {PRESETS}")
    return os.path.join(WORKFLOWS_DIR, f"{preset}.json")


def load_workflow(preset: str, workflow_path: str | None = None) -> dict:
    """Load a ComfyUI API-format workflow template (bundled preset or user override)."""
    path = workflow_path or workflow_template_path(preset)
    with open(path, encoding="utf-8") as fh:
        graph = json.load(fh)
    if not isinstance(graph, dict) or not all(isinstance(n, dict) and "class_type" in n for n in graph.values()):
        raise InputError(f"{path} is not a ComfyUI API-format workflow (expected {{node_id: {{class_type, inputs}}}})")
    return graph


def workflow_slots(graph: Any) -> set[str]:
    """Return every `{{slot}}` name referenced anywhere in a workflow."""
    found: set[str] = set()

    def walk(v: Any) -> None:
        if isinstance(v, str):
            found.update(_SLOT_RE.findall(v))
        elif isinstance(v, dict):
            for k, x in v.items():
                if k != "_meta":
                    walk(x)
        elif isinstance(v, list):
            for x in v:
                walk(x)

    walk(graph)
    return found


def _is_link(v: Any) -> bool:
    return isinstance(v, list) and len(v) == 2 and isinstance(v[0], str) and isinstance(v[1], int)


def _bypass_optional(graph: dict, values: dict) -> dict:
    """Drop nodes tagged `_meta.mode8_optional: <slot>` when that slot is unset, rewiring their consumers
    through `_meta.mode8_passthrough` (the input whose upstream link replaces the node's output)."""
    removed: dict[str, Any] = {}
    for nid, node in graph.items():
        slot = (node.get("_meta") or {}).get("mode8_optional")
        if slot and values.get(slot) is None:
            pt = node["_meta"].get("mode8_passthrough")
            removed[nid] = node.get("inputs", {}).get(pt) if pt else None
    if not removed:
        return graph

    def resolve(link: list, seen: tuple = ()) -> list:
        while _is_link(link) and link[0] in removed:
            if link[0] in seen:
                raise InputError(f"cyclic mode8_passthrough at node {link[0]!r}")
            seen += (link[0],)
            nxt = removed[link[0]]
            if nxt is None:
                raise InputError(f"node {link[0]!r} was bypassed but has no mode8_passthrough to rewire through")
            link = nxt
        return link

    out = {nid: node for nid, node in graph.items() if nid not in removed}
    for node in out.values():
        for k, v in list(node.get("inputs", {}).items()):
            if _is_link(v) and v[0] in removed:
                node["inputs"][k] = resolve(v)
    return out


def _substitute(v: Any, values: dict) -> Any:
    if isinstance(v, str):
        m = _FULL_SLOT_RE.match(v)
        if m:
            return values[m.group(1)]
        return _SLOT_RE.sub(lambda mm: str(values[mm.group(1)]), v)
    if isinstance(v, dict):
        return {k: (x if k == "_meta" else _substitute(x, values)) for k, x in v.items()}
    if isinstance(v, list):
        return [_substitute(x, values) for x in v]
    return v


def fill_workflow(template: dict, values: dict) -> dict:
    """Bypass unset optional nodes, then substitute every `{{slot}}` with its typed value."""
    graph = _bypass_optional(copy.deepcopy(template), values)
    used = workflow_slots(graph)
    missing = sorted(s for s in used if values.get(s) is None)
    if missing:
        raise InputError(f"workflow slots without a value: {', '.join('{{' + s + '}}' for s in missing)}")
    graph = _substitute(graph, values)
    for node in graph.values():
        meta = node.get("_meta")
        if isinstance(meta, dict):
            for k in [k for k in meta if k.startswith("mode8_")]:
                del meta[k]
            if not meta:
                del node["_meta"]
    return graph


# ---------------------------------------------------------------------------
# ComfyUI I/O
# ---------------------------------------------------------------------------

def _upload_draft(
    path: str, scale_to: int = 1024, key_rgb: tuple[int, int, int] = KEY_MAGENTA
) -> tuple[str, tuple[int, int], tuple[int, int, int, int]]:
    """Center-pad a 1x draft on a square `key_rgb` chroma-key canvas (nearest-upscaled) and upload to ComfyUI."""
    with Image.open(path) as src_im:
        im = src_im.convert("RGBA")
    side = max(im.size)
    k = max(1, round(scale_to / side))
    canvas = Image.new("RGBA", (side * k, side * k), tuple(int(v) for v in key_rgb) + (255,))
    ox = ((side - im.width) // 2) * k
    oy = ((side - im.height) // 2) * k
    canvas.alpha_composite(im.resize((im.width * k, im.height * k), Image.NEAREST), (ox, oy))
    crop = (ox, oy, ox + im.width * k, oy + im.height * k)
    with tempfile.NamedTemporaryFile(prefix="mode8_", suffix=".png", delete=False) as tf:
        tmp_path = tf.name
    try:
        canvas.convert("RGB").save(tmp_path)
        boundary = uuid.uuid4().hex
        with open(tmp_path, "rb") as fh:
            raw_bytes = fh.read()
        body = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="image"; filename="{os.path.basename(tmp_path)}"\r\n'
            f"Content-Type: image/png\r\n\r\n"
        ).encode() + raw_bytes + (
            f"\r\n--{boundary}\r\n"
            f'Content-Disposition: form-data; name="overwrite"\r\n\r\ntrue\r\n'
            f"--{boundary}--\r\n"
        ).encode()
        req = urllib.request.Request(
            _comfy_url() + "/upload/image",
            body,
            {"Content-Type": f"multipart/form-data; boundary={boundary}"},
        )
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                name = json.loads(resp.read())["name"]
        except urllib.error.HTTPError as exc:
            exc.close()
            raise
        return name, canvas.size, crop
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)


def _submit(graph: dict) -> str:
    return json.loads(_http("/prompt", {"prompt": graph, "client_id": str(uuid.uuid4())}))["prompt_id"]


def _output_image(entry: dict) -> dict:
    outputs = entry.get("outputs") or {}
    if outputs.get("save", {}).get("images"):
        return outputs["save"]["images"][0]
    for out in outputs.values():
        if isinstance(out, dict) and out.get("images"):
            return out["images"][0]
    raise RuntimeError("ComfyUI finished but produced no output images (does the workflow have a SaveImage node?)")


HISTORY_RETRIES = 3


class GenerationCancelled(Exception):
    """Raised by :func:`generate_asset` when its ``should_cancel`` hook returns true."""


def _cancel_queued(prompt_ids: list[str]) -> bool:
    """Best-effort: drop still-queued prompts from ComfyUI's queue (never raises)."""
    if not prompt_ids:
        return False
    try:
        _http("/queue", {"delete": list(prompt_ids)}, timeout=5)
        return True
    except Exception:  # noqa: BLE001 - cleanup must never mask the original error
        return False


def _collect(
    pids: dict[int, str],
    raw_paths: dict[int, str],
    timeout_s: float,
    poll_interval: float,
    on_progress: ProgressFn | None,
    should_cancel: Callable[[], bool] | None = None,
) -> dict[int, str]:
    """Poll /history for every submitted prompt and download each finished render.

    Failures are isolated per candidate: a ComfyUI error, a missing output, a
    failed download or repeated ``/history`` connection errors (transient
    ``URLError`` is retried up to :data:`HISTORY_RETRIES` times) only fail that
    candidate. Returns ``{index: error message}`` for the failed candidates and
    raises only if *every* candidate failed. Prompts still pending when this
    exits abnormally (timeout, cancellation, unexpected error) are deleted from
    the ComfyUI queue on a best-effort basis. ``should_cancel`` is checked on
    every polling round; when it returns true :class:`GenerationCancelled` is
    raised (and the pending prompts are dequeued).
    """
    pending = dict(pids)
    errors: dict[int, str] = {}
    net_failures: dict[int, int] = {}
    deadline = time.monotonic() + timeout_s

    def _fail(idx: int, msg: str) -> None:
        errors[idx] = msg
        pending.pop(idx, None)
        if on_progress:
            on_progress({"event": "failed", "index": idx, "prompt_id": pids[idx],
                         "failure": {"type": "CandidateFailed", "msg": msg},
                         "remaining": len(pending)})

    try:
        while pending:
            if should_cancel is not None and should_cancel():
                raise GenerationCancelled(f"cancelled with {len(pending)} candidate(s) pending")
            for idx, pid in list(pending.items()):
                try:
                    hist = json.loads(_http(f"/history/{pid}"))
                except urllib.error.URLError as exc:
                    net_failures[idx] = net_failures.get(idx, 0) + 1
                    if net_failures[idx] >= HISTORY_RETRIES:
                        _fail(idx, f"/history unreachable after {HISTORY_RETRIES} attempts: {exc}")
                    continue
                net_failures.pop(idx, None)
                if pid not in hist:
                    continue
                entry = hist[pid]
                status = entry.get("status", {})
                if status.get("status_str") == "error":
                    _fail(idx, f"ComfyUI error on candidate {idx}: {json.dumps(status.get('messages'))[:1200]}")
                    continue
                try:
                    img = _output_image(entry)
                    q = urllib.parse.urlencode({"filename": img["filename"], "subfolder": img.get("subfolder", ""),
                                                "type": img.get("type", "output")})
                    data = _http(f"/view?{q}", timeout=120)
                    with open(raw_paths[idx], "wb") as fh:
                        fh.write(data)
                except (RuntimeError, OSError, KeyError, TypeError, ValueError) as exc:
                    _fail(idx, f"candidate {idx}: {type(exc).__name__}: {exc}")
                    continue
                del pending[idx]
                if on_progress:
                    on_progress({"event": "rendered", "index": idx, "prompt_id": pid, "remaining": len(pending)})
            if not pending:
                break
            if time.monotonic() > deadline:
                n_pending = len(pending)
                if len(errors) + n_pending == len(pids):
                    raise TimeoutError(f"ComfyUI timed out after {timeout_s:.0f}s with {n_pending} candidate(s) pending")
                timed_out = list(pending)
                _cancel_queued([pids[i] for i in timed_out])
                for idx in timed_out:
                    _fail(idx, f"candidate {idx}: timed out after {timeout_s:.0f}s")
                break
            time.sleep(poll_interval)
    finally:
        if pending:
            _cancel_queued(list(pending.values()))
    if errors and len(errors) == len(pids):
        detail = "; ".join(errors[i] for i in sorted(errors))
        raise RuntimeError(f"all {len(pids)} candidate(s) failed: {detail}"[:2000])
    return errors


KEY_MIN_MARGIN = 0.15  # OKLab distance below which a chroma key is too close to the palette


def _key_warnings(
    key_rgb: tuple[int, int, int],
    key_name: str,
    key_margin: float,
    key_tol: int,
    palette: np.ndarray | None,
) -> list[str]:
    """Validate a chroma key against the `#000000` outline and the palette; raise if keying would eat outlines.

    Keying removes every pixel within Chebyshev RGB distance `key_tol` of the key, so a key that dark
    would also delete the black outline: that is a hard error. A low OKLab margin or a palette color
    inside the key tolerance only warns, since those pixels may be keyed out of the sprite.
    """
    kr, kg, kb = (int(v) for v in key_rgb)
    tol = int(key_tol)
    label = f"{key_name} {key_hex(key_rgb)}"
    if max(kr, kg, kb) <= tol:
        raise InputError(f"key color {label} is within key_tol={tol} of the #000000 outline: keying would "
                         "erase outlines; pick a brighter key color or lower key_tol")
    out: list[str] = []
    if key_margin < KEY_MIN_MARGIN:
        out.append(f"key color {label} is close to the palette (OKLab margin {key_margin:.3f} < "
                   f"{KEY_MIN_MARGIN}); sprite colors may be keyed out - consider key_color='auto'")
    if palette is not None and len(palette):
        cols = np.asarray(palette, dtype=np.int64).reshape(-1, 3)
        cheb = np.abs(cols - np.array([kr, kg, kb], dtype=np.int64)).max(axis=1)
        hits = [key_hex(tuple(int(v) for v in c)) for c in cols[cheb <= tol]]
        if hits:
            out.append(f"palette color(s) {', '.join(sorted(set(hits)))} lie within key_tol={tol} of key "
                       f"{label} and will be keyed out as background")
    return out


def _prepare_prompt(
    prompt: str,
    preset: str,
    art_type: str | None = None,
    tile_x: bool = False,
    tile_y: bool = False,
    transparent: bool = True,
    key_rgb: tuple[int, int, int] = KEY_MAGENTA,
    key_name: str = "magenta",
) -> str:
    """Add the asset-type prompt cue and seamless-tiling cue (when absent), and for transparent draft-guided
    sprite presets explicitly preserve the flat chroma-key background (`key_name` / `key_rgb`)."""
    text = prompt
    prof = _art_profile(art_type)
    hint = (prof or {}).get("prompt_hint") or ""
    if hint and hint.lower() not in text.lower():
        text = f"{hint}. {text}"
    if (tile_x or tile_y) and "seamless" not in text.lower():
        text = f"{text.rstrip('. ')}. {SEAMLESS_CUE}."
    if not transparent or preset not in ("kleinedit", "zctrl"):
        return text
    low = text.lower()
    hx = key_hex(key_rgb)
    named = key_name in KEY_CANDIDATES
    # Only an explicit background cue counts: a bare color word ("green cape") must not suppress it.
    if hx in low or hx[1:] in low or (named and f"{key_name} background" in low):
        return text
    label = f"bright {key_name}" if named else "chroma-key"
    return (
        f"{text.rstrip('. ')}. Keep the exact solid flat {label} {hx} background "
        "completely untouched and empty; single isolated sprite matching the reference pose, "
        "no scenery, no floor, no background walls."
    )


def _pixelize_keyed(
    src: Image.Image,
    size: tuple[int, int],
    pal_arr: np.ndarray | None,
    key_tol: int,
    colors: int | None = None,
    metric: str = "redmean",
    dither: str = "none",
    key_rgb: tuple[int, int, int] = KEY_MAGENTA,
    despill: bool = True,
) -> Image.Image:
    """Key `key_rgb` first; if diffusion drifted the flat background off the key, fall back to corner flood-fill.

    With ``despill`` the key-blended silhouette fringe is removed before palette snapping. With
    ``pal_arr=None`` the opaque pixels are quantized to an auto palette of ``colors`` k-means centroids.
    """
    opts = {"palette": pal_arr, "colors": None if pal_arr is not None else colors, "metric": metric, "dither": dither}
    im, _ = pixelize_image(src, size=size, key_color=tuple(key_rgb), key_tol=key_tol, despill=despill, **opts)
    arr = np.asarray(im)
    corners_opaque = sum(int(arr[y, x, 3] >= 128) for y, x in ((0, 0), (0, -1), (-1, 0), (-1, -1)))
    if corners_opaque >= 3:
        im, _ = pixelize_image(src, size=size, bg="corners", **opts)
    return im


def _save_review_sheet(items: list[tuple[str, Image.Image, str]], out_path: str) -> None:
    """Save a crisp pixel-font candidate review sheet (labels tinted green PASS / red FAIL)."""
    from .sheet import render_contact_sheet

    def _st(st: str) -> str:
        st = str(st).strip().lower()
        return "PASS" if st in ("ok", "pass") else ("FAIL" if st in ("fail", "error") else st)

    status = {lbl: _st(st) for lbl, _, st in items}
    n_pass = sum(1 for v in status.values() if v == "PASS")
    # Keep the historical review zoom (4x for <=44px sprites, else 2x), shrunk only if one cell can't fit.
    sc = 4 if max(items[0][1].size) <= 44 else 2
    widest = max(im.width for _, im, _ in items)
    while sc > 1 and widest * sc + 24 > 1600:
        sc -= 1
    render_contact_sheet([(lbl, im) for lbl, im, _ in items], out_path, scale=sc, status=status,
                         header=f"review: {len(items)} candidates, {n_pass} pass")


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------

def _neutral_score(im: Image.Image, lint_pass: bool, cols: int, target_cap: int) -> float:
    """Genre-neutral draftless score: lint pass, palette richness and healthy (not dark-biased) contrast."""
    arr = np.asarray(im.convert("RGBA"))
    opaque = arr[..., 3] >= 128
    rgb = arr[..., :3][opaque].astype(np.float64)
    lum_std = float((rgb @ np.array([0.299, 0.587, 0.114])).std()) if len(rgb) else 0.0
    cap = max(1, target_cap)
    return ((5.0 if lint_pass else 0.0) + min(cols, cap) / cap * 2.5 + min(lum_std / 40.0, 1.0) * 1.5)


def _option_warnings(
    preset: str, transparent: bool, strength: float | None, res: int | None, midnight_sky: bool, ref_path: str | None
) -> list[str]:
    warns: list[str] = []
    if strength is not None and strength != DEFAULT_STRENGTH and preset != "zctrl":
        warns.append(f"--strength {strength} is ignored by preset '{preset}' (only zctrl uses ControlNet strength)")
    if res is not None and res != DEFAULT_RES and preset != "style":
        warns.append(f"--res {res} is ignored by preset '{preset}' (draft presets render at the draft's upscaled size)")
    if midnight_sky and transparent:
        warns.append(f"--midnight-sky is ignored by preset '{preset}' with transparent output (only opaque style backdrops)")
    if ref_path and preset != "kleinedit":
        warns.append(f"--ref is ignored by preset '{preset}' (only kleinedit accepts a style reference)")
    return warns


def generate_asset(
    prompt: str,
    out_path: str,
    palette_path: str | None = None,
    preset: str | None = None,
    draft_path: str | None = None,
    ref_path: str | None = None,
    size: tuple[int, int] | None = None,
    bg: str | None = None,
    n: int = 3,
    seed: int | None = None,
    strength: float | None = DEFAULT_STRENGTH,
    res: int | None = DEFAULT_RES,
    outline_black: bool | None = None,
    midnight_sky: bool = False,
    sheet_path: str | None = None,
    key_tol: int = 55,
    keep_candidates: str | None = None,
    workflow_path: str | None = None,
    on_progress: ProgressFn | None = None,
    timeout_s: float = 600,
    poll_interval: float = 1.0,
    should_cancel: Callable[[], bool] | None = None,
    *,
    art_type: str | None = None,
    colors: int | None = None,
    metric: str | None = None,
    dither: str | None = None,
    tile_x: bool | None = None,
    tile_y: bool | None = None,
    key_color: str | tuple[int, int, int] | None = "auto",
    despill: bool = True,
) -> dict:
    """Generate N candidates via ComfyUI, auto-score with lint, and save the winning PNG.

    All N prompts are queued up front, then collected. `timeout_s` is per candidate.
    `on_progress(event: dict)` receives `submitted`, `rendered`, and `scored` events.

    `art_type` (see :data:`ART_TYPES`) supplies defaults for preset, size, background, outline, metric,
    dither and tiling; every explicit argument overrides its profile value. Without a `palette_path`,
    `colors` k-means centroids per candidate form an auto palette. `tile_x`/`tile_y` crossfade the wrap
    seams of the high-res render before quantization so the result tiles seamlessly.

    `key_color` picks the chroma-key background painted behind the draft and keyed out of each render:
    `"auto"` (default) chooses the candidate furthest from the palette (or the draft's colors with an auto
    palette), or pass a :data:`~mode8.pixelize.KEY_CANDIDATES` name, `"#rrggbb"` or an `(r, g, b)` tuple.
    `despill` strips key-blended edge fringe before palette snapping.
    """
    prof = _art_profile(art_type)
    if preset is None:
        preset = prof["preset"] if prof else "kleinedit"
    if preset not in PRESETS:
        raise InputError(f"unknown preset {preset!r}; expected one of {PRESETS}")
    if preset in ("kleinedit", "zctrl") and not draft_path:
        raise InputError(f"--preset {preset} requires --draft <1x_pose.png>")
    n = check_int(n, "n", 1, MAX_CANDIDATES)
    if res is not None:
        res = check_int(res, "res", 1, MAX_RENDER_RES)
    size = check_size(size)
    if colors is not None:
        if isinstance(colors, bool) or int(colors) < 1:
            raise InputError(f"colors must be >= 1, got {colors!r}")
        colors = int(colors)
    if palette_path is None and colors is None:
        raise InputError("specify a palette (--palette) or an auto-palette color count (--colors N)")
    metric = metric or (prof["metric"] if prof else "redmean")
    dither = dither or (prof["dither"] if prof else "none")
    if metric not in METRICS:
        raise InputError(f"unknown metric {metric!r}; expected one of {METRICS}")
    if dither not in DITHERS:
        raise InputError(f"unknown dither {dither!r}; expected one of {DITHERS}")
    tile_x = bool(prof["tile_x"] if prof else False) if tile_x is None else bool(tile_x)
    tile_y = bool(prof["tile_y"] if prof else False) if tile_y is None else bool(tile_y)
    # Python API default stays False without an art_type (front-ends pass their own default explicitly).
    outline_black = bool(prof["outline_black"] if prof else False) if outline_black is None else bool(outline_black)
    if bg is None:
        bg = "corners" if (prof and preset == "style" and prof["transparent"]) else "none"
    if bg not in BG_MODES:
        raise InputError(f"unknown bg {bg!r}; expected one of {BG_MODES}")
    if size is None:
        if draft_path:
            with Image.open(draft_path) as d:
                size = d.size
        elif prof:
            size = tuple(prof["default_size"])
        else:
            raise InputError("specify --size WxH or --draft PATH.png")
    tw, th = (int(v) for v in size)
    pal_arr: np.ndarray | None = None
    pal_set: set | None = None
    if palette_path is not None:
        palette_path = resolve_palette(palette_path)
        pal_arr = load_palette(palette_path)
        pal_set = load_palette_set(palette_path)
    key_pal = pal_arr
    if key_pal is None and draft_path:
        with Image.open(draft_path) as d:
            d_arr = np.asarray(d.convert("RGBA"))
        d_rgb = d_arr[..., :3][d_arr[..., 3] >= 128]
        key_pal = np.unique(d_rgb.reshape(-1, 3), axis=0) if len(d_rgb) else None
    key_rgb, key_name, key_margin = parse_key_color(key_color, key_pal)
    base_seed = seed if seed is not None else random.randrange(2**31)
    render_res = res or DEFAULT_RES
    eff_strength = DEFAULT_STRENGTH if strength is None else strength
    transparent = bg != "opaque" and (preset in ("kleinedit", "zctrl") or bg == "corners")
    keyed = transparent and preset in ("kleinedit", "zctrl")

    warnings = _option_warnings(preset, transparent, strength, res, midnight_sky, ref_path)
    if keyed:
        warnings.extend(_key_warnings(key_rgb, key_name, key_margin, key_tol, key_pal))
    if palette_path is not None and colors is not None:
        warnings.append(f"--colors {colors} is ignored because --palette is set (the palette wins)")
    if (tile_x or tile_y) and transparent:
        warnings.append("seamless tiling on a transparent asset: only opaque pixels are guaranteed to wrap")
    template = load_workflow(preset, workflow_path)
    slots = workflow_slots(template)
    if "seed" not in slots and n > 1:
        warnings.append("workflow has no {{seed}} slot: all candidates will likely be identical")
    uses_draft = bool(draft_path) and "draft_image" in slots
    if draft_path and not uses_draft:
        warnings.append("workflow has no {{draft_image}} slot: the draft is ignored for rendering and silhouette scoring")

    check_comfy()

    draft_name = ref_name = None
    if uses_draft and draft_path:
        draft_name, render_size, crop = _upload_draft(draft_path, key_rgb=key_rgb)
        if ref_path and preset == "kleinedit":
            ref_name, _, _ = _upload_draft(ref_path, key_rgb=key_rgb)
    else:
        render_size = _aspect_render_size(tw, th, render_res)
        rw, rh = render_size
        # Center-crop when extreme target aspect ratios hit the render_size clamp so output is never squashed.
        target_ratio = tw / th
        render_ratio = rw / rh
        if render_ratio > target_ratio * 1.02:
            cw = max(1, int(round(rh * target_ratio)))
            ox = (rw - cw) // 2
            crop = (ox, 0, ox + cw, rh)
        elif target_ratio > render_ratio * 1.02:
            ch = max(1, int(round(rw / target_ratio)))
            oy = (rh - ch) // 2
            crop = (0, oy, rw, oy + ch)
        else:
            crop = (0, 0, rw, rh)

    allowed_pal: set | None = None
    if pal_set is not None:
        allowed_pal = (pal_set | {(0, 0, 0)}) if outline_black else set(pal_set)
        if midnight_sky:
            allowed_pal |= {(8, 8, 24)}
    max_colors = None if pal_set is not None else colors + int(outline_black) + int(midnight_sky)
    quant_colors = None if pal_arr is not None else colors
    target_cap = min(max(4, colors if pal_arr is None else len(pal_arr)), 16)

    draft_im = None
    sheet_items: list[tuple[str, Image.Image, str]] = []
    if uses_draft and draft_path:
        with Image.open(draft_path) as d:
            draft_im = d.convert("RGBA")
        sheet_items.append(("DRAFT", draft_im, "draft"))

    if keep_candidates:
        os.makedirs(keep_candidates, exist_ok=True)

    w_render, h_render = render_size
    common = {
        "prompt": _prepare_prompt(prompt, preset, art_type, tile_x, tile_y, transparent=transparent,
                                  key_rgb=key_rgb, key_name=key_name),
        "draft_image": draft_name,
        "ref_image": ref_name,
        "width": w_render,
        "height": h_render,
        "res": render_res,
        "strength": eff_strength,
        "lora_strength": 1.0,
        **preset_models(preset),
    }

    scored: list[dict] = []
    with tempfile.TemporaryDirectory(prefix="mode8_gen_") as td:
        pids: dict[int, str] = {}
        raw_paths: dict[int, str] = {}
        try:
            for idx in range(1, n + 1):
                graph = fill_workflow(template, {**common, "seed": base_seed + idx - 1})
                pids[idx] = _submit(graph)
                raw_paths[idx] = os.path.join(td, f"raw_{idx}.png")
                if on_progress:
                    on_progress({"event": "submitted", "index": idx, "prompt_id": pids[idx], "seed": base_seed + idx - 1})
        except BaseException:
            _cancel_queued(list(pids.values()))
            raise
        cand_errors = _collect(pids, raw_paths, timeout_s * n, poll_interval, on_progress, should_cancel)
        if cand_errors:
            warnings.extend(cand_errors[i] for i in sorted(cand_errors))

        for idx in range(1, n + 1):
            if idx in cand_errors:
                continue
            cand_seed = base_seed + idx - 1
            with Image.open(raw_paths[idx]) as raw:
                raw_rgb = raw.convert("RGB")
            if uses_draft:
                src = raw_rgb.resize(render_size).crop(crop)
            elif crop != (0, 0, render_size[0], render_size[1]):
                src = raw_rgb.resize(render_size).crop(crop)
            else:
                src = raw_rgb
            src = _make_seamless(src, tile_x, tile_y)
            if keyed:
                im = _pixelize_keyed(src, (tw, th), pal_arr, key_tol, colors=quant_colors, metric=metric,
                                     dither=dither, key_rgb=key_rgb, despill=despill)
            else:
                im, _ = pixelize_image(src, size=(tw, th), palette=pal_arr, colors=quant_colors,
                                       bg="corners" if transparent else None, metric=metric, dither=dither)

            if transparent:
                im = add_outer_outline(im) if outline_black else clean_stray_islands(im)
            else:
                arr = np.array(im.convert("RGB").convert("RGBA"))
                if midnight_sky:
                    arr[(arr[..., :3] == 0).all(axis=-1)] = (8, 8, 24, 255)
                im = Image.fromarray(arr, "RGBA")

            res_lint = lint_image(
                im, size=(tw, th), palette=allowed_pal, draft=draft_im, max_colors=max_colors,
                allow_outline_black=outline_black, file_label=f"candidate_{idx}",
                key_color=key_rgb if keyed else None,
            )
            m = res_lint["metrics"]
            ok = res_lint["pass"]
            cols = m.get("colors", 0)
            seam = _seam_diff(im, tile_x, tile_y) if (tile_x or tile_y) else None
            if draft_im is not None:
                iou = m.get("draft_iou", 0.0)
                miou = m.get("draft_iou_mirrored", 0.0)
                score = (10.0 if ok else 0.0) + iou * 5.0 + (iou - miou) * 3.0 + min(cols, 5) * 0.4
                lbl = f"#{idx} {'PASS' if ok else 'FAIL'} {iou:.2f}/{miou:.2f}"
            else:
                score = _neutral_score(im, ok, cols, target_cap)
                lbl = f"#{idx} {'PASS' if ok else 'FAIL'} c={cols}"
            if seam is not None:
                score -= min(seam / 30.0, 2.0)
                lbl += f" s={seam:.0f}"

            final_p = os.path.join(td, f"final_{idx}.png")
            im.save(final_p)
            cand: dict = {
                "index": idx,
                "seed": cand_seed,
                "score": round(score, 3),
                "pass": ok,
                "colors_used": cols,
                "draft_iou": m.get("draft_iou"),
                "draft_iou_mirrored": m.get("draft_iou_mirrored"),
                "file": None,
            }
            if seam is not None:
                cand["seam_diff"] = round(seam, 3)
            if keep_candidates:
                kept = os.path.join(keep_candidates, f"cand_{idx}.png")
                kept_raw = os.path.join(keep_candidates, f"raw_{idx}.png")
                shutil.copy2(final_p, kept)
                shutil.copy2(raw_paths[idx], kept_raw)
                cand["file"] = kept
                cand["raw_file"] = kept_raw
            sheet_items.append((lbl, im, "ok" if ok else "fail"))
            scored.append({"score": score, "path": final_p, "cand": cand, "lint": res_lint})
            if on_progress:
                on_progress({"event": "scored", **cand})

        if sheet_path:
            _save_review_sheet(sheet_items, sheet_path)

        best = max(scored, key=lambda s: s["score"])  # first max wins ties (stable)
        os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
        shutil.copy2(best["path"], out_path)

    best_lint = best["lint"]
    return {
        "out": out_path,
        "size": [tw, th],
        "preset": preset,
        "art_type": art_type,
        "palette": palette_path,
        "colors": quant_colors,
        "metric": metric,
        "dither": dither,
        "tile_x": tile_x,
        "tile_y": tile_y,
        "bg": bg,
        "transparent": transparent,
        "outline_black": outline_black,
        "render_size": [int(render_size[0]), int(render_size[1])],
        "seed": base_seed,
        "chosen_index": best["cand"]["index"],
        "score": round(best["score"], 3),
        "colors_used": best_lint["metrics"].get("colors", 0),
        "draft_iou": best_lint["metrics"].get("draft_iou"),
        "draft_iou_mirrored": best_lint["metrics"].get("draft_iou_mirrored"),
        "seam_diff": best["cand"].get("seam_diff"),
        "pass": best["cand"]["pass"],
        "lint_errors": best_lint["errors"],
        "candidates": [s["cand"] for s in scored],
        "failed_candidates": [{"index": i, "failure": {"type": "CandidateFailed", "msg": cand_errors[i]}}
                              for i in sorted(cand_errors)],
        "warnings": warnings,
        "workflow": workflow_path or workflow_template_path(preset),
        "key_tol": key_tol,
        "key_color": key_hex(key_rgb),
        "key_name": key_name,
        "key_margin": round(key_margin, 4),
        "despill": bool(despill),
        "key_fringe_pixels": best_lint["metrics"].get("key_fringe_pixels"),
        "sheet": sheet_path,
        "keep_candidates": keep_candidates,
    }
