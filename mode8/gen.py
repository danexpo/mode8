"""mode8.gen: Offline ComfyUI draft-guided pixel-art generator.

Supports open-weight local ComfyUI workflows (AMD ROCm or NVIDIA CUDA):
  - kleinedit (characters, enemies, bosses): FLUX.2 Klein 4B edit that repaints a --draft blockout (+ optional --ref)
  - style: Z-Image-Turbo + pixel LoRA, text to image (portraits, scenes, isometric props, icons, tiles)

Workflows are ComfyUI API-format JSON templates in `mode8/workflows/` (or a user `workflow_path`)
with `{{slot}}` placeholders. Model filenames can be overridden via `MODE8_*` environment variables.
The ComfyUI address is, in order: the `comfy_url` argument (`--comfy-url`), the COMFY_URL environment
variable, the `comfy_url` of the nearest `mode8.toml` at or above the current directory, and finally
http://127.0.0.1:8188 (see :func:`resolve_comfy_url`).
"""
from __future__ import annotations

import contextlib
import base64
import contextvars
import copy
import functools
import json
import os
import random
import re
import shutil
import socket
import struct
import tempfile
import threading
import time
import tomllib
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Callable, Iterator

import numpy as np
from PIL import Image

from .errors import InputError
from .limits import MAX_CANDIDATES, MAX_RENDER_RES, check_int, check_size
from .lint import lint_image
from .pixelize import (
    DITHERS,
    KEY_CANDIDATES,
    METRICS,
    key_hex,
    load_palette,
    load_palette_set,
    parse_key_color,
    resolve_palette,
    srgb_to_oklab,
)

KEY_MAGENTA = (255, 0, 255)
PRESETS = ("kleinedit", "style")  # BC8: zctrl removed (the round 1 spike lost to kleinedit)
WORKFLOWS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "workflows")

DEFAULT_STRENGTH = 0.78
DEFAULT_RES = 1024
RENDER_MIN = 512
RENDER_MAX = 1536
STYLE_RENDER_MIN = 256  # matched style renders may go this small (an icon renders at ~288 px)
STYLE_RENDER_MAX = 1792  # opaque style renders may go this large so a 240x135 scene gets 240 art pixels
STYLE_BLOCK = 7.0  # art pixel the style preset (Z-Image + pixel LoRA) draws, in render pixels (measured 6.3 to 6.8)
SUBJECT_FILL = 0.8  # share of the render a centered subject typically fills (transparent style renders)
BG_MODES = ("transparent", "fill", "keep")  # T1-5 (BC): were none / corners / opaque
_OLD_BG = {"corners": "transparent", "opaque": "keep", "none": None}
PROMPT_MODES = ("auto", "raw")
REDUCTION_WARN = 2.0  # BC3/T1-5: warn when the art is reduced more than this to fit the target

SEAMLESS_CUE = "seamless tileable texture, edges wrap perfectly with no visible seam"

# Asset-type profiles: per-genre defaults for preset, target size, alpha, outline, quantization and prompt cue.
# Sizes are what the models can fill (BC3); `colors` is the auto-palette size (BC4); `fit` / `anchor` say how a
# text-to-image render maps onto the canvas (draft-guided renders always map the draft's area).
ART_TYPES: dict[str, dict] = {
    "sprite": {
        "label": "Sprite", "preset": "kleinedit", "default_size": (64, 72), "transparent": True,
        "outline_black": True, "metric": "oklab", "dither": "none", "tile_x": False, "tile_y": False,
        "colors": 16, "anchor": "bottom",
        "prompt_hint": "",
        "style_hint": "full body pixel art game sprite, side view, crisp readable silhouette",
        "repaint_style": "pixel art game sprite",
    },
    "portrait": {
        "label": "Portrait / Bust", "preset": "style", "default_size": (96, 96), "transparent": False,
        "outline_black": False, "metric": "oklab", "dither": "none", "tile_x": False, "tile_y": False,
        "colors": 32, "anchor": "bottom", "bg": "fill",
        "prompt_hint": "pixel art character portrait bust, expressive face, head and shoulders framing, "
                       "clean crisp pixel clusters, no border, no frame, no text",
    },
    "isometric": {
        "label": "Isometric Asset", "preset": "style", "default_size": (96, 96), "transparent": True,
        "outline_black": True, "metric": "oklab", "dither": "none", "tile_x": False, "tile_y": False,
        "colors": 24, "anchor": "center",
        "prompt_hint": "2:1 dimetric isometric pixel art game asset, single isolated object, crisp pixel edges, "
                       "clean top-left lighting, no frame, no text",
    },
    "topdown": {
        "label": "Top-Down RPG", "preset": "kleinedit", "default_size": (48, 48), "transparent": True,
        "outline_black": True, "metric": "oklab", "dither": "none", "tile_x": False, "tile_y": False,
        "colors": 16, "anchor": "bottom",
        "prompt_hint": "3/4 top-down 16-bit RPG pixel art sprite, crisp readable silhouette",
        "repaint_style": "3/4 top-down RPG pixel art game sprite",
    },
    "scene": {
        "label": "Scene / Cutscene / Title", "preset": "style", "default_size": (240, 135), "transparent": False,
        "outline_black": False, "metric": "oklab", "dither": "none", "tile_x": False, "tile_y": False,
        "colors": 48, "anchor": "center",
        "prompt_hint": "detailed 16-bit pixel art scene illustration, rich composition, crisp pixel clusters, "
                       "clean atmospheric lighting, a calm sky with soft cloud shapes and no streaks or stripes, "
                       "no border, no frame, no text",
    },
    "icon": {
        "label": "Inventory Icon", "preset": "style", "default_size": (32, 32), "transparent": True,
        "outline_black": True, "metric": "oklab", "dither": "none", "tile_x": False, "tile_y": False,
        "colors": 16, "anchor": "center",
        "prompt_hint": "single game item, 16-bit pixel art inventory icon, centered, bold readable silhouette, "
                       "rich 3-tone cel shading with bright specular highlight and deep shadow, dark 1px outline, "
                       "no frame, no sticker backing, no border, no text",
    },
    "pc98": {
        "label": "PC-98 Cutscene", "preset": "style", "default_size": (256, 160), "transparent": False,
        "outline_black": False, "metric": "oklab", "dither": "bayer4", "tile_x": False, "tile_y": False,
        "colors": 16, "anchor": "center",
        "prompt_hint": "1990s NEC PC-9801 anime visual novel cutscene CG illustration, dramatic high-contrast lighting, "
                       "crisp 1px dark ink lineart, bold cel shadows, 16-color ordered dithered gradients, "
                       "retro Japanese adventure game art, no border, no frame, no dialogue box, no text",
    },
    "vn_bust": {
        "label": "Visual Novel Bust", "preset": "style", "default_size": (128, 160), "transparent": True,
        "outline_black": True, "metric": "oklab", "dither": "none", "tile_x": False, "tile_y": False,
        "colors": 24, "anchor": "bottom",
        "prompt_hint": "16-bit visual novel character half-body bust sprite, head shoulders and upper torso, "
                       "expressive anime pixel art face, clean cel shading, crisp 1px dark outline, "
                       "no border, no frame, no text",
    },
}
# T1-7 / D2 (BC20): `--art-type tile` is removed. Round 1 showed noise; the round 2 spike (Klein repainting a
# procedural tile with 3x3 wrap padding, cobble x3 seeds, r2/T1/sheets/tile_spike.png) lost the grid and the
# stone layout and failed the lattice rule every time. Terrain comes from the procedural generator.
REMOVED_ART_TYPES: dict[str, str] = {
    "tile": ("--art-type tile was removed: a diffusion model cannot draw a terrain tile that survives repetition "
             "(it reads as a grid or a seam). Use `mode8 tile <kind>` for terrain (procedural, with variants) and "
             "`mode8 autotile <kind>` for edges and corners."),
}
ART_TYPE_ORDER: tuple[str, ...] = ("sprite", "portrait", "isometric", "topdown", "scene", "icon", "pc98", "vn_bust")
DEFAULT_COLORS = 16  # auto-palette size without an art type

_CATALOG_KEYS = ("label", "preset", "transparent", "outline_black", "metric", "dither", "tile_x", "tile_y", "colors")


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
    if art_type in REMOVED_ART_TYPES:
        raise InputError(REMOVED_ART_TYPES[art_type], param="art_type")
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


def _cut_path(cost: np.ndarray, lo: int, hi: int) -> np.ndarray:
    """Cyclic minimum-cost path through `cost` rows choosing one column in [lo, hi] per row, moving at most
    one column between rows (first and last row included, so the path also wraps)."""
    h = cost.shape[0]
    cols = np.arange(lo, hi + 1)
    sub = cost[:, lo:hi + 1]
    m = len(cols)
    best_total, best_path = np.inf, None
    for s0 in range(m):
        dp = np.full(m, np.inf)
        dp[s0] = sub[0, s0]
        back = np.zeros((h, m), dtype=np.int32)
        for y in range(1, h):
            cand = np.stack([np.roll(dp, 1), dp, np.roll(dp, -1)])
            cand[0, 0] = np.inf
            cand[2, -1] = np.inf
            k = cand.argmin(axis=0)
            back[y] = np.arange(m) + (k - 1)
            dp = cand[k, np.arange(m)] + sub[y]
        ends = np.arange(m)
        ok = np.abs(ends - s0) <= 1
        tot = np.where(ok, dp, np.inf)
        j = int(tot.argmin())
        if tot[j] < best_total:
            path = np.zeros(h, dtype=np.int32)
            path[-1] = j
            for y in range(h - 1, 0, -1):
                path[y - 1] = back[y, path[y]]
            best_total, best_path = tot[j], path
    return cols[best_path]


