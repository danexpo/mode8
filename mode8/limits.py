"""mode8.limits: Every documented size / count cap of the v1 contract, in one place.

Each cap bounds a user-supplied value before Mode 8 allocates memory for it, so an absurd request
(``--size 99999x99999``, ``--gif-scale 100000``, ``--padding 100000``, ...) is refused with an
:class:`~mode8.errors.InputError` that names the parameter (``error.param``) -- CLI exit 2, MCP
``error.type == "InputError"``, Studio HTTP 400 -- instead of crashing with ``MemoryError``.

The same constants feed the CLI help, the MCP tool input schemas, the Studio route checks and the
``limits`` section of ``mode8 schema`` (:func:`limits_section`). Under the v1 contract a limit may be
raised in a minor release; lowering one is a breaking change.

Import this module freely: it depends only on :mod:`mode8.errors`.
"""
from __future__ import annotations

import numbers
from typing import Any

from .errors import InputError, as_int, short

# Largest side of any canvas Mode 8 is asked to create: drafts, tiles, `pixelize --size` targets,
# `gen --size`, new project assets (`init --default-size`, Studio / MCP asset creation, `draft` in
# Studio) and UI-kit pieces.
MAX_CANVAS_SIDE = 1024
# Largest side of an image whose pixels are sent to Mode 8 Studio (PUT pixels, layer images, masks).
MAX_IMAGE_SIDE = 4096
# Largest side of a standalone FX canvas or an FX source sprite (`mode8 fx`).
MAX_FX_SIDE = 512
# Most frames per FX kind (`mode8 fx --frame-count`).
MAX_FX_FRAMES = 64
# Most frames per export (`mode8 export` inputs) and per import (`mode8 import` sheet / Aseprite / PNGs).
MAX_FRAMES = 256
# Most cells of an imported sprite sheet grid (`mode8 import --cell-size / --cols / --rows`).
MAX_IMPORT_CELLS = 4096
# Largest side of a packed atlas (export) and of an imported sprite sheet.
MAX_ATLAS_SIDE = 8192
# Largest transparent padding between atlas frames (`mode8 export --padding`), in pixels.
MAX_PADDING = 64
# Most edge pixels repeated around each atlas frame (`mode8 export --extrude`), in pixels.
MAX_EXTRUDE = 16
# Largest integer upscale factor: `mode8 export --gif-scale` and `mode8 font --scale`.
MAX_SCALE = 16
# Largest side of an upscaled GIF preview frame (largest frame side x gif_scale).
MAX_GIF_SIDE = 4096
# Largest animation frame rate (`export --fps`, `import --fps`, `aseprite export --fps`).
MAX_FPS = 60
# Most candidates one generation renders (`gen --n`, `inpaint --n`, cast members' `n`, Studio jobs).
MAX_CANDIDATES = 16
# Largest ComfyUI render resolution (`gen --res`).
MAX_RENDER_RES = 4096
# Most layers in one asset's layer stack.
MAX_LAYERS = 32
# Mode 8 Studio request-body caps (bytes): every route, and the image routes (raw RGBA pixels / masks /
# layer images as base64 in JSON; a MAX_IMAGE_SIDE x MAX_IMAGE_SIDE RGBA image is ~89.5 MB as base64).
MAX_BODY_BYTES = 2 * 1024 * 1024
MAX_IMAGE_BODY_BYTES = 96 * 1024 * 1024
# Largest palette text accepted by Studio `POST /api/palettes/import`.
MAX_PALETTE_IMPORT_BYTES = 256 * 1024


def check_int(value: Any, param: str, minimum: int = 1, maximum: int | None = None) -> int:
    """`value` as an int within ``minimum..maximum`` (an int or an integral float; bools and strings are
    refused); otherwise an :class:`InputError` naming `param` (``error.param``)."""
    return as_int(value, param, minimum, maximum)


