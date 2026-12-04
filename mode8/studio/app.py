"""``mode8 studio``: a local, single-user Starlette + WebSocket backend over a Mode 8 project.

Security model (the studio edits files on disk, so it is locked down by default):

* binds ``127.0.0.1`` only unless told otherwise;
* rejects any request whose ``Host`` header is not a loopback name (DNS-rebinding defence, 403);
* every ``/api/*`` route and ``/ws`` needs the per-session token (``X-Mode8-Token`` header,
  ``?token=`` query parameter, or the ``mode8_token`` cookie set when ``/`` is opened with a
  valid ``?token=``), 401 otherwise;
* every file path goes through :meth:`Mode8Project.resolve_path` (no escape from the root).

All mutations go through the journaled :class:`Mode8Project` API (or a project transaction), so
anything done in the studio can be undone from the CLI / MCP server and vice versa. A background
``watchfiles`` watcher broadcasts ``{"type": "file_changed", "paths": [...]}`` over ``/ws`` when
``assets/`` or ``palettes/`` change on disk (e.g. edited by an agent through the CLI or MCP).
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import functools
import http
import http.cookies
import inspect
import io
import ipaddress
import json
import os
import re
import secrets
import socket
import sys
import threading
import urllib.parse
import webbrowser
from pathlib import Path
from typing import Any, Callable

import numpy as np
from PIL import Image

from ..errors import (AssetExistsError, InputError, NotFoundError, NothingToUndoError, ProjectVersionError,
                      as_input_error, as_int, clip, error_payload, short)
from .. import __version__, gen, quality, ui
from ..limits import (MAX_BODY_BYTES, MAX_CANDIDATES, MAX_CANVAS_SIDE, MAX_FPS, MAX_IMAGE_BODY_BYTES, MAX_IMAGE_SIDE,
                      MAX_PALETTE_IMPORT_BYTES, MAX_SCALE, check_int, check_size)
from ..anim import RIGS, _strip_outline, animate_image
from ..boxes import SCENE_KINDS
from ..aseprite import write_aseprite
from ..doctor import run_doctor
from ..drafts import ARCHETYPES, make_draft_image
from ..engines import ENGINE_FORMATS, format_stability
from ..engines.unity import MAX_PIXELS_PER_UNIT, validate_pixels_per_unit
from ..export import DEFAULT_EXPORT_FORMATS, EXPORT_FORMATS, export_sprites
from ..maps import parse_emissive
from ..inpaint import _default_facing, _default_rig, region_mask_array
from ..lint import add_outer_outline, fix_sprite_image, lint_image
from ..parts import (
    _jsonable_legend,
    builtin_parts_rig_spec,
    default_parts_map,
    parts_array,
    pin_array,
    propose_parts_from_draft,
    render_parts_overlay,
    render_parts_rig,
)
from ..pixelize import DITHERS, METRICS, load_palette, snap_to_palette
from ..project import (
    CONFIG_FILE,
    ConflictError,
    LayeredAssetError,
    Mode8Project,
    _Txn,
    _validate_actor,
    _validate_name,
    atomic_write_bytes,
    init_project,
    png_bytes,
    is_sha256,
    sha256_bytes,
    sha256_file,
)
from ..tile import TILE_KINDS
from . import assets_api, layers_api
from .jobs import JobManager, asset_palette_path, project_palette_path

try:  # optional dependencies: pip install "mode8[studio]"
    from starlette.applications import Starlette
    from starlette.concurrency import run_in_threadpool
    from starlette.middleware import Middleware
    from starlette.requests import Request
    from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
    from starlette.routing import Mount, Route, WebSocketRoute
    from starlette.staticfiles import StaticFiles
    from starlette.websockets import WebSocket, WebSocketDisconnect

    _STARLETTE_ERROR: Exception | None = None
except ImportError as _exc:  # pragma: no cover - exercised only without the extra
    _STARLETTE_ERROR = _exc

SOURCE_URL = "https://github.com/danexpo/mode8"
LICENSE = "AGPL-3.0-only"
STATIC_DIR = Path(__file__).resolve().parent / "static"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8420
TOKEN_HEADER = "x-mode8-token"
TOKEN_COOKIE = "mode8_token"
LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
INSTALL_HINT = ('mode8 studio needs optional dependencies: pip install "mode8[studio]" '
                '(from a source checkout: pip install -e ".[studio]")')

_EXPORT_FILE_RE = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,200}\.(png|gif|json|tres|tscn|gdshader|gd|aseprite|lua|css|html|meta|hex|fnt|"
    r"anim|controller)$")
_TEXT_PLAIN = "text/plain; charset=utf-8"
_EXPORT_TYPES = {
    "png": "image/png",
    "gif": "image/gif",
    "json": "application/json",
    "tres": _TEXT_PLAIN,
    "tscn": _TEXT_PLAIN,
    "gdshader": _TEXT_PLAIN,
    "gd": _TEXT_PLAIN,  # the shared mode8_actor.gd a godot_scene export writes (round 2)
    "aseprite": "application/octet-stream",
    # Engine exports (v0.9). Anything a browser could render or execute (the CSS demo page, a
    # stylesheet, Lua, Unity .meta YAML, a hex palette) is served as a text/plain *attachment* with
    # nosniff + a sandbox CSP, so an exported page can never run in the Studio origin.
    "lua": _TEXT_PLAIN,
    "css": _TEXT_PLAIN,
    "html": _TEXT_PLAIN,
    "meta": _TEXT_PLAIN,
    "hex": _TEXT_PLAIN,
    "fnt": _TEXT_PLAIN,  # BMFont text descriptor (starter projects write exports/font/font.fnt)
    "anim": _TEXT_PLAIN,  # Unity AnimationClip YAML (round 2)
    "controller": _TEXT_PLAIN,  # Unity AnimatorController YAML (round 2)
}
_EXPORT_ATTACHMENT_EXTS = frozenset({"lua", "css", "html", "meta", "hex", "fnt", "gd", "anim", "controller"})
# `file_list[].kind` of an export file, by extension (the Export result card groups by it).
_EXPORT_KINDS = {"png": "image", "gif": "animation", "json": "data", "tres": "godot", "tscn": "godot",
                 "gdshader": "godot", "gd": "godot", "aseprite": "aseprite", "lua": "code", "css": "code",
                 "html": "code", "meta": "data", "hex": "data", "fnt": "data", "anim": "animation",
                 "controller": "data"}
MAX_EXPORT_ZIP_BYTES = 512 * 1024 * 1024  # raw bytes zipped by GET /api/exports/{name}.zip
# Engine exporters (pixi, phaser, ...) that read `export_sprites(palette=..., engine_options=...)`.
_ENGINE_EXPORTS = frozenset(ENGINE_FORMATS)
# Export formats that read the asset's parts map / legend / facing.
_PARTS_AWARE_EXPORTS = frozenset({"godot_scene", "normal", "emission"})

# Project palettes (palettes/<name>.gpl) editable from the studio.
_PALETTE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
MAX_PALETTE_COLORS = 256
_RESERVED_BLACK_MSG = "pure black #000000 is reserved for the 1px outer outline"
_GPL_TRIPLE_RE = re.compile(r"^\s*(\d+)\s+(\d+)\s+(\d+)")
_HEX_LINE_RE = re.compile(r"^\s*#?([0-9a-fA-F]{6})\b")
_PLACEHOLDER_HTML = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Mode 8 Studio</title></head>
<body style="font-family: system-ui, sans-serif; background: #10121c; color: #d7e1f5; padding: 2rem">
<h1>Mode 8 Studio</h1>
<p>The studio backend is running, but the web UI files (<code>mode8/studio/static/index.html</code>) are missing.</p>
<p>The JSON API is available under <code>/api/</code>; source code: <a style="color:#7cc4ff" href="%s">%s</a> (%s).</p>
</body></html>
""" % (SOURCE_URL, SOURCE_URL, LICENSE)


def _require_studio() -> None:
    if _STARLETTE_ERROR is not None:
        raise RuntimeError(f"{INSTALL_HINT} ({_STARLETTE_ERROR})") from _STARLETTE_ERROR


# `error.type` of a Studio-raised HTTP error, by status, when no exception class names it.
_HTTP_ERROR_TYPES = {400: "InputError", 401: "AuthError", 403: "ForbiddenError", 404: "NotFoundError",
                     405: "MethodNotAllowedError", 409: "ConflictError", 413: "PayloadTooLargeError",
                     415: "UnsupportedMediaTypeError", 500: "InternalError"}

# Request-body caps (mode8.limits): an image route (raw RGBA pixels / masks / layer images, base64 in JSON)
# takes up to MAX_IMAGE_BODY_BYTES -- a MAX_IMAGE_SIDE x MAX_IMAGE_SIDE RGBA image, the largest `width` x
# `height` accepted, is ~89.5 MB as base64 --, every other route MAX_BODY_BYTES. Larger bodies are refused
# with 413 PayloadTooLargeError before they are parsed.

# Body fields every mutating route takes (anything else is a 400 InputError, never silently ignored).
_RGBA = ("width", "height", "rgba_b64")
_PIXEL_FIELDS: dict[str, frozenset[str]] = {
    "master": frozenset({"actor", "expected_sha256", *_RGBA, "update_pins", "on_layers"}),
    "layer": frozenset({"actor", "expected_sha256", "expected_layer_sha256", *_RGBA, "update_pins"}),
    "draft": frozenset({"actor", "expected_sha256", *_RGBA}),
    "parts": frozenset({"actor", "expected_sha256", *_RGBA, "parts_b64"}),
    "pins": frozenset({"actor", "expected_sha256", *_RGBA}),
    "frame": frozenset({"actor", "expected_sha256", *_RGBA}),
}
LINT_FIELDS = ("check_interior_black", "quality", "fix", "metric", "on_layers", "expected_sha256", "actor")
EXPORT_FIELDS = ("formats", "fps", "gif_scale", "emissive", "emissive_min_chroma", "emissive_min_lightness",
                 "emissive_exclude", "palette", "pixels_per_unit", "guid_namespace", "bevel", "strength", "levels",
                 "relief", "scene_kind", "gif_transparent", "extrude", "power_of_two")
CREATE_ASSET_FIELDS = ("name", "size", "palette", "archetype", "art_type", "actor", "ui_kind", "style", "state")
IMPORT_ASSET_FIELDS = ("name", "filename", "data_b64", "palette", "layers", "actor")
STARTER_FIELDS = ("template", "force")
GEN_JOB_FIELDS = ("asset", "prompt", "preset", "n", "seed", "outline_black", "use_draft", "ref_asset", "art_type",
                  "colors", "metric", "dither", "tile_x", "tile_y", "bg", "prompt_mode", "min_pose_match", "passes")
INPAINT_JOB_FIELDS = ("asset", "prompt", "preset", "n", "seed", "respect_pins", "outline_black", "mask_b64",
                      "mask_png_b64", "mask_rect", "width", "height")
ACCEPT_FIELDS = ("index", "respect_pins", "on_layers", "actor", "expected_sha256")
RETRY_FIELDS = ("seed", "passes")
ANIMATE_JOB_FIELDS = ("asset", "animation", "prompt", "preset", "seed", "n", "fps", "passes")


class HTTPError(Exception):
    """A Studio refusal with an explicit HTTP status: ``{"ok": false, "error": {"type", "msg", **extra}}``."""

    def __init__(self, status: int, message: str, *, type: str | None = None, **extra: Any) -> None:
        super().__init__(message)
        self.status = status
        self.payload = {"ok": False, "error": {"type": type or _HTTP_ERROR_TYPES.get(status, "HTTPError"),
                                               "msg": message, **extra}}


def _error_body(status: int, message: str, type: str | None = None) -> dict:
    return HTTPError(status, message, type=type).payload


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def _b64d(data: Any, what: str) -> bytes:
    if not isinstance(data, str):
        raise InputError(f"{what} must be a base64 string")
    try:
        return base64.b64decode(data, validate=True)
    except (ValueError, TypeError) as exc:
        raise InputError(f"{what} is not valid base64: {exc}") from None


def _b64e(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def _num(value: Any, what: str, cast: Callable = int) -> Any:
    """``cast(value)`` for a request-body number; an uncastable value is an :class:`InputError` (HTTP 400)."""
    if isinstance(value, bool):
        raise InputError(f"{what} must be a number, got {value!r}")
    try:
        return cast(value)
    except (TypeError, ValueError, OverflowError):
        raise InputError(f"{what} must be {'an integer' if cast is int else 'a number'}, got {value!r}") from None


def _size_arg(value: Any, what: str = "size") -> tuple[int, int] | None:
    if value is None:
        return None
    if isinstance(value, str):
        m = re.match(r"^\s*(\d+)\s*[xX,]\s*(\d+)\s*$", value)
        if not m:
            raise InputError(f"{what} must be [w, h] or 'WxH'")
        value = [m.group(1), m.group(2)]
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise InputError(f"{what} must be [w, h]")
    return check_size((_num(value[0], what), _num(value[1], what)), what, MAX_CANVAS_SIDE)


def _wh(body: dict) -> tuple[int, int]:
    try:
        w, h = int(body["width"]), int(body["height"])
    except (KeyError, TypeError, ValueError):
        raise InputError("body needs integer 'width' and 'height'") from None
    if not (1 <= w <= MAX_IMAGE_SIDE and 1 <= h <= MAX_IMAGE_SIDE):
        raise InputError(f"image size {w}x{h}: width and height must be within 1..{MAX_IMAGE_SIDE}",
                         param="width" if not 1 <= w <= MAX_IMAGE_SIDE else "height")
    return w, h


def _decode_rgba(body: dict, key: str = "rgba_b64") -> Image.Image:
    w, h = _wh(body)
    raw = _b64d(body.get(key), key)
    if len(raw) != w * h * 4:
        raise InputError(f"{key} has {len(raw)} bytes, expected {w}*{h}*4 = {w * h * 4}")
    return Image.frombytes("RGBA", (w, h), raw)


def _decode_l(body: dict, key: str = "parts_b64") -> np.ndarray:
    w, h = _wh(body)
    raw = _b64d(body.get(key), key)
    if len(raw) != w * h:
        raise InputError(f"{key} has {len(raw)} bytes, expected {w}*{h} = {w * h}")
    return np.frombuffer(raw, dtype=np.uint8).reshape(h, w).copy()


def _load_rgba(path: Path) -> Image.Image:
    with Image.open(path) as im:
        return im.convert("RGBA")


def _palette_colors(path: str | None) -> list[list[int]]:
    if not path:
        return []
    return [[int(v) for v in c] for c in load_palette(path)]


def _hex(colors: list[list[int]]) -> list[str]:
    return ["#{:02x}{:02x}{:02x}".format(*c) for c in colors]


def _validate_palette_name(name: Any) -> str:
    if not isinstance(name, str) or not _PALETTE_NAME_RE.match(name) or ".." in name:
        raise InputError(f"invalid palette name {name!r}: use 1-64 letters, digits, '_' or '-' (starting alphanumeric)")
    return name


def _parse_color(value: Any) -> tuple[int, int, int]:
    """``[r, g, b]`` (0..255 ints) or ``"#rrggbb"`` / ``"rrggbb"`` -> an RGB triple."""
    if isinstance(value, str):
        m = re.fullmatch(r"#?([0-9a-fA-F]{6})", value.strip())
        if not m:
            raise InputError(f"invalid color {value!r}: use '#rrggbb' or [r, g, b]")
        h = m.group(1)
        return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    if isinstance(value, (list, tuple)) and len(value) in (3, 4):
        if not all(isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 255 for v in value[:3]):
            raise InputError(f"invalid color {value!r}: components must be integers 0..255")
        return int(value[0]), int(value[1]), int(value[2])
    raise InputError(f"invalid color {value!r}: use '#rrggbb' or [r, g, b]")


def _gpl_title(value: Any, default: str) -> str:
    if value is None:
        return default
    if not isinstance(value, str):
        raise InputError("title must be a string")
    title = "".join(ch if ch.isprintable() else " " for ch in value).strip()[:64]
    return title or default


def gpl_text(colors: list[tuple[int, int, int]], title: str) -> bytes:
    """A GIMP Palette (``.gpl``) for `colors`; ``#000000`` stays the implicit outline color."""
    lines = ["GIMP Palette", f"Name: {title}", "Columns: 0",
             "# Saved by Mode 8 Studio (#000000 is reserved for the 1px outer outline)."]
    lines += [f"{r:3d} {g:3d} {b:3d}\t#{r:02x}{g:02x}{b:02x}" for r, g, b in colors]
    return ("\n".join(lines) + "\n").encode("utf-8")


def parse_palette_text(text: str) -> tuple[list[tuple[int, int, int]], int, str | None]:
    """Parse ``.gpl`` (``R G B name``) and/or hex (``#rrggbb`` / ``rrggbb``) lines.

    Returns ``(unique colors in order, dropped #000000 count, gpl Name: or None)``.
    """
    colors: list[tuple[int, int, int]] = []
    dropped_black = 0
    title = None
    for lineno, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if title is None and stripped.lower().startswith("name:"):
            title = stripped[5:].strip() or None
            continue
        m = _GPL_TRIPLE_RE.match(line)
        if m:
            rgb = tuple(int(v) for v in m.groups())
            if any(v > 255 for v in rgb):
                raise InputError(f"line {lineno}: color component out of range 0..255: {stripped!r}")
        else:
            m = _HEX_LINE_RE.match(line)
            if not m:
                continue
            h = m.group(1)
            rgb = (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))
        if rgb == (0, 0, 0):
            dropped_black += 1
            continue
        colors.append(rgb)  # type: ignore[arg-type]
    return list(dict.fromkeys(colors)), dropped_black, title


