"""mode8.mcp_server: stdio MCP server (`mode8 mcp`) exposing the Mode 8 pipeline to coding agents.

Every tool wraps the in-process Mode 8 Python APIs directly (no CLI subprocesses) and returns a
structured JSON `TextContent` block, plus a base64 PNG `ImageContent` preview whenever a sprite,
sheet, or atlas is produced, so vision-capable agents can inspect the pixels inline.

The `mcp` SDK is an optional dependency: importing this module (or `mode8`) never requires it.
Install it with `pip install "mode8[mcp]"`.
"""
from __future__ import annotations

import base64
import inspect
import io
import json
import os
from typing import Any, Callable

from PIL import Image

from .errors import InputError, NotFoundError, require_dir, require_file, require_path, short, suggest
from .limits import MAX_CANDIDATES, MAX_CANVAS_SIDE, MAX_EXTRUDE, MAX_FPS, MAX_RENDER_RES, MAX_SCALE, check_size
from . import __version__

def _find_sdk() -> tuple[bool, Exception | None]:
    """Whether the optional `mcp` SDK is installed, found without importing it (importing it costs ~0.4 s,
    which every `mode8` command used to pay; now only `mode8 mcp` and the MCP tests do)."""
    import importlib.util

    try:
        return importlib.util.find_spec("mcp") is not None, None
    except Exception as exc:  # noqa: BLE001 - a broken or blocked install means "SDK unavailable"
        return False, exc


HAS_MCP, _MCP_IMPORT_ERROR = _find_sdk()


class _LazyMcpTypes:
    """`mcp.types`, imported on first attribute access (call :func:`_require_mcp` first)."""

    _module: Any = None

    def __getattr__(self, name: str) -> Any:
        if _LazyMcpTypes._module is None:
            import mcp.types as module

            _LazyMcpTypes._module = module
        return getattr(_LazyMcpTypes._module, name)


mcp_types: Any = _LazyMcpTypes()


def _server_class() -> Any:
    from mcp.server import Server

    return Server

SERVER_NAME = "mode8"
INSTALL_HINT = ('The Mode 8 MCP server requires the MCP Python SDK. Install it with: pip install "mode8[mcp]" '
                '(from a source checkout: pip install -e ".[mcp]")')
PREVIEW_TARGET_PX = 256
PREVIEW_MAX_ZOOM = 16
# Largest UI-kit piece side `mode8_ui` / `mode8 ui --size` accept (mode8.limits.MAX_CANVAS_SIDE).
UI_MAX_SIDE = MAX_CANVAS_SIDE

SERVER_INSTRUCTIONS = (
    "Mode 8 is an offline, draft-guided pixel-art and zero-boiling sprite animation pipeline. "
    "Typical flow: mode8_draft (1x pose draft) -> mode8_gen (local ComfyUI render, auto-linted) -> "
    "mode8_lint (contract checks, fix=True to auto-repair) -> mode8_anim (pixel-locked frames) -> "
    "mode8_export (atlas/Godot/GIF, plus godot_scene/normal/emission) -> mode8_verify. mode8_import brings an "
    "existing sprite sheet, PNG frame folder, or Aseprite file into a project; mode8_maps builds 2D lighting "
    "maps. Use mode8_tile for deterministic tiles/props, mode8_autotile for blob terrain sets with a Godot "
    "TileSet and Tiled .tsx (also two-terrain shores and paths: grass_water, grass_dirt, dirt_water), "
    "mode8_icons for a matching set of inventory icons, mode8_inpaint to regenerate only a masked region of a "
    "sprite (pinned pixels kept), "
    "and mode8_pixelize to snap existing images onto a grid and palette. mode8_check_animation reports "
    "foot-plant drift and bbox jitter with exact re-plant offsets; mode8_recolor and mode8_fx build palette "
    "swaps and effect strips; mode8_ui builds a 9-slice UI kit with Godot themes and mode8_font a BMFont bitmap "
    "font. mode8_export also targets pixi, phaser, love2d, css, indexed and unity (experimental). To co-edit "
    "a Mode 8 project (the same files Mode 8 Studio edits), use the mode8_project_* tools "
    "(mode8_project_init scaffolds a starter project from a template, or refresh_godot re-exports one; "
    "mode8_export with project_root + asset exports a project asset): read with mode8_project_get_asset, "
    "then write with mode8_project_save_master "
    "passing expected_sha256=master_sha256 so concurrent human edits raise a ConflictError instead of being "
    "overwritten; every write is journaled and reversible via mode8_project_undo / mode8_project_redo. "
    "Layered assets (layers/layers.json) are edited per layer: inspect with mode8_project_layers, paint one "
    "layer with mode8_project_save_layer and init/reorder/hide/merge/flatten with mode8_project_edit_layers; "
    "mode8_project_save_master refuses layered assets unless on_layers='flatten'. "
    "Read mode8://palettes and mode8://archetypes for valid names. Paths are local filesystem paths."
)


def _require_mcp() -> None:
    """Import the MCP SDK now (it is optional and lazy); a RuntimeError with the install hint without it."""
    global HAS_MCP, _MCP_IMPORT_ERROR
    if HAS_MCP:
        try:
            import mcp.types  # noqa: F401
            from mcp.server import Server  # noqa: F401
            return
        except Exception as exc:  # noqa: BLE001 - any failure means "SDK unavailable"
            HAS_MCP, _MCP_IMPORT_ERROR = False, exc
    detail = f" (import error: {_MCP_IMPORT_ERROR})" if _MCP_IMPORT_ERROR else " (the mcp package is not installed)"
    raise RuntimeError(f"{INSTALL_HINT}{detail}")


# --------------------------------------------------------------------------------------------
# Argument helpers
# --------------------------------------------------------------------------------------------

def _size(value, what: str = "size") -> tuple[int, int] | None:
    """Accept 'WxH', [W, H], or None; both sides must be positive integers (InputError otherwise)."""
    if value is None or value == "":
        return None
    if isinstance(value, str):
        parts = value.lower().replace(" ", "").split("x")
        if len(parts) != 2 or not all(p.isdigit() for p in parts):
            raise InputError(f"{what} must be 'WxH' or [W, H] with positive integers, got {short(value)}")
        w, h = int(parts[0]), int(parts[1])
    elif isinstance(value, (list, tuple)) and len(value) == 2 and all(
            isinstance(v, int) and not isinstance(v, bool) or isinstance(v, float) and v.is_integer() for v in value):
        w, h = int(value[0]), int(value[1])
    else:
        raise InputError(f"{what} must be 'WxH' or [W, H] with positive integers, got {short(value)}")
    if w < 1 or h < 1:
        raise InputError(f"{what} sides must be positive, got {w}x{h}")
    return (w, h)


def _csv(value) -> list[str] | None:
    """Accept 'a,b,c', ['a', 'b'], or None."""
    if value is None:
        return None
    if isinstance(value, str):
        items = [p.strip() for p in value.split(",") if p.strip()]
    else:
        items = [str(p).strip() for p in value if str(p).strip()]
    return items or None


def _formats(value, what: str, allowed) -> list[str] | None:
    """`formats` as a list; None (omitted) -> None (the tool's default). An explicitly empty selection
    ('' / []) is an error, not "all" (like `mode8_ui` kinds)."""
    items = _csv(value)
    if value is not None and not items:
        raise InputError(f"no {what} formats given; omit formats for the default or choose from {', '.join(allowed)}",
                         param="formats")
    return items


def _accepts_kwarg(fn: Callable, name: str) -> bool:
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False
    return name in params or any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())


def _optional_kwargs(fn: Callable, values: dict, defaults: dict) -> dict:
    """Keyword arguments of newer API options `fn` understands.

    An option `fn` does not accept is dropped while it has its default value and is an error otherwise,
    so a non-default request is never silently ignored by an older backend.
    """
    out = {}
    for key, value in values.items():
        if _accepts_kwarg(fn, key):
            out[key] = value
        elif value != defaults.get(key):
            raise InputError(f"{getattr(fn, '__name__', fn)} does not support {key}={value!r}")
    return out


def _palette(value: str | None, param: str = "palette") -> str | None:
    """`value` resolved to a palette file (None / "" -> None); an invalid one is an InputError naming `param`,
    with ``suggestions`` (close bundled names) and a ``hint`` pointing at the palettes resource."""
    from .project import resolve_project_palette

    if not value:
        return None
    try:
        return resolve_project_palette(value, None, param=param)
    except InputError as exc:
        exc.extra["param"] = param
        exc.extra.setdefault("hint", "valid names: read the mode8://palettes resource")
        raise


def _jsonable(obj):
    """Make API reports JSON-safe (numpy scalars/arrays, tuples, paths)."""
    if isinstance(obj, dict):
        return {str(k): _jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set)):
        return [_jsonable(v) for v in obj]
    if isinstance(obj, (str, int, float, bool)) or obj is None:
        return obj
    if hasattr(obj, "tolist"):
        return obj.tolist()
    if hasattr(obj, "item"):
        return obj.item()
    if isinstance(obj, os.PathLike):
        return os.fspath(obj)
    return str(obj)


# --------------------------------------------------------------------------------------------
# Content helpers
# --------------------------------------------------------------------------------------------