def _quilt_axis(arr: np.ndarray, axis: int) -> np.ndarray:
    """Make an (H, W, C) pixel image periodic along `axis` without blending (T1-11).

    The image is paired with itself shifted by half (continuous across the wrap). Near the wrap the shifted
    copy is used, in the middle the original, and the two switch along minimum-error cuts: the columns
    (or rows) where both copies already agree, so no seam, ghost or new color appears."""
    a = arr if axis == 1 else arr.transpose(1, 0, 2)
    h, n = a.shape[:2]
    if n < 8:
        return arr
    b = np.roll(a, n // 2, axis=1)
    la, lb = srgb_to_oklab(a[..., :3].astype(float)), srgb_to_oklab(b[..., :3].astype(float))
    diff = np.sqrt(((la - lb) ** 2).sum(axis=-1))
    # a cut at column c puts b[c-1] next to a[c]: natural when a and b agree at c-1 or at c
    cost = np.full((h, n), np.inf)
    cost[:, 1:] = np.minimum(diff[:, :-1], diff[:, 1:]) + 1e-3
    band = max(3, n // 4)
    left = _cut_path(cost, 1, band)
    right = _cut_path(cost, n - band, n - 1)
    j = np.arange(n)[None, :]
    use_b = (j < left[:, None]) | (j >= right[:, None])
    out = np.where(use_b[..., None], b, a)
    return out if axis == 1 else out.transpose(1, 0, 2)


def make_tileable(im: Image.Image, tile_x: bool = True, tile_y: bool = True) -> Image.Image:
    """Make a pixel image wrap seamlessly on the requested axes (minimum-error cuts, no crossfade)."""
    arr = np.asarray(im.convert("RGBA")).copy()
    if tile_x:
        arr = _quilt_axis(arr, 1)
    if tile_y:
        arr = _quilt_axis(arr, 0)
    return Image.fromarray(np.ascontiguousarray(arr), "RGBA")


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
    "MODE8_ZIMAGE_CN": "Z-Image-Turbo-Fun-Controlnet-Union.safetensors",  # no preset uses it since BC8 (doctor, T9)
    "MODE8_ZIMAGE_LORA": "pixel_art_style_z_image_turbo.safetensors",
}

# Workflow model slot -> environment variable, per preset.
PRESET_MODEL_SLOTS: dict[str, dict[str, str]] = {
    "kleinedit": {"unet": "MODE8_KLEIN_UNET", "clip": "MODE8_KLEIN_CLIP", "vae": "MODE8_KLEIN_VAE"},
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


DEFAULT_COMFY_URL = "http://127.0.0.1:8188"
# The ComfyUI URL a running generate_asset / inpaint_region / generate_cast call resolved (per thread / task).
_COMFY_URL: contextvars.ContextVar[str | None] = contextvars.ContextVar("mode8_comfy_url", default=None)


def _project_comfy_url(start: str | os.PathLike | None = None) -> str | None:
    """``comfy_url`` of the nearest ``mode8.toml`` at or above `start` (default: the current directory)."""
    try:
        here = Path(start if start is not None else os.getcwd()).resolve()
    except OSError:
        return None
    for d in (here, *here.parents):
        cfg = d / "mode8.toml"
        if cfg.is_file():
            try:
                with open(cfg, "rb") as fh:
                    url = tomllib.load(fh).get("comfy_url")
            except (OSError, ValueError):  # unreadable / malformed: fall through to the default
                return None
            return url.strip() if isinstance(url, str) and url.strip() else None
    return None


def check_comfy_url(url: Any, param: str = "comfy_url") -> str:
    """`url` (an explicit ComfyUI URL) validated: an ``http://`` / ``https://`` URL string, trailing ``/`` dropped."""
    if not isinstance(url, str) or not url.strip():
        raise InputError(f"{param} must be a non-empty URL string, got {url!r}", param=param)
    url = url.strip()
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise InputError(f"{param} must be an http:// or https:// URL, got {url!r}", param=param)
    return url.rstrip("/")


def resolve_comfy_url(comfy_url: str | None = None, project_root: str | os.PathLike | None = None) -> str:
    """The ComfyUI base URL: `comfy_url` (``--comfy-url``) > ``COMFY_URL`` env > the ``comfy_url`` of the
    nearest ``mode8.toml`` at or above `project_root` (default: the current directory) > the default
    :data:`DEFAULT_COMFY_URL`. Inside a generate / inpaint / cast call the URL that call resolved wins."""
    if comfy_url is not None:
        return check_comfy_url(comfy_url)
    current = _COMFY_URL.get()
    if current:
        return current
    url = os.environ.get("COMFY_URL") or _project_comfy_url(project_root) or DEFAULT_COMFY_URL
    return url.rstrip("/")


@contextlib.contextmanager
def use_comfy_url(url: str | None) -> Iterator[None]:
    """Route every ComfyUI request made in this context (thread / task) to `url` (None: no override)."""
    token = _COMFY_URL.set(check_comfy_url(url) if url is not None else None)
    try:
        yield
    finally:
        _COMFY_URL.reset(token)


def _with_comfy_url(fn: Callable) -> Callable:
    """Decorator: resolve the call's keyword `comfy_url` once (:func:`resolve_comfy_url`) for its duration."""
    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        with use_comfy_url(resolve_comfy_url(kwargs.get("comfy_url"))):
            return fn(*args, **kwargs)
    return wrapper


def _comfy_url() -> str:
    return (_COMFY_URL.get() or os.environ.get("COMFY_URL") or DEFAULT_COMFY_URL).rstrip("/")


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
    """Raise :class:`BackendError` (a ``RuntimeError``) with a next step when ComfyUI does not answer."""
    try:
        _http("/system_stats", timeout=3)
    except Exception as exc:
        url = _comfy_url()
        raise BackendError(
            f"ComfyUI not reachable at {url} (no answer).",
            f"Start ComfyUI (`{os.environ.get('MODE8_COMFY_START') or COMFY_START_COMMAND}`), or point Mode 8 at "
            "it with --comfy-url / COMFY_URL / mode8.toml comfy_url; `mode8 doctor` checks the setup.", url,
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

KLEIN_CANVAS = 1024  # T1-1: draft-guided renders use square canvases of fixed sizes (no per-size GPU tuning)
PASS1_CANVASES = (512, 768, 1024)  # T1-1: the repaint renders small: the model draws simpler, chunkier forms
PASS1_MIN_BLOCK = 5  # ... but every art pixel still gets at least this many render pixels


def pass1_canvas(size: tuple[int, int]) -> int:
    """Canvas for the first (repaint) render of a draft of `size` (T1-1): the smallest of
    :data:`PASS1_CANVASES` that gives each art pixel :data:`PASS1_MIN_BLOCK` render pixels (512 for a 64x72
    sprite). At 1024 Klein paints an illustration with 3 px strokes that a 64 px sprite cannot hold; at 512
    the same subject comes out as fewer, larger forms (spike r2/T1: reduction 5:1 -> 2.6:1, a cleaner
    second pass). Only these sizes are used, so a GPU tunes each shape once."""
    for c in PASS1_CANVASES:
        if draft_canvas(size, c)[0] >= PASS1_MIN_BLOCK:
            return c
    return PASS1_CANVASES[-1]
DRAFT_PAD = 0.08  # T1-1 / T2 note: key margin per side around the draft, so the model never crops the figure
REF_RENDER_MIN = 257  # a --ref this large is a picture (uploaded as is, fit to the canvas), not a 1x sprite


def draft_canvas(size: tuple[int, int], canvas: int = KLEIN_CANVAS, pad: float = DRAFT_PAD) -> tuple[int, int, int, int]:
    """Where a 1x draft of `size` lands on the square render canvas: ``(block, side, ox, oy)``.

    The draft gets a key margin of `pad` of its long side on every side and is nearest-upscaled by the largest
    whole `block` that fits `canvas`, centered (so a 64x72 draft draws 12 render pixels per art pixel). A
    draft too large for the canvas widens it (rounded up to 16)."""
    w, h = (int(v) for v in size)
    side = max(w, h)
    padded = side + 2 * int(round(side * pad))
    c = max(int(canvas), padded + (-padded) % 16)
    k = max(1, c // padded)
    return k, c, (c - w * k) // 2, (c - h * k) // 2


def _upload_image(path: str) -> str:
    """Upload a PNG to ComfyUI's input folder; returns the name ComfyUI stored it under.

    The name is the content hash, so the same draft uploaded twice is the same input and ComfyUI can reuse a
    cached render for the same seed."""
    import hashlib

    boundary = uuid.uuid4().hex
    with open(path, "rb") as fh:
        raw_bytes = fh.read()
    fname = f"mode8_{hashlib.sha1(raw_bytes).hexdigest()[:20]}.png"
    body = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="image"; filename="{fname}"\r\n'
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
            return json.loads(resp.read())["name"]
    except urllib.error.HTTPError as exc:
        exc.close()
        raise


def _upload_draft(
    path_or_im: str | Image.Image, key_rgb: tuple[int, int, int] = KEY_MAGENTA, canvas: int = KLEIN_CANVAS,
    pad: float = DRAFT_PAD,
) -> tuple[str, tuple[int, int], tuple[int, int, int, int]]:
    """Put a 1x draft on the square `key_rgb` render canvas (:func:`draft_canvas`) and upload it to ComfyUI.

    Returns ``(name, canvas size, crop box of the draft on the canvas)``. A picture (either side at least
    :data:`REF_RENDER_MIN` px, e.g. a render used as ``--ref``) is fitted inside the canvas instead of upscaled."""
    if isinstance(path_or_im, Image.Image):
        im = path_or_im.convert("RGBA")
    else:
        with Image.open(path_or_im) as src_im:
            im = src_im.convert("RGBA")
    key = tuple(int(v) for v in key_rgb) + (255,)
    if max(im.size) >= REF_RENDER_MIN:
        c = max(int(canvas), 16)
        fit = im.copy()
        fit.thumbnail((c, c), Image.LANCZOS)
        canvas_im = Image.new("RGBA", (c, c), key)
        ox, oy = (c - fit.width) // 2, (c - fit.height) // 2
        canvas_im.alpha_composite(fit, (ox, oy))
        crop = (ox, oy, ox + fit.width, oy + fit.height)
    else:
        k, c, ox, oy = draft_canvas(im.size, canvas, pad)
        canvas_im = Image.new("RGBA", (c, c), key)
        canvas_im.alpha_composite(im.resize((im.width * k, im.height * k), Image.NEAREST), (ox, oy))
        crop = (ox, oy, ox + im.width * k, oy + im.height * k)
    with tempfile.NamedTemporaryFile(prefix="mode8_", suffix=".png", delete=False) as tf:
        tmp_path = tf.name
    try:
        canvas_im.convert("RGB").save(tmp_path)
        return _upload_image(tmp_path), canvas_im.size, crop
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)


_CLIENT_ID: contextvars.ContextVar[str | None] = contextvars.ContextVar("mode8_comfy_client", default=None)


def _submit(graph: dict) -> str:
    cid = _CLIENT_ID.get() or str(uuid.uuid4())
    return json.loads(_http("/prompt", {"prompt": graph, "client_id": cid}))["prompt_id"]


def _output_image(entry: dict) -> dict:
    outputs = entry.get("outputs") or {}
    if outputs.get("save", {}).get("images"):
        return outputs["save"]["images"][0]
    for out in outputs.values():
        if isinstance(out, dict) and out.get("images"):
            return out["images"][0]
    raise RuntimeError("ComfyUI finished but produced no output images (does the workflow have a SaveImage node?)")


HISTORY_RETRIES = 3
BACKEND_WAIT_S = 30.0  # how long a failed backend gets to answer again before the run stops (BC9)


class GenerationCancelled(Exception):
    """Raised by :func:`generate_asset` when its ``should_cancel`` hook returns true."""


COMFY_START_COMMAND = "python main.py --listen 127.0.0.1 --port 8188"


class BackendError(RuntimeError):
    """ComfyUI failed: unreachable, crashed mid-run, or every candidate errored. The message says what
    happened and what to do next (``hint``); candidates that finished before a crash are returned, not lost.

    Attributes: ``hint`` (next step, plain words), ``url`` (the server), ``log_path`` (``MODE8_COMFY_LOG`` when
    set) and ``start_command`` (``MODE8_COMFY_START``, else the stock ComfyUI command)."""

    def __init__(self, message: str, hint: str | None = None, url: str | None = None):
        super().__init__(f"{message} {hint}" if hint else message)
        self.hint = hint
        self.url = url
        self.log_path = os.environ.get("MODE8_COMFY_LOG") or None
        self.start_command = os.environ.get("MODE8_COMFY_START") or COMFY_START_COMMAND

    def __reduce__(self):
        return (_rebuild_backend_error, (str(self), self.hint, self.url, self.log_path, self.start_command))


def _rebuild_backend_error(text: str, hint: str | None, url: str | None, log_path: str | None = None,
                           start_command: str | None = None) -> BackendError:
    err = BackendError.__new__(BackendError)
    RuntimeError.__init__(err, text)
    err.hint, err.url, err.log_path, err.start_command = hint, url, log_path, start_command
    return err


def _backend_hint(url: str) -> str:
    log = os.environ.get("MODE8_COMFY_LOG")
    start = os.environ.get("MODE8_COMFY_START") or COMFY_START_COMMAND
    where = f"its log ({log})" if log else "the ComfyUI console or log"
    return (f"Check {where} for the cause (a GPU memory fault stops the server), start ComfyUI again "
            f"(`{start}`), then run `mode8 doctor` and retry. Server: {url}.")


class _BackendDown(Exception):
    pass


def _cancel_queued(prompt_ids: list[str]) -> bool:
    """Best-effort: drop still-queued prompts from ComfyUI's queue (never raises)."""
    if not prompt_ids:
        return False
    try:
        _http("/queue", {"delete": list(prompt_ids)}, timeout=5)
        return True
    except Exception:  # noqa: BLE001 - cleanup must never mask the original error
        return False


def _backend_alive(timeout: float = 3.0) -> bool:
    try:
        _http("/system_stats", timeout=int(max(1, timeout)))
        return True
    except Exception:  # noqa: BLE001
        return False


RESTART_WAIT_S = 180.0  # T1-8: how long a configured start command gets to bring ComfyUI back


def comfy_start_command() -> str | None:
    """The command that restarts ComfyUI when the user opted in (T1-8): ``MODE8_COMFY_START``, else
    ``comfy_start`` in the nearest ``mode8.toml``; None when neither is set (Mode 8 never starts a server on
    its own)."""
    from .project import resolve_comfy_start

    try:
        return resolve_comfy_start()
    except Exception:  # noqa: BLE001 - an unreadable mode8.toml must not break generation
        return os.environ.get("MODE8_COMFY_START", "").strip() or None


def start_backend(command: str, wait_s: float = RESTART_WAIT_S, on_progress: ProgressFn | None = None,
                  index: int = 0, t0: float | None = None) -> bool:
    """Run the configured start command (detached, output discarded) and wait for ComfyUI to answer."""
    import subprocess

    t0 = time.monotonic() if t0 is None else t0
    if on_progress:
        on_progress({"event": "progress", "index": index, "stage": "restarting_backend", "step": None,
                     "steps": None, "elapsed": round(time.monotonic() - t0, 1)})
    try:
        subprocess.Popen(command, shell=True, start_new_session=True, stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        return False
    return _wait_backend(wait_s, on_progress, index, t0)


def loaded_unet() -> str | None:
    """The diffusion model of the last prompt ComfyUI ran (from ``/history``), or None when unknown."""
    try:
        hist = json.loads(_http("/history?max_items=1", timeout=5))
    except Exception:  # noqa: BLE001
        return None
    for entry in (hist or {}).values():
        graph = (entry.get("prompt") or [None, None, {}])[2] if isinstance(entry, dict) else {}
        for node in (graph or {}).values():
            if isinstance(node, dict) and node.get("class_type") == "UNETLoader":
                name = (node.get("inputs") or {}).get("unet_name")
                if isinstance(name, str):
                    return name
    return None


def free_models() -> bool:
    """Ask ComfyUI to unload every model and free VRAM (``POST /free``); best effort."""
    try:
        _http("/free", {"unload_models": True, "free_memory": True}, timeout=10)
        return True
    except Exception:  # noqa: BLE001
        return False


def prepare_model_family(preset: str) -> bool:
    """T1-8: before the first render of a preset, unload the other model family if ComfyUI ran it last.

    On a 16 GB card, Z-Image and Klein loaded together stop the server; one ``/free`` between families keeps
    a mixed queue (Z-Image group, then Klein group) running. Returns True when models were freed."""
    want = preset_models(preset).get("unet")
    last = loaded_unet()
    if last and want and last != want:
        return free_models()
    return False


def _wait_backend(wait_s: float, on_progress: ProgressFn | None, index: int, t0: float) -> bool:
    """Poll /system_stats until ComfyUI answers again or `wait_s` passes."""
    deadline = time.monotonic() + max(0.0, wait_s)
    while True:
        if _backend_alive(2):
            return True
        if time.monotonic() >= deadline:
            return False
        if on_progress:
            on_progress({"event": "progress", "index": index, "stage": "waiting_for_backend", "step": None,
                         "steps": None, "elapsed": round(time.monotonic() - t0, 1)})
        time.sleep(min(2.0, max(0.05, wait_s / 10)))


# --------------------------------------------------------------------------- progress feed (websocket)

_NODE_STAGES = {"sample": "sampling", "decode": "decoding", "save": "saving"}


class _ProgressFeed:
    """Best-effort reader of ComfyUI's ``/ws`` progress messages (stdlib only; any failure just disables it).

    Tracks, per prompt id, the executing node and the sampler step (``progress`` messages), so progress
    events can say "sampling, step 3 of 8" instead of a frozen percentage."""

    def __init__(self, base_url: str, client_id: str):
        self.state: dict[str, dict] = {}
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.ok = False
        self.sock = None
        self.thread = threading.Thread(target=self._run, args=(base_url, client_id), daemon=True)
        self.thread.start()

    def get(self, pid: str) -> dict:
        with self.lock:
            return dict(self.state.get(pid) or {})

    def close(self) -> None:
        self.stop.set()
        sock = self.sock
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass

    def _recv(self, n: int) -> bytes:
        buf = b""
        while len(buf) < n:
            if self.stop.is_set():
                raise OSError("closed")
            try:
                chunk = self.sock.recv(n - len(buf))
            except socket.timeout:
                continue
            if not chunk:
                raise OSError("eof")
            buf += chunk
        return buf

    def _run(self, base_url: str, client_id: str) -> None:
        try:
            u = urllib.parse.urlsplit(base_url)
            if u.scheme != "http" or not u.hostname:
                return
            port = u.port or 80
            self.sock = socket.create_connection((u.hostname, port), timeout=3)
            key = base64.b64encode(os.urandom(16)).decode()
            req = (f"GET /ws?clientId={client_id} HTTP/1.1\r\nHost: {u.hostname}:{port}\r\n"
                   f"Upgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Key: {key}\r\n"
                   "Sec-WebSocket-Version: 13\r\n\r\n")
            self.sock.sendall(req.encode())
            head = b""
            while b"\r\n\r\n" not in head and len(head) < 8192:
                chunk = self.sock.recv(1024)
                if not chunk:
                    return
                head += chunk
            if b" 101 " not in head.split(b"\r\n", 1)[0]:
                return
            self.ok = True
            self.sock.settimeout(0.5)
            frag = b""
            while not self.stop.is_set():
                b1, b2 = self._recv(2)
                op, ln = b1 & 0x0F, b2 & 0x7F
                if ln == 126:
                    ln = struct.unpack(">H", self._recv(2))[0]
                elif ln == 127:
                    ln = struct.unpack(">Q", self._recv(8))[0]
                mask = self._recv(4) if b2 & 0x80 else None
                payload = self._recv(ln) if ln else b""
                if mask:
                    payload = bytes(c ^ mask[i % 4] for i, c in enumerate(payload))
                if op == 8:
                    return
                if op == 9:  # ping -> masked pong
                    m = os.urandom(4)
                    body = bytes(c ^ m[i % 4] for i, c in enumerate(payload[:125]))
                    self.sock.sendall(bytes([0x8A, 0x80 | len(body)]) + m + body)
                    continue
                if op in (1, 0):
                    frag += payload
                    if b1 & 0x80:
                        self._handle(frag)
                        frag = b""
        except Exception:  # noqa: BLE001 - progress is optional; polling still works
            return
        finally:
            self.ok = False

    def _handle(self, raw: bytes) -> None:
        try:
            msg = json.loads(raw)
        except ValueError:
            return
        data = msg.get("data") or {}
        pid = data.get("prompt_id")
        if not pid:
            return
        with self.lock:
            st = self.state.setdefault(pid, {})
            kind = msg.get("type")
            if kind == "execution_start":
                st["stage"] = "loading"
            elif kind == "executing":
                node = data.get("node")
                st["stage"] = "finishing" if node is None else _NODE_STAGES.get(str(node), "loading")
            elif kind == "progress":
                st["stage"] = "sampling"
                st["step"], st["steps"] = data.get("value"), data.get("max")


def _queue_stage(pid: str) -> str:
    """'queued' or 'running' from /queue (best effort)."""
    try:
        q = json.loads(_http("/queue", timeout=5))
    except Exception:  # noqa: BLE001
        return "waiting"
    for item in q.get("queue_running") or []:
        if len(item) > 1 and item[1] == pid:
            return "running"
    for item in q.get("queue_pending") or []:
        if len(item) > 1 and item[1] == pid:
            return "queued"
    return "waiting"


def _render_one(
    index: int,
    pid: str,
    raw_path: str,
    timeout_s: float,
    poll_interval: float,
    on_progress: ProgressFn | None,
    should_cancel: Callable[[], bool] | None,
    feed: _ProgressFeed | None,
    t0: float,
) -> str | None:
    """Poll one prompt until its image is downloaded to `raw_path`. Returns None on success or the failure
    message; raises :class:`_BackendDown` when ComfyUI stops answering, :class:`GenerationCancelled` on
    cancel."""
    deadline = time.monotonic() + timeout_s
    net_failures = 0
    started = time.monotonic()
    while True:
        if should_cancel is not None and should_cancel():
            _cancel_queued([pid])
            raise GenerationCancelled(f"cancelled while rendering candidate {index}")
        try:
            hist = json.loads(_http(f"/history/{pid}"))
            net_failures = 0
        except urllib.error.URLError as exc:
            net_failures += 1
            if net_failures >= HISTORY_RETRIES:
                if not _backend_alive():
                    raise _BackendDown(f"ComfyUI stopped answering while rendering candidate {index}") from exc
                return f"candidate {index}: /history unreachable after {HISTORY_RETRIES} attempts"
            time.sleep(poll_interval)
            continue
        except (ConnectionError, OSError) as exc:
            raise _BackendDown(f"ComfyUI stopped answering while rendering candidate {index}") from exc
        if pid in hist:
            entry = hist[pid]
            status = entry.get("status", {})
            if status.get("status_str") == "error":
                msgs = status.get("messages") or []
                detail = ""
                for m in msgs:
                    if isinstance(m, list) and len(m) > 1 and m[0] == "execution_error" and isinstance(m[1], dict):
                        em = str(m[1].get("exception_message") or "").strip()
                        detail = em.splitlines()[0][:200] if em else ""
                return f"ComfyUI reported an error on candidate {index}" + (f": {detail}" if detail else "")
            if on_progress:
                on_progress({"event": "progress", "index": index, "prompt_id": pid, "stage": "downloading",
                             "step": None, "steps": None, "elapsed": round(time.monotonic() - t0, 1)})
            try:
                img = _output_image(entry)
                q = urllib.parse.urlencode({"filename": img["filename"], "subfolder": img.get("subfolder", ""),
                                            "type": img.get("type", "output")})
                data = _http(f"/view?{q}", timeout=120)
                with open(raw_path, "wb") as fh:
                    fh.write(data)
            except urllib.error.URLError as exc:
                if not _backend_alive():
                    raise _BackendDown(f"ComfyUI stopped answering while sending candidate {index}") from exc
                return f"candidate {index}: download failed"
            except (RuntimeError, OSError, KeyError, TypeError, ValueError) as exc:
                return f"candidate {index}: {exc}"
            return None
        if on_progress:
            st = feed.get(pid) if feed is not None else {}
            stage = st.get("stage") or _queue_stage(pid)
            on_progress({"event": "progress", "index": index, "prompt_id": pid, "stage": stage,
                         "step": st.get("step"), "steps": st.get("steps"),
                         "elapsed": round(time.monotonic() - t0, 1),
                         "candidate_elapsed": round(time.monotonic() - started, 1)})
        if time.monotonic() > deadline:
            _cancel_queued([pid])
            return f"candidate {index}: timed out after {timeout_s:.0f}s"
        time.sleep(poll_interval)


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


# Round 1 A/B (same drafts and seeds): "Redraw image 1 as a polished ... Add shading and detail inside every
# flat area" repainted a flat mannequin only partly (2.2x v1.0's change inside the silhouette, blank face
# kept); calling the draft a blockout to replace repaints it fully (4.1x) and is as good on a shaded blockout.
# Wave B (site media, seeds 8102-8106): the template used to list "(face, armor, cloth, hair, weapons)" as the
# details to add, and the model then put pauldrons and blades on a slime, a bat and a wolf. It names no items now.
REPAINT_TEMPLATE = (
    "Image 1 is a rough color blockout. Redraw it as a polished, professionally shaded {style} of {subject}: "
    "replace every flat color block with fully rendered forms, materials and the subject's own details, "
    "with highlights and shadows lit from the top left. Keep the exact same pose, proportions and facing, "
    "and add nothing the subject would not have."
)


_SAFE_BG_WORDS = frozenset({
    "flat", "plain", "solid", "empty", "blank", "transparent", "clean", "simple", "uniform",
    "chroma", "key", "chroma-key", "custom", "no", "without",
    "magenta", "green", "cyan", "blue", "yellow", "orange", "white", "black", "grey", "gray",
})
_BG_WORD_RE = re.compile(r"\b(background|backdrop)\b", re.I)
_HEX_TOKEN_RE = re.compile(r"^#?[0-9a-f]{6}$", re.I)
_SCENERY_RE = re.compile(
    r"\b("
    r"skyscrapers?|cityscape|townscape|landscape|scenery|horizon|"
    r"city\s+streets?|rain-?slicked\s+streets?|wet\s+pavement|neon\s+signs?|"
    r"(?:sunset|night|starry|cloudy|stormy)\s+sky|"
    r"mountain\s+(?:range|peaks?|skyline)|train\s+platform|alleyway|"
    r"(?:castle|cathedral|room|dungeon|tavern)\s+interior|"
    r"(?:standing|set)\s+in\s+(?:a|an|the)\s+(?:city|forest|dungeon|room|street|alley|desert|cave|castle)"
    r")\b",
    re.I,
)


def transparent_prompt_scenery_terms(prompt: str) -> list[str]:
    """Return scenery/background phrases in `prompt` that risk ruining chroma-keying on transparent renders."""
    hits: list[str] = []
    seen: set[str] = set()
    for m in _BG_WORD_RE.finditer(prompt):
        prefix_tokens = re.findall(r"#?[a-z0-9-]+", prompt[:m.start()].lower())
        prev = prefix_tokens[-2:]
        if any(t in _SAFE_BG_WORDS or _HEX_TOKEN_RE.match(t) for t in prev):
            continue
        phrase = f"{prev[-1]} {m.group(0).lower()}" if prev else m.group(0).lower()
        if phrase not in seen:
            seen.add(phrase)
            hits.append(phrase)
    for m in _SCENERY_RE.finditer(prompt):
        prefix_tokens = re.findall(r"[a-z]+", prompt[:m.start()].lower())
        if prefix_tokens and prefix_tokens[-1] in ("no", "without"):
            continue
        phrase = re.sub(r"\s+", " ", m.group(0).lower())
        if phrase not in seen:
            seen.add(phrase)
            hits.append(phrase)
    return hits


def _key_label(key_rgb: tuple[int, int, int], key_name: str) -> str:
    return f"bright {key_name} {key_hex(key_rgb)}" if key_name in KEY_CANDIDATES else f"chroma-key {key_hex(key_rgb)}"


def _prepare_prompt(
    prompt: str,
    preset: str,
    art_type: str | None = None,
    tile_x: bool = False,
    tile_y: bool = False,
    transparent: bool = True,
    key_rgb: tuple[int, int, int] = KEY_MAGENTA,
    key_name: str = "magenta",
    *,
    prompt_mode: str = "auto",
    draft: bool | None = None,
) -> str:
    """The text sent to the model (BC5).

    ``prompt_mode="raw"`` sends `prompt` untouched. Otherwise a draft-guided render (`draft`, default: the
    preset is draft-guided) is wrapped in a repaint instruction (:data:`REPAINT_TEMPLATE`: "Image 1 is a rough
    color blockout. Redraw it as a polished, professionally shaded ...") so the model paints the blockout
    instead of copying it, unless the prompt already starts with "Redraw" / "Repaint". A text-to-image (style) render gets the art
    type's cue first. Tiling adds the seamless cue; a transparent render names its chroma-key background
    and asks for no floor and no shadow."""
    if prompt_mode not in PROMPT_MODES:
        raise InputError(f"unknown prompt_mode {prompt_mode!r}; expected one of {PROMPT_MODES}", param="prompt_mode")
    if prompt_mode == "raw":
        return prompt
    if draft is None:
        draft = preset == "kleinedit"
    prof = _art_profile(art_type) or {}
    subject = prompt.strip().rstrip(".")
    low = subject.lower()
    if draft:
        if low.startswith(("redraw", "repaint")):
            text = subject + "."
        else:
            style = prof.get("repaint_style") or "pixel art game sprite"
            text = REPAINT_TEMPLATE.format(style=style, subject=subject)
    elif prof.get("style_template"):
        text = prof["style_template"].format(subject=subject) + "."
    else:
        hint = prof.get("style_hint") if (prof.get("style_hint") and not draft) else prof.get("prompt_hint")
        text = f"{hint}. {subject}." if hint and hint.lower() not in low else f"{subject}."
    # tiles wrap in post (gen.make_tileable); the seamless cue alone makes Z-Image paint a sheet of tiles
    if (tile_x or tile_y) and prof.get("seam_cue", True) and "seamless" not in text.lower():
        text = f"{text.rstrip('. ')}. {SEAMLESS_CUE}."
    if not transparent:
        return text
    hx = key_hex(key_rgb)
    tl = text.lower()
    # Only an explicit background cue counts: a bare color word ("green cape") must not suppress it.
    if hx in tl or hx[1:] in tl or (key_name in KEY_CANDIDATES and f"{key_name} background" in tl):
        return text
    label = _key_label(key_rgb, key_name)
    scenery_override = (
        " Ignore any background or scenery described above; draw only the isolated subject."
        if transparent_prompt_scenery_terms(prompt) else ""
    )
    if draft:
        return (f"{text.rstrip('. ')}. Keep the flat {label} background empty: a single isolated sprite with no "
                f"floor, no shadow and no scenery.{scenery_override}")
    return (f"{text.rstrip('. ')}. Isolated on a plain flat {label} background, no floor, no ground shadow, "
            f"no scenery.{scenery_override}")


def _save_review_sheet(items: list[tuple[str, Image.Image, str]], out_path: str) -> None:
    """Save a crisp pixel-font candidate review sheet (labels tinted green PASS / red FAIL).

    Each label names the first failing rule instead of a bare FAIL (BC6)."""
    from .sheet import render_contact_sheet

    def _st(st: str) -> str:
        st = str(st).strip().lower()
        return "PASS" if st in ("ok", "pass") else ("FAIL" if st in ("fail", "error") else st)

    status = {lbl: _st(st) for lbl, _, st in items}
    n_pass = sum(1 for v in status.values() if v == "PASS")
    n_cand = sum(1 for _, _, st in items if str(st).strip().lower() != "draft")
    # Keep the historical review zoom (4x for <=44px sprites, else 2x), shrunk only if one cell can't fit.
    sc = 4 if max(items[0][1].size) <= 44 else 2
    widest = max(im.width for _, im, _ in items)
    while sc > 1 and widest * sc + 24 > 1600:
        sc -= 1
    render_contact_sheet([(lbl, im) for lbl, im, _ in items], out_path, scale=sc, status=status,
                         header=f"review: {n_cand} candidates, {n_pass} pass")


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------

HEAD_FLAT_OK = 0.12  # T1-1: the upper 40% of a sprite may be this much one flat patch before ranking drops it


def candidate_score(lint: dict, has_draft: bool) -> float:
    """Rank candidates (BC6, T1-1): passing the gate first, then fidelity and sharpness, then no blank flat head
    (``head_flat``), few orphans, palette fit, subject fill, and pose match only as a tiebreak. Each failed gating rule costs a point so near-misses rank higher."""
    m = lint.get("metrics", {})
    fid = m.get("fidelity")
    orphan = m.get("orphan_ratio") or 0.0
    olim = m.get("orphan_limit") or 0.01
    pfit = m.get("palette_fit") or 0.0
    fill = m.get("subject_fill")
    score = (10.0 if lint.get("pass") else 0.0) - 1.0 * len(lint.get("errors") or [])
    # a second-pass candidate is a redraw: resembling the blurred first render matters less than reading well
    score += (3.0 if m.get("refined") else 4.0) * (fid if fid is not None else 0.5)
    sh = m.get("sharpness")
    score += 3.0 * (float(sh) if sh is not None else 0.9)  # T1-1: sharper first, pose only as a tiebreak
    hf = m.get("head_flat")
    if hf is not None:
        score -= 4.0 * max(0.0, float(hf) - HEAD_FLAT_OK)  # a blank face / unshaded head ranks lower
    score -= 1.5 * min(1.0, orphan / max(olim, 1e-6))
    score -= 1.0 * min(1.0, pfit / 0.08)
    if fill is not None:
        score += 0.5 * float(fill)
    if has_draft and m.get("pose_match") is not None:
        score += 0.25 * float(m["pose_match"])
    return score


def _matched_render_size(tw: int, th: int, transparent: bool, align: int = 16) -> tuple[int, int]:
    """Style-preset render size whose native pixel grid matches the target (BC2).

    The style preset draws about :data:`STYLE_BLOCK` render pixels per art pixel, so the long side is
    ``STYLE_BLOCK * long target side`` (divided by :data:`SUBJECT_FILL` for a transparent subject that will
    be cropped), clamped to ``[STYLE_RENDER_MIN, RENDER_MAX]`` (``STYLE_RENDER_MAX`` for opaque art); the short
    side follows the target aspect."""
    cap = RENDER_MAX if transparent else STYLE_RENDER_MAX
    long_t = max(tw, th)
    long_r = STYLE_BLOCK * long_t / (SUBJECT_FILL if transparent else 1.0)
    long_r = min(cap, max(STYLE_RENDER_MIN, long_r))
    sc = long_r / long_t
    rw = max(STYLE_RENDER_MIN if tw >= th else align, _align(tw * sc, align))
    rh = max(STYLE_RENDER_MIN if th >= tw else align, _align(th * sc, align))
    rw, rh = min(rw, cap), min(rh, cap)
    # keep the short side at least 256 px so the model has room to draw
    if min(rw, rh) < STYLE_RENDER_MIN:
        k = STYLE_RENDER_MIN / min(rw, rh)
        rw, rh = min(cap, _align(rw * k, align)), min(cap, _align(rh * k, align))
    return int(rw), int(rh)


def _option_warnings(
    preset: str, transparent: bool, strength: float | None, res: int | None, midnight_sky: bool, ref_path: str | None
) -> list[str]:
    warns: list[str] = []
    if strength is not None and strength != DEFAULT_STRENGTH:
        warns.append(f"--strength {strength} is ignored: no preset uses ControlNet strength since zctrl was removed")
    if midnight_sky and transparent:
        warns.append(f"--midnight-sky is ignored by preset '{preset}' with transparent output (only opaque style backdrops)")
    if ref_path and preset != "kleinedit":
        warns.append(f"--ref is ignored by preset '{preset}' (only kleinedit accepts a style reference)")
    return warns


def fill_background(im: Image.Image, palette: np.ndarray | None = None,
                    color: tuple[int, int, int] | None = None) -> tuple[Image.Image, tuple[int, int, int]]:
    """T1-5: put a keyed subject on a solid backdrop: `color`, else the palette's darkest neutral (OKLab chroma
    under 0.04 and lightness under 0.5: a backdrop is dark; the darkest color when it has none), else, without a
    palette, the image's own darkest neutral or a dark neutral made from its darkest color. Returns
    ``(opaque image, fill color)``."""
    arr = np.array(im.convert("RGBA"))
    op = arr[..., 3] >= 128
    if color is None:
        if palette is not None and len(palette):
            cols = np.asarray(palette, dtype=np.uint8).reshape(-1, 3)
        else:
            cols = np.unique(arr[..., :3][op].reshape(-1, 3), axis=0) if op.any() else np.zeros((0, 3), np.uint8)
        if len(cols):
            lab = srgb_to_oklab(cols.astype(float))
            chroma = np.hypot(lab[:, 1], lab[:, 2])
            neutral = np.flatnonzero((chroma < 0.04) & (lab[:, 0] < 0.5))  # a light grey is no backdrop
            pick = neutral[np.argmin(lab[neutral, 0])] if len(neutral) else int(np.argmin(lab[:, 0]))
            if palette is not None or len(neutral):
                color = tuple(int(v) for v in cols[pick])
            else:
                from .pixelize import _to_u8, oklab_to_srgb

                dl = lab[pick].copy()
                dl[0] = min(dl[0], 0.2)
                dl[1:] *= 0.25
                color = tuple(int(v) for v in _to_u8(oklab_to_srgb(dl)))
        else:
            color = (24, 24, 32)
    out = np.empty_like(arr)
    out[..., :3] = np.where(op[..., None], arr[..., :3], np.array(color, dtype=np.uint8))
    out[..., 3] = 255
    # subject colors all but identical to the backdrop become the backdrop (no near-duplicate pair, P7)
    if op.any():
        d = np.sqrt(((srgb_to_oklab(out[..., :3].astype(float))
                      - srgb_to_oklab(np.asarray(color, dtype=float))) ** 2).sum(axis=-1))
        out[op & (d < 0.03), :3] = color
    return Image.fromarray(out, "RGBA"), tuple(int(v) for v in color)


def _failed_rule(lint: dict) -> str:
    errs = lint.get("errors") or []
    return errs[0]["rule"] if errs else ""


PASSES = (1, 2)
PASS2_LOST_GRID = 1.5  # a second-pass render reduced more than this lost the grid: keep the first pass instead
# T1-1 spike (r2/T1/spike): handing the reduced first pass back to Klein ON its grid keeps the grid exactly (block
# 12.0, reduction 1.0) and, with the whole prompt as the subject, restores what the reduction lost (a face in the
# visor, a shield rim, an outline, clean clusters). A short subject only copied the noise; a detailed reference
# image as image 2 made Klein draw image 2 again, off the grid; without "keep every emblem" a shield cross was
# painted over.
REFINE_TEMPLATE = (
    "Redraw image 1 as crisp, clean, professional pixel art of {subject}. Keep exactly the same pixel grid, "
    "silhouette, pose and colors, and keep every emblem, marking and detail that image 1 shows. Turn the blurry "
    "pixel clusters into clean shapes: a crisp dark outline, bright highlights and clear shadows on every "
    "material, and readable small details such as the face and eyes. Add nothing the subject would not have."
)


def refine_prompt(prompt: str, transparent: bool = True, key_rgb: tuple[int, int, int] = KEY_MAGENTA,
                  key_name: str = "magenta") -> str:
    """The second-pass (grid-locked clean-up) instruction for `prompt` (T1-1)."""
    text = REFINE_TEMPLATE.format(subject=prompt.strip().rstrip("."))
    if not transparent:
        return text
    return (f"{text.rstrip('. ')}. Keep the flat {_key_label(key_rgb, key_name)} background empty: a single "
            "isolated sprite with no floor, no shadow and no scenery.")


@_with_comfy_url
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
    res: int | None = None,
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
    comfy_url: str | None = None,
    prompt_mode: str = "auto",
    min_pose_match: float | None = None,
    backend_wait_s: float = BACKEND_WAIT_S,
    passes: int | None = None,
) -> dict:
    """Generate N candidates via ComfyUI, pixelize each on its own grid, gate and rank them, save the best PNG.

    Candidates are submitted and collected one at a time and written as they finish (BC9): if ComfyUI dies
    mid-run the finished ones are kept (with a warning); a failed render is retried once after the backend
    answers again (`backend_wait_s`); with nothing finished a :class:`BackendError` explains what to do.
    `timeout_s` is per render. `on_progress(event)` receives ``submitted``, ``progress`` (``stage``, ``step``,
    ``steps``, ``elapsed``), ``rendered``, ``retry``, ``failed`` and ``scored`` events; with two passes the
    render events carry ``pass`` (1 or 2).

    `passes` (T1-1, BC19): ``None`` = 2 for a draft-guided render, else 1. Pass 1 repaints the draft; with 2
    passes the first render is reduced to the target, put back on the canvas one art pixel per block and
    handed to the model again to clean up on exactly that grid (:data:`REFINE_TEMPLATE`), so the result is
    drawn at the target size instead of being an illustration reduced 4:1 to 6:1. Draft-guided renders use a
    square :data:`KLEIN_CANVAS` canvas (`res` overrides it) with a :data:`DRAFT_PAD` key margin.

    `art_type` (:data:`ART_TYPES`) supplies defaults for preset, size, background, outline, colors, metric,
    dither and tiling; explicit arguments override it. Without `palette_path` an auto palette of `colors`
    (default: the art type's count) is clustered in OKLab; with a palette, clusters are mapped onto it and
    ``palette_fit`` reports the error it adds (BC4). The render is resampled on its detected pixel grid and
    reduced to exactly `size` only when the art is finer (BC2); `res` (style preset) defaults to a render
    size matched to `size`. Dither defaults to none (BC1). `outline_black`: None = the art type's policy
    (outline only where the art has none, in its darkest color, BC7), True = the same in #000000, False =
    never. `prompt_mode="raw"` sends `prompt` untouched (BC5). `min_pose_match` turns the draft silhouette
    match into a gate (advisory otherwise, BC6). `key_color` picks the chroma key painted behind the draft
    (``"auto"``, a :data:`~mode8.pixelize.KEY_CANDIDATES` name, ``"#rrggbb"`` or an ``(r, g, b)``); the
    real background is measured on each render. `key_tol` only guards the key against the outline color.
    `comfy_url`: :func:`resolve_comfy_url`.
    """
    from .pixelize import pixelize_render

    prof = _art_profile(art_type)
    if preset is None:
        preset = prof["preset"] if prof else "kleinedit"
    if preset not in PRESETS:
        raise InputError(f"unknown preset {preset!r}; expected one of {PRESETS}")
    if preset == "kleinedit" and not draft_path:
        raise InputError(f"--preset {preset} requires --draft <1x_pose.png>")
    if prompt_mode not in PROMPT_MODES:
        raise InputError(f"unknown prompt_mode {prompt_mode!r}; expected one of {PROMPT_MODES}", param="prompt_mode")
    n = check_int(n, "n", 1, MAX_CANDIDATES)
    if res is not None:
        res = check_int(res, "res", 1, MAX_RENDER_RES)
    if passes is not None:
        if isinstance(passes, bool) or passes not in PASSES:
            raise InputError(f"passes must be 1 or 2, got {passes!r}", param="passes")
        passes = int(passes)
    size = check_size(size)
    if colors is not None:
        if isinstance(colors, bool) or int(colors) < 1:
            raise InputError(f"colors must be >= 1, got {colors!r}")
        colors = int(colors)
    if min_pose_match is not None:
        min_pose_match = float(min_pose_match)
        if not 0.0 <= min_pose_match <= 1.0:
            raise InputError(f"min_pose_match must be within 0..1, got {min_pose_match}", param="min_pose_match")
    metric = metric or (prof["metric"] if prof else "oklab")
    dither = dither or (prof["dither"] if prof else "none")
    if metric not in METRICS:
        raise InputError(f"unknown metric {metric!r}; expected one of {METRICS}")
    if dither not in DITHERS:
        raise InputError(f"unknown dither {dither!r}; expected one of {DITHERS}")
    tile_x = bool(prof["tile_x"] if prof else False) if tile_x is None else bool(tile_x)
    tile_y = bool(prof["tile_y"] if prof else False) if tile_y is None else bool(tile_y)
    # Outline policy (BC7): the profile's outline is "add where missing, darkest color"; True forces #000000.
    if outline_black is None:
        outline_mode = "auto" if (prof and prof["outline_black"]) else "none"
    else:
        outline_mode = "black" if outline_black else "none"
    if bg is None:
        if prof:
            bg = prof.get("bg") or ("transparent" if prof["transparent"] else "keep")
        else:
            bg = "transparent" if preset == "kleinedit" else "keep"
    if bg not in BG_MODES:
        if bg in _OLD_BG:
            new_bg = _OLD_BG[bg]
            hint = f'use bg="{new_bg}"' if new_bg else "omit bg for the art type's default"
            raise InputError(f"bg {bg!r} was renamed in 1.0 (T1-5): {hint}; expected one of {BG_MODES}", param="bg")
        raise InputError(f"unknown bg {bg!r}; expected one of {BG_MODES}", param="bg")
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
    n_colors = colors or (prof["colors"] if prof else DEFAULT_COLORS)
    key_pal = pal_arr
    if key_pal is None and draft_path:
        with Image.open(draft_path) as d:
            d_arr = np.asarray(d.convert("RGBA"))
        d_rgb = d_arr[..., :3][d_arr[..., 3] >= 128]
        key_pal = np.unique(d_rgb.reshape(-1, 3), axis=0) if len(d_rgb) else None
    eff_key = key_color
    if eff_key == "auto" and key_pal is None:
        low = prompt.lower()
        if any(w in low for w in ("red", "crimson", "ruby", "pink", "magenta", "rose", "heart", "blood", "scarlet")):
            eff_key = "cyan"
    key_rgb, key_name, key_margin = parse_key_color(eff_key, key_pal)
    base_seed = seed if seed is not None else random.randrange(2**31)
    eff_strength = DEFAULT_STRENGTH if strength is None else strength
    # the render is drawn on a flat key and keyed out for "transparent" and "fill" (T1-5: "fill" then puts the
    # subject on the palette's darkest neutral, at exactly the requested size)
    transparent = bg in ("transparent", "fill")
    fill_bg = bg == "fill"
    keyed = transparent and preset == "kleinedit"

    warnings = _option_warnings(preset, transparent, strength, res, midnight_sky, ref_path)
    if transparent:
        scenery_hits = transparent_prompt_scenery_terms(prompt)
        if scenery_hits:
            sample = ", ".join(scenery_hits[:4])
            warnings.append(
                f"prompt describes background/scenery ({sample}) on a transparent render: describe the subject only "
                "so chroma-keying succeeds (or pass --bg keep for a full scene)"
            )
    if keyed:
        warnings.extend(_key_warnings(key_rgb, key_name, key_margin, key_tol, key_pal))
    if (tile_x or tile_y) and transparent:
        warnings.append("seamless tiling on a transparent asset: only opaque pixels are guaranteed to wrap")
    template = load_workflow(preset, workflow_path)
    slots = workflow_slots(template)
    if "seed" not in slots and n > 1:
        warnings.append("workflow has no {{seed}} slot: all candidates will likely be identical")
    uses_draft = bool(draft_path) and "draft_image" in slots
    if draft_path and not uses_draft:
        warnings.append("workflow has no {{draft_image}} slot: the draft is ignored for rendering and silhouette scoring")
    n_passes = passes if passes is not None else (2 if uses_draft else 1)
    if n_passes == 2 and not uses_draft:
        warnings.append("--passes 2 needs a draft-guided preset (kleinedit with --draft); ran one pass")
        n_passes = 1

    start_cmd = comfy_start_command()
    try:
        check_comfy()
    except BackendError:
        # T1-8: opt-in restart (MODE8_COMFY_START / mode8.toml comfy_start), then carry on
        if not (start_cmd and start_backend(start_cmd, max(backend_wait_s, RESTART_WAIT_S), on_progress)):
            raise
        warnings.append("ComfyUI was not running; started it with the configured comfy_start command")
    models_freed = prepare_model_family(preset)

    draft_name = ref_name = None
    fit, anchor, region = "canvas", "center", None
    canvas = _align(res, 16) if (res is not None and uses_draft) else pass1_canvas((tw, th))
    canvas2 = KLEIN_CANVAS
    if uses_draft and draft_path:
        draft_name, render_size, crop = _upload_draft(draft_path, key_rgb=key_rgb, canvas=canvas)
        if ref_path and preset == "kleinedit":
            ref_name, _, _ = _upload_draft(ref_path, key_rgb=key_rgb, canvas=canvas)
        fit, region = "region", crop
    else:
        render_size = _aspect_render_size(tw, th, res) if res is not None else _matched_render_size(tw, th, transparent)
        crop = (0, 0, render_size[0], render_size[1])
        if transparent:
            fit, anchor = "subject", (prof["anchor"] if prof else "center")
    render_res = res or max(render_size)

    allowed_pal: set | None = None
    if pal_set is not None:
        allowed_pal = (pal_set | {(0, 0, 0)}) if outline_mode == "black" else set(pal_set)
        if midnight_sky:
            allowed_pal |= {(8, 8, 24)}
    max_colors = None if pal_set is not None else (n_colors + int(outline_mode != "none") + int(midnight_sky)
                                                   + int(fill_bg))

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
                                  key_rgb=key_rgb, key_name=key_name, prompt_mode=prompt_mode, draft=uses_draft),
        "draft_image": draft_name,
        "ref_image": ref_name,
        "width": w_render,
        "height": h_render,
        "res": render_res,
        "strength": eff_strength,
        "lora_strength": 1.0,
        **preset_models(preset),
    }
    refine_text = refine_prompt(prompt, transparent, key_rgb, key_name) if n_passes == 2 else None
    # T1-4: an opaque text-to-image picture is never merged by a fractional factor (tiles must keep their size)
    grid_snap = (preset == "style" and not transparent and fit == "canvas" and not (tile_x or tile_y)
                 and art_type not in ("portrait",))

    base_url = _comfy_url()
    client_id = str(uuid.uuid4())
    cid_token = _CLIENT_ID.set(client_id)
    feed = _ProgressFeed(base_url, client_id) if on_progress else None
    t0 = time.monotonic()
    scored: list[dict] = []
    cand_errors: dict[int, str] = {}
    state: dict = {"backend_failed": None, "restarted": False}

    def emit(ev: dict) -> None:
        if on_progress:
            on_progress(ev)

    def render(idx: int, values: dict, raw_path: str, pass_no: int) -> str | None:
        """Submit one render and wait for it, retrying once after the backend answers again. Returns None on
        success, else the failure message (and records a dead backend in ``state``)."""
        attempt = 0
        tag = {"pass": pass_no, "passes": 2} if n_passes == 2 else {}
        while True:
            if should_cancel is not None and should_cancel():
                raise GenerationCancelled(f"cancelled before candidate {idx}")
            err: str | None = None
            down: str | None = None
            pid = None
            try:
                pid = _submit(fill_workflow(template, values))
                emit({"event": "submitted", "index": idx, "prompt_id": pid, "seed": values.get("seed"),
                      "attempt": attempt + 1, "of": n, **tag})
                err = _render_one(idx, pid, raw_path, timeout_s, poll_interval, on_progress, should_cancel, feed, t0)
            except _BackendDown as exc:
                down = str(exc)
            except urllib.error.URLError:
                down = f"ComfyUI stopped answering before candidate {idx} was queued"
            except (ConnectionError, OSError):
                down = f"ComfyUI stopped answering before candidate {idx} was queued"
            except GenerationCancelled:
                raise
            except BaseException:
                # Stop / Ctrl-C / an on_progress exception mid-render: never leave our prompt in
                # ComfyUI's queue (B-T9 integration fix, as 1.0 did)
                if pid:
                    _cancel_queued([pid])
                raise
            if down is None and err is None:
                return None
            # one retry after the backend answers again; a timeout is not retried (a hung server would cost a
            # second full timeout)
            timed_out = bool(err) and "timed out" in err
            back = False
            if attempt == 0 and not timed_out:
                if down:
                    back = _wait_backend(min(backend_wait_s, 10.0) if start_cmd else backend_wait_s, on_progress,
                                         idx, t0)
                    if not back and start_cmd and not state["restarted"]:
                        # T1-8: the server died (e.g. a GPU fault); the user configured how to start it again
                        state["restarted"] = True
                        back = start_backend(start_cmd, max(backend_wait_s, RESTART_WAIT_S), on_progress, idx, t0)
                        if back:
                            prepare_model_family(preset)
                else:
                    back = _backend_alive()
            if back:
                attempt = 1
                emit({"event": "retry", "index": idx, "reason": down or err, **tag})
                continue
            if down:
                state["backend_failed"] = down
                return f"{down}; it did not answer again within {backend_wait_s:.0f}s"
            return err or f"candidate {idx} failed"

    def pixelize(raw_path: str, size_: tuple[int, int], region_: tuple | None, palette_, fit_: str,
                 expect: tuple[int, int] | None = None):
        with Image.open(raw_path) as raw:
            raw_rgb = raw.convert("RGB")
        want = tuple(expect or render_size)
        if raw_rgb.size != want:
            raw_rgb = raw_rgb.resize(want, Image.LANCZOS)
        return pixelize_render(
            raw_rgb, size_, fit=fit_, region=region_, anchor=anchor, transparent=transparent,
            key_color=key_rgb if transparent else None, palette=palette_, colors=n_colors, metric=metric,
            dither=dither, despill=despill, outline=outline_mode, return_reference=True, grid_snap=grid_snap,
        )

    try:
        with tempfile.TemporaryDirectory(prefix="mode8_gen_") as td:
            for idx in range(1, n + 1):
                if state["backend_failed"]:
                    cand_errors[idx] = f"candidate {idx}: not rendered (ComfyUI stopped)"
                    continue
                cand_seed = base_seed + idx - 1
                raw_path = os.path.join(td, f"raw_{idx}.png")
                fail = render(idx, {**common, "seed": cand_seed}, raw_path, 1)
                if fail:
                    cand_errors[idx] = fail
                    emit({"event": "failed", "index": idx,
                          "failure": {"type": "BackendError" if state["backend_failed"] else "CandidateFailed",
                                      "msg": fail}})
                    continue
                emit({"event": "rendered", "index": idx, "elapsed": round(time.monotonic() - t0, 1),
                      "remaining": n - idx, **({"pass": 1, "passes": 2} if n_passes == 2 else {})})
                emit({"event": "progress", "index": idx, "stage": "pixelizing", "step": None, "steps": None,
                      "elapsed": round(time.monotonic() - t0, 1)})
                pass1: dict | None = None
                raw2_path = None
                pass2_note = None
                if n_passes == 2:
                    # pass 1 reduced on the auto palette (the model sees the render's own colors), then put back on
                    # the canvas one art pixel per block for the grid-locked clean-up
                    im1, pinfo1, ref1 = pixelize(raw_path, (tw, th), region, None, fit)
                    pass1 = {"native_size": pinfo1["native_size"], "block": pinfo1["block"],
                             "reduction": pinfo1["reduction"]}
                    raw2_path = os.path.join(td, f"raw2_{idx}.png")
                    try:
                        d2_name, size2, crop2 = _upload_draft(im1, key_rgb=key_rgb, canvas=canvas2)
                    except (urllib.error.URLError, OSError) as exc:
                        d2_name, size2, crop2 = None, None, None
                        pass2_note = f"second pass skipped: upload failed ({exc})"
                    fail2 = None
                    if d2_name:
                        fail2 = render(idx, {**common, "prompt": refine_text, "draft_image": d2_name,
                                             "ref_image": None, "seed": cand_seed, "width": size2[0],
                                             "height": size2[1], "res": max(size2)}, raw2_path, 2)
                    if d2_name and not fail2:
                        emit({"event": "rendered", "index": idx, "elapsed": round(time.monotonic() - t0, 1),
                              "remaining": n - idx, "pass": 2, "passes": 2})
                        emit({"event": "progress", "index": idx, "stage": "pixelizing", "step": None,
                              "steps": None, "elapsed": round(time.monotonic() - t0, 1)})
                        # a forced #000000 outline drawn in pass 1 stays #000000 (it is not a palette color)
                        pal2 = (np.vstack([pal_arr, np.zeros((1, 3), dtype=pal_arr.dtype)])
                                if (pal_arr is not None and outline_mode == "black") else pal_arr)
                        im, pinfo, _ref2 = pixelize(raw2_path, (tw, th), crop2, pal2, "region", size2)
                        ref = ref1  # fidelity and sharpness compare against the first render (the look asked for)
                        if pinfo["reduction"] > PASS2_LOST_GRID:
                            pass2_note = (f"second pass lost the pixel grid (reduced {pinfo['reduction']:.1f}:1); "
                                          "kept the first pass")
                    else:
                        pass2_note = pass2_note or f"second pass failed ({fail2}); kept the first pass"
                        if state["backend_failed"]:
                            pass2_note = f"second pass not rendered ({fail2}); kept the first pass"
                    if pass2_note:
                        raw2_path = None
                        im, pinfo, ref = pixelize(raw_path, (tw, th), region, pal_arr, fit)
                else:
                    im, pinfo, ref = pixelize(raw_path, (tw, th), region, pal_arr, fit)
                if tile_x or tile_y:
                    im = make_tileable(im, tile_x, tile_y)
                    ref = make_tileable(ref, tile_x, tile_y)  # fidelity compares like with like (B-T9 fix)
                if not transparent and midnight_sky:
                    arr = np.array(im)
                    arr[(arr[..., :3] == 0).all(axis=-1) & (arr[..., 3] >= 128)] = (8, 8, 24, 255)
                    im = Image.fromarray(arr, "RGBA")

                if art_type == "icon" and transparent and not fill_bg and outline_mode != "none":
                    # T1-6: one 1 px contour in the icon's darkest color, so icons made apart still form a set
                    from .pixelize import icon_contour

                    im = icon_contour(im)
                if fill_bg:
                    # one backdrop for every candidate: the first finished one picks it
                    im, state["fill"] = fill_background(im, pal_arr, state.get("fill"))
                    ref, _ = fill_background(ref, None, state["fill"])
                two_pass_done = n_passes == 2 and not pass2_note
                res_lint = lint_image(
                    im, size=im.size if grid_snap else (tw, th), palette=allowed_pal, draft=draft_im, max_colors=max_colors,
                    allow_outline_black=outline_mode == "black", file_label=f"candidate_{idx}",
                    key_color=key_rgb if keyed and not fill_bg else None,
                    art_type=art_type or ("sprite" if transparent and not fill_bg else "scene"), reference=ref,
                    palette_fit=pinfo.get("palette_fit") if pal_arr is not None else None,
                    dither_ok=dither != "none", min_pose_match=min_pose_match, transparent=transparent and not fill_bg,
                    key_measured=pinfo.get("bg_color"), tileable=bool(tile_x or tile_y) and not transparent,
                    reduction=pinfo["reduction"], refined=two_pass_done, grid_reliable=pinfo.get("grid_reliable"),
                )
                m = res_lint["metrics"]
                ok = res_lint["pass"]
                cols = m.get("colors", 0)
                seam = _seam_diff(im, tile_x, tile_y) if (tile_x or tile_y) else None
                score = candidate_score(res_lint, draft_im is not None)
                fr = _failed_rule(res_lint)
                fid = m.get("fidelity")
                lbl = f"#{idx} {'PASS' if ok else fr} f={fid:.2f}" if fid is not None else f"#{idx} {'PASS' if ok else fr}"
                if seam is not None:
                    lbl += f" s={seam:.0f}"

                final_p = os.path.join(td, f"final_{idx}.png")
                im.save(final_p)
                cand: dict = {
                    "index": idx,
                    "seed": cand_seed,
                    "score": round(score, 3),
                    "pass": ok,
                    "failed_rules": [e["rule"] for e in res_lint["errors"]],
                    "colors_used": cols,
                    "fidelity": fid,
                    "sharpness": m.get("sharpness"),
                    "pose_match": m.get("pose_match"),
                    "draft_iou": m.get("draft_iou"),
                    "draft_iou_mirrored": m.get("draft_iou_mirrored"),
                    "native_size": pinfo["native_size"],
                    "block": pinfo["block"],
                    "reduction": pinfo["reduction"],
                    "passes": 2 if two_pass_done else 1,
                    "pass1": pass1,
                    "file": None,
                }
                if pass2_note:
                    cand["pass2_note"] = pass2_note
                if seam is not None:
                    cand["seam_diff"] = round(seam, 3)
                if keep_candidates:
                    # written as soon as the candidate exists, so a later crash cannot lose it
                    kept = os.path.join(keep_candidates, f"cand_{idx}.png")
                    kept_raw = os.path.join(keep_candidates, f"raw_{idx}.png")
                    shutil.copy2(final_p, kept)
                    shutil.copy2(raw_path, kept_raw)
                    cand["file"] = kept
                    cand["raw_file"] = kept_raw
                    if raw2_path:
                        kept_raw2 = os.path.join(keep_candidates, f"raw2_{idx}.png")
                        shutil.copy2(raw2_path, kept_raw2)
                        cand["raw2_file"] = kept_raw2
                sheet_items.append((lbl, im, "ok" if ok else "fail"))
                scored.append({"score": score, "path": final_p, "cand": cand, "lint": res_lint, "pinfo": pinfo})
                emit({"event": "scored", **cand})

            backend_failed = state["backend_failed"]
            if not scored:
                detail = "; ".join(cand_errors[i] for i in sorted(cand_errors))
                if backend_failed:
                    raise BackendError(f"{backend_failed}; no candidate finished.", _backend_hint(base_url), base_url)
                raise BackendError(f"ComfyUI failed every candidate ({detail[:600]}).",
                                   "Check the ComfyUI console for the error, then run `mode8 doctor`.", base_url)
            if sheet_path:
                _save_review_sheet(sheet_items, sheet_path)
            best = max(scored, key=lambda s_: s_["score"])  # first max wins ties (stable)
            os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
            shutil.copy2(best["path"], out_path)
    finally:
        _CLIENT_ID.reset(cid_token)
        if feed is not None:
            feed.close()

    if backend_failed:
        warnings.append(f"{backend_failed}; kept {len(scored)} finished candidate(s). {_backend_hint(base_url)}")
    elif cand_errors:
        warnings.extend(cand_errors[i] for i in sorted(cand_errors))
    best_lint = best["lint"]
    pinfo = best["pinfo"]
    warnings.extend(w for w in pinfo.get("warnings", []) if w not in warnings)
    if best["cand"].get("pass2_note"):
        warnings.append(best["cand"]["pass2_note"])
    if pinfo["reduction"] > REDUCTION_WARN:
        nw_, nh_ = pinfo["native_size"]
        if uses_draft:
            fix = "the default two passes (--passes 2)" if best["cand"]["passes"] == 1 else "a larger draft (mode8 draft --size)"
        else:
            fix = "a larger --size"
        warnings.append(f"the art is finer than {tw}x{th} (about {nw_}x{nh_} art pixels, reduced "
                        f"{pinfo['reduction']:.1f}:1); expect detail loss, or use {fix}")
    if pal_arr is not None and (pinfo.get("palette_fit") or 0) > 0.06:
        worst = ", ".join(f"{a} -> {b}" for a, b, _ in pinfo.get("palette_worst", []))
        warnings.append(f"the palette cannot hold this art (palette_fit {pinfo['palette_fit']:.3f} > 0.06; worst "
                        f"served: {worst}); try an auto palette (no --palette) or a palette with those colors")
    out_size = list(pinfo.get("output_size") or [tw, th])
    return {
        "out": out_path,
        "size": [int(out_size[0]), int(out_size[1])],
        "requested_size": [tw, th],
        "preset": preset,
        "art_type": art_type,
        "palette": palette_path,
        "colors": None if pal_arr is not None else n_colors,
        "metric": metric,
        "dither": dither,
        "tile_x": tile_x,
        "tile_y": tile_y,
        "bg": bg,
        "bg_fill": key_hex(state["fill"]) if state.get("fill") else None,
        "transparent": transparent and not fill_bg,
        "outline_black": outline_mode != "none",
        "outline": outline_mode,
        "outline_added": pinfo.get("outline_added", False),
        "prompt_mode": prompt_mode,
        "models_freed": models_freed,
        "backend_restarted": bool(state["restarted"]),
        "passes": best["cand"]["passes"],
        "passes_requested": n_passes,
        "pass1": best["cand"]["pass1"],
        "render_size": [int(render_size[0]), int(render_size[1])],
        "native_size": pinfo["native_size"],
        "block": pinfo["block"],
        "reduction": pinfo["reduction"],
        "grid_fit": pinfo["grid_fit"],
        "grid_reliable": pinfo["grid_reliable"],
        "palette_fit": pinfo.get("palette_fit"),
        "fidelity": best_lint["metrics"].get("fidelity"),
        "sharpness": best_lint["metrics"].get("sharpness"),
        "seed": base_seed,
        "chosen_index": best["cand"]["index"],
        "score": round(best["score"], 3),
        "colors_used": best_lint["metrics"].get("colors", 0),
        "pose_match": best_lint["metrics"].get("pose_match"),
        "draft_iou": best_lint["metrics"].get("draft_iou"),
        "draft_iou_mirrored": best_lint["metrics"].get("draft_iou_mirrored"),
        "seam_diff": best["cand"].get("seam_diff"),
        "pass": best["cand"]["pass"],
        "lint_errors": best_lint["errors"],
        "candidates": [s_["cand"] for s_ in scored],
        "failed_candidates": [{"index": i, "failure": {"type": "BackendError" if backend_failed and
                                                        "ComfyUI stopped" in cand_errors[i] else "CandidateFailed",
                                                        "msg": cand_errors[i]}}
                              for i in sorted(cand_errors)],
        "warnings": warnings,
        "workflow": workflow_path or workflow_template_path(preset),
        "key_tol": key_tol,
        "key_color": key_hex(key_rgb),
        "key_name": key_name,
        "key_margin": round(key_margin, 4),
        "bg_color": pinfo.get("bg_color"),
        "despill": bool(despill),
        "key_fringe_pixels": best_lint["metrics"].get("key_fringe_pixels"),
        "sheet": sheet_path,
        "keep_candidates": keep_candidates,
    }


ICON_SET_TEMPLATE = (
    "Redraw image 1 as a different item: {item}. Keep exactly the same pixel art style, pixel size, dark outline, "
    "palette, shading and top-left lighting, at the same size in the middle of the canvas, so the two icons "
    "belong to one set."
)


def _slug(text: str) -> str:
    s_ = re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")
    return (s_[:32].rstrip("_") or "icon")


@_with_comfy_url
def generate_icon_set(
    items: list[str],
    out_dir: str,
    palette_path: str | None = None,
    size: tuple[int, int] | None = None,
    n: int = 2,
    seed: int | None = None,
    sheet_path: str | None = None,
    keep_candidates: bool = False,
    on_progress: ProgressFn | None = None,
    *,
    comfy_url: str | None = None,
    colors: int | None = None,
    timeout_s: float = 600,
    poll_interval: float = 1.0,
) -> dict:
    """T1-6: a set of inventory icons that belong together, in one call.

    The first item is drawn from text (art type ``icon``); every other item is drawn by repainting that first
    icon on its own pixel grid (Klein edit, :data:`ICON_SET_TEMPLATE`), so pixel size, outline, palette feel
    and lighting carry over. Every icon gets the one-contour pass and the icon gate (P5 values, P8 outline).
    Writes ``<out_dir>/<NN>_<item>.png`` and, with `sheet_path`, one row of all icons. Returns ``{"icons":
    [{"item", "out", "pass", "failed_rules", "seed"}], "anchor", "pass", "sheet", "warnings"}``."""
    if not isinstance(items, (list, tuple)) or not items or not all(isinstance(i, str) and i.strip() for i in items):
        raise InputError("items must be a non-empty list of item descriptions", param="items")
    if len(items) > 16:
        raise InputError(f"at most 16 icons per set, got {len(items)}", param="items")
    size = tuple(check_size(size) or ART_TYPES["icon"]["default_size"])
    os.makedirs(out_dir, exist_ok=True)
    base_seed = seed if seed is not None else random.randrange(2**31)
    icons: list[dict] = []
    warnings: list[str] = []

    def tagged(i: int) -> ProgressFn | None:
        if on_progress is None:
            return None
        return lambda ev: on_progress({**ev, "icon": i, "icons": len(items)})

    anchor_path = os.path.join(out_dir, f"01_{_slug(items[0])}.png")
    for i, item in enumerate(items, 1):
        out = anchor_path if i == 1 else os.path.join(out_dir, f"{i:02d}_{_slug(item)}.png")
        kw: dict = dict(art_type="icon", size=size, n=n, seed=base_seed, colors=colors, timeout_s=timeout_s,
                        poll_interval=poll_interval, on_progress=tagged(i),
                        keep_candidates=os.path.join(out_dir, "candidates", f"{i:02d}") if keep_candidates else None)
        if i == 1:
            res = generate_asset(item, out, palette_path, **kw)
        else:
            res = generate_asset(ICON_SET_TEMPLATE.format(item=item.strip().rstrip(".")), out, palette_path,
                                 preset="kleinedit", draft_path=anchor_path, passes=1, **kw)
        icons.append({"item": item, "out": out, "pass": res["pass"], "seed": res["seed"],
                      "failed_rules": [e["rule"] for e in res["lint_errors"]], "size": res["size"]})
        warnings.extend(f"{item}: {w}" for w in res["warnings"])
    if sheet_path:
        from .sheet import render_contact_sheet

        cells = []
        for ic in icons:
            with Image.open(ic["out"]) as im:
                cells.append((ic["item"][:18], im.convert("RGBA")))
        render_contact_sheet(cells, sheet_path, scale=4,
                             status={c[0]: ("PASS" if ic["pass"] else ",".join(ic["failed_rules"]))
                                     for c, ic in zip(cells, icons)},
                             header=f"icon set: {len(icons)} icons, {sum(ic['pass'] for ic in icons)} pass")
    return {"icons": icons, "anchor": anchor_path, "pass": all(ic["pass"] for ic in icons), "sheet": sheet_path,
            "seed": base_seed, "warnings": warnings}