def check_fields(body: dict, allowed: frozenset[str] | set[str] | tuple[str, ...], what: str = "request body") -> None:
    """Refuse a body field the route does not take (``InputError``, HTTP 400): no field is silently ignored."""
    unknown = sorted(k for k in body if k not in allowed)
    if unknown:
        raise InputError(f"{what} has unknown field(s) {', '.join(short(k, 60) for k in unknown)}; accepted: "
                         f"{', '.join(sorted(allowed)) or 'none'}", fields=[clip(str(k), 60) for k in unknown][:20])


def _bool(v: Any, default: bool) -> bool:
    if v is None:
        return default
    if isinstance(v, str):
        return v.strip().lower() in ("1", "true", "yes", "on")
    return bool(v)


# Plain words for journal ops (Undo / Redo tooltips); unknown ops fall back to "Op name".
OP_LABELS = {
    "create_asset": "Create asset", "studio_edit": "Paint", "studio_edit_draft": "Edit draft",
    "studio_edit_parts": "Edit parts", "studio_edit_pins": "Edit pins", "studio_layer_edit": "Paint layer",
    "make_draft": "Make draft", "parts_default": "Make parts", "parts_propose": "Propose parts",
    "save_rig": "Re-rig frames", "save_override": "Edit frame", "outline": "Outline", "palette_swap": "Swap palette",
    "lint_fix": "Auto-fix", "accept_gen": "Accept AI candidate", "accept_inpaint": "Accept repaint",
    "save_master": "Save", "agent_edit": "Agent edit", "layer_edit": "Edit layer", "layers_init": "Start layers",
    "layer_add": "Add layer", "layer_props": "Layer settings", "layer_reorder": "Reorder layers",
    "layer_delete": "Delete layer", "layer_duplicate": "Duplicate layer", "layer_merge": "Merge layers",
    "layers_flatten": "Flatten layers", "save_layer_stack": "Edit layers", "wrap_shift": "Wrap shift",
    "starter_reset": "Reset starter",
    **assets_api.OP_LABELS,
}
LINT_STATES = ("empty", "attention", "ready")
_GENERATED_DRAFT_OPS = frozenset({"create_asset", "make_draft", "starter_reset"})


def op_label(op: Any) -> str | None:
    """Plain words for a journal op (``None`` for no op)."""
    if not isinstance(op, str) or not op:
        return None
    return OP_LABELS.get(op) or op.replace("_", " ").strip().capitalize()


def lint_with_state(report: dict, master: Image.Image, has_draft: bool) -> dict:
    """`report` (a :func:`mode8.lint.lint_image` result) plus ``state`` and ``has_draft``.

    ``state`` is ``"empty"`` when the master has no opaque pixel (nothing to judge yet: show no red),
    ``"attention"`` when ``pass`` is false and ``"ready"`` when it is true. ``has_draft`` says whether
    the pose meters (draft IoU) mean anything.
    """
    alpha = np.asarray(master.getchannel("A")) if master.mode == "RGBA" else None
    empty = alpha is not None and not (alpha >= 128).any()
    report["state"] = "empty" if empty else ("ready" if report.get("pass") else "attention")
    report["has_draft"] = bool(has_draft)
    return report


def _parse_kind(kind: str) -> tuple[str, str | None]:
    if ":" in kind:
        base, frame = kind.split(":", 1)
        if base == "layer":
            return base, layers_api.validate_layer_id(frame)
        if base not in ("frame", "override"):
            raise InputError(f"unknown image kind {kind!r}")
        return base, _validate_name(frame, "frame name")
    return kind, None


def _base_rig_name(rig: Any) -> Any:
    """``"humanoid_parts"`` -> ``"humanoid"`` for built-in rigs (custom names are kept)."""
    if isinstance(rig, str) and rig.endswith("_parts") and rig[: -len("_parts")] in RIGS:
        return rig[: -len("_parts")]
    return rig


def _host_name(host_header: str) -> str:
    host = host_header.strip().lower()
    if host.startswith("["):
        end = host.find("]")
        return host[1:end] if end > 0 else host
    if host.count(":") == 1:
        host = host.split(":", 1)[0]
    return host.rstrip(".")


# Export-body emission gate fields; the same names as the `export_sprites` / MCP `mode8_export` parameters.
_EMISSION_KWARGS = ("emissive_min_chroma", "emissive_min_lightness", "emissive_exclude")


def _emission_options(body: dict) -> dict:
    """``export_sprites`` emission kwargs from an export body (``emissive`` + gate thresholds).

    ``emissive`` is a preset (``auto`` / ``neon`` / ``flame`` / ``none``), ``#rrggbb`` colors, or a
    comma-separated / list mix (``"neon,#ffcc00"``); it is validated here so a typo is a 400. The
    ``emissive_min_chroma`` / ``emissive_min_lightness`` / ``emissive_exclude`` thresholds are only
    forwarded when this build's :func:`export_sprites` accepts them.
    """
    out: dict = {}
    emissive = body.get("emissive")
    if emissive is not None and emissive != "":
        if not (isinstance(emissive, str) or isinstance(emissive, list)
                and all(isinstance(e, str) for e in emissive)):
            raise InputError("emissive must be a string or a list of strings")
        parse_emissive(emissive)
        out["emissive"] = emissive
    accepted = inspect.signature(export_sprites).parameters
    for key in _EMISSION_KWARGS:
        kw = key
        value = body.get(key)
        if value is None or value == "":
            continue
        if kw == "emissive_exclude":
            if not (isinstance(value, str) or isinstance(value, list)
                    and all(isinstance(e, (str, list)) for e in value)):
                raise InputError(f"{key} must be a '#rrggbb' string or a list of colors")
        else:
            if isinstance(value, bool):
                raise InputError(f"{key} must be a number")
            try:
                value = float(value)
            except (TypeError, ValueError):
                raise InputError(f"{key} must be a number, got {value!r}") from None
            if not value >= 0.0 or (kw == "emissive_min_lightness" and value > 1.0):
                raise InputError(f"{key} must be {'within 0..1' if kw == 'emissive_min_lightness' else '>= 0'}, got {value}")
        if kw in accepted:
            out[kw] = value
    return out


def _passes_arg(value: Any) -> int | None:
    """A gen body's ``passes``: 1, 2 or null / absent (automatic: T1-1's default)."""
    if value is None or value == "":
        return None
    if isinstance(value, bool) or value not in (1, 2):
        raise InputError(f"passes must be 1, 2 or null (automatic), got {short(value)}", param="passes")
    return int(value)


def _light_options(body: dict) -> dict:
    """Lighting-map kwargs of an export body: ``bevel`` (``"auto"`` or a number), ``strength``, ``levels``,
    ``relief``; type-checked here, ranges checked by :func:`export_sprites` (a 400 either way)."""
    out: dict = {}
    bevel = body.get("bevel")
    if bevel is not None and bevel != "":
        out["bevel"] = "auto" if bevel == "auto" else _num(bevel, "bevel", float)
    for key, cast in (("strength", float), ("levels", int), ("relief", float)):
        if body.get(key) is not None:
            out[key] = _num(body[key], key, cast)
    return out


def _is_local_client(host: str | None) -> bool:
    """Whether a request comes from this machine (loopback peer address)."""
    if not host:
        return False
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.split("%", 1)[0]).is_loopback
    except ValueError:
        return False


def folder_opener() -> tuple[list[str] | None, str | None]:
    """``(opener command, None)`` when this server can show a folder in a file manager, else ``(None, reason)``.
    ``MODE8_NO_OPEN=1`` turns it off (tests, headless servers)."""
    import shutil

    if os.environ.get("MODE8_NO_OPEN"):
        return None, "Opening folders is turned off on this server; copy the folder path instead."
    if sys.platform == "darwin":
        return ["open"], None
    if os.name == "nt":  # pragma: no cover - Windows only
        return ["startfile"], None
    if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        return None, "There is no desktop session to open a folder in; copy the folder path instead."
    if shutil.which("xdg-open") is None:
        return None, "No file manager opener (xdg-open) is installed; copy the folder path instead."
    return ["xdg-open"], None


def open_folder(path: str) -> tuple[bool, str | None]:
    """Show `path` in the desktop file manager: ``(opened, reason when not)`` (see :func:`folder_opener`)."""
    import subprocess

    opener, reason = folder_opener()
    if opener is None:
        return False, reason
    try:
        if opener == ["startfile"]:  # pragma: no cover - Windows only
            os.startfile(path)  # type: ignore[attr-defined]
            return True, None
        cmd = [*opener, path]
        subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)
        return True, None
    except OSError as exc:
        return False, f"The folder could not be opened ({short(str(exc), 120)}); copy the folder path instead."


def _pixels_per_unit(value: Any) -> int | None:
    """Validate an export body's ``pixels_per_unit`` (or absent -> None).

    Same rule as MCP ``mode8_export``: an integral JSON number (``32`` or ``32.0``) within
    1..:data:`~mode8.engines.unity.MAX_PIXELS_PER_UNIT`, bools rejected. Studio also takes the integer
    string a form field posts (``"32"``). Range / type checks are :func:`validate_pixels_per_unit`'s.
    """
    if value is None or value == "":
        return None
    if isinstance(value, str) and re.fullmatch(r"\s*\d{1,6}\s*", value):
        value = int(value)
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return validate_pixels_per_unit(value)


# ---------------------------------------------------------------------------
# Studio state + domain logic (sync; run in a threadpool by the endpoints)
# ---------------------------------------------------------------------------