def check_size(size: Any, param: str = "size", max_side: int = MAX_CANVAS_SIDE) -> tuple[int, int] | None:
    """`size` (a ``(width, height)`` pair of integers, or None) with each side within ``1..max_side``;
    otherwise an :class:`InputError` naming `param`. None stays None."""
    if size is None:
        return None
    try:
        w, h = size
    except (TypeError, ValueError):
        raise InputError(f"{param} must be a (width, height) pair of integers, got {short(size)}",
                         param=param) from None
    sides = []
    for v in (w, h):
        if isinstance(v, float) and v.is_integer():
            v = int(v)
        if isinstance(v, bool) or not isinstance(v, numbers.Integral):
            raise InputError(f"{param} must be a (width, height) pair of integers, got {short(size)}", param=param)
        sides.append(int(v))
    w, h = sides
    if not (1 <= w <= max_side and 1 <= h <= max_side):
        raise InputError(f"{param} sides must be within 1..{max_side}, got {w}x{h}", param=param)
    return w, h


# name -> (value, what it bounds); the `limits` section of `mode8 schema`.
LIMITS: dict[str, tuple[int, str]] = {
    "max_canvas_side": (MAX_CANVAS_SIDE, "Largest side of a canvas Mode 8 creates: draft / tile / gen / pixelize "
                        "--size, init --default-size, new project assets, UI-kit pieces."),
    "max_image_side": (MAX_IMAGE_SIDE, "Largest side of an image sent to Studio (pixels, layer images, masks)."),
    "max_fx_side": (MAX_FX_SIDE, "Largest side of an FX canvas or FX source sprite."),
    "max_fx_frames": (MAX_FX_FRAMES, "Most frames per FX kind (fx --frame-count)."),
    "max_frames": (MAX_FRAMES, "Most frames per export and per import."),
    "max_import_cells": (MAX_IMPORT_CELLS, "Most cells of an imported sprite sheet grid."),
    "max_atlas_side": (MAX_ATLAS_SIDE, "Largest side of a packed export atlas or an imported sprite sheet."),
    "max_padding": (MAX_PADDING, "Largest atlas frame padding in pixels (export --padding)."),
    "max_extrude": (MAX_EXTRUDE, "Most edge pixels repeated around each atlas frame (export --extrude)."),
    "max_scale": (MAX_SCALE, "Largest integer upscale (export --gif-scale, font --scale)."),
    "max_gif_side": (MAX_GIF_SIDE, "Largest side of an upscaled GIF preview frame (frame side x gif_scale)."),
    "max_fps": (MAX_FPS, "Largest frame rate (export / import / aseprite export --fps)."),
    "max_candidates": (MAX_CANDIDATES, "Most candidates per generation (gen / inpaint --n, cast n, Studio jobs)."),
    "max_render_res": (MAX_RENDER_RES, "Largest ComfyUI render resolution (gen --res)."),
    "max_layers": (MAX_LAYERS, "Most layers in one asset's layer stack."),
    "max_body_bytes": (MAX_BODY_BYTES, "Studio request-body cap (413 PayloadTooLargeError above it)."),
    "max_image_body_bytes": (MAX_IMAGE_BODY_BYTES, "Studio request-body cap of the image routes."),
    "max_palette_import_bytes": (MAX_PALETTE_IMPORT_BYTES, "Largest palette text for Studio palette import."),
}


def limits_section() -> dict:
    """The ``limits`` section of ``mode8 schema``: every cap with its value and meaning."""
    return {
        "error": "A value over a limit is an InputError naming the parameter (error.param): CLI exit 2, "
        "MCP error.type \"InputError\", Studio HTTP 400.",
        "policy": "A limit may be raised in a minor release; lowering one is a breaking change.",
        "values": {name: {"value": value, "applies_to": what} for name, (value, what) in LIMITS.items()},
    }


__all__ = [
    "LIMITS",
    "MAX_ATLAS_SIDE",
    "MAX_BODY_BYTES",
    "MAX_CANDIDATES",
    "MAX_CANVAS_SIDE",
    "MAX_EXTRUDE",
    "MAX_FPS",
    "MAX_FRAMES",
    "MAX_FX_FRAMES",
    "MAX_FX_SIDE",
    "MAX_GIF_SIDE",
    "MAX_IMAGE_BODY_BYTES",
    "MAX_IMAGE_SIDE",
    "MAX_IMPORT_CELLS",
    "MAX_LAYERS",
    "MAX_PADDING",
    "MAX_PALETTE_IMPORT_BYTES",
    "MAX_RENDER_RES",
    "MAX_SCALE",
    "check_int",
    "check_size",
    "limits_section",
]