def _preview_zoom(w: int, h: int, target: int = PREVIEW_TARGET_PX, max_zoom: int = PREVIEW_MAX_ZOOM) -> int:
    return max(1, min(max_zoom, target // max(1, w, h)))


def encode_png_preview(path_or_im, zoom: int | None = None) -> tuple[str, list[int]]:
    """Return (base64 PNG, [w, h]) of an image, nearest-neighbor upscaled if tiny.

    `zoom=None` picks an integer factor so the longest side reaches ~PREVIEW_TARGET_PX.
    """
    if isinstance(path_or_im, Image.Image):
        im = path_or_im.copy()
    else:
        with Image.open(path_or_im) as src:
            src.seek(0)
            im = src.convert("RGBA")
    if im.mode not in ("RGBA", "RGB"):
        im = im.convert("RGBA")
    factor = zoom if zoom and zoom > 0 else _preview_zoom(im.width, im.height)
    if factor > 1:
        im = im.resize((im.width * factor, im.height * factor), Image.NEAREST)
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii"), [im.width, im.height]


def _image_content(path_or_im, zoom: int | None = None):
    """Encode a PNG preview as MCP `ImageContent(type="image", data=<b64>, mimeType="image/png")`."""
    _require_mcp()
    data, _ = encode_png_preview(path_or_im, zoom)
    return mcp_types.ImageContent(type="image", data=data, mimeType="image/png")


def _text_content(payload: dict):
    _require_mcp()
    return mcp_types.TextContent(type="text", text=json.dumps(_jsonable(payload), indent=2))


# --------------------------------------------------------------------------------------------
# Tool implementations: each returns (json_report, [(image_path_or_PIL, zoom), ...])
# --------------------------------------------------------------------------------------------

Preview = tuple[Any, int | None]
ToolResult = tuple[dict, list[Preview]]


def _hex_rgb(value, param: str) -> tuple[int, int, int] | None:
    if value is None or value == "":
        return None
    v = str(value).strip().lstrip("#")
    if len(v) != 6 or any(c not in "0123456789abcdefABCDEF" for c in v):
        raise InputError(f"{param} must be a '#rrggbb' color, got {short(value)}", param=param)
    return (int(v[0:2], 16), int(v[2:4], 16), int(v[4:6], 16))


def tool_draft(out: str, archetype: str | None = None, palette: str | None = None, size=None,
               source: str | None = None, colors: int | None = None, key_color: str | None = None,
               pose: str | None = None) -> ToolResult:
    from .cli import draft_pose
    from .drafts import draft_from_image

    if source:
        if archetype:
            raise InputError("pass either archetype or source, not both", param="archetype")
        if pose:
            raise InputError("pose applies to an archetype, not to source", param="pose")
        if _size(size) is None:
            raise InputError("source needs size (the draft canvas, e.g. '64x72')", param="size")
        res = draft_from_image(source, out, _size(size), palette_path=_palette(palette),
                               colors=None if colors is None else int(colors),
                               key_color=_hex_rgb(key_color, "key_color"))
        return res, [(out, 4)]
    if not archetype:
        raise InputError("mode8_draft needs an archetype (or source)", param="archetype")
    if colors is not None or key_color:
        raise InputError("colors and key_color only apply with source", param="colors" if colors is not None
                         else "key_color")
    res = draft_pose(archetype, out, _palette(palette), _size(size), pose or None)
    return res, [(out, 4)]


def draft_required_error(preset: str | None, art_type: str | None, draft: str | None,
                         cli: bool = False) -> InputError | None:
    """The InputError for a draft-guided preset (kleinedit) without a draft, raised before ComfyUI is
    contacted (``param="draft"``); None when the request is fine. `preset` None = the art type's preset."""
    from .gen import ART_TYPES

    if preset is None:
        profile = ART_TYPES.get(art_type) if art_type else None
        preset = profile["preset"] if profile else "kleinedit"
    if preset != "kleinedit" or draft:
        return None
    if cli:
        return InputError("--preset kleinedit repaints a pose draft: pass --draft PNG, or draw from the prompt "
                          "alone with --preset style (or an --art-type such as icon or scene)", param="draft",
                          hint="make one: mode8 draft knight_right --out drafts/hero.png")
    return InputError("preset kleinedit repaints a pose draft: pass draft (a mode8_draft PNG), or preset='style' "
                      "/ an art_type such as icon or scene to draw from the prompt alone", param="draft")


def tool_gen(
    prompt: str,
    out: str,
    palette: str | None = None,
    preset: str | None = None,
    draft: str | None = None,
    ref: str | None = None,
    size=None,
    n: int = 3,
    seed: int | None = None,
    outline_black: bool | None = None,
    sheet: str | None = None,
    keep_candidates: str | None = None,
    art_type: str | None = None,
    colors: int | None = None,
    metric: str | None = None,
    dither: str | None = None,
    tile_x: bool | None = None,
    tile_y: bool | None = None,
    bg: str | None = None,
    key_color: str | None = "auto",
    comfy_url: str | None = None,
    res: int | None = None,
    prompt_mode: str = "auto",
    min_pose_match: float | None = None,
    backend_wait: float | None = None,
    passes: int | None = None,
) -> ToolResult:
    from .gen import BACKEND_WAIT_S, generate_asset

    err = draft_required_error(preset or None, art_type or None, draft)
    if err is not None:
        raise err
    # No palette and no colors: an auto palette of the art type's color count (BC4).
    extra: dict = {}
    if _accepts_kwarg(generate_asset, "key_color"):
        extra["key_color"] = key_color or "auto"
    elif key_color not in (None, "", "auto"):
        raise InputError("key_color is not supported by this Mode 8 build's generate_asset")
    if comfy_url:
        if not _accepts_kwarg(generate_asset, "comfy_url"):
            raise InputError("comfy_url is not supported by this Mode 8 build's generate_asset", param="comfy_url")
        extra["comfy_url"] = comfy_url
    report = generate_asset(
        prompt=prompt,
        out_path=out,
        palette_path=_palette(palette),
        preset=preset or None,
        draft_path=draft,
        ref_path=ref,
        size=_size(size),
        bg=bg or None,
        n=int(n),
        seed=seed,
        outline_black=None if outline_black is None else bool(outline_black),
        sheet_path=sheet,
        keep_candidates=keep_candidates,
        art_type=art_type or None,
        colors=None if colors is None else int(colors),
        metric=metric or None,
        dither=dither or None,
        tile_x=None if tile_x is None else bool(tile_x),
        tile_y=None if tile_y is None else bool(tile_y),
        **_optional_kwargs(generate_asset, {
            "res": None if res is None else int(res),
            "prompt_mode": prompt_mode or "auto",
            "min_pose_match": None if min_pose_match is None else float(min_pose_match),
            "backend_wait_s": BACKEND_WAIT_S if backend_wait is None else float(backend_wait),
            "passes": None if passes is None else int(passes),
        }, {"res": None, "prompt_mode": "auto", "min_pose_match": None, "backend_wait_s": BACKEND_WAIT_S,
            "passes": None}),
        **extra,
    )
    if sheet and os.path.isfile(sheet):
        return report, [(sheet, 1)]
    return report, [(out, None)]


def tool_icons(
    items,
    out_dir: str,
    palette: str | None = None,
    colors: int | None = None,
    size=None,
    n: int = 2,
    seed: int | None = None,
    sheet: str | None = None,
    keep_candidates: bool = False,
    comfy_url: str | None = None,
) -> ToolResult:
    from .gen import generate_icon_set
    from .project import resolve_comfy_url

    item_list = [items] if isinstance(items, str) else list(items or [])
    res = generate_icon_set(item_list, out_dir, palette_path=_palette(palette), size=_size(size), n=int(n),
                            seed=seed, sheet_path=sheet or None, keep_candidates=bool(keep_candidates),
                            comfy_url=resolve_comfy_url(comfy_url or None),
                            colors=None if colors is None else int(colors))
    if sheet and os.path.isfile(sheet):
        return res, [(sheet, 1)]
    outs = [ic["out"] for ic in res.get("icons") or [] if os.path.isfile(ic.get("out") or "")]
    return res, [(_strip(outs), None)] if outs else []


def tool_anim(
    master: str,
    out_dir: str,
    rig: str | None = None,
    rig_file: str | None = None,
    prefix: str | None = None,
    facing: str | None = None,
    frames=None,
    sheet: str | None = None,
    sheet_cols: int = 12,
    archetype: str | None = None,
) -> ToolResult:
    if not rig and not rig_file:
        raise InputError("specify either rig=<name> or rig_file=<path.json>")
    res = animate_with_sheet(
        master,
        rig,
        out_dir,
        prefix=prefix,
        facing=facing,
        sheet_path=sheet,
        rig_file=rig_file,
        frames_filter=_csv(frames),
        sheet_cols=sheet_cols,
        archetype=archetype or None,
    )
    if sheet and os.path.isfile(sheet):
        return res, [(sheet, 1)]
    # No sheet requested: build an in-memory strip (master + frames) for the preview.
    return res, [(_strip([master] + list(res.get("frames", []))), None)]


def _sheet_cols(value) -> int:
    if isinstance(value, bool) or int(value) != value or int(value) < 1:
        raise InputError(f"sheet_cols must be an integer >= 1, got {value!r}")
    return int(value)


def default_anim_prefix(master_path) -> str:
    """The frame file prefix `mode8 anim` uses without ``--prefix``: the master's file name, except for a
    project asset's ``assets/<name>/master.png``, whose frames are named after the asset (``hero_idle.png``),
    so ``mode8 export ... --name <name>`` gets plain animation names."""
    path = os.path.abspath(os.fspath(master_path))
    stem = os.path.splitext(os.path.basename(path))[0]
    folder = os.path.dirname(path)
    if stem == "master" and os.path.basename(os.path.dirname(folder)) == "assets" and os.path.basename(folder):
        return os.path.basename(folder)
    return stem


def animate_with_sheet(
    master_path: str,
    rig: str | None,
    out_dir: str,
    prefix: str | None = None,
    facing: str | None = None,
    sheet_path: str | None = None,
    rig_file: str | None = None,
    frames_filter: list[str] | None = None,
    sheet_cols: int = 12,
    archetype: str | None = None,
) -> dict:
    """:func:`mode8.anim.animate_sprite` whose contact sheet wraps at `sheet_cols` columns.

    The frames are rendered by ``animate_sprite``; the sheet is then drawn with
    :func:`mode8.anim.save_anim_sheet` (master first, one banner section per animation), exactly as
    ``animate_sprite`` would draw it, but with ``max_cols=sheet_cols``.
    """
    from .anim import animate_sprite, save_anim_sheet

    sheet_cols = _sheet_cols(sheet_cols)
    prefix = prefix or default_anim_prefix(master_path)
    res = animate_sprite(master_path, rig, out_dir, prefix=prefix, facing=facing, sheet_path=None,
                         rig_file=rig_file, frames_filter=frames_filter,
                         **({"archetype": archetype} if archetype else {}))
    if sheet_path:
        stem = prefix
        frames: dict[str, Image.Image] = {}
        for fp in res.get("frames") or []:
            fstem = os.path.splitext(os.path.basename(fp))[0]
            frames[fstem[len(stem) + 1:] if fstem.startswith(stem + "_") else fstem] = _load_rgba(fp)
        save_anim_sheet(_load_rgba(master_path), frames, stem, sheet_path, animations=res.get("animations"),
                        max_cols=sheet_cols)
        res["sheet"] = sheet_path
    return res


def _strip(paths: list, pad: int = 1) -> Image.Image:
    """Horizontal, bottom-aligned preview strip of PNG paths and/or PIL images."""
    ims = []
    for p in paths:
        if isinstance(p, Image.Image):
            ims.append(p.convert("RGBA"))
            continue
        with Image.open(p) as im:
            im.seek(0)
            ims.append(im.convert("RGBA"))
    if not ims:
        raise InputError("nothing to preview")
    cw = max(i.width for i in ims)
    ch = max(i.height for i in ims)
    strip = Image.new("RGBA", (pad + len(ims) * (cw + pad), ch + 2 * pad), (16, 18, 28, 255))
    for idx, im in enumerate(ims):
        strip.alpha_composite(im, (pad + idx * (cw + pad), pad + (ch - im.height)))
    return strip


def tool_tile(kind: str, out: str, palette: str | None = None, size=None, source: str | None = None,
              variant: int = 0, variants: int = 1, outline_black: bool = False, shadow: bool = False) -> ToolResult:
    from .tile import VARIANT_KINDS, generate_tile

    if (variant or variants != 1) and kind not in VARIANT_KINDS:
        raise InputError(f"variant/variants apply to terrain and side-view kinds, not {kind!r}",
                         param="variant" if variant else "variants")
    res = generate_tile(kind, out, _palette(palette), _size(size), source, variant=int(variant),
                        variants=int(variants), outline="black" if outline_black else "dark", shadow=bool(shadow))
    files = res.get("files") or [out]
    preview = files[0] if len(files) == 1 else _strip(files)
    return res, [(preview, None)]


_PATH_SUFFIXES = (".png", ".gif", ".webp", ".bmp", ".jpg", ".jpeg", ".tga")


def autotile_source_error(source: str, cli: bool = False) -> Exception | None:
    """Why `source` (an ``autotile`` base: a tile PNG path or a tile kind) cannot be used, else None.

    A path-like value that does not exist is a :class:`NotFoundError` (``param="source"``); any other
    unknown value is an InputError with the close tile kinds as ``suggestions``."""
    from .autotile import TRANSITIONS
    from .tile import TILE_KINDS

    if not isinstance(source, str) or not source:
        return InputError(f"source must be a tile kind, a transition or a tile PNG path, got {source!r}",
                          param="source")
    if source in TILE_KINDS or source in TRANSITIONS or os.path.isfile(source):
        return None
    if os.sep in source or "/" in source or source.lower().endswith(_PATH_SUFFIXES):
        try:
            require_file(source, "source")
        except InputError as exc:
            return exc
        return None
    hint = "all kinds: mode8 list tiles (or pass a tile PNG)" if cli else \
        "valid kinds: the tile_kinds of the mode8://archetypes resource (or pass a tile PNG path)"
    return InputError(f"unknown tile kind {source!r} (transitions: {', '.join(TRANSITIONS)})", param="source",
                      suggestions=suggest(source, [*TILE_KINDS, *TRANSITIONS]), hint=hint)


def tool_autotile(
    source: str,
    out_dir: str,
    name: str = "terrain",
    palette: str | None = None,
    layout: str = "blob16",
    formats="godot,tiled",
    godot_res_prefix: str | None = None,
    border_px: int = 2,
    style: str = "auto",
    view: str | None = None,
    outline_color: str = "dark",
    size=None,
    variant: int = 0,
    interior_variants: int | None = None,
    physics: bool = True,
    occluders: bool = False,
) -> ToolResult:
    from .autotile import AUTOTILE_FORMATS, export_autotile

    err = autotile_source_error(source)
    if err is not None:
        raise err
    res = export_autotile(
        source, out_dir, name=name, palette_path=_palette(palette), layout=layout,
        formats=_formats(formats, "autotile", AUTOTILE_FORMATS), godot_res_prefix=godot_res_prefix or None,
        border_px=int(border_px), style=style or "auto", view=view or None, outline_color=outline_color or "dark",
        physics=bool(physics), occluders=bool(occluders), size=_size(size), variant=int(variant),
        interior_variants=None if interior_variants is None else int(interior_variants),
    )
    sheet = (res.get("sheet") or {}).get("image")
    return res, [(sheet, None)] if sheet and os.path.isfile(sheet) else []


def tool_inpaint(
    master: str,
    mask: str,
    prompt: str,
    palette: str,
    out: str,
    pins: str | None = None,
    preset: str = "kleinedit",
    n: int = 3,
    seed: int | None = None,
    outline_black: bool = True,
    key_tol: int = 55,
    sheet: str | None = None,
    keep_candidates: str | None = None,
    workflow: str | None = None,
    comfy_url: str | None = None,
    passes: int | None = None,
) -> ToolResult:
    from .inpaint import inpaint_region
    from .project import resolve_comfy_url

    if not isinstance(prompt, str) or not prompt.strip():
        raise InputError("prompt must describe the regenerated region, e.g. 'golden helmet'", param="prompt")
    pal = _palette(palette)
    if pal is None:
        raise InputError("palette is required: the master's palette (a bundled name or a palette file)",
                         param="palette", hint="valid names: read the mode8://palettes resource")
    url = resolve_comfy_url(comfy_url or None)
    report = inpaint_region(master, mask, prompt, pal, out_path=out, pin_mask=pins or None, preset=preset,
                            n=int(n), seed=seed, outline_black=bool(outline_black), key_tol=int(key_tol),
                            sheet_path=sheet or None, keep_candidates=keep_candidates or None,
                            workflow_path=workflow or None, comfy_url=url,
                            passes=None if passes is None else int(passes))
    if sheet and os.path.isfile(sheet):
        return report, [(sheet, 1)]
    return report, [(out, None)]


def _bevel(value) -> float | str:
    """``"auto"`` or a positive radius in pixels."""
    if value is None or (isinstance(value, str) and value.strip().lower() == "auto"):
        return "auto"
    if isinstance(value, bool):
        raise InputError(f"bevel must be 'auto' or a number > 0, got {value!r}", param="bevel")
    try:
        v = float(value)
    except (TypeError, ValueError):
        raise InputError(f"bevel must be 'auto' or a number > 0, got {short(value)}", param="bevel") from None
    if v <= 0:
        raise InputError(f"bevel must be 'auto' or a number > 0, got {value!r}", param="bevel")
    return v


def _ui_font(value):
    """`font` of mode8_ui: 'builtin' (default), 'none' / null (no font) or a BMFont .fnt path."""
    if value is None or (isinstance(value, str) and value.strip().lower() == "none"):
        return None
    if value is True or value == "builtin" or value == "":
        return "builtin"
    if value is False:
        return None
    from .errors import require_file

    require_file(str(value), "font")
    return str(value)


def _materials(value) -> dict | None:
    """`materials` of mode8_ui: {slot: material} or the CLI's 'body=stone,accent=gold'."""
    if value is None or value == "" or value == {}:
        return None
    if isinstance(value, dict):
        return {str(k): str(v) for k, v in value.items()}
    out: dict[str, str] = {}
    for item in _csv(value) or []:
        slot, sep, material = item.partition("=")
        if not sep or not slot.strip() or not material.strip():
            raise InputError(f"materials entries must be slot=material, got {item!r}", param="materials")
        out[slot.strip()] = material.strip()
    return out or None


_EMISSIVE_DEFAULTS = {"emissive_min_chroma": 0.13, "emissive_min_lightness": 0.58, "emissive_exclude": None}


def _emissive(value):
    """'auto' / a single color stay a string; '#a,#b' or a list of several becomes a list."""
    items = _csv(value)
    if not items:
        return "auto"
    return items[0] if len(items) == 1 else items


def tool_export(
    inputs=None,
    out_dir: str | None = None,
    name: str | None = None,
    formats=None,
    fps: int = 8,
    gif_scale: int = 4,
    parts: str | None = None,
    bevel: float | str = "auto",
    levels: int = 8,
    emissive="auto",
    master: str | None = None,
    facing: str | None = None,
    strength: float = 2.0,
    emissive_min_chroma: float = 0.13,
    emissive_min_lightness: float = 0.58,
    emissive_exclude=None,
    palette: str | None = None,
    pixels_per_unit: int | None = None,
    guid_namespace: str | None = None,
    animations: dict | None = None,
    godot_res_prefix: str | None = None,
    gif_transparent: bool = False,
    scene_kind: str = "auto",
    actor_script: bool = True,
    relief: float = 2.0,
    extrude: int = 0,
    power_of_two: bool = False,
    box_overrides=None,
    project_root: str | None = None,
    asset: str | None = None,
) -> ToolResult:
    from .engines.unity import validate_pixels_per_unit
    from .export import EXPORT_FORMATS, export_project_asset, export_sprites

    if facing not in (None, "left", "right"):
        raise InputError(f"facing must be 'left' or 'right', got {facing!r}", param="facing")
    fmt_list = _formats(formats, "export", EXPORT_FORMATS)
    unknown = [f for f in fmt_list or [] if f not in EXPORT_FORMATS]
    if unknown:
        raise InputError(f"unknown export format(s) {', '.join(unknown)}; choose from {', '.join(EXPORT_FORMATS)}",
                         param="formats")
    engine_options: dict = {}
    if pixels_per_unit is not None:
        # Same rule as Studio: an integral JSON number (32 or 32.0) within 1..MAX_PIXELS_PER_UNIT; bools rejected.
        if isinstance(pixels_per_unit, float) and pixels_per_unit.is_integer():
            pixels_per_unit = int(pixels_per_unit)
        engine_options["pixels_per_unit"] = validate_pixels_per_unit(pixels_per_unit)
    if guid_namespace is not None:
        if not isinstance(guid_namespace, str):
            raise InputError(f"guid_namespace must be a string, got {guid_namespace!r}", param="guid_namespace")
        engine_options["guid_namespace"] = guid_namespace

    if isinstance(inputs, (list, tuple)):
        src = inputs[0] if len(inputs) == 1 else list(inputs)
    else:
        src = inputs
    if animations is not None and not isinstance(animations, dict):
        raise InputError(f"animations must be an object {{anim: {{frames, fps, loop}}}}, got {type(animations).__name__}",
                         param="animations")
    if bool(project_root) != bool(asset):
        raise InputError("project_root and asset go together (export that project asset)",
                         param="asset" if project_root else "project_root")
    if asset and inputs:
        raise InputError("pass either inputs or project_root + asset, not both", param="inputs")
    if not asset and (not inputs or not out_dir):
        raise InputError("mode8_export needs inputs and out_dir (or project_root + asset)",
                         param="inputs" if not inputs else "out_dir")
    common = dict(formats=fmt_list, fps=int(fps), gif_scale=int(gif_scale), extrude=int(extrude),
                  power_of_two=bool(power_of_two))
    if box_overrides is not None and not isinstance(box_overrides, (str, dict)):
        raise InputError("box_overrides must be a boxes.json path or its document", param="box_overrides")
    if asset:
        res = export_project_asset(
            project_root, asset, out_dir=out_dir or None, name=name or None, animations=animations or None,
            parts=parts or None, bevel=_bevel(bevel), levels=int(levels), emissive=_emissive(emissive),
            master=master or None, facing=facing, strength=float(strength), godot_res_prefix=godot_res_prefix or None,
            gif_transparent=bool(gif_transparent), scene_kind=scene_kind or "auto", actor_script=bool(actor_script),
            relief=float(relief), box_overrides=box_overrides or None,
            emissive_min_chroma=float(emissive_min_chroma), emissive_min_lightness=float(emissive_min_lightness),
            emissive_exclude=_csv(emissive_exclude), palette=_palette(palette),
            engine_options=engine_options or None, **common)
        atlas = (res.get("atlas") or {}).get("image")
        return res, [(atlas, None)] if atlas and os.path.isfile(atlas) else []
    res = export_sprites(src, out_dir, name=name or "sprite", formats=fmt_list, fps=int(fps), gif_scale=int(gif_scale),
                         animations=animations or None,
                         parts=parts or None, bevel=_bevel(bevel), levels=int(levels),
                         emissive=_emissive(emissive), master=master or None, facing=facing,
                         strength=float(strength), godot_res_prefix=godot_res_prefix or None,
                         gif_transparent=bool(gif_transparent), scene_kind=scene_kind or "auto",
                         actor_script=bool(actor_script), relief=float(relief), extrude=int(extrude),
                         power_of_two=bool(power_of_two), box_overrides=box_overrides or None,
                         **_optional_kwargs(export_sprites, {
                             "emissive_min_chroma": float(emissive_min_chroma),
                             "emissive_min_lightness": float(emissive_min_lightness),
                             "emissive_exclude": _csv(emissive_exclude),
                         }, _EMISSIVE_DEFAULTS),
                         **_optional_kwargs(export_sprites, {
                             "palette": _palette(palette),
                             "engine_options": engine_options or None,
                         }, {"palette": None, "engine_options": None}))
    previews: list[Preview] = []
    atlas = (res.get("atlas") or {}).get("image")
    if atlas and os.path.isfile(atlas):
        previews.append((atlas, None))
    elif (res.get("gif") or {}).get("path"):
        previews.append((res["gif"]["path"], 1))
    return res, previews


def tool_lint(
    sprite: str,
    size=None,
    palette: str | None = None,
    draft: str | None = None,
    min_pose_match: float | None = None,
    max_colors: int | None = None,
    check_interior_black: bool = False,
    fix: bool = False,
    out: str | None = None,
    quality: bool = False,
    quality_rules=None,
    art_type: str | None = None,
    dither_ok: bool = False,
) -> ToolResult:
    from .lint import fix_sprite_image, lint_sprite

    pal = _palette(palette)
    if min_pose_match is not None and not draft:
        raise InputError("min_pose_match needs draft (the pose to match)", param="min_pose_match")
    if dither_ok and not art_type:
        raise InputError("dither_ok only applies with art_type", param="dither_ok")
    target = sprite
    fix_report = None
    if fix:
        with Image.open(sprite) as im:
            fixed, fix_report = fix_sprite_image(im.convert("RGBA"), palette=pal, fix_interior_black=check_interior_black)
        target = out or sprite
        os.makedirs(os.path.dirname(os.path.abspath(target)), exist_ok=True)
        fixed.save(target)
    res = lint_sprite(
        target,
        size=_size(size),
        palette=pal,
        draft=draft,
        max_colors=max_colors,
        check_interior_black=bool(check_interior_black),
        art_type=art_type or None,
        min_pose_match=None if min_pose_match is None else float(min_pose_match),
        dither_ok=bool(dither_ok),
    )
    if fix_report is not None:
        res["fixed"] = fix_report
        res["out"] = target
    rules = _csv(quality_rules)
    if quality or rules:
        from .quality import check_quality

        with Image.open(target) as qim:
            qim.load()
            res["quality"] = check_quality(qim, palette=pal, rules=rules)
    return res, []


def pixelize_file(
    source: str,
    out: str,
    size: tuple[int, int] | None = None,
    palette: str | None = None,
    colors: int | None = None,
    bg: str | None = None,
    metric: str = "oklab",
    dither: str = "none",
    despill: bool = True,
    preview: int = 0,
) -> dict:
    """`mode8 pixelize` / ``mode8_pixelize``: :func:`mode8.pixelize.pixelize_render`, the grid-aware pipeline
    ``mode8 gen`` uses, on an image file.

    The image's own pixel grid is detected and resampled (one color per art pixel); without `size` the
    output is that grid (the image's own size when it has no reliable grid), with `size` the art is reduced
    to it when finer (never upsampled; the image is center-cropped to the target aspect). Colors are
    clustered in OKLab: `colors` clusters (default 16) form an auto palette, or map onto `palette`.
    ``bg="transparent"`` keys the background measured on the border; an image with real transparency keeps it.
    """
    import numpy as np

    from .errors import require_file
    from .limits import MAX_CANVAS_SIDE
    from .pixelize import DITHERS, METRICS, detect_grid, palette_colors, pick_key_color, pixelize_render

    if bg == "corners":
        raise InputError("bg 'corners' was renamed: use bg='transparent' (key the background to alpha)", param="bg",
                         suggestions=["transparent"])
    if bg not in (None, "transparent"):
        raise InputError(f"bg must be 'transparent' or omitted, got {bg!r}", param="bg")
    if metric not in METRICS:
        raise InputError(f"unknown metric {metric!r}; choose from {', '.join(METRICS)}", param="metric")
    if dither not in DITHERS:
        raise InputError(f"unknown dither {dither!r}; choose from {', '.join(DITHERS)}", param="dither")
    if colors is not None and (isinstance(colors, bool) or int(colors) < 1):
        raise InputError(f"colors must be an integer >= 1, got {colors!r}", param="colors")
    with Image.open(require_file(source, "image")) as im:
        im.seek(0)
        raw = im.convert("RGBA")
    warnings: list[str] = []
    alpha = np.asarray(raw)[..., 3]
    had_alpha = bool((alpha < 128).mean() > 0.01)
    key = None
    if had_alpha:
        # Real transparency: flatten onto the key farthest from the palette and key it out again.
        key = pick_key_color(palette_colors(palette))[0]
        flat = Image.new("RGBA", raw.size, (*key, 255))
        flat.alpha_composite(raw)
        raw = flat
    grid = detect_grid(np.asarray(raw.convert("RGB")))
    if size is None:
        if grid["reliable"]:
            size = (max(1, int(round(raw.width / grid["block"]))), max(1, int(round(raw.height / grid["block"]))))
        else:
            size = (raw.width, raw.height)
            if max(size) > MAX_CANVAS_SIDE:
                raise InputError(f"no pixel grid detected in {source} ({raw.width}x{raw.height}); pass size WxH "
                                 f"(each side 1..{MAX_CANVAS_SIDE})", param="size", path=source)
            warnings.append(f"no pixel grid detected; kept {raw.width}x{raw.height} (pass a size to reduce it)")
    transparent = bg == "transparent" or had_alpha
    res_im, info = pixelize_render(raw, size, fit="canvas", transparent=transparent, key_color=key,
                                   palette=palette, colors=int(colors) if colors else 16, metric=metric,
                                   dither=dither, despill=bool(despill))
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    res_im.save(out)
    report = {
        "out": out,
        "source": source,
        "size": [res_im.width, res_im.height],
        "palette": os.path.splitext(os.path.basename(palette))[0] if isinstance(palette, str) else None,
        "colors": int(colors) if colors else 16,
        "metric": metric,
        "dither": dither,
        "transparent": transparent,
        "despill": bool(despill) and transparent,
        **{k: v for k, v in info.items() if k != "warnings"},
        "warnings": warnings + list(info.get("warnings") or []),
    }
    if preview and int(preview) > 1:
        z = int(preview)
        pv = os.path.splitext(out)[0] + f"_x{z}.png"
        res_im.resize((res_im.width * z, res_im.height * z), Image.NEAREST).save(pv)
        report["preview"] = pv
    return report


def tool_pixelize(
    source: str,
    out: str,
    size=None,
    palette: str | None = None,
    colors: int | None = None,
    bg: str | None = None,
    metric: str = "oklab",
    dither: str = "none",
    despill: bool = True,
) -> ToolResult:
    res = pixelize_file(source, out, size=_size(size), palette=_palette(palette), colors=colors, bg=bg or None,
                        metric=metric, dither=dither, despill=bool(despill))
    return res, [(out, None)]


def tool_doctor(comfy_url: str | None = None, preset: str = "all") -> ToolResult:
    from .doctor import run_doctor

    return run_doctor(comfy_url=comfy_url, preset=preset), []


def tool_verify(
    assets_dir: str | None = None,
    palette: str | None = None,
    godot_project: str | None = None,
    probe_scene: str | None = None,
    max_dx: float = 2.5,
    check_anim: bool = False,
    max_foot_drift: int | None = None,
    max_bbox_jitter: int | None = None,
    include_root: bool = False,
    quality: bool = False,
    quality_rules=None,
    render_scene: str | None = None,
    render_golden: str | None = None,
    render_frame: int = 30,
    render_max_diff: int = 0,
) -> ToolResult:
    from .verify import run_verify

    if check_anim and not assets_dir:
        raise InputError("check_anim=true requires assets_dir", param="check_anim")
    if render_scene and not godot_project:
        raise InputError("render_scene needs godot_project", param="render_scene")
    if render_golden and not render_scene:
        raise InputError("render_golden needs render_scene", param="render_golden")
    res = run_verify(
        assets_dir=assets_dir,
        palette=_palette(palette),
        godot_project=godot_project,
        probe_scene=probe_scene,
        max_dx=float(max_dx),
        check_anim=bool(check_anim),
        max_foot_drift=None if max_foot_drift is None else int(max_foot_drift),
        max_bbox_jitter=None if max_bbox_jitter is None else int(max_bbox_jitter),
        include_root=bool(include_root),
        render_scene=render_scene or None,
        render_golden=render_golden or None,
        render_frame=int(render_frame),
        render_max_diff_pixels=int(render_max_diff),
        **_optional_kwargs(run_verify, {"quality": bool(quality or _csv(quality_rules)),
                                        "quality_rules": _csv(quality_rules)},
                           {"quality": False, "quality_rules": None}),
    )
    return res, []


def tool_check_animation(frames, max_foot_drift: int | None = None, max_bbox_jitter: int | None = None) -> ToolResult:
    from .verify import _load_frames, check_animation_stability

    if isinstance(frames, (list, tuple)):
        if not frames:
            raise InputError("frames is empty")
        items = _load_frames([str(f) for f in frames])
    else:
        items = _load_frames(str(frames))
    loaded = {name: im for name, _, im in items}
    if len(loaded) != len(items):
        raise InputError("frame names must be unique (two frames share a filename stem)")
    res = check_animation_stability(loaded, max_foot_drift=None if max_foot_drift is None else int(max_foot_drift),
                                    max_bbox_jitter=None if max_bbox_jitter is None else int(max_bbox_jitter))
    files = {name: f for name, f, _ in items}
    for row in res["frames"]:
        if files.get(row["name"]):
            row["file"] = files[row["name"]]
    return res, [(_strip([im for _, _, im in items]), None)]


# --------------------------------------------------------------------------------------------
# Recolor / FX wrappers (lazy imports)
# --------------------------------------------------------------------------------------------

def _files_preview(res: dict, sheet_key: str | None = None) -> list[Preview]:
    sheet = res.get(sheet_key) if sheet_key else None
    if isinstance(sheet, dict):
        sheet = sheet.get("image") or sheet.get("path")
    if isinstance(sheet, (str, os.PathLike)) and os.path.isfile(sheet):
        return [(os.fspath(sheet), None)]
    files = [f for f in (res.get("files") or []) if isinstance(f, (str, os.PathLike)) and os.path.isfile(f)]
    if not files:
        return []
    return [(files[0] if len(files) == 1 else _strip(files), None)]


def tool_recolor(
    inputs,
    out_dir: str,
    source_palette: str | None = None,
    target_palette: str | None = None,
    color_map=None,
    name: str | None = None,
    shader: bool = False,
    variants=None,
    godot_res_prefix: str | None = None,
) -> ToolResult:
    from .recolor import recolor_sprites

    if isinstance(color_map, str):
        color_map = color_map.strip() or None
        if color_map and color_map.startswith("{"):
            try:
                color_map = json.loads(color_map)
            except ValueError as exc:
                raise InputError(f"color_map is not valid JSON: {exc}", param="color_map") from None
    if not target_palette and not color_map and not shader:
        raise InputError("mode8_recolor needs target_palette, color_map and/or shader=true", param="target_palette")
    if variants is not None and not shader:
        raise InputError("variants only applies with shader=true", param="variants")
    src = list(inputs) if isinstance(inputs, (list, tuple)) else inputs
    from_pal = _palette(source_palette, "source_palette")
    to_pal = _palette(target_palette, "target_palette")
    res: dict = {}
    if to_pal or color_map:
        res = recolor_sprites(
            src,
            out_dir,
            source_palette=from_pal,
            target_palette=to_pal,
            color_map=color_map,
            name=name or None,
        )
    if shader:
        from .recolor import collect_sprite_paths, export_palette_shader, sprite_colors

        # Mirrors `mode8 recolor --shader [--variants ...] [--name ...] [--godot-res-prefix ...]`.
        shader_variants = _shader_variants(variants)
        if not shader_variants and to_pal:
            shader_variants = {os.path.splitext(os.path.basename(to_pal))[0]: to_pal}
        if not shader_variants:
            raise InputError("shader=true needs variants (name=palette pairs) or a target_palette", param="variants")
        shader_src = from_pal or sprite_colors(collect_sprite_paths(src))
        # Inferred source colors are mapped by lightness, exactly as recolor_sprites maps the PNGs.
        res["shader"] = export_palette_shader(shader_src, shader_variants, out_dir, name=name or "sprite",
                                              godot_res_prefix=godot_res_prefix or None, lightness_order=not from_pal)
    previews = _files_preview(res)
    if not previews and shader:
        lut = res["shader"].get("palette_tex") if isinstance(res.get("shader"), dict) else None
        if isinstance(lut, str) and os.path.isfile(lut):
            previews = [(lut, None)]
    return res, previews


def _shader_variants(value) -> dict[str, str]:
    """`variants` of mode8_recolor: ``"name=palette,..."`` (the CLI --variants syntax) or ``{name: palette}``."""
    if value is None:
        return {}
    if isinstance(value, dict):
        items = [(str(k), v) for k, v in value.items()]
    else:
        items = []
        for item in _csv(value) or []:
            vname, sep, pal = item.partition("=")
            if not sep:
                raise InputError(f"variants entries must be name=palette, got {item!r}", param="variants")
            items.append((vname, pal))
    out: dict[str, str] = {}
    for vname, pal in items:
        if not isinstance(pal, str) or not vname.strip() or not pal.strip():
            raise InputError(f"variants entries must be name=palette, got {vname!r}: {pal!r}", param="variants")
        out[vname.strip()] = _palette(pal.strip(), "variants")
    if not out:
        raise InputError("variants is empty; give name=palette pairs", param="variants")
    return out


def tool_fx(
    kinds,
    out_dir: str,
    source: str | None = None,
    palette: str | None = None,
    frame_count: int | None = None,
    size=None,
    seed: int = 0,
    prefix: str | None = None,
    sheet: str | None = None,
    sheet_cols: int = 12,
    outline: str = "ramp",
) -> ToolResult:
    from .fx import generate_fx

    kind_list = _csv(kinds)
    if not kind_list:
        raise InputError("mode8_fx needs at least one effect kind")
    res = generate_fx(
        kind_list,
        out_dir,
        source=source or None,
        palette=_palette(palette),
        frame_count=frame_count,
        size=_size(size),
        seed=int(seed),
        prefix=prefix or None,
        sheet=sheet or None,
        **_optional_kwargs(generate_fx, {"sheet_cols": _sheet_cols(sheet_cols), "outline": outline or "ramp"},
                           {"sheet_cols": 12, "outline": "ramp"}),
    )
    return res, _files_preview(res, "sheet")


def tool_maps(
    inputs,
    out_dir: str,
    parts: str | None = None,
    bevel: float | str = "auto",
    strength: float = 2.0,
    levels: int = 8,
    emissive="auto",
    name: str | None = None,
    emissive_min_chroma: float = 0.13,
    emissive_min_lightness: float = 0.58,
    emissive_exclude=None,
    relief: float = 2.0,
) -> ToolResult:
    from .maps import generate_lighting_maps

    if isinstance(inputs, (list, tuple)):
        src = inputs[0] if len(inputs) == 1 else list(inputs)
    else:
        src = inputs
    res = generate_lighting_maps(
        src,
        out_dir,
        parts=parts or None,
        bevel=_bevel(bevel),
        strength=float(strength),
        levels=int(levels),
        emissive=_emissive(emissive),
        name=name or None,
        relief=float(relief),
        **_optional_kwargs(generate_lighting_maps, {
            "emissive_min_chroma": float(emissive_min_chroma),
            "emissive_min_lightness": float(emissive_min_lightness),
            "emissive_exclude": _csv(emissive_exclude),
        }, _EMISSIVE_DEFAULTS),
    )
    pngs = [f for f in (res.get("files") or []) if isinstance(f, (str, os.PathLike))
            and os.fspath(f).lower().endswith(".png") and os.path.isfile(f)]
    previews: list[Preview] = []
    if pngs:
        previews.append((pngs[0] if len(pngs) == 1 else _strip(pngs[:12]), None))
    return res, previews


def tool_import(
    source: str,
    project_root: str,
    name: str,
    cell_size=None,
    cols: int | None = None,
    rows: int | None = None,
    margin: int = 0,
    spacing: int = 0,
    keep_empty: bool = False,
    frame_names=None,
    palette: str | None = None,
    master_frame: str | None = None,
    fps: int = 8,
    art_type: str | None = None,
    layers: str = "flatten",
) -> ToolResult:
    from .importer import import_to_project
    from .project import Mode8Project

    res = import_to_project(
        source,
        project_root,
        name,
        cell_size=_size(cell_size),
        cols=int(cols) if cols is not None else None,
        rows=int(rows) if rows is not None else None,
        margin=int(margin),
        spacing=int(spacing),
        keep_empty=bool(keep_empty),
        frame_names=_csv(frame_names),
        palette=palette or None,
        master_frame=master_frame or None,
        fps=int(fps),
        art_type=art_type or None,
        actor=AGENT_ACTOR,
        layers=layers,
    )
    project = Mode8Project(res["project_root"])
    adir = project.asset_dir(name)
    previews: list[Preview] = [(str(adir / "master.png"), None)]
    if res.get("frames_recorded"):
        frame_files = [str(adir / "frames" / f"{f}.png") for f in res["frames"][:16]]
        frame_files = [f for f in frame_files if os.path.isfile(f)]
        if len(frame_files) > 1:
            previews.append((_strip(frame_files), None))
    return res, previews


# --------------------------------------------------------------------------------------------
# UI kit / bitmap font / starter projects (lazy imports)
# --------------------------------------------------------------------------------------------

def _margins(value):
    """Accept 'L,T,R,B', [L, T, R, B], a {left, top, right, bottom} dict, or None."""
    if value is None or value == "":
        return None
    if isinstance(value, dict):
        return value
    items = value.split(",") if isinstance(value, str) else value
    if not isinstance(items, (list, tuple)) or len(items) != 4:
        raise InputError(f"margins must be 'L,T,R,B', [L, T, R, B] or a left/top/right/bottom object, got {value!r}")
    out = []
    for item in items:
        if isinstance(item, bool):
            raise InputError(f"margins must be integers, got {value!r}")
        try:
            out.append(int(str(item).strip()) if isinstance(item, str) else int(item))
        except (TypeError, ValueError):
            raise InputError(f"margins must be integers, got {value!r}") from None
        if isinstance(item, float) and item != int(item):
            raise InputError(f"margins must be integers, got {value!r}")
    return tuple(out)


def tool_ui(
    out_dir: str,
    kinds="all",
    palette: str | None = None,
    style: str | None = None,
    name: str = "ui",
    formats="png,json,godot",
    size=None,
    source: str | None = None,
    margins=None,
    sheet: str | None = None,
    godot_res_prefix: str | None = None,
    font: str | None = "builtin",
    materials=None,
    studs: bool = False,
    outline_black: bool = False,
    preview: str | None = None,
    preview_scale: int = 3,
) -> ToolResult:
    from .ui import UI_FORMATS, UI_KINDS, generate_ui

    kind_list = _csv(kinds)
    if not kind_list:
        # Like `mode8 ui --kinds ''`: an empty selection is an error, not the full kit (omit kinds for 'all').
        raise InputError(f"no UI kinds given; pass 'all' or choose from {', '.join(UI_KINDS)}")
    if [k.lower() for k in kind_list] == ["all"]:
        kind_list = "all"
    ui_size = _size(size)
    if preview_scale != 3 and not preview:
        raise InputError("preview_scale only applies with preview", param="preview_scale")
    if source:
        fixed = [key for key, value in (("size", ui_size), ("style", style), ("preview", preview or None))
                 if value is not None] + (["studs"] if studs else []) + (["outline_black"] if outline_black else [])
        if fixed:
            raise InputError(f"{', '.join(fixed)} cannot be combined with source (a re-export keeps the "
                             "hand-edited PNG's size and look)")
    ui_size = check_size(ui_size)
    res = generate_ui(
        kind_list,
        out_dir,
        palette=_palette(palette),  # lint_image needs a palette file path, not a bundled name
        style="bevel" if style is None else style,
        name=name,
        formats=_formats(formats, "UI", UI_FORMATS) or ("png", "json", "godot"),
        godot_res_prefix=godot_res_prefix or None,
        source=source or None,
        margins=_margins(margins),
        sheet=sheet or None,
        size=_size(size),
        font=_ui_font(font),
        materials=_materials(materials),
        studs=bool(studs),
        outline_black=bool(outline_black),
        preview=preview or None,
        preview_scale=int(preview_scale),
    )
    pngs = [f for f in (res.get("files") or []) if isinstance(f, str) and f.lower().endswith(".png")
            and f not in (sheet, preview) and os.path.isfile(f)]
    if preview and os.path.isfile(preview):
        return res, [(preview, None)]
    if sheet and os.path.isfile(sheet):
        return res, [(sheet, None)]
    if not pngs:
        return res, []
    return res, [(pngs[0] if len(pngs) == 1 else _strip(pngs[:16]), None)]


def tool_font(
    out_dir: str,
    name: str = "font",
    color: str = "#ffffff",
    outline: str | None = None,
    shadow: str | None = None,
    scale: int = 1,
    formats="png,fnt,json",
    mono: bool = False,
    charset: str = "latin1",
    kern: bool = True,
) -> ToolResult:
    from .font import FONT_EXPORT_FORMATS, export_font

    # Same rule as pixels_per_unit: an integral JSON number (2 or 2.0); bools and fractions are rejected.
    if isinstance(scale, float) and scale.is_integer():
        scale = int(scale)
    if isinstance(scale, bool) or not isinstance(scale, int):
        raise InputError(f"scale must be an integer, got {scale!r}")
    res = export_font(out_dir, name=name, color=color, outline=outline or None, shadow=shadow or None,
                      scale=scale, formats=_formats(formats, "font", FONT_EXPORT_FORMATS) or list(FONT_EXPORT_FORMATS),
                      mono=bool(mono), charset=charset or "latin1", kern=bool(kern))
    png = res.get("png")
    return res, [(png, None)] if png and os.path.isfile(png) else []


def tool_compose_vn(
    backdrop: str,
    out: str,
    bust: str | None = None,
    bust_align: str = "right",
    bust_offset=None,
    box: str | None = None,
    box_height: int | None = None,
    box_margin: int = 4,
    ui_style: str = "pc98",
    speaker: str | None = None,
    text: str | None = None,
    palette: str | None = None,
    clip_bust: bool = True,
    preview: int = 0,
) -> ToolResult:
    from .compose import compose_vn

    offset = (0, 0)
    if bust_offset is not None:
        if isinstance(bust_offset, str):
            parts = [p.strip() for p in bust_offset.split(",")]
            if len(parts) != 2:
                raise InputError(f"bust_offset must be 'X,Y' or [X, Y], got {bust_offset!r}", param="bust_offset")
            try:
                offset = (int(parts[0]), int(parts[1]))
            except ValueError as exc:
                raise InputError(f"bust_offset must have integer values, got {bust_offset!r}",
                                 param="bust_offset") from exc
        elif isinstance(bust_offset, (list, tuple)) and len(bust_offset) == 2:
            offset = (int(bust_offset[0]), int(bust_offset[1]))
        else:
            raise InputError(f"bust_offset must be 'X,Y' or [X, Y], got {bust_offset!r}", param="bust_offset")
    res = compose_vn(
        backdrop,
        out,
        bust_path=bust or None,
        bust_align=bust_align or "right",
        bust_offset=offset,
        box_path=box or None,
        box_height=box_height,
        box_margin=box_margin,
        ui_style=ui_style or "pc98",
        speaker=speaker,
        text=text,
        palette_path=palette or None,
        clip_bust=bool(clip_bust),
        preview_scale=int(preview or 0),
    )
    return res, [(out, None)] if os.path.isfile(out) else []


def tool_compose_iso(
    spec,
    out: str,
    palette: str | None = None,
    preview: int = 0,
) -> ToolResult:
    from .compose import compose_iso

    res = compose_iso(
        spec,
        out,
        palette_path=palette or None,
        preview_scale=int(preview or 0),
    )
    return res, [(out, None)] if os.path.isfile(out) else []


def tool_project_init(project_root: str, template: str | None = None, name: str | None = None, force: bool = False,
                      refresh_godot: bool = False, assets=None) -> ToolResult:
    from . import starters
    from .project import Mode8Project

    if not project_root:
        raise InputError("project_root is required")
    if refresh_godot:
        given = [k for k, v in (("template", template), ("name", name), ("force", force)) if v]
        if given:
            raise InputError(f"refresh_godot re-exports an existing starter's art; drop {', '.join(given)}",
                             param=given[0])
        res = starters.refresh_godot(project_root, assets=_csv(assets))
        return res, []
    if assets is not None:
        raise InputError("assets only applies with refresh_godot", param="assets")
    if not template:
        raise InputError("template is required (or refresh_godot: true for an existing starter)", param="template")
    if template not in starters.TEMPLATES:
        raise InputError(f"unknown template {template!r}; choose from {', '.join(starters.TEMPLATES)}")
    actor = {"actor": AGENT_ACTOR} if _accepts_kwarg(starters.scaffold_project, "actor") else {}
    res = starters.scaffold_project(project_root, template, name=name or None, force=bool(force), **actor)
    project = Mode8Project(project_root)
    masters = []
    for row in res.get("assets") or []:
        asset = row.get("name") if isinstance(row, dict) else row
        if not isinstance(asset, str):
            continue
        try:
            master = project.resolve_path(f"assets/{asset}/master.png")
        except ValueError:
            continue
        if master.is_file():
            masters.append(str(master))
    previews: list[Preview] = [(_strip(masters[:16]), None)] if masters else []
    return res, previews


# --------------------------------------------------------------------------------------------
# Project-aware co-editing (Mode8Project transactions, actor="agent")
# --------------------------------------------------------------------------------------------

AGENT_ACTOR = "agent"


def _open_project(project_root: str):
    """Open a Mode 8 project; raises FileNotFoundError when `mode8.toml` is missing."""
    from .project import Mode8Project

    if not project_root:
        raise InputError("project_root is required")
    project = Mode8Project(project_root)
    cfg = project.load_config()
    return project, cfg


def _project_palette(project, palette: str | None) -> str | None:
    """Project-local `palettes/<name>.gpl` first, then bundled palettes / file paths."""
    from .pixelize import resolve_palette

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
    return resolve_palette(str(palette))


def _asset_palette(project, name: str) -> str | None:
    pal = project._read_sidecar(name).get("palette") or project.load_config().get("default_palette")
    try:
        return _project_palette(project, pal)
    except (FileNotFoundError, ValueError):
        return None


def _load_rgba(path) -> Image.Image:
    with Image.open(path) as im:
        im.seek(0)
        return im.convert("RGBA")


def _load_input_image(image_path: str) -> Image.Image:
    return _load_rgba(require_file(image_path, "image_path"))


def _project_lint(project, name: str) -> dict:
    """Lint `master.png` the way Studio does (palette from the sidecar, draft IoU when applicable)."""
    import numpy as np

    from .gen import ART_TYPES
    from .lint import lint_image
    from .pixelize import load_palette

    d = project.asset_dir(name)
    master = _load_rgba(d / "master.png")
    pal = _asset_palette(project, name)
    art_type = project._read_sidecar(name).get("art_type")
    skip_draft = bool(art_type in ART_TYPES and not ART_TYPES[art_type]["transparent"])
    if not skip_draft and (np.asarray(master)[..., 3] >= 128).all():
        skip_draft = True
    draft = None
    if not skip_draft and (d / "draft.png").is_file():
        draft = _load_rgba(d / "draft.png")
        if draft.size != master.size:
            draft = None
    return lint_image(master, palette=load_palette(pal) if pal else None, draft=draft,
                      allow_outline_black=True, file_label=f"assets/{name}/master.png")


def _op_label(op) -> str | None:
    try:
        from .studio.app import op_label  # plain words shared with Studio (no starlette needed)
    except ImportError:  # pragma: no cover - the studio package ships with mode8
        return op.replace("_", " ").capitalize() if isinstance(op, str) and op else None
    return op_label(op)


# Journal ops whose undo removes the asset (Studio's assets_api.ASSET_CREATING_OPS).
ASSET_CREATING_OPS = ("create_asset", "duplicate_asset")


def _undo_flags(project, name: str) -> dict:
    """``can_undo`` / ``can_redo`` plus what the next Undo / Redo would do: the same undo-state keys every
    Studio response carries (``next_undo_op``, ``next_redo_op``, ``undo_deletes_asset``,
    ``undo_restores_asset`` (the name a rename's undo moves the asset back to), ``next_*_label``)."""
    done, redo, by_id = project._undo_state(name)
    nu_entry = by_id[done[-1]] if done else {}
    nu = nu_entry.get("op") if done else None
    nr = by_id[redo[-1]].get("op") if redo else None
    restores = (nu_entry.get("meta") or {}).get("renamed_from") if nu == "rename_asset" else None
    return {"can_undo": bool(done), "can_redo": bool(redo), "next_undo_op": nu, "next_redo_op": nr,
            "undo_deletes_asset": nu in ASSET_CREATING_OPS, "next_undo_label": _op_label(nu),
            "next_redo_label": _op_label(nr), "undo_restores_asset": restores if isinstance(restores, str) else None}




def _asset_exists(project, name: str) -> bool:
    try:
        return project.resolve_path(f"assets/{name}/master.png").is_file()
    except ValueError:
        return False


def _asset_previews(project, name: str, include_draft: bool = True) -> list[Preview]:
    d = project.asset_dir(name)
    master = d / "master.png"
    if not master.is_file():
        return []
    with Image.open(master) as im:
        zoom = _preview_zoom(*im.size)
    previews: list[Preview] = [(str(master), zoom)]
    if include_draft and (d / "draft.png").is_file():
        previews.append((str(d / "draft.png"), zoom))
    return previews


def _asset_details(project, name: str) -> dict:
    a = project.get_asset(name)
    out = dict(a)
    out.update(_undo_flags(project, name))
    out["palette_path"] = _asset_palette(project, name)
    out["lint"] = _project_lint(project, name)
    return out


def tool_project_info(project_root: str) -> ToolResult:
    project, cfg = _open_project(project_root)
    assets = [project.asset_summary(row["name"]) for row in project.list_assets()]
    return {
        "project_root": str(project.root),
        "config": cfg,
        "asset_count": len(assets),
        "assets": assets,
    }, []


def tool_project_get_asset(project_root: str, asset: str) -> ToolResult:
    project, _ = _open_project(project_root)
    return _asset_details(project, asset), _asset_previews(project, asset)


def tool_project_create_asset(
    project_root: str,
    name: str,
    archetype: str | None = None,
    palette: str | None = None,
    size=None,
    art_type: str | None = None,
) -> ToolResult:
    from .drafts import ARCHETYPES, make_draft_image
    from .gen import ART_TYPE_ORDER, ART_TYPES
    from .inpaint import _default_facing
    from .lint import add_outer_outline

    project, cfg = _open_project(project_root)
    sz = _size(size)
    archetype = archetype or None
    art_type = art_type or None
    if art_type is not None and art_type not in ART_TYPES:
        raise InputError(f"unknown art_type {art_type!r}; choose from {', '.join(ART_TYPE_ORDER)}")
    if archetype is not None and archetype not in ARCHETYPES:
        raise InputError(f"unknown archetype {archetype!r}; choose from {', '.join(ARCHETYPES)}")
    if sz is None and art_type is not None and not archetype:
        sz = tuple(ART_TYPES[art_type]["default_size"])
    pal_path = _project_palette(project, palette or cfg.get("default_palette")) if (palette or archetype) else None
    master = draft = None
    prov: dict = {"art_type": art_type} if art_type else {}
    if archetype:
        draft = make_draft_image(archetype, pal_path, sz)
        master = add_outer_outline(draft)
        prov["archetype"] = archetype
        facing = _default_facing(archetype)
        if facing:
            prov["facing"] = facing
    created = project.create_asset(name, master=master, size=sz, palette=palette or None, draft=draft,
                                   provenance=prov, actor=AGENT_ACTOR)
    out = {"created": created, **_asset_details(project, name)}
    return out, _asset_previews(project, name)


def tool_project_save_master(
    project_root: str,
    asset: str,
    image_path: str,
    expected_sha256: str | None = None,
    op: str = "agent_edit",
    respect_pins: bool = True,
    on_layers: str = "error",
) -> ToolResult:
    import numpy as np

    from .parts import apply_pinned_pixels, pin_array

    from .project import validate_op

    if on_layers not in ("error", "flatten"):
        raise InputError(f"on_layers must be 'error' or 'flatten', got {on_layers!r}")
    op = validate_op(str(op or "agent_edit"))
    expected_sha256 = expected_sha256 or None  # "" means "no concurrency check", not a hash
    project, _ = _open_project(project_root)
    im = _load_input_image(image_path)
    warnings: list[str] = []
    pinned_pixels = pinned_preserved = 0
    with project._locked():  # pins are read against the exact master being replaced
        d = project._require_asset(asset)
        project._check_expected(d / "master.png", expected_sha256)
        pins_path = d / "pins.png"
        if respect_pins and pins_path.is_file():
            pin_im = _load_rgba(pins_path)
            original = _load_rgba(d / "master.png")
            if pin_im.size != im.size or original.size != im.size:
                raise InputError(
                    f"cannot respect pins: pins {pin_im.width}x{pin_im.height}, master "
                    f"{original.width}x{original.height}, new image {im.width}x{im.height}; "
                    "save an image of the master's size, or pass respect_pins=false to drop pin protection")
            else:
                pins = pin_array(pin_im, im.size)
                pinned_pixels = int(pins.sum())
                differs = np.any(np.asarray(im) != np.asarray(original), axis=-1)
                pinned_preserved = int(np.count_nonzero(pins & differs))
                im = apply_pinned_pixels(im, original, pin_im)
        saved = project.save_master(asset, im, expected_sha256=expected_sha256, actor=AGENT_ACTOR, op=op,
                                    on_layers=on_layers)
    out = {
        "asset": asset,
        "sha256": saved["sha256"],
        "previous_sha256": saved["previous_sha256"],
        "entry_id": saved["entry_id"],
        "op": op,
        "respect_pins": bool(respect_pins),
        "pinned_pixels": pinned_pixels,
        "pinned_preserved": pinned_preserved,
        "stale": project.is_frames_stale(asset),
        **_undo_flags(project, asset),
        "lint": _project_lint(project, asset),
    }
    if "layers_dropped" in saved:
        out["layers_dropped"] = saved["layers_dropped"]
    if warnings:
        out["warnings"] = warnings
    return out, _asset_previews(project, asset, include_draft=False)


def _rig_frame(project, name: str, frame: str) -> Image.Image:
    """The un-overridden rig output of `frame` (what overrides are diffed against), as Studio resolves it."""
    from .project import is_sha256

    sidecar = project._read_sidecar(name)
    fpath = project.resolve_path(f"assets/{name}/frames/{frame}.png")
    if not fpath.is_file():
        raise NotFoundError(f"frame not found: {frame}")
    candidates = [((sidecar.get("frames") or {}).get("rig_sha256") or {}).get(frame)]
    if project.resolve_path(f"assets/{name}/overrides/{frame}.png").is_file():
        candidates.append(((sidecar.get("overrides") or {}).get(frame) or {}).get("base_sha256"))
    for sha in candidates:
        snap = project.snapshot_path(sha) if is_sha256(sha) else None  # sidecar values are untrusted
        if snap is not None and snap.is_file():
            return _load_rgba(snap)
    return _load_rgba(fpath)


def tool_project_save_override(project_root: str, asset: str, frame: str, image_path: str) -> ToolResult:
    from .project import _validate_name, sha256_file

    project, _ = _open_project(project_root)
    _validate_name(frame, "frame name")
    im = _load_input_image(image_path)
    with project._locked():
        project._require_asset(asset)
        rig = _rig_frame(project, asset, frame)
        if rig.size != im.size:
            raise InputError(f"frame edit is {im.width}x{im.height}, rig frame is {rig.width}x{rig.height}")
        res = project.save_override(asset, frame, im, rig, actor=AGENT_ACTOR)
    fpath = project.resolve_path(f"assets/{asset}/frames/{frame}.png")
    out = {
        **res,
        "frame_sha256": sha256_file(fpath),
        "override_stats": {k: res[k] for k in ("pixels", "paint_pixels", "erase_pixels")},
        **_undo_flags(project, asset),
    }
    return out, [(str(fpath), None)]


def tool_project_history(project_root: str, asset: str, limit: int = 20) -> ToolResult:
    project, _ = _open_project(project_root)
    return {**project.history_report(asset, limit=limit), **_undo_flags(project, asset)}, []


def undo_redo_report(project, asset: str, which: str, actor: str, lint: Callable[[str], dict]) -> dict:
    """Undo / redo `asset` and build the report every surface answers with (MCP and Studio alike):

    the :meth:`Mode8Project.undo` / ``redo`` result (``entry_id``, ``undoes`` / ``redoes``, ``op``,
    ``actor``, ``sha256``, ``drift``) plus ``action``, ``exists``, ``summary`` (:meth:`asset_summary`, or
    ``null`` when the undo removed the asset), ``lint`` (``null`` likewise), the undo-state flags and
    ``switch_to``: the name the asset lives under after the step when the step moved it (undoing a rename gives
    the old name), else ``null``.
    """
    from .project import _validate_name

    _validate_name(asset, "asset name")
    done, redo, by_id = project._undo_state(asset)
    stack = done if which == "undo" else redo
    target = by_id.get(stack[-1]) if stack else None
    switch_to = None
    if target and target.get("op") == "rename_asset":
        old = (target.get("meta") or {}).get("renamed_from")
        switch_to = (old if isinstance(old, str) else None) if which == "undo" else asset
    res = project.undo(asset, actor=actor) if which == "undo" else project.redo(asset, actor=actor)
    out = {"action": which, **res}
    exists = _asset_exists(project, asset)
    out["exists"] = exists
    out["summary"] = project.asset_summary(asset) if exists else None  # undoing create_asset removes it
    out["lint"] = lint(asset) if exists else None
    out.update(_undo_flags(project, asset))
    out["switch_to"] = switch_to
    return out


def _undo_redo(project_root: str, asset: str, which: str) -> ToolResult:
    project, _ = _open_project(project_root)
    out = undo_redo_report(project, asset, which, AGENT_ACTOR, lambda name: _project_lint(project, name))
    return out, _asset_previews(project, asset, include_draft=False)


def tool_project_undo(project_root: str, asset: str) -> ToolResult:
    return _undo_redo(project_root, asset, "undo")


def tool_project_redo(project_root: str, asset: str) -> ToolResult:
    return _undo_redo(project_root, asset, "redo")


# --------------------------------------------------------------------------------------------
# Layer stacks (layers/layers.json + layers/<id>.png; master.png is always their flattened composite)
# --------------------------------------------------------------------------------------------

LAYER_POSITIONS = ("top", "bottom", "above:<id>", "below:<id>")


def _layer_images(project, name: str, layers: list[dict]) -> list[tuple[dict, Image.Image]]:
    out = []
    for layer in layers:
        path = project.resolve_path(project._layers_rel(name, layer["file"]))
        out.append((layer, _load_rgba(path)))
    return out


def _layer_label(index: int, layer: dict) -> str:
    label = f"{index} {layer['name']}"
    if not layer.get("visible", True):
        label += " hidden"
    if layer.get("opacity", 255) != 255:
        label += f" a{layer['opacity']}"
    return label


def _layer_sheet(project, name: str, layers: list[dict] | None) -> Image.Image | None:
    """Per-layer contact sheet (bottom -> top), or ``None`` for a flat asset."""
    from .sheet import render_contact_sheet

    if not layers:
        return None
    items = [(_layer_label(i, layer), im) for i, (layer, im) in enumerate(_layer_images(project, name, layers))]
    sheet, _ = render_contact_sheet(items, header=f"{name} layers (bottom -> top)")
    return sheet


def _layers_report(project, name: str, layers: list[dict] | None) -> dict:
    from .project import sha256_file

    return {
        "asset": name,
        "layered": layers is not None,
        "layer_count": len(layers) if layers else 0,
        "layers": layers,
        "master_sha256": sha256_file(project.asset_dir(name) / "master.png"),
        **_undo_flags(project, name),
    }


def _layers_previews(project, name: str, layers: list[dict] | None) -> list[Preview]:
    previews = _asset_previews(project, name, include_draft=False)
    sheet = _layer_sheet(project, name, layers)
    if sheet is not None:
        previews.append((sheet, 1))
    return previews


def tool_project_layers(project_root: str, asset: str) -> ToolResult:
    project, _ = _open_project(project_root)
    layers = project.get_layers(asset)
    return _layers_report(project, asset, layers), _layers_previews(project, asset, layers)


def _position_index(stack: list[dict] | None, position: str) -> int | None:
    """Insertion index for ``position`` (``None`` = on top); a flat asset counts as ``[base]``."""
    ids = [l["id"] for l in stack] if stack is not None else ["base"]
    pos = str(position or "top").strip()
    if pos == "top":
        return None
    if pos == "bottom":
        return 0
    where, sep, ref = pos.partition(":")
    if sep and where in ("above", "below") and ref:
        if ref not in ids:
            raise InputError(f"unknown layer id {ref!r} in position {position!r}; layers: {ids}")
        i = ids.index(ref)
        return i + 1 if where == "above" else i
    raise InputError(f"position must be one of {', '.join(LAYER_POSITIONS)}, got {position!r}")


def _pins_for(project, name: str, size: tuple[int, int]):
    """Boolean pin array of ``pins.png`` (``None`` when absent); its size must match the canvas."""
    from .parts import pin_array

    ppath = project.asset_dir(name) / "pins.png"
    if not ppath.is_file():
        return None
    pin_im = _load_rgba(ppath)
    if pin_im.size != tuple(size):
        raise InputError(
            f"cannot respect pins: pins {pin_im.width}x{pin_im.height}, layer image {size[0]}x{size[1]}; "
            "save an image of the canvas size, or pass respect_pins=false to drop pin protection")
    return pin_array(pin_im, tuple(size))


def _preserve_pins(im: Image.Image, previous: Image.Image, pins) -> tuple[Image.Image, int]:
    """Copy ``previous`` back onto ``im`` at pinned pixels; returns (image, pixels that were restored)."""
    import numpy as np

    if pins is None or not pins.any():
        return im, 0
    new = np.array(im.convert("RGBA"))
    old = np.asarray(previous.convert("RGBA"))
    if old.shape != new.shape:
        raise InputError(f"layer image is {new.shape[1]}x{new.shape[0]}, canvas is {old.shape[1]}x{old.shape[0]}")
    restored = int(np.count_nonzero(pins & np.any(new != old, axis=-1)))
    new[pins] = old[pins]
    return Image.fromarray(new, "RGBA"), restored


def tool_project_save_layer(
    project_root: str,
    asset: str,
    image_path: str,
    layer_id: str | None = None,
    name: str | None = None,
    position: str = "top",
    visible: bool | None = None,
    opacity: int | None = None,
    expected_sha256: str | None = None,
    expected_layer_sha256: str | None = None,
    respect_pins: bool = True,
) -> ToolResult:
    from .project import Mode8Project

    expected_sha256 = expected_sha256 or None  # "" means "no concurrency check", not a hash
    expected_layer_sha256 = expected_layer_sha256 or None
    if opacity is not None:
        Mode8Project._check_opacity(opacity)
    if name is not None:
        Mode8Project._check_layer_name(name)
    project, _ = _open_project(project_root)
    im = _load_input_image(image_path)
    pinned_pixels = pinned_preserved = 0
    entries: list[str] = []
    with project._locked():  # pins / previous pixels are read against the exact state being replaced
        d = project._require_asset(asset)
        project._check_expected(d / "master.png", expected_sha256)
        stack = project.get_layers(asset)
        canvas = _load_rgba(d / "master.png").size
        if im.size != canvas:
            raise InputError(f"layer image is {im.width}x{im.height}, canvas is {canvas[0]}x{canvas[1]}")
        pins = _pins_for(project, asset, canvas) if respect_pins else None
        pinned_pixels = int(pins.sum()) if pins is not None else 0
        if layer_id is None:
            if expected_layer_sha256:
                raise InputError("expected_layer_sha256 needs layer_id=<id> (it guards an existing layer's pixels)")
            index = _position_index(stack, position)
            im, pinned_preserved = _preserve_pins(im, Image.new("RGBA", canvas, (0, 0, 0, 0)), pins)
            res = project.add_layer(asset, image=im, layer_name=name, index=index,
                                    visible=True if visible is None else bool(visible),
                                    opacity=255 if opacity is None else opacity,
                                    expected_sha256=expected_sha256, actor=AGENT_ACTOR)
            created = True
            first_previous = res["previous_sha256"]
            layer_id = res["layer_id"]
            entries.append(res["entry_id"])
        else:
            if stack is None:
                raise NotFoundError(f"asset {asset!r} has no layers; omit layer_id to add one, or call "
                                    "mode8_project_edit_layers action='init' first", asset=asset)
            current = next((l for l in stack if l["id"] == layer_id), None)
            if current is None:
                raise NotFoundError(f"unknown layer id {layer_id!r}; layers: {[l['id'] for l in stack]}",
                                    layer_id=layer_id)
            previous = _load_rgba(project.resolve_path(project._layers_rel(asset, current["file"])))
            im, pinned_preserved = _preserve_pins(im, previous, pins)
            res = project.save_layer(asset, layer_id, im, expected_layer_sha256=expected_layer_sha256,
                                     expected_sha256=expected_sha256, actor=AGENT_ACTOR)
            entries.append(res["entry_id"])
            first_previous = res["previous_sha256"]
            if name is not None or visible is not None or opacity is not None:
                res = project.set_layer_props(asset, layer_id, layer_name=name,
                                              visible=None if visible is None else bool(visible),
                                              opacity=opacity, actor=AGENT_ACTOR)
                entries.append(res["entry_id"])
            created = False
    layers = project.get_layers(asset)
    lrow = next((l for l in layers or [] if l["id"] == layer_id), None)
    out = {
        **_layers_report(project, asset, layers),
        "sha256": res["sha256"],
        "previous_sha256": first_previous,
        "entry_id": res["entry_id"],
        "entries": entries,
        "layer_id": layer_id,
        "layer_sha256": lrow["sha256"] if lrow else None,
        "created": created,
        "respect_pins": bool(respect_pins),
        "pinned_pixels": pinned_pixels,
        "pinned_preserved": pinned_preserved,
        "stale": project.is_frames_stale(asset),
        "lint": _project_lint(project, asset),
    }
    if created:
        out["index"] = res.get("index")
    return out, _layers_previews(project, asset, layers)


LAYER_ACTIONS = ("init", "set", "reorder", "delete", "duplicate", "merge_down", "flatten")


def tool_project_edit_layers(
    project_root: str,
    asset: str,
    action: str,
    layer_id: str | None = None,
    name: str | None = None,
    visible: bool | None = None,
    opacity: int | None = None,
    order=None,
    expected_sha256: str | None = None,
) -> ToolResult:
    if action not in LAYER_ACTIONS:
        raise InputError(f"unknown action {action!r}; choose from {', '.join(LAYER_ACTIONS)}")
    expected_sha256 = expected_sha256 or None
    project, _ = _open_project(project_root)
    kw = {"expected_sha256": expected_sha256, "actor": AGENT_ACTOR}
    needs_layer = action in ("set", "delete", "duplicate", "merge_down")
    if needs_layer and not layer_id:
        raise InputError(f"action {action!r} needs layer_id=<id>")
    layer = layer_id
    if action == "init":
        res = project.init_layers(asset, base_name=name or "Base", **kw)
    elif action == "set":
        res = project.set_layer_props(asset, layer, layer_name=name,
                                      visible=None if visible is None else bool(visible), opacity=opacity, **kw)
    elif action == "reorder":
        ids = _csv(order)
        if not ids:
            raise InputError("action 'reorder' needs order=[ids bottom -> top] (a list or 'a,b,c')")
        res = project.reorder_layers(asset, ids, **kw)
    elif action == "delete":
        res = project.delete_layer(asset, layer, **kw)
    elif action == "duplicate":
        res = project.duplicate_layer(asset, layer, **kw)
    elif action == "merge_down":
        res = project.merge_layer_down(asset, layer, **kw)
    else:
        res = project.flatten_asset_layers(asset, **kw)
    layers = project.get_layers(asset)
    out = {
        **_layers_report(project, asset, layers),
        "action": action,
        "sha256": res["sha256"],
        "previous_sha256": res["previous_sha256"],
        "entry_id": res["entry_id"],
        "stale": project.is_frames_stale(asset),
    }
    for key in ("layer_id", "index", "merged", "layers_dropped"):
        if key in res:
            out[key] = res[key]
    if needs_layer and "layer_id" not in out:
        out["layer_id"] = layer
    return out, _layers_previews(project, asset, layers)


# --------------------------------------------------------------------------------------------
# Tool schemas
# --------------------------------------------------------------------------------------------

_STR = {"type": "string"}
_OPT_STR = {"type": ["string", "null"]}
_SIZE = {
    "description": "Optional WxH override, as 'WxH' or [W, H] (positive integers; a canvas Mode 8 creates is at "
    "most max_canvas_side per side, see `mode8 schema --section limits`).",
    "anyOf": [{"type": "string"},
              {"type": "array", "items": {"type": "integer", "minimum": 1}, "minItems": 2, "maxItems": 2},
              {"type": "null"}],
}
_PALETTE = {"type": ["string", "null"], "description": "Palette file path or bundled palette name (see mode8://palettes)."}
_STR_OR_LIST = {"anyOf": [{"type": "string"}, {"type": "array", "items": {"type": "string"}}, {"type": "null"}]}
_PROJECT_ROOT = {"type": "string", "description": "Mode 8 project directory (contains mode8.toml)."}
_ASSET = {"type": "string", "description": "Asset name (assets/<name>/)."}
_EMISSIVE = {
    "description": "Which pixels glow in the emission map. Presets: 'auto' (light sources only: flames, lamps, "
    "neon, effects; never cloth, skin, gold trim or lit surfaces), 'neon' (cool neon / magic hues), 'flame' (warm "
    "fire, embers), 'none' (no emission; "
    "must stand alone). Custom: '#rrggbb' colors, as a comma-separated string or a list, optionally unioned "
    "with presets (e.g. 'neon,#ffcc00'). Tune the preset gate with emissive_min_chroma / "
    "emissive_min_lightness and remove colors with emissive_exclude.",
    "anyOf": [{"type": "string"}, {"type": "array", "items": {"type": "string"}}],
    "default": "auto",
}
_EMISSIVE_GATE = {
    "emissive_min_chroma": {"type": "number", "minimum": 0, "default": 0.13,
                            "description": "Minimum OKLab chroma for preset-detected emissive pixels."},
    "emissive_min_lightness": {"type": "number", "minimum": 0, "maximum": 1, "default": 0.58,
                               "description": "Minimum OKLab lightness (0..1) for preset-detected emissive pixels."},
    "emissive_exclude": {**_STR_OR_LIST, "description": "'#rrggbb' colors that never glow (comma-separated "
                         "string or list), e.g. a bright skin or UI color."},
}
_QUALITY = {
    "quality": {"type": "boolean", "default": False,
                "description": "Also run the advisory pixel-art quality checks (orphan pixels, silhouette "
                "jaggies, ramp harmony); warnings never change pass."},
    "quality_rules": {"anyOf": [{"type": "string"},
                                {"type": "array", "items": {"type": "string",
                                                            "enum": ["orphan_pixels", "jaggies", "ramp_harmony"]}},
                                {"type": "null"}],
                      "description": "Subset of quality rules (implies quality): orphan_pixels, jaggies, "
                      "ramp_harmony."},
}
_SHEET_COLS = {"type": "integer", "minimum": 1, "default": 12,
               "description": "Contact sheet columns before wrapping to a new row."}
_LAYER_VISIBLE = {"type": ["boolean", "null"], "description": "Layer visibility (hidden layers are not flattened)."}
_GODOT_PREFIX = {"type": ["string", "null"], "default": None,
                 "description": "How the Godot resources reference their PNGs: null / 'relative' (default) for "
                 "paths relative to each .tres/.tscn, which work at any res:// depth, or a res:// folder the files "
                 "are imported under (e.g. 'res://assets')."}
_BEVEL = {"anyOf": [{"type": "number", "exclusiveMinimum": 0}, {"type": "string", "enum": ["auto"]}],
          "default": "auto", "description": "Normal-map bevel radius in pixels, or 'auto' (from the sprite size)."}
_RELIEF = {"type": "number", "minimum": 0, "maximum": 8, "default": 2.0,
           "description": "Normal-map interior relief from the art's own shading, 0..8 (0 = flat bevel only)."}
_ANIM_LIMIT = {"type": ["integer", "null"], "minimum": 0, "default": None}
_LAYER_OPACITY = {"type": ["integer", "null"], "minimum": 0, "maximum": 255, "description": "Layer opacity 0..255."}


# Mirrors `mode8.starters.TEMPLATES` for the schema enum when the module cannot be imported;
# `tool_project_init` always validates against the real module.
_STARTER_TEMPLATES = ("platformer", "topdown", "isometric", "scifi")


def _starter_templates() -> tuple[str, ...]:
    try:
        from .starters import TEMPLATES
    except ImportError:
        return _STARTER_TEMPLATES
    return tuple(TEMPLATES)


def _schema(props: dict, required: list[str], any_of: list[dict] | None = None) -> dict:
    out = {"type": "object", "properties": props, "required": required, "additionalProperties": False}
    if any_of:  # alternative required sets (one of them must hold)
        out["anyOf"] = any_of
    return out


# Descriptions for parameters whose meaning is the same in every tool (filled in where a tool has none).
_PARAM_DOCS = {
    "out_dir": "Output directory (created if needed).",
    "out": "Output PNG path.",
    "name": "Base name for the written files ([A-Za-z0-9_.-]).",
    "fps": "Animation frame rate.",
    "gif_scale": "Integer upscale of the GIF previews.",
    "seed": "Random seed (same seed, same output).",
    "prefix": "Frame file name prefix (default: the master's file name).",
    "facing": "Direction the master faces (default: the rig's canonical facing).",
    "rig": "Built-in proportional rig (see the mode8://archetypes resource).",
    "kind": "What to make (see the mode8://archetypes resource: tile_kinds).",
    "assets_dir": "Directory of exported pixel-art PNGs to lint (and, with check_anim, frame folders to check).",
    "preset": "ComfyUI preset to check, or 'all'.",
    "respect_pins": "Keep human-pinned pixels (pins.png) from the previous pixels.",
    "limit": "How many entries to return (newest last).",
    "action": "Layer-stack operation.",
    "template": "Starter template to scaffold.",
    "archetype": "Archetype draft to start the asset from (omit for a blank master).",
    "art_type": "Art-type profile recorded in the asset's sidecar.",
}


def _document_params(specs: dict[str, dict]) -> dict[str, dict]:
    for spec in specs.values():
        props = spec["schema"]["properties"]
        for key, prop in list(props.items()):
            if "description" not in prop and key in _PARAM_DOCS:
                # a copy: `prop` may be a shared module-level dict (_STR ...), which must never pick up one
                # parameter's description for every later spec built from it
                props[key] = {**prop, "description": _PARAM_DOCS[key]}
    return specs


def _tool_specs() -> dict[str, dict]:
    return _document_params(_tool_specs_raw())


def _tool_specs_raw() -> dict[str, dict]:
    from .anim import RIGS
    from .drafts import ARCHETYPES
    from .fx import FX_KINDS, FX_MAX_FRAMES, FX_MAX_SIDE, FX_OUTLINES, SPRITE_FX_KINDS, STANDALONE_FX_KINDS
    from .gen import ART_TYPE_ORDER, BG_MODES, PROMPT_MODES
    from .gen import PRESETS as GEN_PRESETS
    from .pixelize import DITHERS, METRICS
    from .engines import ENGINE_FORMATS, EXPERIMENTAL_ENGINE_FORMATS
    from .engines.unity import MAX_PIXELS_PER_UNIT
    from .export import EXPORT_FORMATS
    from .font import FONT_CHARSETS, FONT_EXPORT_FORMATS, MAX_EXPORT_SCALE
    from .tile import TILE_KINDS
    from .autotile import AUTOTILE_FORMATS, EDGE_STYLES, OUTLINE_COLORS
    from .autotile import LAYOUTS as AUTOTILE_LAYOUTS
    from .autotile import TRANSITIONS as AUTOTILE_TRANSITIONS
    from .autotile import VIEWS as AUTOTILE_VIEWS
    from .inpaint import INPAINT_PRESETS
    from .boxes import SCENE_KINDS
    from .lint import GATE_PROFILES
    from .ui import MATERIAL_SLOTS, UI_FORMATS, UI_KINDS, UI_STYLES

    gen_presets = list(GEN_PRESETS)
    engine_list = ", ".join(f"{f} (experimental)" if f in EXPERIMENTAL_ENGINE_FORMATS else f for f in ENGINE_FORMATS)
    return {
        "mode8_draft": {
            "fn": tool_draft,
            "description": "Draw a shaded 1x pose blockout PNG of an archetype (side, top-down, portrait, "
            "isometric or sci-fi, lit from the top left) from the palette's material ramps: the shape guide for "
            "mode8_gen. With source, turn any concept render into a draft instead (background keyed, "
            "cropped, reduced into size, colors quantized). Returns JSON plus a 4x nearest-neighbor preview.",
            "schema": _schema(
                {
                    "archetype": {"type": ["string", "null"], "enum": [*ARCHETYPES, None],
                                  "description": "What to draw (see the mode8://archetypes resource); omit with "
                                  "source."},
                    "out": {**_STR, "description": "Output PNG path."},
                    "palette": _PALETTE,
                    "size": {**_SIZE, "description": "Canvas 'WxH' or [W, H] (default: the archetype's size, e.g. "
                             "knight 64x72; an archetype's Mode 8 1.0 size is drawn natively too). Required with "
                             "source."},
                    "source": {**_OPT_STR, "description": "Concept image to make the draft from (instead of "
                               "an archetype)."},
                    "colors": {"type": ["integer", "null"], "minimum": 1,
                               "description": "With source and no palette: color count (default 16)."},
                    "key_color": {**_OPT_STR, "description": "With source: the image's background color "
                                  "'#rrggbb' (default: measured on its border)."},
                    "pose": {**_OPT_STR, "description": "Draw the archetype in this pose instead of at rest, e.g. "
                             "walk_0, windup, attack, jump, hurt (each archetype's poses: the mode8://archetypes "
                             "resource; default idle)."},
                },
                ["out"],
            ),
        },
        "mode8_gen": {
            "fn": tool_gen,
            "description": "Generate pixel art via a local ComfyUI server: renders N candidates one at a time, "
            "resamples each on its own pixel grid, clusters its colors (onto palette, or an auto palette), gates "
            "it with the quality rules and keeps the best; a draft-guided run cleans each candidate up in a second "
            "pass on the target pixel grid (passes). art_type picks a genre profile (sprite, portrait, isometric, "
            "topdown, scene, icon; terrain tiles are procedural: mode8_tile) for preset/size/background/outline/"
            "colors/tiling defaults; explicit options override it. Returns JSON (native_size, reduction, grid_fit, "
            "passes, sharpness, palette_fit, pose_match, lint_errors with rule names) plus the contact sheet (or "
            "zoomed winner).",
            "schema": _schema(
                {
                    "prompt": {**_STR, "description": "What to draw, in plain words: the subject only (a "
                               "draft-guided prompt is wrapped in the repaint instruction unless prompt_mode='raw')."},
                    "out": {**_STR, "description": "Output PNG path for the winning sprite."},
                    "palette": {**_OPT_STR, "description": "Palette file path or bundled palette name (default: "
                                "an auto palette of the art type's color count)."},
                    "art_type": {"type": ["string", "null"], "enum": [*ART_TYPE_ORDER, None],
                                 "description": "Art-type profile supplying defaults."},
                    "colors": {"type": ["integer", "null"], "minimum": 1,
                               "description": "Color clusters: the auto palette's size, or with palette how many "
                               "clusters map onto it (default: the art type's count: sprite/topdown/icon 16, "
                               "isometric 24, portrait 32, scene 48)."},
                    "metric": {"type": ["string", "null"], "enum": [*METRICS, None],
                               "description": "Color distance for mapping clusters onto palette (default: oklab)."},
                    "dither": {"type": ["string", "null"], "enum": [*DITHERS, None],
                               "description": "Ordered dither, applied only on smooth gradients (default: none)."},
                    "tile_x": {"type": ["boolean", "null"], "description": "Seamless horizontal wrap."},
                    "tile_y": {"type": ["boolean", "null"], "description": "Seamless vertical wrap."},
                    "bg": {"type": ["string", "null"], "enum": [*BG_MODES, None],
                           "description": "Background: 'transparent' (key the backdrop to alpha), 'fill' (key it, "
                           "then fill with the palette's darkest neutral) or 'keep' (the backdrop as drawn). "
                           "Default: from art_type (portrait fill, scene keep, else transparent)."},
                    "passes": {"type": ["integer", "null"], "enum": [1, 2, None],
                               "description": "Render passes: 2 hands the reduced first repaint back to the model "
                               "to clean it up on the target pixel grid (sharper, about 30% slower). Default: 2 "
                               "with a draft, else 1."},
                    "preset": {"type": ["string", "null"], "enum": [*gen_presets, None],
                               "description": "kleinedit repaints a draft, style draws from the prompt alone. "
                               "Default: the art_type preset, else kleinedit."},
                    "draft": {**_OPT_STR, "description": "1x pose draft PNG (required for kleinedit)."},
                    "ref": {**_OPT_STR, "description": "Optional style reference image (kleinedit)."},
                    "size": {**_SIZE, "description": "Target 'WxH' or [W, H]: finer art is reduced to it, never "
                             "upsampled (default: the draft size, else the art type's size, e.g. sprite 64x72)."},
                    "n": {"type": "integer", "minimum": 1, "maximum": MAX_CANDIDATES, "default": 3,
                          "description": "Candidates to render."},
                    "seed": {"type": ["integer", "null"],
                             "description": "Base seed; candidate i uses seed + i (default: random)."},
                    "res": {"type": ["integer", "null"], "minimum": 1, "maximum": MAX_RENDER_RES,
                            "description": "Render resolution: the style preset's render size (default: matched "
                            "to size, about 7 render pixels per art pixel); draft presets: the first-pass canvas "
                            "(default: 512, 768 or 1024 by draft size)."},
                    "prompt_mode": {"type": "string", "enum": list(PROMPT_MODES), "default": "auto",
                                    "description": "auto wraps a draft-guided prompt in the repaint instruction; "
                                    "raw sends it as written."},
                    "min_pose_match": {"type": ["number", "null"], "minimum": 0, "maximum": 1,
                                       "description": "Fail a candidate whose silhouette matches the draft less "
                                       "than this (default: advisory only, reported as pose_match)."},
                    "backend_wait": {"type": ["number", "null"], "minimum": 0,
                                     "description": "Seconds a ComfyUI that stopped answering gets to come back "
                                     "before the run stops, keeping the finished candidates (default 30)."},
                    "outline_black": {"type": ["boolean", "null"],
                                      "description": "null (default): a 1px outline only where the art has none, "
                                      "in its darkest color; true: the same in #000000; false: never."},
                    "sheet": {**_OPT_STR, "description": "Optional contact sheet PNG path."},
                    "keep_candidates": {**_OPT_STR, "description": "Directory to keep all candidates."},
                    "key_color": {"type": ["string", "null"], "default": "auto",
                                  "description": "Key color painted behind the draft: 'auto' (furthest from the "
                                  "palette), a named key candidate, or '#rrggbb'; the real background is measured "
                                  "on each render."},
                    "comfy_url": {**_OPT_STR, "description": "ComfyUI server URL. Default: COMFY_URL, else the "
                                  "comfy_url of the nearest mode8.toml at or above the server's working directory, "
                                  "else http://127.0.0.1:8188."},
                },
                ["prompt", "out"],
            ),
        },
        "mode8_inpaint": {
            "fn": tool_inpaint,
            "description": "Regenerate only a masked region of a master sprite via the local ComfyUI (a draft-locked "
            "repaint of that region), keeping every pixel outside the mask and every pinned pixel byte-identical. "
            "Renders N candidates, composites each into the master, lints them on the master's palette and keeps "
            "the best. Returns JSON (candidates with changed_pixels, lint_errors) plus the contact sheet (or the "
            "zoomed result).",
            "schema": _schema(
                {
                    "master": {**_STR, "description": "Master sprite PNG to edit."},
                    "mask": {**_STR, "description": "Mask PNG of the master's size: opaque or bright pixels are the "
                             "region to regenerate."},
                    "prompt": {**_STR, "description": "What the region should become, e.g. 'golden helmet'."},
                    "palette": {**_STR, "description": "The master's palette: a bundled name (mode8://palettes) or "
                                "a palette file path."},
                    "out": {**_STR, "description": "Output PNG path for the edited sprite."},
                    "pins": {**_OPT_STR, "description": "Optional pin mask PNG: pixels kept exactly, even inside "
                             "the mask."},
                    "preset": {"type": "string", "enum": list(INPAINT_PRESETS), "default": "kleinedit",
                               "description": "ComfyUI workflow preset (draft-locked)."},
                    "n": {"type": "integer", "minimum": 1, "maximum": MAX_CANDIDATES, "default": 3,
                          "description": "Candidates to render."},
                    "seed": {"type": ["integer", "null"],
                             "description": "Base seed; candidate i uses seed + i (default: random)."},
                    "outline_black": {"type": "boolean", "default": True,
                                      "description": "Re-ink the edited region's 1px outer outline in #000000."},
                    "passes": {"type": ["integer", "null"], "enum": [1, 2, None],
                               "description": "Render passes: 2 hands the reduced first repaint back to the model "
                               "to clean it up on the master's pixel grid (default: 2)."},
                    "key_tol": {"type": "integer", "minimum": 0, "maximum": 255, "default": 55,
                                "description": "Chroma-key tolerance for the render's background."},
                    "sheet": {**_OPT_STR, "description": "Optional contact sheet PNG path (original, mask, "
                              "every candidate)."},
                    "keep_candidates": {**_OPT_STR, "description": "Directory to keep every candidate and raw "
                                        "render."},
                    "workflow": {**_OPT_STR, "description": "Custom ComfyUI API workflow JSON template path."},
                    "comfy_url": {**_OPT_STR, "description": "ComfyUI server URL. Default: COMFY_URL, else the "
                                  "comfy_url of the nearest mode8.toml at or above the server's working directory, "
                                  "else http://127.0.0.1:8188."},
                },
                ["master", "mask", "prompt", "palette", "out"],
            ),
        },
        "mode8_icons": {
            "fn": tool_icons,
            "description": "Generate a set of inventory icons that belong together via the local ComfyUI: the first "
            "item is drawn from its words (art type icon), every other one by repainting that first icon, so pixel "
            "size, outline, palette and light carry over; every icon gets the icon gate (one contour, value "
            "steps). Writes <out_dir>/01_<item>.png, 02_<item>.png ... Returns JSON (icons with pass and "
            "failed_rules) plus the sheet (or a strip of the icons).",
            "schema": _schema(
                {
                    "items": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 16,
                              "description": "What each icon shows, in plain words, e.g. ['red potion', 'iron "
                              "sword']."},
                    "out_dir": {**_STR, "description": "Output directory (created if needed)."},
                    "palette": {**_OPT_STR, "description": "Palette file path or bundled palette name (default: an "
                                "auto palette)."},
                    "colors": {"type": ["integer", "null"], "minimum": 1,
                               "description": "Color clusters: the auto palette's size, or with palette how many "
                               "map onto it (default 16)."},
                    "size": {**_SIZE, "description": "Icon 'WxH' or [W, H] (default 32x32)."},
                    "n": {"type": "integer", "minimum": 1, "maximum": MAX_CANDIDATES, "default": 2,
                          "description": "Candidates per icon."},
                    "seed": {"type": ["integer", "null"], "description": "Base seed (default: random)."},
                    "sheet": {**_OPT_STR, "description": "Optional PNG: one zoomed row of every icon."},
                    "keep_candidates": {"type": "boolean", "default": False,
                                        "description": "Keep every candidate under <out_dir>/candidates/."},
                    "comfy_url": {**_OPT_STR, "description": "ComfyUI server URL. Default: COMFY_URL, else the "
                                  "comfy_url of the nearest mode8.toml at or above the server's working directory, "
                                  "else http://127.0.0.1:8188."},
                },
                ["items", "out_dir"],
            ),
        },
        "mode8_anim": {
            "fn": tool_anim,
            "description": "Generate zero-boiling, pixel-locked animation frames from an approved master sprite "
            "using a built-in rig or a JSON rig file: skeleton rigs move real limb parts (head and torso stay "
            "pixel-identical), blob squashes and stretches. Animations carry fps, loop and, when frames are held "
            "longer, per-frame durations in ticks. The report says the rig method (keyframes / bands / custom), "
            "the matched archetype and the fit (iou, mode). Returns JSON plus the animation strip.",
            "schema": _schema(
                {
                    "master": {**_STR, "description": "Master sprite PNG."},
                    "out_dir": _STR,
                    "rig": {"type": ["string", "null"], "enum": [*RIGS, None]},
                    "rig_file": {**_OPT_STR, "description": "Custom JSON rig spec (overrides rig)."},
                    "archetype": {"type": ["string", "null"], "enum": [*ARCHETYPES, None],
                                  "description": "The draft archetype the master was made from (e.g. knight_right): "
                                  "the rig's limbs are placed from it instead of fitted to the silhouette."},
                    "prefix": {**_OPT_STR, "description": "Frame file name prefix (default: the master's file name; "
                               "the asset name for assets/<name>/master.png)."},
                    "facing": {"type": ["string", "null"], "enum": ["left", "right", None]},
                    "frames": {**_STR_OR_LIST, "description": "Frame or animation names, e.g. 'idle,walk'."},
                    "sheet": {**_OPT_STR, "description": "Optional zoomed animation strip PNG path."},
                    "sheet_cols": _SHEET_COLS,
                },
                ["master", "out_dir"],
            ),
        },
        "mode8_tile": {
            "fn": tool_tile,
            "description": "Generate a deterministic terrain tile (top-down or side view, seamless variants), prop, "
            "weapon, or HUD portrait, colored from the palette's named material ramps. Returns JSON plus a zoomed "
            "preview.",
            "schema": _schema(
                {
                    "kind": {"type": "string", "enum": list(TILE_KINDS)},
                    "out": _STR,
                    "palette": _PALETTE,
                    "size": _SIZE,
                    "source": {**_OPT_STR, "description": "Source sprite PNG (required for hud_portrait)."},
                    "variant": {"type": "integer", "minimum": 0, "default": 0,
                                "description": "Terrain and side-view kinds: which variant to draw (every variant "
                                "tiles seamlessly with every other)."},
                    "variants": {"type": "integer", "minimum": 1, "maximum": 64, "default": 1,
                                 "description": "Terrain and side-view kinds: write this many variants (<out>.png, "
                                 "<out>_v1.png, ...); terrain variants are weighted calm / light / feature (the "
                                 "report's weights)."},
                    "outline_black": {"type": "boolean", "default": False,
                                      "description": "Props: draw the 1px contour in #000000 instead of the "
                                      "palette's darkest color."},
                    "shadow": {"type": "boolean", "default": False,
                               "description": "Props (trees, rocks, chests ...): also write a contact-shadow decal "
                               "<out>_shadow.png to place under the prop at the same top-left."},
                },
                ["kind", "out"],
            ),
        },
        "mode8_autotile": {
            "fn": tool_autotile,
            "description": "Generate a blob autotile terrain set from a tile kind (grass, brick, ground_top ...) or a "
            "base tile PNG: 16 tiles (blob16, sides) or 47 (blob47, sides and inner corners) with per-terrain "
            "edges, plus a Godot 4 TileSet (one terrain with peering bits, a physics layer) and a Tiled .tsx. "
            "Returns JSON (sheet, tile_count, seam and pixel lint) plus a zoomed preview of the sheet.",
            "schema": _schema(
                {
                    "source": {**_STR, "description": "A tile kind (see the mode8://archetypes resource: "
                               "tile_kinds), a two-terrain transition (" + ", ".join(AUTOTILE_TRANSITIONS) + ": the "
                               "first terrain over the second) or a base tile PNG path."},
                    "out_dir": _STR,
                    "name": {**_STR, "default": "terrain",
                             "description": "Base name for the written files ([A-Za-z0-9_.-])."},
                    "palette": _PALETTE,
                    "layout": {"type": "string", "enum": list(AUTOTILE_LAYOUTS), "default": "blob16",
                               "description": "blob16: 16 tiles, 4-neighbor; blob47: 47 tiles with inner corners."},
                    "formats": {**_STR_OR_LIST, "default": ",".join(AUTOTILE_FORMATS),
                                "description": "Extra exports: " + ", ".join(AUTOTILE_FORMATS) + " (the sheet, its "
                                "JSON and the base tile are always written)."},
                    "godot_res_prefix": _GODOT_PREFIX,
                    "border_px": {"type": "integer", "minimum": 0, "default": 2,
                                  "description": "Edge bevel width inside the contour, in pixels."},
                    "style": {"type": "string", "enum": list(EDGE_STYLES), "default": "auto",
                              "description": "Edge style: grass (blade overhang and cast shadow), dirt "
                              "(crumbling), water (foam line, 2 frames), curb (cobble curb stones), organic, masonry "
                              "(brick), plain; auto picks it from the kind."},
                    "view": {"type": ["string", "null"], "enum": [*AUTOTILE_VIEWS, None],
                             "description": "top: edges on all sides; side: a platformer ground with a lip on top "
                             "(default: side for ground_top / ground_fill, else top)."},
                    "outline_color": {"type": "string", "enum": list(OUTLINE_COLORS), "default": "dark",
                                      "description": "Edge contour: dark (the terrain's darkest color) or black."},
                    "size": {**_SIZE, "description": "Tile size for a tile kind, 'WxH' or [W, H] (default: the "
                             "kind's size)."},
                    "variant": {"type": "integer", "minimum": 0, "default": 0,
                                "description": "Which terrain variant the interior tiles use."},
                    "interior_variants": {"type": ["integer", "null"], "minimum": 1, "maximum": 16,
                                          "description": "Tile kinds: interchangeable interior tiles in the sheet, "
                                          "scattered by Godot and Tiled with the variants' weights (default: 8 "
                                          "weighted variants for organic terrain such as grass, dirt and water; "
                                          "else 2 for blob47, 1 for blob16)."},
                    "physics": {"type": "boolean", "default": True,
                                "description": "Godot: a physics layer with one collision polygon per tile."},
                    "occluders": {"type": "boolean", "default": False,
                                  "description": "Godot: also a light-occlusion layer."},
                },
                ["source", "out_dir"],
            ),
        },
        "mode8_export": {
            "fn": tool_export,
            "description": "Pack sprite frames into an atlas + JSON, a Godot SpriteFrames .tres, and a preview GIF, "
            "and/or engine exports for PixiJS, Phaser 3, LOVE2D, CSS sprites, an indexed palette PNG, or Unity "
            "(experimental); per-frame durations (ticks) are honored by every format. With project_root + asset "
            "(instead of inputs) it exports that project asset: its frames, recorded animation timing and edited "
            "boxes, into godot/art/<asset> (godot, godot_scene) in a Godot starter, else exports/<asset>. Returns "
            "JSON plus the atlas image.",
            "schema": _schema(
                {
                    "inputs": {
                        "description": "Directory, glob, file prefix, a single PNG, or a list of PNG paths "
                        "(required unless project_root + asset).",
                        "anyOf": [{"type": "string"}, {"type": "array", "items": {"type": "string"}}, {"type": "null"}],
                    },
                    "out_dir": {**_OPT_STR, "description": "Output directory (created if needed; required unless "
                                "project_root + asset, whose default is godot/art/<asset> or exports/<asset>)."},
                    "project_root": {**_OPT_STR, "description": "With asset: the Mode 8 project the asset is in."},
                    "asset": {**_OPT_STR, "description": "With project_root: export this project asset (assets/"
                              "<asset>/) instead of inputs."},
                    "name": {"type": ["string", "null"], "default": None,
                             "description": "Base name for the written files (default: sprite; a project asset: "
                             "its name)."},
                    "formats": {
                        "anyOf": [{"type": "string"},
                                  {"type": "array", "minItems": 1, "items": {"type": "string", "enum": list(EXPORT_FORMATS)}},
                                  {"type": "null"}],
                        "description": "Comma-separated string or list of: atlas,godot,gif,godot_scene,normal,"
                        "emission (godot_scene: .tscn with pivot + per-frame hit/hurt boxes; normal: normal-map atlas "
                        "+ CanvasTexture; emission: emission atlas + shader) and the engine formats "
                        f"{engine_list} (pixi: <name>_pixi.json; phaser: <name>_phaser_atlas.json (atlas + per-frame anchor) + <name>_phaser_anims.json; "
                        "love2d: <name>.lua; css: <name>.css + <name>_demo.html; indexed: <name>_indexed.png + "
                        "<name>.hex; unity: <name>_atlas.png.meta + <name>_<anim>.anim clips + <name>.controller; "
                        "love2d also writes the mode8_sprite.lua runtime). Default: atlas,godot,gif (a project asset "
                        "in a Godot starter: godot,godot_scene).",
                        "default": None,
                    },
                    "extrude": {"type": "integer", "minimum": 0, "maximum": MAX_EXTRUDE, "default": 0,
                                "description": "Repeat each frame's edge pixels this far around it in the atlas, so "
                                "filtering or rounding never samples a neighbour."},
                    "power_of_two": {"type": "boolean", "default": False,
                                     "description": "Round the atlas sides up to powers of two."},
                    "box_overrides": {"anyOf": [{"type": "string"}, {"type": "object"}, {"type": "null"}],
                                      "description": "godot_scene: hand-edited hurt/hit/body boxes over the computed "
                                      "ones: a Studio boxes.json path or its document {schema: 'mode8.boxes/1', "
                                      "body?, frames: {frame: {hurtbox?, hitbox?}}} (absent = computed, null = none; "
                                      "default: computed, a project asset: its boxes.json)."},
                    "fps": {"type": "integer", "minimum": 1, "maximum": MAX_FPS, "default": 8},
                    "gif_scale": {"type": "integer", "minimum": 1, "maximum": MAX_SCALE, "default": 4},
                    "parts": {**_OPT_STR, "description": "Optional indexed part map PNG (refines boxes and maps)."},
                    "bevel": _BEVEL,
                    "relief": _RELIEF,
                    "levels": {"type": "integer", "minimum": 0, "default": 8,
                               "description": "Normal-map quantization levels (0 = unquantized)."},
                    "strength": {"type": "number", "minimum": 0, "default": 2.0,
                                 "description": "Normal-map strength."},
                    "emissive": {**_EMISSIVE},
                    "master": {**_OPT_STR, "description": "Optional master PNG the part map was painted on "
                               "(refines godot_scene boxes)."},
                    "facing": {"type": ["string", "null"], "enum": ["left", "right", None],
                               "description": "Sprite facing (refines godot_scene hitbox detection)."},
                    "scene_kind": {"type": "string", "enum": list(SCENE_KINDS), "default": "auto",
                                   "description": "godot_scene root: character (CharacterBody2D, body fitted to the "
                                   "feet), static (StaticBody2D) or sprite (no physics); auto picks from the "
                                   "animations."},
                    "actor_script": {"type": "boolean", "default": True,
                                     "description": "godot_scene character: write and attach mode8_actor.gd."},
                    "gif_transparent": {"type": "boolean", "default": False,
                                        "description": "GIFs keep the sprite's transparency (default: a solid "
                                        "backdrop). gif writes <name>_<anim>.gif per animation and <name>.gif "
                                        "(the idle or first loop)."},
                    "godot_res_prefix": _GODOT_PREFIX,
                    **_EMISSIVE_GATE,
                    "palette": {**_PALETTE, "description": "Palette file path or bundled palette name for the "
                                "engine formats (indexed: the exact color table; default: the frames' own colors)."},
                    "pixels_per_unit": {"type": ["integer", "null"], "minimum": 1, "maximum": MAX_PIXELS_PER_UNIT,
                                        "description": "Engine option pixels_per_unit for unity: an integral "
                                        f"number 1..{MAX_PIXELS_PER_UNIT} (32 or 32.0; default 16)."},
                    "guid_namespace": {**_OPT_STR, "description": "Engine option guid_namespace for unity: seeds "
                                       "the .meta GUIDs (e.g. the project name) so exports from different projects "
                                       "do not collide. Default: none."},
                    "animations": {
                        "type": ["object", "null"],
                        "description": "Animations {anim: {frames: [frame names], fps: positive number, loop: "
                        "bool, durations?: [ticks per frame]}} (e.g. a project asset's frames.animations, as Studio "
                        "exports it; durations hold a frame for that many ticks of fps). Default: the mode8 anim "
                        "timing sidecar beside the frames, else inferred from the frame names.",
                        "additionalProperties": {
                            "anyOf": [
                                {"type": "object", "properties": {
                                    "frames": {"type": "array", "items": {"type": "string"}},
                                    "fps": {"type": "number", "exclusiveMinimum": 0},
                                    "loop": {"type": "boolean"},
                                    "durations": {"type": "array", "items": {"type": "integer", "minimum": 1,
                                                                             "maximum": 1000}}},
                                 "required": ["frames"]},
                                {"type": "array", "items": {"type": "string"}},
                            ],
                        },
                    },
                },
                [],
            ),
        },
        "mode8_maps": {
            "fn": tool_maps,
            "description": "Generate 2D lighting maps for sprite frames: a palette-quantized normal map (Godot "
            "CanvasTexture-ready) and an emission map for glowing parts (eyes, visors, flames). Returns JSON plus "
            "an inline preview of the written maps.",
            "schema": _schema(
                {
                    "inputs": {
                        "description": "Sprite PNG, directory of PNGs, or a list of PNG paths.",
                        "anyOf": [{"type": "string"}, {"type": "array", "items": {"type": "string"}}],
                    },
                    "out_dir": _STR,
                    "parts": {**_OPT_STR, "description": "Optional indexed part map PNG."},
                    "bevel": _BEVEL,
                    "relief": _RELIEF,
                    "strength": {"type": "number", "minimum": 0, "default": 2.0, "description": "Normal strength."},
                    "levels": {"type": "integer", "minimum": 0, "default": 8,
                               "description": "Normal quantization levels (0 = unquantized)."},
                    "emissive": {**_EMISSIVE},
                    "name": {**_OPT_STR, "description": "Base name for the written files: <name>_n.png / "
                             "<name>_e.png for a single sprite, <name>_<stem>_n.png / _e.png per sprite when the "
                             "inputs hold several (default: each sprite's own stem)."},
                    **_EMISSIVE_GATE,
                },
                ["inputs", "out_dir"],
            ),
        },
        "mode8_import": {
            "fn": tool_import,
            "description": "Import existing art into a Mode 8 project as a new asset (journaled as 'agent'): a "
            "PNG sprite sheet/strip (auto-detected square strips, cell_size, or a cols x rows grid with "
            "margin/spacing), a directory of frame PNGs, or an .ase/.aseprite file (tags become animations). "
            "Initializes mode8.toml when missing and extracts palettes/<name>.gpl unless an existing palette is "
            "given. Returns JSON plus the master and frame-strip previews.",
            "schema": _schema(
                {
                    "source": {**_STR, "description": "Sprite sheet PNG, directory of frame PNGs, or .ase/.aseprite file."},
                    "project_root": {**_STR, "description": "Mode 8 project directory (auto-initialized if needed)."},
                    "name": {**_STR, "description": "New asset name (assets/<name>/)."},
                    "cell_size": {**_SIZE, "description": "Sheet cell size, as 'WxH' or [W, H]."},
                    "cols": {"type": ["integer", "null"], "minimum": 1, "description": "Sheet grid columns."},
                    "rows": {"type": ["integer", "null"], "minimum": 1, "description": "Sheet grid rows."},
                    "margin": {"type": "integer", "minimum": 0, "default": 0, "description": "Sheet border margin."},
                    "spacing": {"type": "integer", "minimum": 0, "default": 0, "description": "Pixels between cells."},
                    "keep_empty": {"type": "boolean", "default": False,
                                   "description": "Keep fully transparent sheet cells."},
                    "frame_names": {**_STR_OR_LIST, "description": "One name per imported frame, e.g. 'idle,walk_0'."},
                    "palette": {**_OPT_STR, "description": "Existing project or bundled palette name; otherwise a "
                                "palette is extracted from the art."},
                    "master_frame": {**_OPT_STR, "description": "Frame used as master (default: idle, else first)."},
                    "fps": {"type": "integer", "minimum": 1, "maximum": MAX_FPS, "default": 8,
                            "description": "Animation fps for PNG sources (Aseprite files keep their own timing)."},
                    "art_type": {"type": ["string", "null"], "enum": [*ART_TYPE_ORDER, None],
                                 "description": "Art-type profile recorded in the sidecar."},
                    "layers": {"type": "string", "enum": ["flatten", "keep"], "default": "flatten",
                               "description": "Aseprite sources: 'keep' turns the master frame's layers into the "
                               "asset's layer stack (layers/layers.json); 'flatten' imports composited pixels only."},
                },
                ["source", "project_root", "name"],
            ),
        },
        "mode8_lint": {
            "fn": tool_lint,
            "description": "Lint a sprite against the pixel-art contract (binary alpha, size, palette, colors, "
            "facing, interior black) with its pose match against a draft (advisory unless min_pose_match); "
            "art_type adds the measured quality-bar rules (grid, orphan_ratio, color_budget, key_residue, "
            "frame_border, double_outline, subject_fill, ...). Errors carry a `rule` name and structured `pixels` "
            "[[x, y], ...]. fix=True auto-repairs alpha, stray islands and off-palette pixels first (writes `out` "
            "or in place).",
            "schema": _schema(
                {
                    "sprite": {**_STR, "description": "Sprite PNG to check."},
                    "size": {**_SIZE, "description": "Expected 'WxH' or [W, H] (default: not checked)."},
                    "palette": _PALETTE,
                    "draft": {**_OPT_STR, "description": "Draft PNG the silhouette is compared against "
                              "(metrics.pose_match)."},
                    "min_pose_match": {"type": ["number", "null"], "minimum": 0, "maximum": 1,
                                       "description": "Fail when pose_match is below this (needs draft; default: "
                                       "advisory only)."},
                    "art_type": {"type": ["string", "null"], "enum": [*GATE_PROFILES, None],
                                 "description": "Apply the quality-bar rules of this art type."},
                    "dither_ok": {"type": "boolean", "default": False,
                                  "description": "With art_type: an ordered-dither pattern is intended (skip the "
                                  "dither rule)."},
                    "max_colors": {"type": ["integer", "null"], "minimum": 1,
                                   "description": "Maximum distinct opaque colors."},
                    "check_interior_black": {"type": "boolean", "default": False,
                                             "description": "Fail on #000000 inside the sprite's interior."},
                    "fix": {"type": "boolean", "default": False,
                            "description": "Repair alpha, stray islands and off-palette pixels before linting."},
                    "out": {**_OPT_STR, "description": "Output path for fix=True (defaults to overwriting sprite)."},
                    **_QUALITY,
                },
                ["sprite"],
            ),
        },
        "mode8_pixelize": {
            "fn": tool_pixelize,
            "description": "Pixelize an image on its own pixel grid (the pipeline mode8_gen uses): detect the grid, "
            "resample one color per art pixel, key a background (bg='transparent', or the image's own transparency), "
            "cluster colors in OKLab onto palette (or an auto palette) and reduce to size when the art is finer "
            "(never upsampled). Returns JSON (block, native_size, reduction, grid_fit, palette_fit) plus a zoomed "
            "preview.",
            "schema": _schema(
                {
                    "source": {**_STR, "description": "Image to pixelize."},
                    "out": {**_STR, "description": "Output PNG path."},
                    "size": {**_SIZE, "description": "Target 'WxH' or [W, H] (default: the detected art-pixel grid)."},
                    "palette": _PALETTE,
                    "colors": {"type": ["integer", "null"], "minimum": 1,
                               "description": "Color clusters: the auto palette's size, or with palette how many "
                               "clusters map onto it (default 16)."},
                    "bg": {"type": ["string", "null"], "enum": ["transparent", None],
                           "description": "'transparent': key the background measured on the image border to "
                           "alpha (default: keep the image's own transparency, if any)."},
                    "metric": {"type": "string", "enum": list(METRICS), "default": "oklab",
                               "description": "Color distance for mapping clusters onto palette."},
                    "dither": {"type": "string", "enum": list(DITHERS), "default": "none",
                               "description": "Ordered dither, applied only on smooth gradients."},
                    "despill": {"type": "boolean", "default": True,
                                "description": "Strip key-blended edge pixels of a keyed background before "
                                "clustering, as mode8_gen does; false keeps them."},
                },
                ["source", "out"],
            ),
        },
        "mode8_doctor": {
            "fn": tool_doctor,
            "description": "Check ComfyUI reachability, required node classes and installed models per preset. "
            "Returns a JSON readiness report (`pass` summarizes it: reachable and every checked preset ready).",
            "schema": _schema(
                {
                    "comfy_url": {**_OPT_STR, "description": "Default: COMFY_URL, else the comfy_url of the nearest "
                                  "mode8.toml at or above the server's working directory, else http://127.0.0.1:8188."},
                    "preset": {"type": "string", "enum": ["all", *GEN_PRESETS], "default": "all"},
                },
                [],
            ),
        },
        "mode8_verify": {
            "fn": tool_verify,
            "description": "Verify an exported asset folder against the pixel-art contract and optionally run a "
            "headless Godot sprite-tracking probe. Returns a JSON verification report.",
            "schema": _schema(
                {
                    "assets_dir": _OPT_STR,
                    "palette": _PALETTE,
                    "godot_project": {**_OPT_STR, "description": "Godot 4 project directory for the live "
                                      "probe (with probe_scene)."},
                    "probe_scene": {**_OPT_STR, "description": "Godot probe scene that prints 'SYNC_CHECK "
                                    "dx=<float>' (with godot_project)."},
                    "max_dx": {"type": "number", "default": 2.5,
                               "description": "Max allowed sprite-to-actor drift of the probe, in pixels."},
                    "render_scene": {**_OPT_STR, "description": "With godot_project: render this scene "
                                     "(res://...tscn) headless and check the frame (report godot_render)."},
                    "render_golden": {**_OPT_STR, "description": "With render_scene: PNG the rendered frame must "
                                      "match."},
                    "render_frame": {"type": "integer", "minimum": 0, "default": 30,
                                     "description": "With render_scene: frame to capture, at 60 fps."},
                    "render_max_diff": {"type": "integer", "minimum": 0, "default": 0,
                                        "description": "With render_golden: pixels allowed to differ."},
                    "check_anim": {"type": "boolean", "default": False,
                                   "description": "Also check every frame subdirectory of assets_dir (found "
                                   "recursively) for foot drift / bbox jitter. Requires assets_dir."},
                    "include_root": {"type": "boolean", "default": False,
                                     "description": "With check_anim: also treat loose PNGs directly in assets_dir "
                                     "as one animation (off by default: root sprites are usually unrelated)."},
                    "max_foot_drift": {**_ANIM_LIMIT, "description": "With check_anim: max foot-line drift in "
                                       "pixels (default null: scaled with the frame height, 2 px up to 36 px tall)."},
                    "max_bbox_jitter": {**_ANIM_LIMIT, "description": "With check_anim: max bbox size/center "
                                        "jitter in pixels (default null: scaled with the frame height, 4 px up to "
                                        "36 px tall)."},
                    **_QUALITY,
                },
                [],
            ),
        },
        "mode8_check_animation": {
            "fn": tool_check_animation,
            "description": "Deterministic animation stability check: per-frame opaque bbox, foot-plant (bottom "
            "row) drift, horizontal center drift and bbox size jitter vs the idle (or first) frame, with an exact "
            "integer suggested_offset [dx, dy] that re-plants each frame. Returns JSON plus a frame strip.",
            "schema": _schema(
                {
                    "frames": {
                        "description": "Directory of PNG frames (natural-sorted) or a list of PNG paths in order.",
                        "anyOf": [{"type": "string"}, {"type": "array", "items": {"type": "string"}, "minItems": 1}],
                    },
                    "max_foot_drift": {**_ANIM_LIMIT, "description": "Max foot-line drift in pixels (default "
                                       "null: scaled with the frame height, 2 px up to 36 px tall)."},
                    "max_bbox_jitter": {**_ANIM_LIMIT, "description": "Max bbox size/center jitter in pixels "
                                        "(default null: scaled with the frame height, 4 px up to 36 px tall)."},
                },
                ["frames"],
            ),
        },
        "mode8_recolor": {
            "fn": tool_recolor,
            "description": "Palette-swap sprites (enemy variants, team colors). Without color_map, source colors "
            "(source_palette, default: the sprites' own opaque non-black colors) are grouped into hue/neutral ramps "
            "and mapped ramp-to-ramp onto target_palette, keeping each color's relative lightness; an explicit color_map wins. "
            "The #000000 outline and alpha are untouched. Outputs keep their filename stem, suffixed _<name> when "
            "name is given. Returns JSON plus a recolored strip.",
            "schema": _schema(
                {
                    "inputs": {
                        "description": "A directory of PNGs, a single PNG, or a list of PNG paths/directories.",
                        "anyOf": [{"type": "string"}, {"type": "array", "items": {"type": "string"}}],
                    },
                    "out_dir": _STR,
                    "source_palette": _PALETTE,
                    "target_palette": _PALETTE,
                    "color_map": {
                        "description": "Explicit {'#rrggbb': '#rrggbb'} map (or its JSON string).",
                        "anyOf": [{"type": "object", "additionalProperties": {"type": "string"}},
                                  {"type": "string"}, {"type": "null"}],
                    },
                    "name": {**_OPT_STR, "description": "Optional output suffix: <stem>_<name>.png "
                             "([A-Za-z0-9_.-], starting alphanumeric); with shader, also the shader files' base "
                             "name (default: sprite)."},
                    "shader": {"type": "boolean", "default": False,
                               "description": "Also write a Godot 4 palette-swap shader + lookup texture + "
                               "ShaderMaterial (<name>_palette_swap.gdshader, <name>_palettes.png, "
                               "<name>_palette_swap.tres), like `mode8 recolor --shader`."},
                    "variants": {
                        "description": "With shader: the variant palettes, as 'name=palette,...' (the CLI "
                        "--variants syntax) or {name: palette} (default: the target_palette).",
                        "anyOf": [{"type": "string"},
                                  {"type": "object", "additionalProperties": {"type": "string"}},
                                  {"type": "null"}],
                    },
                    "godot_res_prefix": {**_GODOT_PREFIX, "description": "With shader: "
                                         + _GODOT_PREFIX["description"]},
                },
                ["inputs", "out_dir"],
            ),
        },
        "mode8_fx": {
            "fn": tool_fx,
            "description": "Generate deterministic, palette-locked pixel-art effect animations as frame PNGs plus "
            "an optional sheet. Sprite-derived kinds (need source): " + ", ".join(SPRITE_FX_KINDS) + ". Standalone "
            "kinds: " + ", ".join(STANDALONE_FX_KINDS) + ". Returns JSON plus the sheet or strip.",
            "schema": _schema(
                {
                    "kinds": {
                        "description": "Effect kind(s): a comma list like 'impact,sparkle' or an array.",
                        "anyOf": [{"type": "string"},
                                  {"type": "array", "items": {"type": "string", "enum": list(FX_KINDS)}}],
                    },
                    "out_dir": _STR,
                    "source": {**_OPT_STR, "description": "Source sprite PNG (required for sprite-derived kinds)."},
                    "palette": _PALETTE,
                    "frame_count": {"type": ["integer", "null"], "minimum": 1, "maximum": FX_MAX_FRAMES,
                                    "default": None, "description": "Frames per effect (default: 8 for standalone "
                                    "effects, 6 for sprite effects)."},
                    "outline": {"type": "string", "enum": list(FX_OUTLINES), "default": "ramp",
                                "description": "Standalone effects' contour: 'ramp' (the effect's darkest ramp "
                                "tone), 'black' (#000000) or 'none'."},
                    "size": {**_SIZE, "description": f"Canvas WxH for standalone kinds (5..{FX_MAX_SIDE} per side)."},
                    "seed": {"type": "integer", "default": 0},
                    "prefix": {**_OPT_STR, "description": "Frame file name prefix put before the effect name: "
                               "<prefix>_<effect>_00.png ([A-Za-z0-9_.-], no '..'; default: none)."},
                    "sheet": {**_OPT_STR, "description": "Optional sheet PNG path."},
                    "sheet_cols": _SHEET_COLS,
                },
                ["kinds", "out_dir"],
            ),
        },
        "mode8_ui": {
            "fn": tool_ui,
            "description": "Generate a deterministic palette-locked 9-slice UI kit (dialog_box, panel, button with "
            "normal/hover/pressed/disabled states, slot_frame, health_bar frame/fill, checkbox and radio icons, "
            "slider, tabs, tooltip, cursor) in a style colored from the palette's material ramps, with label colors "
            "that reach 4.5:1 on their surface, plus a JSON manifest with 9-slice margins and Godot StyleBoxTexture "
            "+ Theme .tres files (crisp under any filter, with the pixel font, a focus ring, a health-bar scene and a "
            "preview scene). With source + margins, re-export a hand-edited piece PNG under the kit's names instead. "
            "Returns JSON plus the preview, the contact sheet or a strip of the pieces.",
            "schema": _schema(
                {
                    "out_dir": _STR,
                    "kinds": {**_STR_OR_LIST, "default": "all",
                              "description": f"'all' (default), or UI kinds as a comma-separated string or list: "
                              f"{', '.join(UI_KINDS)} (button emits every state, health_bar its frame and fill). "
                              "An empty value is an error. With source, name the single piece key instead "
                              "(e.g. 'panel', 'button_hover')."},
                    "palette": _PALETTE,
                    "style": {"type": "string", "enum": list(UI_STYLES),
                              "description": "Generated kit style (omitted: bevel; not used with source)."},
                    "name": {"type": "string", "default": "ui", "description": "Base file name ([A-Za-z0-9_.-])."},
                    "formats": {"anyOf": [{"type": "string"},
                                          {"type": "array", "minItems": 1,
                                           "items": {"type": "string", "enum": list(UI_FORMATS)}},
                                          {"type": "null"}],
                                "default": ",".join(UI_FORMATS),
                                "description": f"Outputs, any of {', '.join(UI_FORMATS)}."},
                    "size": {**_SIZE, "description": f"Optional 'WxH' or [W, H] override for every requested "
                             f"kind, each side 1..{UI_MAX_SIDE} (not used with source)."},
                    "source": {**_OPT_STR, "description": "Hand-edited piece PNG to re-export (requires margins; "
                               "size and style must be omitted)."},
                    "margins": {
                        "description": "9-slice margins for source: 'L,T,R,B', [L, T, R, B] or "
                        "{left, top, right, bottom} (non-negative integers).",
                        "anyOf": [
                            {"type": "string"},
                            {"type": "array", "items": {"type": "integer", "minimum": 0}, "minItems": 4, "maxItems": 4},
                            {"type": "object", "properties": {k: {"type": "integer", "minimum": 0}
                                                              for k in ("left", "top", "right", "bottom")},
                             "required": ["left", "top", "right", "bottom"], "additionalProperties": False},
                            {"type": "null"},
                        ],
                    },
                    "sheet": {**_OPT_STR, "description": "Optional labeled contact sheet PNG path."},
                    "godot_res_prefix": _GODOT_PREFIX,
                    "font": {**_OPT_STR, "default": "builtin",
                             "description": "Theme font: 'builtin' (writes <name>_font.png/.fnt, a white tint mask "
                             "the theme colors), 'none' / null, or a BMFont .fnt path to wire in."},
                    "materials": {"anyOf": [{"type": "object", "properties": {k: {"type": "string"}
                                                                                for k in MATERIAL_SLOTS},
                                             "additionalProperties": False},
                                            {"type": "string"}, {"type": "null"}],
                                  "description": "Override the style's material ramps per slot "
                                  f"({', '.join(MATERIAL_SLOTS)}): {{'body': 'stone', 'accent': 'gold'}} or "
                                  "'body=stone,accent=gold' (material names: mode8.ramps.MATERIALS)."},
                    "studs": {"type": "boolean", "default": False,
                              "description": "bevel style: add the corner stud plates to dialogs and panels."},
                    "outline_black": {"type": "boolean", "default": False,
                                      "description": "Draw the outer contour in #000000 (default: the palette's "
                                      "darkest color)."},
                    "preview": {**_OPT_STR, "description": "Also render a mock screen of the kit (dialog, buttons, "
                                "checkbox, slider, tabs, tooltip, with text) to this PNG; the report measures label "
                                "centring and contrast."},
                    "preview_scale": {"type": "integer", "minimum": 1, "maximum": MAX_SCALE, "default": 3,
                                      "description": "With preview: integer zoom of the mock screen."},
                },
                ["out_dir"],
            ),
        },
        "mode8_font": {
            "fn": tool_font,
            "description": "Export the built-in 5x9 pixel font (95 printable ASCII glyphs, 7 px caps, 2 px "
            "descenders, proportional with tabular digits) as an AngelCode BMFont text .fnt + PNG atlas + JSON "
            "metrics, with optional outline / drop shadow and integer scale. Output is byte-deterministic. Returns "
            "JSON (size = the Godot font size that draws it 1:1) plus the atlas image.",
            "schema": _schema(
                {
                    "out_dir": _STR,
                    "name": {"type": "string", "default": "font", "description": "Base file name ([A-Za-z0-9_.-])."},
                    "color": {"type": "string", "default": "#ffffff", "description": "Glyph color '#rrggbb'."},
                    "outline": {**_OPT_STR, "description": "Optional outline color '#rrggbb'."},
                    "shadow": {**_OPT_STR, "description": "Optional drop-shadow color '#rrggbb'."},
                    "scale": {"type": "integer", "minimum": 1, "maximum": MAX_EXPORT_SCALE, "default": 1,
                              "description": f"Integer scale 1..{MAX_EXPORT_SCALE}; an integral number such as 2 or "
                              "2.0."},
                    "formats": {"anyOf": [{"type": "string"},
                                          {"type": "array", "minItems": 1,
                                           "items": {"type": "string", "enum": list(FONT_EXPORT_FORMATS)}},
                                          {"type": "null"}],
                                "default": ",".join(FONT_EXPORT_FORMATS),
                                "description": f"Outputs, any of {', '.join(FONT_EXPORT_FORMATS)} (an empty "
                                "selection is an error; omit for all)."},
                    "mono": {"type": "boolean", "default": False,
                             "description": "Monospaced: every glyph advances the same width (default: "
                             "proportional)."},
                    "charset": {"type": "string", "enum": list(FONT_CHARSETS), "default": "latin1",
                                "description": "Glyphs to export: 'latin1' (ASCII plus the Latin-1 letters and "
                                "signs, 191 glyphs) or 'ascii' (95)."},
                    "kern": {"type": "boolean", "default": True,
                             "description": "Write the kerning pairs (AV, To, Yo ...) into the .fnt."},
                },
                ["out_dir"],
            ),
        },
        "mode8_compose_vn": {
            "fn": tool_compose_vn,
            "description": "Deterministically composite a visual novel / PC-98 cutscene on CPU: backdrop + optional "
            "transparent character bust (auto-clipped cleanly at the dialog box) + 9-slice UI dialog box + "
            "pixel-measured word-wrapped dialogue + optional palette lock and lint.",
            "schema": _schema(
                {
                    "backdrop": {**_STR, "description": "Backdrop scene PNG path (sets canvas size)."},
                    "out": {**_STR, "description": "Output scene PNG path."},
                    "bust": {**_OPT_STR, "description": "Optional transparent character bust PNG path."},
                    "bust_align": {"type": "string", "enum": ["left", "center", "right"], "default": "right",
                                   "description": "Horizontal alignment of the bust."},
                    "bust_offset": {"anyOf": [{"type": "string"},
                                              {"type": "array", "items": {"type": "integer"}, "minItems": 2, "maxItems": 2},
                                              {"type": "null"}],
                                    "description": "Optional fine pixel nudge for the bust as 'X,Y' or [X, Y]."},
                    "box": {**_OPT_STR, "description": "Optional pre-generated dialog box PNG (stretched via 9-slice)."},
                    "box_height": {"anyOf": [{"type": "integer", "minimum": 18, "maximum": MAX_CANVAS_SIDE}, {"type": "null"}],
                                   "description": "Dialog box height in pixels (default: ~27.5% of canvas height)."},
                    "box_margin": {"type": "integer", "minimum": 0, "maximum": 64, "default": 4,
                                   "description": "Outer margin around the dialog box in pixels."},
                    "ui_style": {"type": "string", "enum": list(UI_STYLES), "default": "pc98",
                                 "description": "UI kit style when auto-generating the dialog box."},
                    "speaker": {**_OPT_STR, "description": "Optional speaker nameplate rendered at the top of the box."},
                    "text": {**_OPT_STR, "description": "Dialogue text (auto word-wrapped to the dialog box width)."},
                    "palette": _PALETTE,
                    "clip_bust": {"type": "boolean", "default": True,
                                  "description": "Clip bust cleanly at the dialog box bottom edge (default: true)."},
                    "preview": {"type": "integer", "minimum": 0, "maximum": MAX_SCALE, "default": 0,
                                "description": "Optional integer nearest-neighbor preview zoom (0 = none)."},
                },
                ["backdrop", "out"],
            ),
        },
        "mode8_compose_iso": {
            "fn": tool_compose_iso,
            "description": "Deterministically composite a stepped-elevation isometric tactics scene from a JSON spec "
            "(file path or inline object) on CPU: staggered 2:1 diamond grid, vertical cliff stacking, back-to-front "
            "depth sort, inline faction recoloring, auto-fitted HUD panels with contained HP bars, and palette lock.",
            "schema": _schema(
                {
                    "spec": {"anyOf": [{"type": "string"}, {"type": "object"}],
                             "description": "Isometric scene JSON spec file path or inline JSON object."},
                    "out": {**_STR, "description": "Output scene PNG path."},
                    "palette": _PALETTE,
                    "preview": {"type": "integer", "minimum": 0, "maximum": MAX_SCALE, "default": 0,
                                "description": "Optional integer nearest-neighbor preview zoom (0 = none)."},
                },
                ["spec", "out"],
            ),
        },
        "mode8_project_info": {
            "fn": tool_project_info,
            "description": "Open a Mode 8 project (directory with mode8.toml) and return its config plus a "
            "summary of every asset (size, palette, art_type, master_sha256, frames, overrides, stale, "
            "can_undo/can_redo).",
            "schema": _schema({"project_root": _PROJECT_ROOT}, ["project_root"]),
        },
        "mode8_project_get_asset": {
            "fn": tool_project_get_asset,
            "description": "Read one project asset: sidecar provenance, master_sha256 (pass it back as "
            "expected_sha256 when saving), frames, overrides, stale, undo/redo flags and a lint report. "
            "Returns JSON plus zoomed master (and draft) previews.",
            "schema": _schema({"project_root": _PROJECT_ROOT, "asset": _ASSET}, ["project_root", "asset"]),
        },
        "mode8_project_create_asset": {
            "fn": tool_project_create_asset,
            "description": "Create a journaled project asset as actor 'agent'. With an archetype, builds a 1x "
            "pose draft and a 1px-outlined master from it (as Mode 8 Studio does); otherwise a blank master. "
            "Returns JSON plus a zoomed preview.",
            "schema": _schema(
                {
                    "project_root": _PROJECT_ROOT,
                    "name": {**_STR, "description": "New asset name (letters, digits, '_', '-', '.')."},
                    "archetype": {"type": ["string", "null"], "enum": [*ARCHETYPES, None]},
                    "palette": _PALETTE,
                    "size": _SIZE,
                    "art_type": {"type": ["string", "null"], "enum": [*ART_TYPE_ORDER, None]},
                },
                ["project_root", "name"],
            ),
        },
        "mode8_project_save_master": {
            "fn": tool_project_save_master,
            "description": "Replace an asset's master.png with an image file as a journaled 'agent' edit. "
            "Pass expected_sha256 (from mode8_project_get_asset) for optimistic concurrency: if a human "
            "changed the master meanwhile, a ConflictError with expected vs actual SHA-256 is returned and "
            "nothing is written. respect_pins keeps human-pinned pixels (pins.png). Layered assets are refused "
            "unless on_layers='flatten' (edit layers with mode8_project_save_layer). Returns the new SHA-256, "
            "lint report and a preview.",
            "schema": _schema(
                {
                    "project_root": _PROJECT_ROOT,
                    "asset": _ASSET,
                    "image_path": {**_STR, "description": "RGBA PNG holding the new master."},
                    "expected_sha256": {**_OPT_STR, "description": "SHA-256 of the master you edited."},
                    "op": {"type": "string", "default": "agent_edit", "description": "Journal operation label."},
                    "respect_pins": {"type": "boolean", "default": True},
                    "on_layers": {"type": "string", "enum": ["error", "flatten"], "default": "error",
                                  "description": "On a layered asset: 'error' refuses (structured error with "
                                  "layered/layer_count; use mode8_project_save_layer instead), 'flatten' replaces "
                                  "the master and drops the layer stack in one undoable entry."},
                },
                ["project_root", "asset", "image_path"],
            ),
        },
        "mode8_project_save_override": {
            "fn": tool_project_save_override,
            "description": "Save a hand-edited animation frame as a sparse per-frame override (diffed against "
            "the rig output, journaled as 'agent'). Returns override stats plus the composed frame preview.",
            "schema": _schema(
                {
                    "project_root": _PROJECT_ROOT,
                    "asset": _ASSET,
                    "frame": {**_STR, "description": "Frame name (frames/<frame>.png)."},
                    "image_path": {**_STR, "description": "Edited full frame PNG (same size as the frame)."},
                },
                ["project_root", "asset", "frame", "image_path"],
            ),
        },
        "mode8_project_history": {
            "fn": tool_project_history,
            "description": "Recent operation-journal entries (oldest first) for an asset, from every actor "
            "(human, agent, cli), plus can_undo/can_redo.",
            "schema": _schema(
                {
                    "project_root": _PROJECT_ROOT,
                    "asset": _ASSET,
                    "limit": {"type": "integer", "minimum": 1, "maximum": 500, "default": 20},
                },
                ["project_root", "asset"],
            ),
        },
        "mode8_project_undo": {
            "fn": tool_project_undo,
            "description": "Undo the most recent operation on an asset (any actor's), journaled as 'agent'. "
            "Returns the updated asset summary plus a master preview.",
            "schema": _schema({"project_root": _PROJECT_ROOT, "asset": _ASSET}, ["project_root", "asset"]),
        },
        "mode8_project_redo": {
            "fn": tool_project_redo,
            "description": "Redo the most recently undone operation on an asset, journaled as 'agent'. "
            "Returns the updated asset summary plus a master preview.",
            "schema": _schema({"project_root": _PROJECT_ROOT, "asset": _ASSET}, ["project_root", "asset"]),
        },
        "mode8_project_layers": {
            "fn": tool_project_layers,
            "description": "Read an asset's layer stack (bottom -> top: id, name, visible, opacity, file, per-layer "
            "sha256; null for a flat asset) plus master_sha256. Returns JSON plus the flattened master preview and "
            "a per-layer contact sheet.",
            "schema": _schema({"project_root": _PROJECT_ROOT, "asset": _ASSET}, ["project_root", "asset"]),
        },
        "mode8_project_save_layer": {
            "fn": tool_project_save_layer,
            "description": "Write one layer's pixels from an image file as a journaled 'agent' edit; master.png is "
            "re-flattened. Omit layer_id to add a new layer (a flat asset is promoted to a stack, its master becoming "
            "layer 'base') at position top|bottom|above:<id>|below:<id>; pass layer_id=<id> to replace that layer's "
            "pixels (plus optional name/visible/opacity). respect_pins keeps human-pinned pixels (pins.png) from "
            "the layer's previous pixels (transparent for a new layer) and reports pinned_preserved. "
            "expected_sha256 guards the master, expected_layer_sha256 the layer; stale hashes return a "
            "ConflictError and nothing is written.",
            "schema": _schema(
                {
                    "project_root": _PROJECT_ROOT,
                    "asset": _ASSET,
                    "image_path": {**_STR, "description": "RGBA PNG of the layer (canvas size)."},
                    "layer_id": {**_OPT_STR, "description": "Existing layer id to replace; omit to add a new layer."},
                    "name": {**_OPT_STR, "description": "Layer display name (1-128 printable characters)."},
                    "position": {"type": "string", "default": "top",
                                 "description": "New layers only: 'top', 'bottom', 'above:<id>' or 'below:<id>'."},
                    "visible": _LAYER_VISIBLE,
                    "opacity": _LAYER_OPACITY,
                    "expected_sha256": {**_OPT_STR, "description": "SHA-256 of the master you edited."},
                    "expected_layer_sha256": {**_OPT_STR, "description": "SHA-256 of the layer PNG you edited "
                                              "(from mode8_project_layers)."},
                    "respect_pins": {"type": "boolean", "default": True},
                },
                ["project_root", "asset", "image_path"],
            ),
        },
        "mode8_project_edit_layers": {
            "fn": tool_project_edit_layers,
            "description": "Edit an asset's layer stack as one journaled, undoable 'agent' operation: init (promote "
            "the flat master to a one-layer stack), set (name/visible/opacity of layer), reorder (order = ids "
            "bottom -> top), delete, duplicate, merge_down (composite layer onto the one below) or flatten (drop "
            "the stack, keeping master.png). Returns the updated stack JSON plus master and layer previews.",
            "schema": _schema(
                {
                    "project_root": _PROJECT_ROOT,
                    "asset": _ASSET,
                    "action": {"type": "string", "enum": list(LAYER_ACTIONS)},
                    "layer_id": {**_OPT_STR, "description": "Target layer id (set, delete, duplicate, merge_down)."},
                    "name": {**_OPT_STR, "description": "set: new layer name; init: base layer name (default Base)."},
                    "visible": _LAYER_VISIBLE,
                    "opacity": _LAYER_OPACITY,
                    "order": {**_STR_OR_LIST, "description": "reorder: every layer id, bottom -> top."},
                    "expected_sha256": {**_OPT_STR, "description": "SHA-256 of the master you read."},
                },
                ["project_root", "asset", "action"],
            ),
        },
        "mode8_project_init": {
            "fn": tool_project_init,
            "description": "Scaffold a ready-to-edit Mode 8 project from a starter template (platformer, topdown, "
            "isometric, scifi): mode8.toml with the template palette plus deterministic CPU-generated assets (hero "
            "with animation frames, tiles, props, UI kit, bitmap font), each journaled as create_asset. Existing "
            "assets are skipped unless force=true. Returns the scaffold report (assets, skipped, next commands) plus "
            "a strip of the asset masters. With refresh_godot=true (no template), re-export an existing starter's "
            "art into its godot/ folder instead (project.godot, scenes, scripts, tiles, UI kit and font are kept).",
            "schema": _schema(
                {
                    "project_root": {"type": "string", "description": "Project directory to create or complete."},
                    "template": {"type": ["string", "null"], "enum": [*_starter_templates(), None],
                                 "description": "Starter template to scaffold (required unless refresh_godot)."},
                    "name": {**_OPT_STR, "description": "Project name (default: the directory name)."},
                    "force": {"type": "boolean", "default": False,
                              "description": "Overwrite existing template assets instead of skipping them."},
                    "refresh_godot": {"type": "boolean", "default": False,
                                      "description": "Re-export an existing starter's art into godot/ with this Mode "
                                      "8 (actors, animated fixtures, props) and change nothing else."},
                    "assets": {**_STR_OR_LIST, "description": "With refresh_godot: only these asset names "
                               "(default: every asset that has a Godot export)."},
                },
                ["project_root"],
                # a template to scaffold, or refresh_godot: true for an existing starter
                any_of=[{"required": ["template"]},
                        {"required": ["refresh_godot"], "properties": {"refresh_godot": {"enum": [True]}}}],
            ),
        },
    }


TOOL_NAMES = (
    "mode8_draft",
    "mode8_gen",
    "mode8_inpaint",
    "mode8_icons",
    "mode8_anim",
    "mode8_tile",
    "mode8_autotile",
    "mode8_export",
    "mode8_maps",
    "mode8_import",
    "mode8_lint",
    "mode8_pixelize",
    "mode8_doctor",
    "mode8_verify",
    "mode8_check_animation",
    "mode8_recolor",
    "mode8_fx",
    "mode8_ui",
    "mode8_font",
    "mode8_compose_vn",
    "mode8_compose_iso",
    "mode8_project_info",
    "mode8_project_get_asset",
    "mode8_project_create_asset",
    "mode8_project_save_master",
    "mode8_project_save_override",
    "mode8_project_history",
    "mode8_project_undo",
    "mode8_project_redo",
    "mode8_project_layers",
    "mode8_project_save_layer",
    "mode8_project_edit_layers",
    "mode8_project_init",
)

# Tools that may block on network, long renders, or a project lock held by Studio run in a worker thread.
_THREADED_TOOLS = {"mode8_gen", "mode8_icons", "mode8_inpaint", "mode8_autotile", "mode8_doctor", "mode8_verify", "mode8_import",
                   "mode8_maps", "mode8_ui", "mode8_font", "mode8_compose_vn", "mode8_compose_iso"} | {n for n in TOOL_NAMES if n.startswith("mode8_project_")}


# --------------------------------------------------------------------------------------------
# Resources
# --------------------------------------------------------------------------------------------

def _palette_dirs() -> list[str]:
    """Where the bundled palettes live (BC12: one folder, ``mode8/palettes/``)."""
    return [os.path.join(os.path.dirname(os.path.abspath(__file__)), "palettes")]


def list_palettes() -> list[dict]:
    """Bundled palettes (first directory wins on name clashes) with their colors as #RRGGBB hex."""
    from .pixelize import load_palette

    seen: dict[str, dict] = {}
    for d in _palette_dirs():
        if not os.path.isdir(d):
            continue
        for fname in sorted(os.listdir(d)):
            if not fname.endswith(".gpl"):
                continue
            stem = fname[:-4]
            if stem in seen:
                continue
            path = os.path.join(d, fname)
            try:
                cols = load_palette(path)
            except Exception:  # noqa: BLE001 - skip unreadable palettes
                continue
            seen[stem] = {
                "name": stem,
                "path": path,
                "count": int(len(cols)),
                "colors": ["#{:02x}{:02x}{:02x}".format(*(int(v) for v in c)) for c in cols],
            }
    return [seen[k] for k in sorted(seen)]


def list_archetypes() -> dict:
    """Supported draft archetypes, tile kinds, and built-in animation rigs."""
    from .anim import RIGS, get_rig_metadata
    from .drafts import ARCHETYPES
    from .tile import ANIMATED_KINDS, TILE_KINDS

    rigs = {}
    for r in RIGS:
        meta = get_rig_metadata(r)
        rigs[r] = {
            "canonical_facing": meta["canonical_facing"],
            "frames": meta["frames"],
            "animations": meta["animations"],
        }
    return {
        "archetypes": list(ARCHETYPES),
        "tile_kinds": list(TILE_KINDS),
        "animated_tile_kinds": list(ANIMATED_KINDS),
        "rigs": rigs,
    }


RESOURCES: dict[str, dict] = {
    "mode8://palettes": {
        "name": "palettes",
        "description": 'Bundled palettes with their RGB hex colors: {"ok": true, "palettes": [...]} (the shape of '
        "Studio GET /api/palettes).",
        "fn": lambda: {"ok": True, "palettes": list_palettes()},
    },
    "mode8://archetypes": {
        "name": "archetypes",
        "description": 'Supported draft archetypes, tile kinds, and animation rigs: {"ok": true, "archetypes", '
        '"tile_kinds", "animated_tile_kinds", "rigs"}.',
        "fn": lambda: {"ok": True, **list_archetypes()},
    },
}


def read_resource_json(uri: str) -> str:
    uri = str(uri)
    if uri not in RESOURCES:
        raise InputError(f"unknown resource {uri!r}; available: {', '.join(RESOURCES)}")
    return json.dumps(_jsonable(RESOURCES[uri]["fn"]()), indent=2)


# --------------------------------------------------------------------------------------------
# Argument validation (the JSON-schema subset the tool specs use; no dependency)
# --------------------------------------------------------------------------------------------

_JSON_TYPES: dict[str, Callable[[Any], bool]] = {
    "string": lambda v: isinstance(v, str),
    "integer": lambda v: (isinstance(v, int) and not isinstance(v, bool)) or (isinstance(v, float) and v.is_integer()),
    "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
    "boolean": lambda v: isinstance(v, bool),
    "array": lambda v: isinstance(v, (list, tuple)),
    "object": lambda v: isinstance(v, dict),
    "null": lambda v: v is None,
}


def _describe(schema: dict) -> str:
    if "anyOf" in schema:
        return " or ".join(_describe(s) for s in schema["anyOf"])
    types = schema.get("type")
    names = types if isinstance(types, list) else [types] if types else ["any value"]
    out = []
    for t in names:
        if t == "array" and isinstance(schema.get("items"), dict) and schema["items"].get("type"):
            out.append(f"an array of ({_describe(schema['items'])})")
        else:
            out.append({"integer": "an integer", "number": "a number", "string": "a string", "boolean": "a boolean",
                        "object": "an object", "null": "null", "array": "an array"}.get(t, str(t)))
    return " or ".join(out)


def schema_error(schema: dict, value: Any, where: str) -> str | None:
    """Why `value` does not match `schema` (``None`` when it does). Supports type (incl. lists), enum,
    anyOf, minimum / maximum / exclusiveMinimum, minItems / maxItems, items, properties, required and
    additionalProperties (bool or schema) -- every keyword the Mode 8 tool input schemas use."""
    if "anyOf" in schema:
        errors = [schema_error(sub, value, where) for sub in schema["anyOf"]]
        if any(err is None for err in errors):
            return None
        for sub, err in zip(schema["anyOf"], errors):  # the branch of the right type explains best
            t = sub.get("type")
            if t and any(_JSON_TYPES[x](value) for x in (t if isinstance(t, list) else [t])):
                return err
        return f"{where} must be {_describe(schema)}, got {short(value, 80)}"
    types = schema.get("type")
    if types is not None:
        names = types if isinstance(types, list) else [types]
        if not any(_JSON_TYPES[t](value) for t in names):
            return f"{where} must be {_describe(schema)}, got {short(value, 80)}"
    if "enum" in schema and value not in schema["enum"]:
        allowed = ", ".join(repr(v) for v in schema["enum"] if v is not None)
        return f"{where} must be one of {allowed}, got {short(value, 80)}"
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            return f"{where} must be >= {schema['minimum']}, got {value}"
        if "maximum" in schema and value > schema["maximum"]:
            return f"{where} must be <= {schema['maximum']}, got {value}"
        if "exclusiveMinimum" in schema and value <= schema["exclusiveMinimum"]:
            return f"{where} must be > {schema['exclusiveMinimum']}, got {value}"
    if isinstance(value, (list, tuple)):
        if "minItems" in schema and len(value) < schema["minItems"]:
            return f"{where} needs at least {schema['minItems']} item(s), got {len(value)}"
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            return f"{where} takes at most {schema['maxItems']} item(s), got {len(value)}"
        items = schema.get("items")
        if isinstance(items, dict):
            for i, item in enumerate(value):
                err = schema_error(items, item, f"{where}[{i}]")
                if err:
                    return err
    if isinstance(value, dict):
        props = schema.get("properties") or {}
        for key in schema.get("required") or []:
            if key not in value:
                return f"{where} is missing {key!r}"
        extra = schema.get("additionalProperties", True)
        for key, item in value.items():
            if key in props:
                err = schema_error(props[key], item, f"{where}.{key}")
            elif extra is False:
                err = f"{where} has unknown key {short(key, 60)}"
            elif isinstance(extra, dict):
                err = schema_error(extra, item, f"{where}[{short(key, 60)}]")
            else:
                err = None
            if err:
                return err
    return None


# Argument values that are gone: (tool, param, value) -> the value to use now (an InputError suggests it).
RETIRED_VALUES: dict[tuple[str, str, str], str] = {
    ("mode8_gen", "bg", "corners"): "transparent",
    ("mode8_gen", "bg", "opaque"): "keep",
    ("mode8_pixelize", "bg", "corners"): "transparent",
}


def _enum_suggestions(name: str, key: str, prop: dict, value: Any) -> list[str]:
    """Close enum values for a mistyped string (the retired value's replacement first)."""
    if not isinstance(value, str):
        return []
    retired = RETIRED_VALUES.get((name, key, value))
    if retired:
        return [retired]
    enum = prop.get("enum") or next((sub.get("enum") for sub in prop.get("anyOf") or [] if sub.get("enum")), None)
    return suggest(value, [v for v in enum or [] if isinstance(v, str)])


def validate_arguments(name: str, schema: dict, args: dict) -> None:
    """Check `args` against a tool's input schema; the first violation is an InputError naming the param
    (with ``suggestions``: the closest accepted argument names, or enum values)."""
    props = schema.get("properties") or {}
    unknown = sorted(k for k in args if k not in props)
    if unknown:
        raise InputError(f"{name} got unknown argument(s) {', '.join(unknown)}; accepted: {', '.join(sorted(props))}",
                         param=unknown[0], suggestions=suggest(unknown[0], list(props)))
    missing = [k for k in schema.get("required", []) if k not in args]
    if missing:
        raise InputError(f"{name} is missing required argument(s) {', '.join(missing)}", param=missing[0])
    for key, value in args.items():
        err = schema_error(props[key], value, key)
        if err:
            near = _enum_suggestions(name, key, props[key], value)
            raise InputError(f"{name}: {err}", param=key, **({"suggestions": near} if near else {}))
    alternatives = schema.get("anyOf") or []
    if alternatives and all(schema_error(alt, args, name) is not None for alt in alternatives):
        options = " or ".join(
            ", ".join(f"{k}: true" if (alt.get("properties") or {}).get(k, {}).get("enum") == [True] else k
                      for k in alt.get("required") or [])
            for alt in alternatives)
        first = next((k for alt in alternatives for k in alt.get("required") or [] if k not in args), None)
        raise InputError(f"{name} is missing required argument(s): {options}", param=first)


# Every user-supplied *input* path parameter, per tool: param -> "file" | "dir" | "path" (either). A missing
# one is a NotFoundError (``error.path``) before the tool runs -- the same table-driven check as the CLI.
INPUT_PATHS: dict[str, dict[str, str]] = {
    "mode8_draft": {"source": "file"},
    "mode8_gen": {"draft": "file", "ref": "file"},
    "mode8_inpaint": {"master": "file", "mask": "file", "pins": "file", "workflow": "file"},
    "mode8_anim": {"master": "file", "rig_file": "file"},
    "mode8_tile": {"source": "file"},
    "mode8_export": {"parts": "file", "master": "file", "project_root": "dir"},
    "mode8_maps": {"inputs": "path", "parts": "file"},
    "mode8_import": {"source": "path"},
    "mode8_lint": {"sprite": "file", "draft": "file"},
    "mode8_pixelize": {"source": "file"},
    "mode8_verify": {"assets_dir": "dir", "godot_project": "dir", "render_golden": "file"},
    "mode8_check_animation": {"frames": "path"},
    "mode8_recolor": {"inputs": "path"},
    "mode8_fx": {"source": "file"},
    "mode8_ui": {"source": "file"},
    "mode8_compose_vn": {"backdrop": "file", "bust": "file", "box": "file"},
    "mode8_compose_iso": {"spec": "file"},
    "mode8_project_save_master": {"image_path": "file"},
    "mode8_project_save_override": {"image_path": "file"},
    "mode8_project_save_layer": {"image_path": "file"},
}
_REQUIRE = {"file": require_file, "dir": require_dir, "path": require_path}


def _check_input_paths(name: str, args: dict) -> None:
    for key, kind in INPUT_PATHS.get(name, {}).items():
        value = args.get(key)
        for item in value if isinstance(value, (list, tuple)) else [value]:
            if isinstance(item, str) and item != "":
                _REQUIRE[kind](item, key)


# --------------------------------------------------------------------------------------------
# Dispatch (SDK-independent core)
# --------------------------------------------------------------------------------------------

def call_tool_sync(name: str, arguments: dict | None) -> tuple[dict, list[Preview], bool]:
    """Run a tool and return (json_report, previews, is_error). Exceptions become error reports.

    Every report carries ``ok`` and ``tool``; an error is ``{"ok": false, "tool", "error": {"type", "msg",
    ...extras}}`` with the same extras as the CLI and Studio (:func:`mode8.errors.error_info`). An argument
    the tool's input schema does not declare, a missing required one, or one that does not match its schema
    (type, enum, range, ...) is an ``InputError`` whose ``param`` names it; a missing input path is a
    ``NotFoundError``.
    """
    from .errors import as_input_error, error_payload

    specs = _tool_specs()
    if name not in specs:
        return {"ok": False, "tool": name, "error": {"type": "UnknownToolError",
                                                     "msg": f"unknown tool {name!r}; available: {', '.join(specs)}"}}, [], True
    fn: Callable[..., ToolResult] = specs[name]["fn"]
    args = {k: v for k, v in (arguments or {}).items() if v is not None}
    try:
        validate_arguments(name, specs[name]["schema"], args)
        _check_input_paths(name, args)
        report, previews = fn(**args)
    except Exception as exc:  # noqa: BLE001 - surface every failure as structured JSON to the agent
        payload = error_payload(as_input_error(exc), tool=name)
        if payload["error"].get("layered"):
            payload["error"]["hint"] = (
                "this asset has a layer stack: pass on_layers='flatten' to mode8_project_save_master to "
                "replace the master and drop the layers (one undo restores them), or edit a single layer with "
                "mode8_project_save_layer")
        return payload, [], True
    report = {"ok": True, "tool": name, **{k: v for k, v in report.items() if k not in ("ok", "tool")}}
    return report, previews, False


def _build_contents(report: dict, previews: list[Preview]) -> list:
    contents = [_text_content(report)]
    for src, zoom in previews:
        try:
            contents.append(_image_content(src, zoom))
        except Exception as exc:  # noqa: BLE001 - previews are best-effort
            report.setdefault("preview_errors", []).append(f"{type(exc).__name__}: {exc}")
            contents[0] = _text_content(report)
    return contents


async def _run_tool(name: str, arguments: dict | None):
    if name in _THREADED_TOOLS:
        import anyio

        return await anyio.to_thread.run_sync(call_tool_sync, name, arguments)
    return call_tool_sync(name, arguments)


def _tool_list() -> list:
    return [
        mcp_types.Tool(name=name, description=spec["description"], inputSchema=spec["schema"])
        for name, spec in _tool_specs().items()
    ]


def _resource_list() -> list:
    return [
        mcp_types.Resource(uri=uri, name=r["name"], description=r["description"], mimeType="application/json")
        for uri, r in RESOURCES.items()
    ]


# --------------------------------------------------------------------------------------------
# Server construction
# --------------------------------------------------------------------------------------------

async def handle_list_tools(ctx=None, params=None):
    return mcp_types.ListToolsResult(tools=_tool_list())


async def handle_call_tool(ctx, params):
    report, previews, is_error = await _run_tool(params.name, params.arguments)
    return mcp_types.CallToolResult(content=_build_contents(report, previews), isError=is_error)


async def handle_list_resources(ctx=None, params=None):
    return mcp_types.ListResourcesResult(resources=_resource_list())


async def handle_read_resource(ctx, params):
    uri = str(params.uri)
    text = read_resource_json(uri)
    return mcp_types.ReadResourceResult(
        contents=[mcp_types.TextResourceContents(uri=uri, mimeType="application/json", text=text)]
    )


def _uses_decorator_api() -> bool:
    """mcp<2 registers handlers with decorators; mcp>=2 takes on_* constructor callbacks."""
    server = _server_class()
    return hasattr(server, "call_tool") and callable(getattr(server, "call_tool"))


def create_server():
    """Build the `mode8` MCP server (tools + resources) without starting a transport."""
    _require_mcp()
    if not _uses_decorator_api():
        return _server_class()(
            SERVER_NAME,
            version=__version__,
            instructions=SERVER_INSTRUCTIONS,
            on_list_tools=handle_list_tools,
            on_call_tool=handle_call_tool,
            on_list_resources=handle_list_resources,
            on_read_resource=handle_read_resource,
        )

    # Legacy (mcp 1.x) decorator API.
    server = _server_class()(SERVER_NAME, version=__version__, instructions=SERVER_INSTRUCTIONS)

    @server.list_tools()
    async def _list_tools():
        return _tool_list()

    @server.call_tool()
    async def _call_tool(name: str, arguments: dict):
        report, previews, is_error = await _run_tool(name, arguments)
        contents = _build_contents(report, previews)
        if is_error:
            raise RuntimeError(contents[0].text)
        return contents

    @server.list_resources()
    async def _list_resources():
        return _resource_list()

    @server.read_resource()
    async def _read_resource(uri):
        return read_resource_json(str(uri))

    return server


async def _serve_stdio() -> None:
    from mcp.server.stdio import stdio_server

    server = create_server()
    async with stdio_server() as (read_stream, write_stream):
        await server.run(read_stream, write_stream, server.create_initialization_options())


def run_stdio_server() -> int:
    """Entrypoint for `mode8 mcp`: serve the Mode 8 tools over stdio until the client disconnects."""
    _require_mcp()
    import anyio

    anyio.run(_serve_stdio)
    return 0


def run_mcp_server() -> int:
    """Alias of `run_stdio_server()`; raises a helpful RuntimeError when the `mcp` SDK is missing."""
    return run_stdio_server()


__all__ = [
    "HAS_MCP",
    "TOOL_NAMES",
    "RESOURCES",
    "call_tool_sync",
    "create_server",
    "encode_png_preview",
    "list_archetypes",
    "list_palettes",
    "read_resource_json",
    "run_mcp_server",
    "run_stdio_server",
]


if __name__ == "__main__":
    raise SystemExit(run_stdio_server())