class Studio:
    def __init__(self, project: Mode8Project, comfy_url: str, poll_interval: float = 1.0) -> None:
        self.project = project
        self.comfy_url = comfy_url
        self.clients: set[WebSocket] = set()
        self.loop: asyncio.AbstractEventLoop | None = None
        self.recent_events: list[dict] = []
        self._events_lock = threading.Lock()
        self.jobs = JobManager(on_event=self.broadcast, comfy_url=comfy_url, poll_interval=poll_interval)

    # -- events ---------------------------------------------------------------
    def bind_loop(self) -> None:
        loop = asyncio.get_running_loop()
        if self.loop is not loop:
            self.loop = loop
            self.jobs.bind_loop(loop)

    async def broadcast(self, event: dict) -> None:
        with self._events_lock:
            self.recent_events.append(event)
            del self.recent_events[:-200]
        dead = []
        for ws in list(self.clients):
            try:
                await ws.send_json(event)
            except Exception:  # noqa: BLE001 - drop broken clients
                dead.append(ws)
        for ws in dead:
            self.clients.discard(ws)

    def _schedule_broadcast(self, event: dict) -> None:
        """Broadcast from a sync (threadpool) endpoint body onto the bound event loop."""
        loop = self.loop
        if loop is None or loop.is_closed():
            return
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            loop.create_task(self.broadcast(event))
        else:
            asyncio.run_coroutine_threadsafe(self.broadcast(event), loop)

    # -- palettes ---------------------------------------------------------------
    def palette_path(self, name: str | None) -> str | None:
        return project_palette_path(self.project, name)

    def asset_palette(self, name: str) -> str | None:
        return asset_palette_path(self.project, name)

    def list_palettes(self) -> list[dict]:
        pkg = Path(__file__).resolve().parent.parent
        sources = [(self.project.root / "palettes", "project"),
                   (pkg.parent / "artkit" / "palettes", "bundled"),
                   (pkg / "palettes", "bundled")]
        seen: dict[str, dict] = {}
        for d, source in sources:
            if not d.is_dir():
                continue
            for p in sorted(d.glob("*.gpl")):
                if p.stem in seen or not p.is_file():
                    continue
                if source == "project":
                    try:
                        self.project.resolve_path(f"palettes/{p.name}")
                    except ValueError:
                        continue
                try:
                    cols = _palette_colors(str(p))
                except Exception:  # noqa: BLE001 - skip unreadable palettes
                    continue
                seen[p.stem] = {
                    "name": p.stem,
                    "path": self.project.rel(p) if source == "project" else str(p),
                    "source": source,
                    "colors": cols,
                    "hex": _hex(cols),
                }
        return [seen[k] for k in sorted(seen)]

    def engine_palette_path(self, value: Any) -> str | None:
        """Resolve an export body's ``palette`` (a project or bundled palette *name*) to a file path.

        Only bare names are accepted (``pico8``, optionally ``pico8.gpl``): no paths, so nothing outside
        ``<root>/palettes/`` or the bundled palette directories can be read. Absent / empty -> None.
        """
        if value is None or value == "":
            return None
        if not isinstance(value, str):
            raise InputError("palette must be a palette name string")
        name = value[:-4] if value.lower().endswith(".gpl") else value
        _validate_palette_name(name)
        local = self.project.root / "palettes" / f"{name}.gpl"
        if local.is_file() or local.is_symlink():
            return str(self._palette_file(name))  # refuses symlinks / escapes
        pkg = Path(__file__).resolve().parent.parent
        for d in (pkg.parent / "artkit" / "palettes", pkg / "palettes"):
            cand = d / f"{name}.gpl"
            if cand.is_file() and not cand.is_symlink():
                return str(cand)
        avail = ", ".join(p["name"] for p in self.list_palettes()) or "none"
        raise InputError(f"unknown palette {value!r}; available: {avail}")

    def _palette_file(self, name: str) -> Path:
        """``<root>/palettes/<name>.gpl``, refusing a symlinked palettes dir or palette file."""
        _validate_palette_name(name)
        pdir = self.project.root / "palettes"
        if pdir.is_symlink() or (pdir.exists() and self.project.resolve_path("palettes") != pdir):
            raise InputError("the project palettes/ directory must not be a symlink")
        path = pdir / f"{name}.gpl"
        if path.is_symlink():
            raise InputError(f"refusing to touch a symlinked palette: palettes/{name}.gpl")
        if self.project.resolve_path(f"palettes/{name}.gpl") != path:  # pragma: no cover - defensive
            raise InputError(f"palette path escapes the project palettes/ directory: {name}")
        return path

    def _write_palette(self, name: str, colors: list[tuple[int, int, int]], title: str, action: str) -> dict:
        path = self._palette_file(name)
        atomic_write_bytes(path, gpl_text(colors, title))
        self._schedule_broadcast({"type": "palette_changed", "name": name, "action": action})
        cols = [list(c) for c in colors]
        return {"name": name, "path": self.project.rel(path), "source": "project", "title": title,
                "colors": cols, "hex": _hex(cols)}

    def save_palette(self, name: str, body: dict) -> dict:
        """Create or replace the project palette ``palettes/<name>.gpl`` (bundled palettes are never touched)."""
        _validate_palette_name(name)
        raw = body.get("colors")
        if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_PALETTE_COLORS:
            raise InputError(f"body needs 'colors': a list of 1..{MAX_PALETTE_COLORS} '#rrggbb' or [r, g, b] colors")
        colors = [_parse_color(c) for c in raw]
        if (0, 0, 0) in colors:
            raise HTTPError(400, _RESERVED_BLACK_MSG)
        colors = list(dict.fromkeys(colors))
        title = _gpl_title(body.get("title"), name)
        return {"ok": True, "palette": self._write_palette(name, colors, title, "saved")}

    def import_palette(self, body: dict) -> dict:
        """Import ``.gpl`` / hex palette text as ``palettes/<name>.gpl`` (``#000000`` entries are dropped)."""
        name = _validate_palette_name(body.get("name"))
        text = body.get("text")
        if not isinstance(text, str) or not text.strip():
            raise InputError("body needs 'text' (GIMP .gpl or hex palette text)")
        if len(text.encode("utf-8")) > MAX_PALETTE_IMPORT_BYTES:
            raise InputError(f"palette text exceeds {MAX_PALETTE_IMPORT_BYTES // 1024} KB")
        colors, dropped_black, gpl_name = parse_palette_text(text)
        if not colors:
            raise InputError("no usable colors found in the palette text (#000000 is reserved for the outline)")
        if len(colors) > MAX_PALETTE_COLORS:
            raise InputError(f"palette has {len(colors)} colors; at most {MAX_PALETTE_COLORS} are allowed")
        title = _gpl_title(body.get("title") if body.get("title") is not None else gpl_name, name)
        pal = self._write_palette(name, colors, title, "imported")
        return {"ok": True, "dropped_black": dropped_black, "palette": pal}

    def delete_palette(self, name: str, force: bool = False) -> dict:
        """Delete a project palette; bundled palettes cannot be deleted (404).

        A palette still assigned to an asset (or set as the project ``default_palette``) is a 409
        listing ``used_by`` unless `force` is true.
        """
        with self.project._locked():
            path = self._palette_file(name)
            if not path.is_file():
                raise NotFoundError(f"not a project palette: {name}", palette=name)
            used_by = [a["name"] for a in self.project.list_assets() if a.get("palette") == name]
            if self.project.load_config().get("default_palette") == name:
                used_by.append("<project default>")
            if used_by and not force:
                raise HTTPError(
                    409,
                    f"palette {name!r} is still used by {', '.join(used_by)}; send {{\"force\": true}} to delete "
                    "anyway",
                    type="PaletteInUseError", used_by=used_by,
                )
            path.unlink()
        self._schedule_broadcast({"type": "palette_changed", "name": name, "action": "deleted"})
        return {"ok": True, "deleted": name, "used_by": used_by}

    # -- asset views ---------------------------------------------------------------
    def _paths(self, name: str) -> Path:
        return self.project._require_asset(name)

    def _f(self, name: str, rel: str) -> Path:
        """Resolve ``assets/<name>/<rel>`` through the project, refusing symlink escapes.

        The resolved file must stay inside the asset's own directory (and so the
        project root); a symlinked asset file pointing anywhere else is a 400.
        """
        path = self.project.resolve_path(f"assets/{_validate_name(name, 'asset name')}/{rel}")
        try:
            path.relative_to(self.project.asset_dir(name))
        except ValueError:
            raise InputError(f"asset file escapes the asset directory: assets/{name}/{rel}") from None
        return path

    def lint_master(self, name: str, check_interior_black: bool = False, im: Image.Image | None = None) -> dict:
        d = self._paths(name)
        master = im if im is not None else _load_rgba(self._f(name, "master.png"))
        pal = self.asset_palette(name)
        sidecar = self.project._read_sidecar(name)
        art_type = sidecar.get("art_type")
        # Opaque / text-to-image art types (portraits, scenes, tiles) aren't silhouette-locked to a draft.
        skip_draft = bool(art_type in gen.ART_TYPES and not gen.ART_TYPES[art_type]["transparent"])
        if not skip_draft and (np.asarray(master)[..., 3] >= 128).all():
            skip_draft = True
        draft = None
        if not skip_draft and (self._f(name, "draft.png")).is_file():
            draft = _load_rgba(self._f(name, "draft.png"))
            if draft.size != master.size:
                draft = None
        rep = lint_image(master, palette=load_palette(pal) if pal else None, draft=draft,
                         allow_outline_black=True, check_interior_black=check_interior_black,
                         file_label=f"assets/{name}/master.png")
        return lint_with_state(rep, master, has_draft=draft is not None)

    def lint_draft(self, name: str) -> dict | None:
        d = self._paths(name)
        if not (self._f(name, "draft.png")).is_file():
            return None
        pal = self.asset_palette(name)
        return lint_image(_load_rgba(self._f(name, "draft.png")), palette=load_palette(pal) if pal else None,
                          allow_outline_black=True, file_label=f"assets/{name}/draft.png")

    def _frame_entries(self, name: str, frames: list[str], overrides: list[str],
                       extras: dict[str, dict] | None = None) -> list[dict]:
        """One entry per frame; `extras` (:func:`assets_api.frame_view`) adds ``duration_ms``, ``animations``
        ``ticks``, ``animations`` and ``custom`` (read from the sidecar when not given)."""
        if extras is None:
            extras = assets_api.frame_view(self.project._read_sidecar(name), frames)[1]
        q = urllib.parse.quote
        return [{"name": f, "has_override": f in overrides,
                 "url": f"/api/assets/{q(name)}/image/frame:{q(f)}",
                 "override_url": f"/api/assets/{q(name)}/image/override:{q(f)}" if f in overrides else None,
                 **(extras.get(f) or {"ticks": None, "duration_ms": None, "animations": [], "custom": False})}
                for f in frames]

    def asset_details(self, name: str) -> dict:
        p = self.project
        a = p.get_asset(name)
        d = p.asset_dir(name)
        pal_path = self.asset_palette(name)
        sidecar = a["sidecar"]
        rig = None
        if (self._f(name, "rig.json")).is_file():
            try:
                rig = json.loads((self._f(name, "rig.json")).read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                rig = None
        frames_rec = sidecar.get("frames") or {}
        anims, extras, custom = assets_api.frame_view(sidecar, a["frames"])
        q = urllib.parse.quote(name)
        state = p._undo_state(name)  # one journal read for the undo flags and draft_edited
        out = dict(a)
        out.update({
            "palette_path": pal_path,
            "palette_colors": _palette_colors(pal_path),
            "parts_legend": sidecar.get("parts_legend"),
            "rig": rig,
            "facing": sidecar.get("facing") or _default_facing(sidecar.get("archetype")),
            "archetype": sidecar.get("archetype"),
            "art_type": sidecar.get("art_type"),
            "frame_names": a["frames"],
            "frames": self._frame_entries(name, a["frames"], a["overrides"], extras),
            # recorded animations, normalized to {frames, fps, loop, durations} ({} when none is recorded)
            "animations": anims,
            "frames_custom": custom,
            "frames_rig": frames_rec.get("rig"),
            "boxes_sha256": sha256_file(self._f(name, assets_api.BOXES_FILE)),
            **self._undo_flags(name, state),
            "draft_edited": self.draft_edited(name, state),
            "pins_sha256": sha256_file(self._f(name, "pins.png")),
            "pins_count": self.pins_count(name),
            "draft_sha256": sha256_file(self._f(name, "draft.png")),
            "parts_sha256": sha256_file(self._f(name, "parts.png")),
            "urls": {k: f"/api/assets/{q}/image/{k}" for k in ("master", "draft", "parts", "parts_overlay", "pins")},
            "lint": self.lint_master(name),
        })
        return out

    def summary(self, name: str) -> dict:
        p = self.project
        d = p.asset_dir(name)
        return {"sha256": sha256_file(self._f(name, "master.png")), "stale": p.is_frames_stale(name),
                **self._undo_flags(name)}

    # -- generic journaled write ------------------------------------------------------
    def journaled_write(self, name: str, rel: str, im: Image.Image, op: str, actor: str,
                        expected_sha256: str | None = None, sidecar: dict | None = None,
                        extra_files: dict[str, bytes] | None = None) -> str:
        p = self.project
        with p._locked():
            p._require_asset(name)
            path = p.resolve_path(f"assets/{name}/{rel}")
            p._check_expected(path, expected_sha256)
            txn = _Txn(p, name, actor, op)
            txn.write_image(f"assets/{name}/{rel}", im)
            for frel, data in (extra_files or {}).items():
                txn.write_bytes(f"assets/{name}/{frel}", data)
            for k, v in (sidecar or {}).items():
                if v is None:
                    txn.unset(k)
                else:
                    txn.set(k, v)
            entry = txn.commit(primary=f"assets/{name}/{rel}")
        return entry["after_sha256"]

    def _require_master_size(self, name: str, size: tuple[int, int], what: str) -> None:
        with Image.open(self._f(name, "master.png")) as m:
            if m.size != size:
                raise InputError(f"{what} is {size[0]}x{size[1]}, master is {m.width}x{m.height}")

    # -- frames -----------------------------------------------------------------
    def rig_frame(self, name: str, frame: str) -> Image.Image:
        """The un-overridden rig output of ``frame`` (what overrides are diffed against)."""
        p = self.project
        self._paths(name)
        sidecar = p._read_sidecar(name)
        fpath = self._f(name, f"frames/{frame}.png")
        if not fpath.is_file():
            raise NotFoundError(f"frame not found: {frame}")
        candidates = [((sidecar.get("frames") or {}).get("rig_sha256") or {}).get(frame)]
        if (self._f(name, f"overrides/{frame}.png")).is_file():
            candidates.append(((sidecar.get("overrides") or {}).get(frame) or {}).get("base_sha256"))
        for sha in candidates:
            snap = p.snapshot_path(sha) if is_sha256(sha) else None  # sidecar values are untrusted
            if snap is not None and snap.is_file():
                return _load_rgba(snap)
        return _load_rgba(fpath)

    # -- image / pixels ------------------------------------------------------------
    def image_path(self, name: str, kind: str) -> Path:
        d = self._paths(name)
        base, frame = _parse_kind(kind)
        if base == "frame":
            return self._f(name, f"frames/{frame}.png")
        if base == "override":
            return self._f(name, f"overrides/{frame}.png")
        if base == "layer":
            return layers_api.layer_entry(self, name, frame)[1]
        if base in ("master", "draft", "parts", "pins"):
            return self._f(name, f"{base}.png")
        raise InputError(f"unknown image kind {kind!r}")

    def image_bytes(self, name: str, kind: str) -> bytes:
        if kind == "parts_overlay":
            d = self._paths(name)
            if not (self._f(name, "parts.png")).is_file():
                raise NotFoundError(f"asset {name!r} has no parts.png")
            legend = self.project._read_sidecar(name).get("parts_legend")
            return png_bytes(render_parts_overlay(str(self._f(name, "parts.png")), legend))
        path = self.image_path(name, kind)
        if not path.is_file():
            raise NotFoundError(f"{kind} not found for asset {name!r}")
        return path.read_bytes()

    def get_pixels(self, name: str, kind: str) -> dict:
        base, layer_id = _parse_kind(kind)
        if base == "layer":
            self._paths(name)
            return layers_api.get_layer_pixels(self, name, layer_id)
        path = self.image_path(name, kind)
        exists = path.is_file()
        if not exists and base in ("master", "frame", "override"):
            raise NotFoundError(f"{kind} not found for asset {name!r}")
        with Image.open(self._f(name, "master.png")) as m:
            msize = m.size
        out: dict = {"kind": kind, "exists": exists, "sha256": sha256_file(path)}
        if base == "parts":
            labels = parts_array(str(path)) if exists else np.zeros((msize[1], msize[0]), dtype=np.uint8)
            legend = self.project._read_sidecar(name).get("parts_legend")
            im = render_parts_overlay(labels, legend)
            out["parts_b64"] = _b64e(np.ascontiguousarray(labels).tobytes())
            out["legend"] = legend
        else:
            im = _load_rgba(path) if exists else Image.new("RGBA", msize, (0, 0, 0, 0))
        out.update({"width": im.width, "height": im.height, "rgba_b64": _b64e(im.tobytes())})
        return out

    def put_pixels(self, name: str, kind: str, body: dict) -> tuple[int, dict]:
        p = self.project
        d = self._paths(name)
        base, frame = _parse_kind(kind)
        check_fields(body, _PIXEL_FIELDS.get(base, _PIXEL_FIELDS["frame"]), f"PUT pixels/{base} body")
        actor = _validate_actor(body.get("actor") or "human")
        expected = body.get("expected_sha256")
        if base == "master":
            im = _decode_rgba(body)
            saved = p.save_master(name, im, expected_sha256=expected, actor=actor, op="studio_edit",
                                  update_pins=_bool(body.get("update_pins"), False),
                                  on_layers=layers_api.on_layers_arg(body))
            return 200, {"ok": True, **self.summary(name), "pins_changed": saved["pins_changed"],
                         "previous_sha256": saved["previous_sha256"], "layers_dropped": saved.get("layers_dropped", 0),
                         "lint": self.lint_master(name)}
        if base == "layer":
            return 200, layers_api.put_layer_pixels(self, name, frame, body)
        if base == "draft":
            im = _decode_rgba(body)
            sha = self.journaled_write(name, "draft.png", im, "studio_edit_draft", actor, expected,
                                       sidecar={"draft": "draft.png"})
            return 200, {"ok": True, "sha256": sha, "lint": self.lint_draft(name), **self._undo_flags(name)}
        if base == "parts":
            if body.get("parts_b64") is not None:
                labels = _decode_l(body)
            else:
                labels = parts_array(_decode_rgba(body))
            self._require_master_size(name, (labels.shape[1], labels.shape[0]), "parts map")
            sha = self.journaled_write(name, "parts.png", Image.fromarray(labels, "L"), "studio_edit_parts",
                                       actor, expected)
            return 200, {"ok": True, "sha256": sha, "part_ids": sorted(int(v) for v in np.unique(labels) if v),
                         **self._undo_flags(name)}
        if base == "pins":
            im = _decode_rgba(body)
            self._require_master_size(name, im.size, "pin mask")
            sha = self.journaled_write(name, "pins.png", im, "studio_edit_pins", actor, expected)
            return 200, {"ok": True, "sha256": sha, "pins_count": self.pins_count(name), **self._undo_flags(name)}
        if base == "frame":
            im = _decode_rgba(body)
            fpath = self._f(name, f"frames/{frame}.png")
            with p._locked():
                p._check_expected(fpath, expected)
                rig = self.rig_frame(name, frame)
                if rig.size != im.size:
                    raise InputError(f"frame edit is {im.width}x{im.height}, rig frame is {rig.width}x{rig.height}")
                res = p.save_override(name, frame, im, rig, actor=actor)
            stats = {k: res[k] for k in ("pixels", "paint_pixels", "erase_pixels")}
            return 200, {"ok": True, "frame": frame, "sha256": sha256_file(fpath),
                         "override_sha256": res["override_sha256"], "override_stats": stats,
                         **self._undo_flags(name)}
        raise InputError(f"pixels of kind {kind!r} are read-only")

    def _undo_flags(self, name: str, state: tuple | None = None) -> dict:
        """``can_undo`` / ``can_redo`` plus what the next Undo / Redo would do (one journal read).

        ``next_undo_op`` / ``next_redo_op`` are the journal ops Undo / Redo would revert / re-apply,
        ``undo_deletes_asset`` is true when Undo would remove the asset (its creation or duplication is next),
        ``undo_restores_asset`` names the asset Undo would move it back to (a rename is next), and
        ``next_undo_label`` / ``next_redo_label`` name them in plain words (:func:`op_label`).
        """
        done, redo, by_id = state if state is not None else self.project._undo_state(name)
        nu_entry = by_id[done[-1]] if done else {}
        nu = nu_entry.get("op") if done else None
        nr = by_id[redo[-1]].get("op") if redo else None
        restores = (nu_entry.get("meta") or {}).get("renamed_from") if nu == "rename_asset" else None
        return {"can_undo": bool(done), "can_redo": bool(redo), "next_undo_op": nu, "next_redo_op": nr,
                "undo_deletes_asset": nu in assets_api.ASSET_CREATING_OPS, "next_undo_label": op_label(nu),
                "next_redo_label": op_label(nr),
                "undo_restores_asset": restores if isinstance(restores, str) else None}

    def draft_edited(self, name: str, state: tuple | None = None) -> bool:
        """Whether draft.png's current content comes from a hand / agent edit (so replacing it needs a confirm).

        The newest not-undone journal entry that wrote ``draft.png`` decides: generated drafts
        (``create_asset``, ``make_draft``, ``starter_reset``) are not edits; anything else is.
        """
        done, _redo, by_id = state if state is not None else self.project._undo_state(name)
        target = f"assets/{name}/draft.png"
        for entry_id in reversed(done):
            e = by_id.get(entry_id) or {}
            if any(isinstance(f, dict) and f.get("path") == target for f in e.get("files") or []):
                return e.get("op") not in _GENERATED_DRAFT_OPS
        return False

    def pins_count(self, name: str) -> int:
        """Pinned pixels of the asset (0 without a pins.png, or one that does not match the master size)."""
        path = self._f(name, "pins.png")
        if not path.is_file():
            return 0
        with Image.open(self._f(name, "master.png")) as m:
            size = m.size
        with Image.open(path) as im:
            arr = pin_array(im.convert("RGBA"))
        return int(arr.sum()) if arr is not None and arr.shape == (size[1], size[0]) else 0

    # -- operations ------------------------------------------------------------------
    def import_asset_upload(self, body: dict) -> dict:
        """``POST /api/assets/import``: import a base64 PNG or .aseprite dropped into Studio."""
        import tempfile
        from ..importer import import_to_project

        raw_b64 = body.get("data_b64")
        if not isinstance(raw_b64, str) or not raw_b64.strip():
            raise InputError("body needs base64-encoded file bytes in 'data_b64'", param="data_b64")
        if "," in raw_b64 and raw_b64.lstrip().startswith("data:"):
            raw_b64 = raw_b64.split(",", 1)[1]
        try:
            data = base64.b64decode(raw_b64, validate=True)
        except Exception as exc:  # noqa: BLE001
            raise InputError(f"invalid base64 in 'data_b64': {exc}", param="data_b64") from exc
        if not data:
            raise InputError("imported file is empty", param="data_b64")

        filename = body.get("filename")
        if filename is not None and not isinstance(filename, str):
            raise InputError(f"filename must be a string, got {short(filename)}", param="filename")
        ext = Path(filename or "").suffix.lower()
        if not ext:
            if data[:8] == b"\x89PNG\r\n\x1a\n":
                ext = ".png"
            elif len(data) >= 6 and data[4:6] == b"\xe0\xa5":
                ext = ".aseprite"
            else:
                ext = ".png"
        if ext not in (".png", ".aseprite", ".ase"):
            raise InputError(f"unsupported file type {ext!r}; drop a .png or .aseprite file", param="filename")

        layers = body.get("layers") or "keep"
        if layers not in ("keep", "flatten"):
            raise InputError(f"layers must be 'keep' or 'flatten', got {short(layers)}", param="layers")
        palette = body.get("palette") or None
        if palette is not None and not isinstance(palette, str):
            raise InputError(f"palette must be a string, got {short(palette)}", param="palette")
        actor = _validate_actor(body.get("actor") or "human")

        explicit_name = body.get("name")
        if explicit_name is not None and explicit_name != "":
            name = _validate_name(explicit_name, "asset name")
            if self.project.resolve_path(f"assets/{name}/master.png").is_file():
                raise AssetExistsError(f"asset {name!r} already exists", name=name)
        else:
            stem = re.sub(r"[^A-Za-z0-9_-]+", "_", Path(filename or "imported").stem).strip("_-") or "imported"
            if not stem[0].isalnum():
                stem = "a_" + stem
            stem = stem[:48]
            existing = {a["name"] for a in self.project.list_assets()}
            name = stem
            suffix = 2
            while name in existing:
                name = f"{stem}_{suffix}"
                suffix += 1
            name = _validate_name(name, "asset name")

        with tempfile.TemporaryDirectory(prefix="mode8-import-") as td:
            src_path = Path(td) / f"{name}{ext}"
            src_path.write_bytes(data)
            res = import_to_project(
                str(src_path),
                str(self.project.root),
                name=name,
                palette=palette,
                actor=actor,
                layers=layers,
            )
        return {"name": name, "asset": self.asset_details(name), "imported": res}

    def apply_starter(self, body: dict) -> dict:
        """``POST /api/project/starter``: populate this project with one of the built-in starter packs."""
        from ..starters import TEMPLATES, scaffold_project

        template = body.get("template")
        if not isinstance(template, str) or template not in TEMPLATES:
            raise InputError(
                f"unknown template {short(template)}; choose from {', '.join(TEMPLATES)}",
                param="template",
            )
        force = body.get("force", False)
        if not isinstance(force, bool):
            raise InputError(f"force must be true or false, got {short(force)}", param="force")
        res = scaffold_project(self.project.root, template, force=force, actor="human")
        asset_names = [a["name"] for a in self.project.list_assets()]
        default_asset = "hero" if "hero" in asset_names else (asset_names[0] if asset_names else None)
        return {
            "template": template,
            "assets": asset_names,
            "asset_count": len(asset_names),
            "palette": res.get("palette"),
            "default_asset": default_asset,
        }

    def create_asset(self, body: dict) -> dict:
        name = _validate_name(body.get("name"), "asset name")
        size = _size_arg(body.get("size"))
        palette = body.get("palette") or None
        pal_path = self.palette_path(palette or self.project.load_config().get("default_palette"))
        archetype = body.get("archetype") or None
        art_type = body.get("art_type") or None
        if art_type is not None and art_type not in gen.ART_TYPES:
            removed = getattr(gen, "REMOVED_ART_TYPES", {}).get(art_type)
            raise InputError(removed or f"unknown art_type {art_type!r}; choose from {', '.join(gen.ART_TYPE_ORDER)}",
                             param="art_type")
        if size is None and art_type is not None and not archetype and body.get("size") is None:
            size = tuple(gen.ART_TYPES[art_type]["default_size"])
        actor = _validate_actor(body.get("actor") or "human")
        master = draft = None
        prov: dict = {"art_type": art_type} if art_type else {}
        ui_kind = body.get("ui_kind")
        if ui_kind is not None and ui_kind != "":
            if archetype:
                raise InputError("ui_kind and archetype are mutually exclusive")
            if art_type:
                raise InputError("ui_kind and art_type are mutually exclusive")
            master, prov["ui"] = self._ui_master(ui_kind, body, pal_path, size)
        if archetype:
            if archetype not in ARCHETYPES:
                raise InputError(f"unknown archetype {archetype!r}; choose from {', '.join(ARCHETYPES)}")
            draft = make_draft_image(archetype, pal_path, size)
            master = add_outer_outline(draft)
            prov["archetype"] = archetype
            facing = _default_facing(archetype)
            if facing:
                prov["facing"] = facing
        self.project.create_asset(name, master=master, size=size, palette=palette, draft=draft,
                                  provenance=prov, actor=actor)
        return self.asset_details(name)

    @staticmethod
    def _ui_master(kind: Any, body: dict, pal_path: str | None,
                   size: tuple[int, int] | None) -> tuple[Image.Image, dict]:
        """A UI-kit piece (:func:`mode8.ui.generate_ui_image`) in the asset's palette + its provenance."""
        if not isinstance(kind, str) or kind not in ui.UI_KINDS:
            raise InputError(f"unknown ui_kind {kind!r}; choose from {', '.join(ui.UI_KINDS)}")
        style = body.get("style")
        style = "bevel" if style is None or style == "" else style
        if not isinstance(style, str) or style not in ui.UI_STYLES:
            raise InputError(f"unknown UI style {style!r}; choose from {', '.join(ui.UI_STYLES)}")
        state = body.get("state")
        state = None if state == "" else state
        states = ui.KIND_STATES.get(kind)
        if state is not None and (not isinstance(state, str) or not states or state not in states):
            raise InputError(f"invalid state {state!r} for ui_kind {kind!r}; "
                             + (f"choose from {', '.join(states)}" if states else "this kind has no states"))
        im, meta = ui.generate_ui_image(kind, palette_path=pal_path, size=size, style=style, state=state)
        return im, {k: meta[k] for k in ("kind", "style", "state", "margins", "content", "min_size") if k in meta}

    def quality_master(self, name: str, im: Image.Image | None = None) -> dict:
        """Advisory pixel-art quality report (:func:`mode8.quality.check_quality`) of the master."""
        self._paths(name)
        master = im if im is not None else _load_rgba(self._f(name, "master.png"))
        return quality.check_quality(master, palette=self.asset_palette(name))

    def lint(self, name: str, body: dict) -> dict:
        check_ib = _bool(body.get("check_interior_black"), False)
        want_quality = _bool(body.get("quality"), False)
        if not _bool(body.get("fix"), False):
            rep = self.lint_master(name, check_interior_black=check_ib)
            out = {"ok": True, **rep, "lint": rep, "fixed": None, **self.summary(name)}
            if want_quality:
                out["quality"] = self.quality_master(name)
            return out
        metric = body.get("metric") or "redmean"
        if metric not in METRICS:
            raise InputError(f"unknown metric {metric!r}; expected one of {METRICS}")
        on_layers = layers_api.on_layers_arg(body)
        d = self._paths(name)
        pal = self.asset_palette(name)
        master = _load_rgba(self._f(name, "master.png"))
        fixed, report = fix_sprite_image(master, palette=load_palette(pal) if pal is not None else None,
                                         allow_outline_black=True, metric=metric,
                                         fix_interior_black=check_ib)
        changed = fixed.tobytes() != master.tobytes()
        saved: dict = {}
        if changed:
            saved = self.project.save_master(name, fixed, expected_sha256=body.get("expected_sha256"),
                                             actor=_validate_actor(body.get("actor") or "human"), op="lint_fix",
                                             on_layers=on_layers)
        rep = self.lint_master(name, check_interior_black=check_ib)
        out = {"ok": True, **rep, "lint": rep, "fixed": report, "changed": changed,
               "layers_dropped": saved.get("layers_dropped", 0), **self.summary(name)}
        if want_quality:
            out["quality"] = self.quality_master(name)
        return out

    def lint_fix(self, name: str, body: dict) -> dict:
        return self.lint(name, {**body, "fix": True})

    def make_draft(self, name: str, body: dict) -> dict:
        archetype = body.get("archetype")
        if archetype not in ARCHETYPES:
            raise InputError(f"unknown archetype {archetype!r}; choose from {', '.join(ARCHETYPES)}")
        pal = self.palette_path(body["palette"]) if body.get("palette") else self.asset_palette(name)
        with Image.open(self._f(name, "master.png")) as m:
            msize = m.size
        size = _size_arg(body.get("size")) or msize
        im = make_draft_image(archetype, pal, size)
        sc = {"draft": "draft.png", "archetype": archetype}
        facing = _default_facing(archetype)
        if facing:
            sc["facing"] = facing
        sha = self.journaled_write(name, "draft.png", im, "make_draft", _validate_actor(body.get("actor") or "human"),
                                   body.get("expected_sha256"), sidecar=sc)
        return {"ok": True, "sha256": sha, "size": list(im.size), "lint": self.lint_draft(name), **self._undo_flags(name)}

    def make_parts(self, name: str, body: dict) -> dict:
        d = self._paths(name)
        mode = body.get("mode") or "default"
        sidecar = self.project._read_sidecar(name)
        facing = body.get("facing") or sidecar.get("facing") or _default_facing(sidecar.get("archetype")) or "right"
        master = _load_rgba(self._f(name, "master.png"))
        if mode == "default":
            rig = body.get("rig") or _default_rig(sidecar.get("archetype")) or "humanoid"
            if rig not in RIGS:
                raise InputError(f"unknown rig {rig!r}; choose from {', '.join(RIGS)}", param="rig")
            pmap, legend = default_parts_map(master, rig=rig, facing=facing)
            spec = builtin_parts_rig_spec(rig)
            write_rig = not (self._f(name, "rig.json")).is_file()
        elif mode == "propose":
            src = master
            if (self._f(name, "draft.png")).is_file():
                draft = _load_rgba(self._f(name, "draft.png"))
                if draft.size == master.size:
                    src = draft
            pmap, legend = propose_parts_from_draft(src, facing=facing)
            spec = legend.pop("rig_spec")
            write_rig = True
        else:
            raise InputError("mode must be 'default' or 'propose'", param="mode")
        legend = _jsonable_legend(legend)
        extra = {"rig.json": (json.dumps(spec, indent=2, sort_keys=True) + "\n").encode("utf-8")} if write_rig else None
        sha = self.journaled_write(name, "parts.png", pmap, f"parts_{mode}", _validate_actor(body.get("actor") or "human"),
                                   sidecar={"parts_legend": legend, "facing": facing}, extra_files=extra)
        rig_out = spec if write_rig else json.loads((self._f(name, "rig.json")).read_text(encoding="utf-8"))
        labels = parts_array(pmap)
        return {"ok": True, "mode": mode, "sha256": sha, "legend": legend, "rig": rig_out, "rig_written": write_rig,
                "facing": facing, "part_ids": sorted(int(v) for v in np.unique(labels) if v), **self.summary(name)}

    def rig(self, name: str, body: dict) -> dict:
        p = self.project
        d = self._paths(name)
        sidecar = p._read_sidecar(name)
        facing = body.get("facing") or sidecar.get("facing") or _default_facing(sidecar.get("archetype"))
        use_parts = _bool(body.get("use_parts"), True) and (self._f(name, "parts.png")).is_file()
        actor = _validate_actor(body.get("actor") or "human")
        rig_arg = body.get("rig")
        rig_json = None
        if (self._f(name, "rig.json")).is_file():
            rig_json = json.loads((self._f(name, "rig.json")).read_text(encoding="utf-8"))
        if isinstance(rig_arg, dict):
            spec: dict | str = rig_arg
        elif isinstance(rig_arg, str) and rig_arg:
            if rig_arg not in RIGS:
                raise InputError(f"unknown rig {rig_arg!r}; choose from {', '.join(RIGS)}", param="rig")
            spec = rig_arg
        elif rig_json is not None:
            spec = rig_json
        else:
            legend_rig = (sidecar.get("parts_legend") or {}).get("rig")
            spec = legend_rig if legend_rig in RIGS else (_default_rig(sidecar.get("archetype")) or "humanoid")
        master = _load_rgba(self._f(name, "master.png"))
        is_parts_spec = isinstance(spec, dict) and "part_ids" in spec
        if is_parts_spec and not use_parts:
            if not (self._f(name, "parts.png")).is_file():
                raise InputError("this rig is a parts rig: create parts.png first (POST /api/assets/{name}/parts)",
                                 param="use_parts")
            use_parts = True
        try:
            if use_parts and (is_parts_spec or isinstance(spec, str)):
                frames, meta = render_parts_rig(master, str(self._f(name, "parts.png")), spec, facing=facing)
            elif isinstance(spec, dict):
                frames, meta = animate_image(master, None, facing=facing, rig_spec=spec)
            else:
                frames, meta = animate_image(master, spec, facing=facing)
        except InputError as exc:
            # The library names its own argument (rig_spec); this route's body field is `rig`.
            if exc.extra.get("param") == "rig_spec":
                exc.extra["param"] = "rig"
            if not isinstance(rig_arg, (dict, str)) or not rig_arg:  # the spec came from the asset's rig.json
                if rig_json is not None and spec is rig_json and exc.extra.get("param") == "rig":
                    exc.extra.setdefault("path", f"assets/{name}/rig.json")
            raise
        if isinstance(rig_arg, dict) and rig_arg != rig_json:
            data = (json.dumps(rig_arg, indent=2, sort_keys=True) + "\n").encode("utf-8")
            with p._locked():
                txn = _Txn(p, name, actor, "save_rig")
                txn.write_bytes(f"assets/{name}/rig.json", data)
                txn.commit(primary=f"assets/{name}/rig.json")
        rig_name = _base_rig_name(meta.get("rig"))
        with p._locked():
            # Frames made in Studio (added, duplicated, accepted from an AI animation job) survive a re-rig, and
            # so does every animation that holds one; the rig's other animations replace the old ones.
            custom, kept_anims, custom_sha = assets_api.keep_custom_on_rig(self, name)
            skipped = sorted(f for f in custom if f in frames)
            all_frames = {**{f: im for f, im in frames.items() if f not in custom}, **custom}
            rec = p.record_frames_generated(name, all_frames, rig_name=rig_name, actor=actor)
            sc = p._read_sidecar(name)
            fr = sc.setdefault("frames", {})
            anims_out = dict(meta.get("animations") or {})
            anims_out.update(assets_api.compact_animations(kept_anims))
            fr["animations"] = anims_out
            fr["facing"] = meta.get("facing")
            fr["parts_rig"] = bool(meta.get("parts_rig"))
            fr["rig_sha256"] = {**{f: p._snapshot_image(im) for f, im in frames.items() if f not in custom},
                                **custom_sha}
            if custom:
                fr["custom"] = sorted(custom)
            p._write_sidecar(name, sc)
        a = p.get_asset(name)
        return {"ok": True, "rig": rig_name, "rig_spec_name": meta.get("rig"), "facing": meta.get("facing"),
                "parts_rig": bool(meta.get("parts_rig")),
                "frames": self._frame_entries(name, a["frames"], a["overrides"]),
                "animations": anims_out, "override_report": rec["override_report"],
                "kept_custom_frames": sorted(custom), "kept_animations": sorted(kept_anims),
                "rig_frames_skipped": skipped, **self.summary(name)}

    def outline(self, name: str, body: dict) -> dict:
        d = self._paths(name)
        master = _load_rgba(self._f(name, "master.png"))
        im = add_outer_outline(_strip_outline(master))
        saved = self.project.save_master(name, im, expected_sha256=body.get("expected_sha256"),
                                         actor=_validate_actor(body.get("actor") or "human"), op="outline",
                                         on_layers=layers_api.on_layers_arg(body))
        return {"ok": True, **self.summary(name), "layers_dropped": saved.get("layers_dropped", 0),
                "lint": self.lint_master(name)}

    def palette_swap(self, name: str, body: dict) -> dict:
        palette = body.get("palette")
        if not palette or not isinstance(palette, str):
            raise InputError("body needs 'palette'")
        metric = body.get("metric") or "redmean"
        dither = body.get("dither") or "none"
        if metric not in METRICS:
            raise InputError(f"unknown metric {metric!r}; expected one of {METRICS}")
        if dither not in DITHERS:
            raise InputError(f"unknown dither {dither!r}; expected one of {DITHERS}")
        pal_path = self.palette_path(palette)
        pal = load_palette(pal_path)
        self._paths(name)

        def swap(im: Image.Image) -> Image.Image:
            arr = np.array(im.convert("RGBA"))
            opaque = arr[..., 3] >= 128
            black = (arr[..., :3] == 0).all(axis=-1)
            sel = opaque & ~black  # outline / reserved #000000 pixels are kept
            arr[..., :3] = snap_to_palette(arr[..., :3], sel.astype(np.uint8) * 255, pal, metric=metric,
                                           dither=dither)
            return Image.fromarray(arr, "RGBA")

        expected = body.get("expected_sha256")
        actor = _validate_actor(body.get("actor") or "human")
        p = self.project
        with p._locked():
            if p.get_layers(name):
                # Layered asset: remap every layer natively (one journal entry, stack preserved).
                res = p.transform_layers(name, swap, "palette_swap", expected_sha256=expected, actor=actor,
                                         provenance_patch={"palette": palette})
            else:
                res = p.save_master(name, swap(_load_rgba(self._f(name, "master.png"))), expected_sha256=expected,
                                    actor=actor, op="palette_swap", provenance_patch={"palette": palette})
        cols = _palette_colors(pal_path)
        return {"ok": True, **self.summary(name), "palette": palette, "palette_colors": cols, "hex": _hex(cols),
                "layers": res.get("layers"), "previous_sha256": res.get("previous_sha256"),
                "entry_id": res.get("entry_id"), "lint": self.lint_master(name)}

    def undo_redo(self, name: str, which: str, body: dict) -> dict:
        """The same report as MCP ``mode8_project_undo`` / ``_redo`` (:func:`mode8.mcp_server.undo_redo_report`)
        plus :meth:`_undo_flags`.

        ``keep_asset: true`` (undo only) refuses, with :class:`~mode8.errors.NothingToUndoError` (extras
        ``guarded: true`` and the undo flags), to undo the asset's creation: Studio's Ctrl+Z never deletes
        an asset from disk. The check and the undo run under one project lock.
        """
        from ..mcp_server import undo_redo_report

        _validate_name(name, "asset name")  # no existence check: redo can restore an asset whose creation was undone
        actor = _validate_actor(body.get("actor") or "human")
        keep = body.get("keep_asset", False)
        if not isinstance(keep, bool):
            raise InputError(f"keep_asset must be true or false, got {short(keep)}", param="keep_asset")
        p = self.project
        with p._locked():
            existed = assets_api._exists(p, name)
            state = p._undo_state(name)
            flags = self._undo_flags(name, state)
            if which == "undo" and keep and flags["undo_deletes_asset"]:
                raise NothingToUndoError(
                    f"nothing left to undo on {name!r} without deleting it: the next undo would remove the "
                    "asset (send keep_asset=false to delete it)", asset=name, guarded=True, **flags)
            done, redo, by_id = state
            stack = done if which == "undo" else redo
            target = by_id.get(stack[-1]) if stack else None
            switch_to = assets_api.undo_guard(self, name, which, flags, by_id, stack[-1] if stack else None)
            rep = undo_redo_report(p, name, which, actor, self.lint_master)
            exists = assets_api._exists(p, name)
            moved = ((target or {}).get("meta") or {}).get("renamed_from") if target else None
            for gone in {name, moved if isinstance(moved, str) else name}:
                if not assets_api._exists(p, gone):
                    assets_api.prune_empty_dirs(p, gone)
        if existed != exists or switch_to:
            action = "restored" if exists else ("renamed" if switch_to and switch_to != name else "deleted")
            assets_api._broadcast_list(self, action, name, switch_to if switch_to != name else None)
        # switch_to: the name the asset lives under after this step when the step moved it (a rename), else null
        return {"ok": True, **rep, **self._undo_flags(name), "switch_to": switch_to}

    def export(self, name: str, body: dict) -> dict:
        p = self.project
        d = self._paths(name)
        formats = body.get("formats")
        if formats is None:
            formats = list(DEFAULT_EXPORT_FORMATS) + ["aseprite"]
        elif isinstance(formats, str):  # a comma string, like the CLI --formats and the MCP tool
            formats = [f.strip() for f in formats.split(",") if f.strip()]
        elif not isinstance(formats, list) or not all(isinstance(f, str) for f in formats):
            raise InputError("formats must be a list of strings or a comma-separated string", param="formats")
        else:
            formats = [f.strip() for f in formats if f.strip()]
        if not formats:
            raise InputError(f"no export formats given; omit formats for the default or choose from "
                             f"{', '.join(list(EXPORT_FORMATS) + ['aseprite'])}", param="formats")
        formats = list(dict.fromkeys(formats))
        unknown = [f for f in formats if f not in EXPORT_FORMATS and f != "aseprite"]
        if unknown:
            raise InputError(f"unknown export format(s) {', '.join(unknown)}; choose from "
                             f"{', '.join(list(EXPORT_FORMATS) + ['aseprite'])}",
                             param="formats")
        fps = 8 if body.get("fps") is None else check_int(body["fps"], "fps", 1, MAX_FPS)
        gif_scale = 4 if body.get("gif_scale") is None else check_int(body["gif_scale"], "gif_scale", 1, MAX_SCALE)
        emission_opts = _emission_options(body)  # validated up front, even if no map is exported
        engine_palette = self.engine_palette_path(body.get("palette"))  # validated up front, too
        if engine_palette is None and "indexed" in formats:
            # "the asset's palette" by default, as for the aseprite export: the .hex keeps its color order.
            engine_palette = self.asset_palette(name)
        ppu = _pixels_per_unit(body.get("pixels_per_unit"))
        guid_namespace = body.get("guid_namespace")
        if guid_namespace is not None and not isinstance(guid_namespace, str):
            raise InputError(f"guid_namespace must be a string, got {type(guid_namespace).__name__}")
        light_opts = _light_options(body)  # bevel ("auto" or a number), strength, levels, relief
        scene_kind = body.get("scene_kind")
        if scene_kind is not None and scene_kind != "":
            if scene_kind not in SCENE_KINDS:
                raise InputError(f"scene_kind must be one of {', '.join(SCENE_KINDS)}, got {short(scene_kind)}",
                                 param="scene_kind")
        else:
            scene_kind = None
        gif_transparent = body.get("gif_transparent")
        if gif_transparent is not None and not isinstance(gif_transparent, bool):
            raise InputError(f"gif_transparent must be true or false, got {short(gif_transparent)}",
                             param="gif_transparent")
        out_dir = p.resolve_path(f"exports/{name}")
        frames, anims = assets_api.export_inputs(self, name)
        box_doc, box_orphans = assets_api.split_orphans(assets_api.read_boxes(p, name), frames)
        files: dict[str, str] = {}
        report: dict = {}
        written: list[str] = []
        warnings: list[str] = []
        boxes_applied = False
        engine = [f for f in formats if f in EXPORT_FORMATS]
        extra: dict = {}
        if gif_transparent is not None:
            extra["gif_transparent"] = gif_transparent
        if scene_kind is not None:
            extra["scene_kind"] = scene_kind
        if body.get("extrude") is not None:
            extra["extrude"] = _num(body["extrude"], "extrude", int)  # 0..MAX_EXTRUDE, checked by the exporter
        power_of_two = body.get("power_of_two")
        if power_of_two is not None:
            if not isinstance(power_of_two, bool):
                raise InputError(f"power_of_two must be true or false, got {short(power_of_two)}",
                                 param="power_of_two")
            extra["power_of_two"] = power_of_two
        if box_orphans and "godot_scene" in engine:
            warnings.append(f"Edited boxes of frames that no longer exist ({', '.join(box_orphans[:5])}) were left out.")
        if box_doc and "godot_scene" in engine:
            if assets_api.exporter_takes_box_overrides():
                extra["box_overrides"] = box_doc
                boxes_applied = True
            else:
                warnings.append("Your edited hit and hurt boxes are not in this export yet: this version's "
                                "exporter still computes the boxes itself.")
        if _PARTS_AWARE_EXPORTS & set(engine):
            sidecar = p._read_sidecar(name)
            parts_file = self._f(name, "parts.png")
            if parts_file.is_file():
                extra["parts"] = str(parts_file)
                legend = sidecar.get("parts_legend")
                extra["parts_legend"] = legend if isinstance(legend, dict) else None
            facing = (sidecar.get("frames") or {}).get("facing") or sidecar.get("facing")
            extra["facing"] = facing if facing in ("left", "right") else None
            extra["master"] = _load_rgba(self._f(name, "master.png"))
            extra.update(light_opts)
            extra.update(emission_opts)
        engine_fmts = [f for f in engine if f in _ENGINE_EXPORTS]
        if engine_fmts:
            extra["palette"] = engine_palette
            extra["engine_options"] = {"pixels_per_unit": ppu} if ppu is not None else {}
            if guid_namespace is not None:
                # Same default as the CLI / MCP: no namespace unless the caller passes one.
                extra["engine_options"]["guid_namespace"] = guid_namespace
        if engine:
            # Frame names are passed verbatim (never re-inferred from temp file names).
            rep = export_sprites(dict(frames), str(out_dir), name=name, formats=engine, fps=fps,
                                 gif_scale=gif_scale, animations=anims, **extra)
            report = dict(rep)  # the export_sprites report itself (paths made project-relative below)
            written += [f for f in rep.get("files") or [] if isinstance(f, str)]
            if rep.get("atlas"):
                files["atlas_png"] = rep["atlas"]["image"]
                if rep["atlas"].get("json"):
                    files["atlas_json"] = rep["atlas"]["json"]
            if rep.get("godot"):
                files["godot_tres"] = rep["godot"]["tres"]
            if rep.get("gif"):
                files["gif"] = rep["gif"]["path"]
            scene = rep.get("godot_scene")
            if scene and scene.get("tscn"):
                files["godot_tscn"] = scene["tscn"]
            maps = rep.get("maps")
            if maps:
                ct = maps.get("canvas_texture")
                em = maps.get("emission") if isinstance(maps.get("emission"), dict) else {}
                found = {
                    "normal_atlas": maps.get("normal_atlas"),
                    "canvas_texture": ct.get("tres") if isinstance(ct, dict) else ct,
                    "emission_atlas": maps.get("emission_atlas"),
                    "emission_shader": maps.get("emission_shader") or em.get("shader"),
                    "emission_material": maps.get("emission_material") or em.get("material"),
                }
                for key, val in found.items():
                    if isinstance(val, str) and val and os.path.isfile(val):
                        files[key] = val
            if engine_fmts:
                self._engine_files(rep, engine_fmts, out_dir, files)
        if "aseprite" in formats:
            out_dir.mkdir(parents=True, exist_ok=True)
            ase_path = out_dir / f"{name}.aseprite"
            pal_path = self.asset_palette(name)
            pal = [tuple(c) for c in _palette_colors(pal_path)] if pal_path else None
            ase = write_aseprite(str(ase_path), frames, fps=fps, animations=anims, palette=pal)
            files["aseprite"] = str(ase_path)
            written.append(str(ase_path))
            report["aseprite"] = dict(ase)
            layered = layers_api.export_layered_aseprite(self, name, out_dir, pal)
            if layered is not None:
                lpath, lrep = layered
                files["aseprite_layers"] = str(lpath)
                written.append(str(lpath))
                report["aseprite_layers"] = dict(lrep)
        q = urllib.parse.quote
        urls = {k: f"/api/exports/{q(name)}/{q(Path(v).name)}" for k, v in files.items()}
        out = self._relative(report)
        file_list = self._export_file_list(name, out_dir, [*written, *files.values()])
        out.update({"ok": True, "name": name, "out_dir": p.rel(out_dir), "out_dir_abs": str(out_dir.resolve()),
                    "formats": formats,
                    "frame_count": len(frames), "files": [self._relative(f) for f in dict.fromkeys(written)],
                    "paths": {k: p.rel(Path(v)) for k, v in files.items()}, "urls": urls,
                    "file_list": file_list, "total_bytes": sum(f["bytes"] for f in file_list),
                    "zip_url": f"/api/exports/{q(name)}.zip", "open_url": f"/api/exports/{q(name)}/open",
                    "boxes_applied": boxes_applied, "warnings": warnings})
        return out

    def _export_file_list(self, name: str, out_dir: Path, paths: list[str]) -> list[dict]:
        """``[{name, path, bytes, url, kind}]`` of the files in `paths` that sit inside ``exports/<name>/``."""
        q = urllib.parse.quote
        base = out_dir.resolve()
        seen: set[str] = set()
        out = []
        for raw in paths:
            fp = Path(raw)
            try:
                rp = fp.resolve()
                rel = rp.relative_to(base)
            except (OSError, ValueError):
                continue
            if str(rp) in seen or fp.is_symlink() or not rp.is_file():
                continue
            seen.add(str(rp))
            ext = rp.suffix.lower().lstrip(".")
            servable = rp.parent == base and bool(_EXPORT_FILE_RE.match(rp.name))
            out.append({"name": rel.as_posix(), "path": self.project.rel(rp), "bytes": rp.stat().st_size,
                        "url": f"/api/exports/{q(name)}/{q(rp.name)}" if servable else None,
                        "kind": _EXPORT_KINDS.get(ext, "other")})
        return sorted(out, key=lambda f: f["name"])

    def _export_dir(self, name: str) -> Path:
        _validate_name(name, "asset name")
        d = self.project.resolve_path(f"exports/{name}")
        exports = self.project.root / "exports"
        if exports.is_symlink() or d.is_symlink() or (d.exists() and d.parent != exports.resolve()):
            raise InputError(f"refusing a symlinked export folder: exports/{name}")
        return d

    def _export_disk_files(self, d: Path) -> list[Path]:
        if not d.is_dir():
            return []
        out = []
        for root, dirs, fnames in os.walk(d, followlinks=False):
            dirs[:] = [x for x in dirs if not (Path(root) / x).is_symlink()]
            for fn in fnames:
                fp = Path(root) / fn
                if fp.is_symlink() or not fp.is_file() or (fn.startswith(".") and fn.endswith(".tmp")):
                    continue
                out.append(fp)
        return sorted(out)

    def export_listing(self, name: str) -> dict:
        """``GET /api/exports/{name}``: the files of ``exports/<name>/`` now (the Export result card on reload)."""
        d = self._export_dir(name)
        disk = self._export_disk_files(d)
        file_list = self._export_file_list(name, d, [str(f) for f in disk])
        q = urllib.parse.quote
        mtime = max((f.stat().st_mtime for f in disk), default=None)
        from datetime import datetime, timezone

        return {"name": name, "exists": bool(disk), "out_dir": f"exports/{name}", "out_dir_abs": str(d),
                "file_list": file_list, "total_bytes": sum(f["bytes"] for f in file_list),
                "zip_url": f"/api/exports/{q(name)}.zip", "open_url": f"/api/exports/{q(name)}/open",
                "updated_at": None if mtime is None else
                datetime.fromtimestamp(mtime, timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")}

    def export_zip(self, name: str) -> bytes:
        """``GET /api/exports/{name}.zip``: every exported file under ``<name>/`` in one deflated zip."""
        import zipfile

        d = self._export_dir(name)
        disk = self._export_disk_files(d)
        if not disk:
            raise NotFoundError(f"nothing exported for {name!r} yet: export it first", asset=name)
        total = sum(f.stat().st_size for f in disk)
        if total > MAX_EXPORT_ZIP_BYTES:
            raise HTTPError(413, f"the export folder holds {total // (1024 * 1024)} MB; zip it from the folder "
                                 "instead", type="PayloadTooLargeError", limit=MAX_EXPORT_ZIP_BYTES)
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            for fp in disk:
                info = zipfile.ZipInfo(f"{name}/{fp.relative_to(d).as_posix()}",
                                       date_time=(1980, 1, 1, 0, 0, 0))  # byte-stable for unchanged files
                info.compress_type = zipfile.ZIP_DEFLATED
                info.external_attr = 0o644 << 16
                zf.writestr(info, fp.read_bytes())
        return buf.getvalue()

    def open_export_folder(self, name: str, client_host: str | None) -> dict:
        """``POST /api/exports/{name}/open``: show the export folder in the desktop's file manager.

        Only for a request from this machine (a browser on another computer would open nothing it can
        see); ``opened: false`` with a plain ``reason`` otherwise, or without a desktop session / opener.
        """
        d = self._export_dir(name)
        if not d.is_dir():
            raise NotFoundError(f"nothing exported for {name!r} yet: export it first", asset=name)
        path = str(d)
        if not _is_local_client(client_host):
            return {"opened": False, "path": path,
                    "reason": "Studio runs on another computer; copy the folder path instead."}
        opened, reason = open_folder(path)
        return {"opened": opened, "path": path, "reason": reason}

    def _relative(self, value: Any) -> Any:
        """`value` with every absolute path inside the project root made project-relative (recursively)."""
        if isinstance(value, dict):
            return {k: self._relative(v) for k, v in value.items()}
        if isinstance(value, list):
            return [self._relative(v) for v in value]
        if isinstance(value, str) and os.path.isabs(value):
            try:
                return self.project.rel(Path(value))
            except ValueError:
                return value
        return value

    @staticmethod
    def _engine_files(rep: dict, engine_fmts: list[str], out_dir: Path, files: dict[str, str]) -> dict:
        """Add each engine's files to `files` (the response's ``urls`` keys) as ``<format>_<role>`` keys.

        Roles are the engine report's file keys (``pixi_spritesheet_json``, ``phaser_atlas_json``,
        ``phaser_anims_json``, ``love2d_module_lua``, ``css_stylesheet``, ``css_demo_html``, ``indexed_png``,
        ``indexed_hex``, ``unity_meta``); the shared atlas stays under ``atlas_png`` / ``atlas_json``.
        """
        stability = format_stability()
        base = out_dir.resolve()
        engines: dict = {}
        for fmt in engine_fmts:
            er = rep.get(fmt) if isinstance(rep.get(fmt), dict) else {}
            written = [f for f in er.get("files") or [] if isinstance(f, str)]
            roles = {v: k for k, v in er.items() if k != "files" and isinstance(v, str) and v in written}
            keys = []
            for i, path in enumerate(written):
                fp = Path(path)
                if fp.resolve().parent != base or not fp.is_file():
                    continue
                key = f"{fmt}_{roles.get(path) or f'file{i}'}"
                files[key] = str(fp)
                keys.append(key)
            summary = {k: v for k, v in er.items()
                       if k not in roles.values() and k != "files"
                       and isinstance(v, (str, int, float, bool, list, dict, type(None)))
                       and not (isinstance(v, str) and os.path.isabs(v))}
            engines[fmt] = {**summary, "stability": stability[fmt], "files": keys}
        return engines

    def export_file(self, name: str, filename: str) -> tuple[bytes, str, bool]:
        """``(data, content_type, as_attachment)`` for ``exports/<name>/<filename>``."""
        _validate_name(name, "asset name")
        if not isinstance(filename, str) or not _EXPORT_FILE_RE.match(filename) or ".." in filename:
            raise InputError(f"invalid export filename {filename!r}")
        path = self.project.resolve_path(f"exports/{name}/{filename}")
        base = self.project.resolve_path(f"exports/{name}")
        if path.parent != base or not path.is_file():
            raise NotFoundError(f"export not found: {name}/{filename}")
        ext = filename.rsplit(".", 1)[1]
        return path.read_bytes(), _EXPORT_TYPES[ext], ext in _EXPORT_ATTACHMENT_EXTS

    # -- jobs ------------------------------------------------------------------------
    def start_gen(self, body: dict) -> dict:
        name = _validate_name(body.get("asset"), "asset name")
        art_type = (body.get("art_type") or None) if "art_type" in body else (self.project._read_sidecar(name).get("art_type") or None)
        if art_type is not None and art_type not in gen.ART_TYPES:
            removed = getattr(gen, "REMOVED_ART_TYPES", {}).get(art_type)
            raise InputError(removed or f"unknown art_type {art_type!r}; expected one of "
                             f"{', '.join(gen.ART_TYPE_ORDER)}", param="art_type")
        outline = body.get("outline_black")
        colors = body.get("colors")
        return self.jobs.start_gen_job(
            self.project, name, body.get("prompt"), preset=body.get("preset") or None,
            n=check_int(_num(body.get("n") or 3, "n"), "n", 1, MAX_CANDIDATES), seed=None if body.get("seed") is None else _num(body["seed"], "seed"),
            outline_black=None if outline is None else _bool(outline, True),  # None: outline only where none (BC7)
            use_draft=_bool(body.get("use_draft"), True),
            ref_asset=_validate_name(body["ref_asset"], "asset name") if body.get("ref_asset") else None,
            art_type=art_type, colors=None if colors in (None, "") else _num(colors, "colors"),
            metric=body.get("metric") or None, dither=body.get("dither") or None,
            tile_x=None if body.get("tile_x") is None else _bool(body.get("tile_x"), False),
            tile_y=None if body.get("tile_y") is None else _bool(body.get("tile_y"), False),
            bg=body.get("bg") or None,
            prompt_mode=body.get("prompt_mode") or "auto",
            min_pose_match=None if body.get("min_pose_match") in (None, "") else _num(body["min_pose_match"],
                                                                                    "min_pose_match", float),
            passes=_passes_arg(body.get("passes")),
        )

    def feature_routes(self, client_host: str | None) -> dict[str, bool]:
        """``/api/info`` ``routes``: the round-2 features this server (and, for Open folder, this client) has."""
        try:
            from .. import keyframes

            animate = callable(getattr(keyframes, "keyframe_drafts", None))
        except ImportError:  # pragma: no cover
            animate = False
        return {"asset_rename": True, "asset_duplicate": True, "asset_delete": True, "asset_restore": True,
                "asset_import": True, "project_starter": True,
                "resize": True, "frames": True, "boxes": True, "boxes_export": assets_api.exporter_takes_box_overrides(),
                "export_list": True, "export_zip": True,
                "export_open": _is_local_client(client_host) and folder_opener()[0] is not None,
                "jobs_animate": animate, "gen_passes": "passes" in inspect.signature(gen.generate_asset).parameters}

    def start_animate(self, body: dict) -> dict:
        """``POST /api/jobs/animate``: ST-15 "Animate with AI" (see :meth:`JobManager.start_animate_job`)."""
        name = _validate_name(body.get("asset"), "asset name")
        anim = body.get("animation")
        if not isinstance(anim, str) or not anim:
            raise InputError("body needs 'animation' (walk, idle, attack, ...)", param="animation")
        fps = body.get("fps")
        return self.jobs.start_animate_job(
            self.project, name, anim, prompt=body.get("prompt") or None, preset=body.get("preset") or None,
            n=check_int(_num(body.get("n") or 1, "n"), "n", 1, MAX_CANDIDATES),
            seed=None if body.get("seed") is None else _num(body["seed"], "seed"),
            fps=None if fps in (None, "") else _num(fps, "fps", float), passes=_passes_arg(body.get("passes")))

    def _mask_from_body(self, name: str, body: dict) -> np.ndarray:
        with Image.open(self._f(name, "master.png")) as m:
            w, h = m.size
        if body.get("mask_png_b64"):
            with Image.open(io.BytesIO(_b64d(body["mask_png_b64"], "mask_png_b64"))) as im:
                im.load()
                return region_mask_array(im, (w, h))
        if body.get("mask_rect") is not None:
            r = body["mask_rect"]
            if not isinstance(r, (list, tuple)) or len(r) != 4:
                raise InputError("mask_rect must be [x0, y0, x1, y1] (exclusive end)")
            x0, y0, x1, y1 = (_num(v, "mask_rect") for v in r)
            mask = np.zeros((h, w), dtype=bool)
            mask[max(0, y0):max(0, y1), max(0, x0):max(0, x1)] = True
            return mask
        key = "mask_b64" if body.get("mask_b64") else None
        if key is None:
            raise InputError("inpaint needs a mask: mask_b64 (raw RGBA or L bytes), mask_png_b64 or mask_rect")
        bw, bh = _num(body.get("width") or w, "width"), _num(body.get("height") or h, "height")
        if (bw, bh) != (w, h):
            raise InputError(f"mask is {bw}x{bh}, master is {w}x{h}")
        raw = _b64d(body[key], key)
        if len(raw) == w * h * 4:
            arr = np.frombuffer(raw, dtype=np.uint8).reshape(h, w, 4)
            return arr[..., 3] >= 128
        if len(raw) == w * h:
            return np.frombuffer(raw, dtype=np.uint8).reshape(h, w) >= 128
        raise InputError(f"{key} has {len(raw)} bytes, expected {w * h * 4} (RGBA) or {w * h} (L)")

    def start_inpaint(self, body: dict) -> dict:
        name = _validate_name(body.get("asset"), "asset name")
        mask = self._mask_from_body(name, body)
        return self.jobs.start_inpaint_job(
            self.project, name, body.get("prompt"), mask, preset=body.get("preset") or "kleinedit",
            n=check_int(_num(body.get("n") or 3, "n"), "n", 1, MAX_CANDIDATES), seed=None if body.get("seed") is None else _num(body["seed"], "seed"),
            respect_pins=_bool(body.get("respect_pins"), True), outline_black=_bool(body.get("outline_black"), True),
        )

    def job(self, job_id: str) -> dict:
        job = self.jobs.get_job(job_id)
        if job is None:
            raise NotFoundError(f"unknown job {job_id!r}")
        return job

    def retry(self, job_id: str, body: dict) -> dict:
        """A new job with the parameters of `job_id` (``seed`` omitted: same; null: random; int: that seed)."""
        self.job(job_id)
        kwargs: dict = {}
        if "seed" in body:
            kwargs["seed"] = None if body["seed"] is None else _num(body["seed"], "seed")
        if "passes" in body:
            kwargs["passes"] = _passes_arg(body["passes"])
        return self.jobs.retry_job(job_id, **kwargs)

    def accept(self, job_id: str, body: dict) -> dict:
        job = self.job(job_id)
        if job.get("kind") == "animate":
            return assets_api.accept_animation(self, job, body)
        idx = body.get("index")
        rp = body.get("respect_pins")
        on_layers = layers_api.on_layers_arg(body)
        actor = _validate_actor(body.get("actor") or "human")
        kwargs: dict = {"index": idx, "expected_sha256": body.get("expected_sha256"), "actor": actor,
                        "respect_pins": None if rp is None else _bool(rp, True)}
        p = self.project
        dropped = 0
        if "on_layers" in inspect.signature(self.jobs.accept_candidate).parameters:
            res = self.jobs.accept_candidate(job_id, on_layers=on_layers, **kwargs)
        elif on_layers == "flatten" and p.get_layers(job["asset"]):
            # The job manager writes the flat master itself: under one project lock, drop the
            # stack first (the flattened master is unchanged, so the sha guard still holds).
            with p._locked():
                layers = p.get_layers(job["asset"]) or []
                if layers:
                    p.flatten_asset_layers(job["asset"], expected_sha256=body.get("expected_sha256"), actor=actor)
                    dropped = len(layers)
                res = self.jobs.accept_candidate(job_id, **kwargs)
        else:
            res = self.jobs.accept_candidate(job_id, **kwargs)
        if dropped:
            res["layers_dropped"] = dropped
        res["lint"] = self.lint_master(job["asset"])
        res.update(self.summary(job["asset"]))
        return res


# ---------------------------------------------------------------------------
# ASGI security middleware
# ---------------------------------------------------------------------------

class SecurityMiddleware:
    """Host-header (DNS rebinding) + per-session token enforcement for http and websocket scopes."""

    def __init__(self, app, token: str | None, allowed_hosts: frozenset[str]) -> None:
        self.app = app
        self.token = token
        self.allowed_hosts = allowed_hosts

    @staticmethod
    def _header(scope, name: bytes) -> str | None:
        for k, v in scope.get("headers") or []:
            if k.lower() == name:
                return v.decode("latin-1")
        return None

    def _token_ok(self, scope) -> bool:
        if self.token is None:
            return True
        cands = [self._header(scope, TOKEN_HEADER.encode())]
        qs = urllib.parse.parse_qs((scope.get("query_string") or b"").decode("latin-1"))
        cands.extend(qs.get("token", []))
        cookie = self._header(scope, b"cookie")
        if cookie:
            jar = http.cookies.SimpleCookie()
            with contextlib.suppress(http.cookies.CookieError):
                jar.load(cookie)
                if TOKEN_COOKIE in jar:
                    cands.append(jar[TOKEN_COOKIE].value)
        return any(c is not None and secrets.compare_digest(c.encode(), self.token.encode()) for c in cands)

    async def _reject(self, scope, receive, send, status: int, message: str) -> None:
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 4403 if status == 403 else 4401, "reason": message})
            return
        await JSONResponse(_error_body(status, message), status_code=status)(scope, receive, send)

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        host = self._header(scope, b"host")
        if host is None or _host_name(host) not in self.allowed_hosts:
            return await self._reject(scope, receive, send, 403, "forbidden host (mode8 studio only answers on localhost)")
        origin = self._header(scope, b"origin")
        if origin and origin != "null":
            ohost = urllib.parse.urlsplit(origin).hostname or ""
            if ohost.lower() not in self.allowed_hosts:
                return await self._reject(scope, receive, send, 403, "forbidden origin")
        path = scope.get("path", "")
        if (path.startswith("/api/") or path == "/api" or path == "/ws") and not self._token_ok(scope):
            return await self._reject(scope, receive, send, 401, "missing or invalid session token")
        return await self.app(scope, receive, send)


# ---------------------------------------------------------------------------
# App factory
# ---------------------------------------------------------------------------

def _status_for(exc: Exception) -> int:
    """HTTP status of a request failure: InputError 400; missing file / asset / job 404; stale hash,
    layered refusal, existing asset or unreadable project version 409; anything else 500."""
    if isinstance(exc, HTTPError):
        return exc.status
    if isinstance(exc, (ConflictError, LayeredAssetError, AssetExistsError, FileExistsError, ProjectVersionError)):
        return 409
    if isinstance(exc, (NotFoundError, FileNotFoundError)):
        return 404
    if isinstance(exc, InputError):
        return 400
    return 500


def _error_response(exc: Exception) -> "JSONResponse":
    """``{"ok": false, "error": {"type", "msg", ...extras}}`` -- the CLI / MCP envelope, with the HTTP status."""
    exc = as_input_error(exc)
    payload = exc.payload if isinstance(exc, HTTPError) else error_payload(exc)
    return JSONResponse(payload, status_code=_status_for(exc))


def _ok(result: Any) -> Any:
    """Every JSON object a route answers carries ``"ok": true`` (first) unless it already states ``ok``."""
    if isinstance(result, dict) and "ok" not in result:
        return {"ok": True, **result}
    return result


_MUTATING = ("POST", "PUT", "PATCH", "DELETE")


async def _read_body(request: "Request", limit: int) -> bytes:
    """The raw request body, refused with 413 once it exceeds `limit` bytes (checked while streaming)."""
    too_big = HTTPError(413, f"request body exceeds {limit} bytes", limit=limit)
    declared = request.headers.get("content-length")
    if declared is not None:
        try:
            if int(declared) > limit:
                raise too_big
        except ValueError:
            raise HTTPError(400, "invalid Content-Length header") from None
    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > limit:
            raise too_big
        chunks.append(chunk)
    return b"".join(chunks)


def _parse_body(request: "Request", raw: bytes) -> dict:
    """Decode a JSON object body; anything else is a 400 (415 for a non-JSON Content-Type)."""
    if not raw.strip():
        return {}
    ctype = (request.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
    if ctype and ctype != "application/json" and not ctype.endswith("+json"):
        raise HTTPError(415, f"request body must be application/json, got Content-Type {short(ctype, 80)}")
    try:
        body = json.loads(raw)
    except (ValueError, RecursionError) as exc:  # bad JSON / UTF-8 (UnicodeDecodeError), huge ints, deep nesting
        raise InputError(f"invalid JSON body: {short(str(exc), 200)}") from None
    if not isinstance(body, dict):
        raise InputError("JSON body must be an object")
    return body


def _endpoint(fn: Callable[..., Any], default_status: int = 200, *, fields: tuple[str, ...] | None = None,
              max_body: int | None = None):
    """Wrap a sync ``fn(studio, request, body)`` into an async endpoint run in the threadpool.

    For POST / PUT / PATCH / DELETE the body (at most `max_body` bytes) must be a JSON object whose keys
    are all in `fields`; ``fields=None`` means "checked by `fn` itself" (per-kind pixel bodies).
    """
    allowed = None if fields is None else frozenset(fields)
    limit = MAX_BODY_BYTES if max_body is None else max_body

    @functools.wraps(fn)
    async def endpoint(request: "Request"):
        studio: Studio = request.app.state.studio
        studio.bind_loop()
        body: dict = {}
        try:
            if request.method in _MUTATING:
                body = _parse_body(request, await _read_body(request, limit))
                if allowed is not None:
                    check_fields(body, allowed)
            result = await run_in_threadpool(fn, studio, request, body)
        except Exception as exc:  # noqa: BLE001 - mapped onto HTTP status codes
            return _error_response(exc)
        if isinstance(result, Response):
            return result
        status = default_status
        if isinstance(result, tuple):
            status, result = result
        return JSONResponse(_ok(result), status_code=status)

    endpoint.body_fields = allowed  # introspected by tests/test_contract_v1.py
    endpoint.max_body = limit
    return endpoint


def _png(data: bytes) -> "Response":
    return Response(data, media_type="image/png", headers={"Cache-Control": "no-store"})


def create_app(
    project_root: str | Path,
    token: str | None = None,
    require_token: bool = True,
    enable_watcher: bool = True,
    comfy_url: str | None = None,
    allowed_hosts: list[str] | tuple[str, ...] | None = None,
    poll_interval: float = 1.0,
) -> "Starlette":
    """Build the studio ASGI app for an existing Mode 8 project directory."""
    _require_studio()
    project = Mode8Project(project_root)
    cfg = project.load_config()
    if require_token and token is None:
        token = secrets.token_urlsafe(24)
    if not require_token:
        token = None
    comfy = (comfy_url or os.environ.get("COMFY_URL") or cfg.get("comfy_url") or "http://127.0.0.1:8188").rstrip("/")
    studio = Studio(project, comfy, poll_interval=poll_interval)
    hosts = frozenset(LOCAL_HOSTS | {h.strip("[]").lower() for h in (allowed_hosts or ())})

    # -- plain routes ---------------------------------------------------------------
    async def index(request: Request):
        index_html = STATIC_DIR / "index.html"
        if index_html.is_file():
            resp: Response = HTMLResponse(index_html.read_text(encoding="utf-8"))
        else:
            resp = HTMLResponse(_PLACEHOLDER_HTML)
        resp.headers["Cache-Control"] = "no-store"
        qtok = request.query_params.get("token")
        if token is not None and qtok and secrets.compare_digest(qtok.encode(), token.encode()):
            resp.set_cookie(TOKEN_COOKIE, token, httponly=True, samesite="strict", path="/")
        return resp

    async def source(request: Request):
        if "text/html" in request.headers.get("accept", ""):
            return RedirectResponse(SOURCE_URL, status_code=307)
        return JSONResponse({"ok": True, "license": LICENSE, "mode8_version": __version__, "source_url": SOURCE_URL})

    # -- api (sync bodies) ------------------------------------------------------------
    def info(s: Studio, req, body):
        return {"mode8_version": __version__, "config": s.project.load_config(), "project_root": str(s.project.root),
                "comfy_url": s.comfy_url, "source_url": SOURCE_URL, "license": LICENSE,
                "archetypes": list(ARCHETYPES), "rigs": list(RIGS), "tile_kinds": list(TILE_KINDS),
                "export_formats": list(EXPORT_FORMATS) + ["aseprite"], "metrics": list(METRICS),
                "dithers": list(DITHERS), "art_types": gen.art_type_catalog(), "token_required": token is not None,
                "engine_formats": [{"id": f, "stability": st} for f, st in format_stability().items()],
                "ui_kinds": list(ui.UI_KINDS), "ui_styles": list(ui.UI_STYLES),
                "ui_states": {k: list(v) for k, v in ui.KIND_STATES.items()},
                "ui_default_sizes": {k: list(v) for k, v in ui.DEFAULT_SIZES.items()},
                # round 2: which optional routes / features this server has (the UI hides what is false)
                "routes": s.feature_routes(req.client.host if req.client else None)}

    def doctor(s: Studio, req, body):
        return run_doctor(s.comfy_url, req.query_params.get("preset") or "all")

    def palettes(s: Studio, req, body):
        return {"palettes": s.list_palettes()}

    def palette_save(s: Studio, req, body):
        return s.save_palette(req.path_params["name"], body)

    def palette_import(s: Studio, req, body):
        return 201, s.import_palette(body)

    def palette_delete(s: Studio, req, body):
        force = body.get("force", False)
        if not isinstance(force, bool):
            raise InputError(f"force must be true or false, got {short(force)}")
        return s.delete_palette(req.path_params["name"], force=force)

    def assets_list(s: Studio, req, body):
        return {"assets": s.project.list_assets()}

    def assets_create(s: Studio, req, body):
        return 201, s.create_asset(body)

    def assets_import(s: Studio, req, body):
        return 201, s.import_asset_upload(body)

    def project_starter(s: Studio, req, body):
        return s.apply_starter(body)

    def _name(req) -> str:
        return _validate_name(req.path_params["name"], "asset name")

    def asset_get(s: Studio, req, body):
        return s.asset_details(_name(req))

    def asset_image(s: Studio, req, body):
        return _png(s.image_bytes(_name(req), req.path_params["kind"]))

    def pixels_get(s: Studio, req, body):
        return s.get_pixels(_name(req), req.path_params["kind"])

    def pixels_put(s: Studio, req, body):
        return s.put_pixels(_name(req), req.path_params["kind"], body)

    def op(method: str):
        def run(s: Studio, req, body):
            return getattr(s, method)(_name(req), body)
        run.__name__ = f"asset_{method}"
        return run

    def lint_get(s: Studio, req, body):
        q = req.query_params
        opts = {k: q.get(k) for k in ("quality", "check_interior_black") if q.get(k) is not None}
        return s.lint(_name(req), opts)  # read-only: GET never applies a fix

    def undo(s: Studio, req, body):
        return s.undo_redo(_name(req), "undo", body)

    def redo(s: Studio, req, body):
        return s.undo_redo(_name(req), "redo", body)

    def history(s: Studio, req, body):
        # The MCP mode8_project_history shape: {asset, count, entries, can_undo, can_redo}.
        raw = req.query_params.get("limit")
        limit = 20 if raw is None else _num(raw, "limit")
        name = _name(req)
        s._paths(name)
        return {**s.project.history_report(name, limit=limit), **s._undo_flags(name)}

    def export_list(s: Studio, req, body):
        return s.export_listing(req.path_params["name"])

    def export_zip(s: Studio, req, body):
        name = _validate_name(req.path_params["name"], "asset name")
        data = s.export_zip(name)
        return Response(data, media_type="application/zip", headers={
            "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
            # _validate_name limits the name to [A-Za-z0-9_.-], so it is safe to quote as-is
            "Content-Disposition": f'attachment; filename="{name}_export.zip"'})

    def export_open(s: Studio, req, body):
        return s.open_export_folder(req.path_params["name"], req.client.host if req.client else None)

    def export_get(s: Studio, req, body):
        filename = req.path_params["filename"]
        data, ctype, attachment = s.export_file(req.path_params["name"], filename)
        headers = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
        if attachment:  # the regex limits filename to [A-Za-z0-9_.-], so it is safe to quote as-is
            headers["Content-Disposition"] = f'attachment; filename="{filename}"'
            headers["Content-Security-Policy"] = "default-src 'none'; sandbox"
        return Response(data, media_type=ctype, headers=headers)

    def jobs_list(s: Studio, req, body):
        return {"jobs": s.jobs.list_jobs()}

    def jobs_gen(s: Studio, req, body):
        return 202, s.start_gen(body)

    def jobs_inpaint(s: Studio, req, body):
        return 202, s.start_inpaint(body)

    def jobs_animate(s: Studio, req, body):
        return 202, s.start_animate(body)

    def job_get(s: Studio, req, body):
        return s.job(req.path_params["job_id"])

    def job_candidate(s: Studio, req, body):
        s.job(req.path_params["job_id"])
        path = s.jobs.candidate_path(req.path_params["job_id"], int(req.path_params["index"]))
        if path is None:
            raise NotFoundError("candidate not found")
        return _png(path.read_bytes())

    def job_accept(s: Studio, req, body):
        return s.accept(req.path_params["job_id"], body)

    def job_cancel(s: Studio, req, body):
        s.job(req.path_params["job_id"])
        return s.jobs.cancel_job(req.path_params["job_id"])

    def job_retry(s: Studio, req, body):
        return 202, s.retry(req.path_params["job_id"], body)

    # -- websocket ----------------------------------------------------------------------
    async def ws_endpoint(websocket: WebSocket):
        studio.bind_loop()
        await websocket.accept()
        studio.clients.add(websocket)
        try:
            await websocket.send_json({"type": "hello", "mode8_version": __version__, "project_root": str(project.root),
                                       "jobs": studio.jobs.list_jobs()})
            while True:
                msg = await websocket.receive_text()
                try:
                    data = json.loads(msg)
                except json.JSONDecodeError:
                    continue
                if isinstance(data, dict) and data.get("type") == "ping":
                    await websocket.send_json({"type": "pong", "t": data.get("t")})
        except WebSocketDisconnect:
            pass
        finally:
            studio.clients.discard(websocket)

    # -- watcher --------------------------------------------------------------------------
    async def watch_files(stop: asyncio.Event) -> None:
        import watchfiles

        dirs = [project.root / "assets", project.root / "palettes"]
        for dd in dirs:
            dd.mkdir(parents=True, exist_ok=True)
        async for changes in watchfiles.awatch(*dirs, stop_event=stop, debounce=300, step=50,
                                               recursive=True, ignore_permission_denied=True):
            paths = set()
            for _change, raw in changes:
                pth = Path(raw)
                if pth.name.startswith(".") and pth.name.endswith(".tmp"):
                    continue  # atomic-write temp files
                try:
                    paths.add(pth.resolve().relative_to(project.root).as_posix())
                except ValueError:
                    continue
            if paths:
                await studio.broadcast({"type": "file_changed", "paths": sorted(paths)})

    @contextlib.asynccontextmanager
    async def lifespan(app):
        studio.bind_loop()
        stop = asyncio.Event()
        task = asyncio.create_task(watch_files(stop)) if enable_watcher else None
        try:
            yield
        finally:
            stop.set()
            if task is not None:
                with contextlib.suppress(Exception, asyncio.CancelledError):
                    await asyncio.wait_for(task, timeout=3)
            studio.jobs.shutdown(wait=False)

    A = "/api/assets/{name}"
    E = _endpoint
    routes = [
        Route("/", index, methods=["GET"]),
        Route("/source", source, methods=["GET"]),
        Route("/api/info", E(info), methods=["GET"]),
        Route("/api/doctor", E(doctor), methods=["GET"]),
        Route("/api/project/starter", E(project_starter, fields=STARTER_FIELDS), methods=["POST"]),
        Route("/api/palettes", E(palettes), methods=["GET"]),
        Route("/api/palettes/import", E(palette_import, fields=("name", "text", "title")), methods=["POST"]),
        Route("/api/palettes/{name}", E(palette_save, fields=("colors", "title")), methods=["PUT"]),
        Route("/api/palettes/{name}", E(palette_delete, fields=("force",)), methods=["DELETE"]),
        Route("/api/assets", E(assets_list), methods=["GET"]),
        Route("/api/assets", E(assets_create, fields=CREATE_ASSET_FIELDS), methods=["POST"]),
        Route("/api/assets/import", E(assets_import, fields=IMPORT_ASSET_FIELDS, max_body=MAX_IMAGE_BODY_BYTES),
              methods=["POST"]),
        Route(A, E(asset_get), methods=["GET"]),
        Route(A + "/image/{kind}", E(asset_image), methods=["GET"]),
        Route(A + "/pixels/{kind}", E(pixels_get), methods=["GET"]),
        Route(A + "/pixels/{kind}", E(pixels_put, max_body=MAX_IMAGE_BODY_BYTES), methods=["PUT"]),
        Route(A + "/lint", E(lint_get), methods=["GET"]),
        Route(A + "/lint", E(op("lint"), fields=LINT_FIELDS), methods=["POST"]),
        Route(A + "/lint-fix", E(op("lint_fix"), fields=tuple(f for f in LINT_FIELDS if f != "fix")),
              methods=["POST"]),
        Route(A + "/draft", E(op("make_draft"), fields=("archetype", "palette", "size", "actor", "expected_sha256")),
              methods=["POST"]),
        Route(A + "/parts", E(op("make_parts"), fields=("mode", "facing", "rig", "actor")), methods=["POST"]),
        Route(A + "/rig", E(op("rig"), fields=("rig", "facing", "use_parts", "actor")), methods=["POST"]),
        Route(A + "/outline", E(op("outline"), fields=("expected_sha256", "actor", "on_layers")), methods=["POST"]),
        Route(A + "/palette-swap", E(op("palette_swap"), fields=("palette", "metric", "dither", "expected_sha256",
                                                                 "actor")), methods=["POST"]),
        Route(A + "/undo", E(undo, fields=("actor", "keep_asset")), methods=["POST"]),
        Route(A + "/redo", E(redo, fields=("actor",)), methods=["POST"]),
        Route(A + "/history", E(history), methods=["GET"]),
        Route(A + "/export", E(op("export"), fields=EXPORT_FIELDS), methods=["POST"]),
        *layers_api.routes(E, _name, A, image_body=MAX_IMAGE_BODY_BYTES),
        *assets_api.routes(E, _name, A),
        Route("/api/exports/{name}.zip", E(export_zip), methods=["GET"]),
        Route("/api/exports/{name}", E(export_list), methods=["GET"]),
        Route("/api/exports/{name}/open", E(export_open, fields=()), methods=["POST"]),
        Route("/api/exports/{name}/{filename}", E(export_get), methods=["GET"]),
        Route("/api/jobs", E(jobs_list), methods=["GET"]),
        Route("/api/jobs/gen", E(jobs_gen, fields=GEN_JOB_FIELDS), methods=["POST"]),
        Route("/api/jobs/inpaint", E(jobs_inpaint, fields=INPAINT_JOB_FIELDS, max_body=MAX_IMAGE_BODY_BYTES),
              methods=["POST"]),
        Route("/api/jobs/animate", E(jobs_animate, fields=ANIMATE_JOB_FIELDS), methods=["POST"]),
        Route("/api/jobs/{job_id}", E(job_get), methods=["GET"]),
        Route("/api/jobs/{job_id}/candidate/{index:int}", E(job_candidate), methods=["GET"]),
        Route("/api/jobs/{job_id}/accept", E(job_accept, fields=ACCEPT_FIELDS), methods=["POST"]),
        Route("/api/jobs/{job_id}/cancel", E(job_cancel, fields=()), methods=["POST"]),
        Route("/api/jobs/{job_id}/retry", E(job_retry, fields=RETRY_FIELDS), methods=["POST"]),
        WebSocketRoute("/ws", ws_endpoint),
        Mount("/static", StaticFiles(directory=STATIC_DIR, check_dir=False), name="static"),
    ]

    async def http_error(request, exc):
        """Every Starlette HTTPException (unknown route 404, wrong method 405, ...) in the JSON envelope."""
        status = int(getattr(exc, "status_code", 500))
        detail = getattr(exc, "detail", None)
        msg = "not found" if status == 404 else (detail if isinstance(detail, str) and detail else
                                                 http.HTTPStatus(status).phrase.lower())
        headers = dict(getattr(exc, "headers", None) or {})
        return JSONResponse(_error_body(status, msg, _HTTP_ERROR_TYPES.get(status, "HTTPError")), status_code=status,
                            headers=headers)

    async def unhandled(request, exc):
        """Any exception that escaped an endpoint: 500 with ``{type: <class>, msg}`` (never a traceback)."""
        return JSONResponse(error_payload(exc), status_code=500)

    from starlette.exceptions import HTTPException as StarletteHTTPException

    app = Starlette(
        routes=routes,
        lifespan=lifespan,
        exception_handlers={StarletteHTTPException: http_error, Exception: unhandled},
        middleware=[Middleware(SecurityMiddleware, token=token, allowed_hosts=hosts)],
    )
    app.state.studio = studio
    app.state.token = token
    app.state.project = project
    return app


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------

def _url_host(host: str) -> str:
    if host in ("0.0.0.0", "::", ""):
        return "127.0.0.1"
    return f"[{host}]" if ":" in host and not host.startswith("[") else host


WILDCARD_HOSTS = ("0.0.0.0", "::")


def _is_ip(value: str) -> bool:
    try:
        ipaddress.ip_address(value)
        return True
    except ValueError:
        return False


def _lan_addresses() -> list[str]:
    """Non-loopback local interface IPs plus this machine's hostname(s), best effort.

    Used when the studio binds a wildcard address so LAN / mobile clients that
    reach it by IP or hostname pass the Host-header check.
    """
    found: list[str] = []

    def add(value: str | None) -> None:
        if not value:
            return
        v = value.split("%", 1)[0].strip("[]").lower().rstrip(".")
        if not v or v in found or v in LOCAL_HOSTS:
            return
        if _is_ip(v):
            ip = ipaddress.ip_address(v)
            if ip.is_loopback or ip.is_unspecified:
                return
        found.append(v)

    # Primary outbound IPv4 interface (connect() on UDP sends no packets).
    with contextlib.suppress(OSError):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("10.254.254.254", 1))
            add(sock.getsockname()[0])
    hostname = ""
    with contextlib.suppress(OSError):
        hostname = socket.gethostname()
    if hostname:
        with contextlib.suppress(OSError, UnicodeError):
            for info in socket.getaddrinfo(hostname, None):
                add(str(info[4][0]))
        add(hostname)
        with contextlib.suppress(OSError, UnicodeError):
            add(socket.getfqdn(hostname))
    return found


def studio_allowed_hosts(host: str, allow_hosts: list[str] | None = None) -> tuple[list[str], str | None]:
    """Extra Host-header names for a bind address, and the preferred LAN host for a URL (or None)."""
    extra = [h.strip().strip("[]").lower() for h in (allow_hosts or []) if h and h.strip()]
    lan_host = None
    if host in WILDCARD_HOSTS:
        lan = _lan_addresses()
        extra.extend(lan)
        lan_host = next((a for a in lan if _is_ip(a) and ":" not in a), None) or (lan[0] if lan else None)
    elif _host_name(host) not in LOCAL_HOSTS:
        extra.append(_host_name(host))
    return list(dict.fromkeys(extra)), lan_host


def _bind_socket(host: str, port: int) -> socket.socket:
    """Create, bind and listen on the studio's TCP socket (so a busy port fails *before* anything is printed)."""
    infos = socket.getaddrinfo(host or None, port, type=socket.SOCK_STREAM, flags=socket.AI_PASSIVE)
    last: OSError | None = None
    for family, socktype, proto, _canon, addr in infos:
        sock = socket.socket(family, socktype, proto)
        try:
            if os.name != "nt":
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            if family == socket.AF_INET6 and hasattr(socket, "IPPROTO_IPV6"):
                with contextlib.suppress(OSError):
                    sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0 if host in ("::", "") else 1)
            sock.bind(addr)
            sock.listen(128)
            sock.set_inheritable(True)
            return sock
        except OSError as exc:
            last = exc
            sock.close()
    raise last or OSError(f"cannot bind {host}:{port}")


def _serve(app, sock: socket.socket) -> None:
    """Run uvicorn on the already-bound `sock` until interrupted (patched out by tests)."""
    import uvicorn

    uvicorn.Server(uvicorn.Config(app, log_level="warning")).run(sockets=[sock])


def run_studio(
    project_root: str | Path = ".",
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    open_browser: bool = True,
    comfy_url: str | None = None,
    allow_hosts: list[str] | None = None,
    ready: Callable[[dict], None] | None = None,
) -> int:
    """Serve the studio for ``project_root`` (auto-initialized if needed) until interrupted.

    The listening socket is bound *before* the ready document is printed: a busy port or an unusable
    host fails with the usual ``{"ok": false, "error"}`` envelope (exit 3) and nothing else on stdout;
    a port outside 1..65535 is an :class:`~mode8.errors.InputError` (exit 2). The ready document is one
    JSON line ``{"ok": true, "url", "lan_url", "allowed_hosts", "host", "port", "token", "project_root",
    "project_initialized", "comfy_url", "mode8_version", "license", "source_url"}``, or, with `ready`, that
    document is handed to ``ready(doc)`` instead (the CLI prints a human summary on a terminal).
    """
    _require_studio()
    port = as_int(port, "port", 1, 65535)
    if not isinstance(host, str):
        raise InputError(f"host must be a string, got {short(host)}")
    try:
        import uvicorn
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError(f"{INSTALL_HINT} ({exc})") from exc
    sock = _bind_socket(host, port)  # first: a busy port must not leave a half-started studio behind
    try:
        root = Path(project_root)
        initialized = False
        if not (root / CONFIG_FILE).is_file():
            init_project(root)
            initialized = True
        if comfy_url:
            os.environ["COMFY_URL"] = comfy_url.rstrip("/")
        extra_hosts, lan_host = studio_allowed_hosts(host, allow_hosts)
        token = secrets.token_urlsafe(24)
        app = create_app(root, token=token, require_token=True, enable_watcher=True, comfy_url=comfy_url,
                         allowed_hosts=extra_hosts)
        if _host_name(host) not in LOCAL_HOSTS:
            print(f"warning: mode8 studio bound to non-loopback host {host!r}; anyone who can reach it and "
                  "holds the token can edit this project", file=sys.stderr)
        url = f"http://{_url_host(host)}:{port}/?token={token}"
        lan_url = f"http://{_url_host(lan_host)}:{port}/?token={token}" if lan_host else None
        doc = {
            "ok": True,
            "url": url,
            "lan_url": lan_url,
            "allowed_hosts": sorted(LOCAL_HOSTS | set(extra_hosts)),
            "host": host,
            "port": port,
            "token": token,
            "project_root": str(Path(root).resolve()),
            "project_initialized": initialized,
            "comfy_url": app.state.studio.comfy_url,
            "mode8_version": __version__,
            "license": LICENSE,
            "source_url": SOURCE_URL,
        }
        if ready is not None:
            ready(doc)
            sys.stdout.flush()
        else:
            print(json.dumps(doc), flush=True)
        if open_browser:
            threading.Timer(0.8, lambda: webbrowser.open(url)).start()
        try:
            _serve(app, sock)
        except KeyboardInterrupt:  # pragma: no cover
            pass
    finally:
        sock.close()
    return 0
