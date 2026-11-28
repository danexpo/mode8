"""mode8.mcp_server: stdio MCP server (`mode8 mcp`) exposing the Mode 8 pipeline to coding agents.

Every tool wraps the in-process Mode 8 Python APIs directly (no CLI subprocesses) and returns a
structured JSON `TextContent` block, plus a base64 PNG `ImageContent` preview whenever a sprite,
sheet, or atlas is produced, so vision-capable agents can inspect the pixels inline.

The `mcp` SDK is an optional dependency: importing this module (or `mode8`) never requires it.
Install it with `pip install "mode8[mcp]"`.
"""
from __future__ import annotations

import base64
import io
import json
import os
from typing import Any, Callable

from PIL import Image

from . import __version__

try:  # Optional dependency: keep `import mode8.mcp_server` working without the SDK.
    import mcp.types as mcp_types
    from mcp.server import Server as _McpServer

    HAS_MCP = True
    _MCP_IMPORT_ERROR: Exception | None = None
except Exception as _exc:  # noqa: BLE001 - any failure means "SDK unavailable"
    mcp_types = None  # type: ignore[assignment]
    _McpServer = None  # type: ignore[assignment]
    HAS_MCP = False
    _MCP_IMPORT_ERROR = _exc

SERVER_NAME = "mode8"
INSTALL_HINT = 'The Mode 8 MCP server requires the MCP Python SDK. Install it with: pip install "mode8[mcp]"'
PREVIEW_TARGET_PX = 256
PREVIEW_MAX_ZOOM = 16

SERVER_INSTRUCTIONS = (
    "Mode 8 is an offline, draft-guided pixel-art and zero-boiling sprite animation pipeline. "
    "Typical flow: mode8_draft (1x pose draft) -> mode8_gen (local ComfyUI render, auto-linted) -> "
    "mode8_lint (contract checks, fix=True to auto-repair) -> mode8_anim (pixel-locked frames) -> "
    "mode8_export (atlas/Godot/GIF) -> mode8_verify. Use mode8_tile for deterministic tiles/props and "
    "mode8_pixelize to snap existing images onto a grid and palette. Read mode8://palettes and "
    "mode8://archetypes for valid names. Paths are local filesystem paths."
)


def _require_mcp() -> None:
    if not HAS_MCP:
        raise RuntimeError(f"{INSTALL_HINT} (import error: {_MCP_IMPORT_ERROR})")


# --------------------------------------------------------------------------------------------
# Argument helpers
# --------------------------------------------------------------------------------------------

def _size(value) -> tuple[int, int] | None:
    """Accept 'WxH', [W, H], or None."""
    if value is None or value == "":
        return None
    if isinstance(value, str):
        parts = value.lower().replace(" ", "").split("x")
        if len(parts) != 2:
            raise ValueError(f"size must be 'WxH' or [W, H], got {value!r}")
        return (int(parts[0]), int(parts[1]))
    if isinstance(value, (list, tuple)) and len(value) == 2:
        return (int(value[0]), int(value[1]))
    raise ValueError(f"size must be 'WxH' or [W, H], got {value!r}")


def _csv(value) -> list[str] | None:
    """Accept 'a,b,c', ['a', 'b'], or None."""
    if value is None:
        return None
    if isinstance(value, str):
        items = [p.strip() for p in value.split(",") if p.strip()]
    else:
        items = [str(p).strip() for p in value if str(p).strip()]
    return items or None


def _palette(value: str | None) -> str | None:
    from .pixelize import resolve_palette

    return resolve_palette(value) if value else None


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


def tool_draft(archetype: str, out: str, palette: str | None = None, size=None) -> ToolResult:
    from .drafts import make_draft

    res = make_draft(archetype, out, _palette(palette), _size(size))
    return res, [(out, 4)]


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
) -> ToolResult:
    from .gen import generate_asset

    if not palette and colors is None:
        raise ValueError("mode8_gen needs a palette or an auto-palette color count (colors)")
    if outline_black is None and art_type is None:
        outline_black = True  # historical tool default when no asset-type profile decides
    res = generate_asset(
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
    )
    if sheet and os.path.isfile(sheet):
        return res, [(sheet, 1)]
    return res, [(out, None)]


def tool_anim(
    master: str,
    out_dir: str,
    rig: str | None = None,
    rig_file: str | None = None,
    prefix: str | None = None,
    facing: str | None = None,
    frames=None,
    sheet: str | None = None,
) -> ToolResult:
    from .anim import animate_sprite

    if not rig and not rig_file:
        raise ValueError("specify either rig=<name> or rig_file=<path.json>")
    res = animate_sprite(
        master,
        rig,
        out_dir,
        prefix=prefix,
        facing=facing,
        sheet_path=sheet,
        rig_file=rig_file,
        frames_filter=_csv(frames),
    )
    if sheet and os.path.isfile(sheet):
        return res, [(sheet, 1)]
    # No sheet requested: build an in-memory strip (master + frames) for the preview.
    return res, [(_strip([master] + list(res.get("frames", []))), None)]


def _strip(paths: list[str], pad: int = 1) -> Image.Image:
    ims = []
    for p in paths:
        with Image.open(p) as im:
            ims.append(im.convert("RGBA"))
    cw = max(i.width for i in ims)
    ch = max(i.height for i in ims)
    strip = Image.new("RGBA", (pad + len(ims) * (cw + pad), ch + 2 * pad), (16, 18, 28, 255))
    for idx, im in enumerate(ims):
        strip.alpha_composite(im, (pad + idx * (cw + pad), pad + (ch - im.height)))
    return strip


def tool_tile(kind: str, out: str, palette: str | None = None, size=None, src: str | None = None) -> ToolResult:
    from .tile import generate_tile

    res = generate_tile(kind, out, _palette(palette), _size(size), src)
    files = res.get("files") or [out]
    preview = files[0] if len(files) == 1 else _strip(files)
    return res, [(preview, None)]


def tool_export(
    inputs,
    out_dir: str,
    name: str = "sprite",
    formats="atlas,godot,gif",
    fps: int = 8,
    gif_scale: int = 4,
) -> ToolResult:
    from .export import export_sprites

    if isinstance(inputs, (list, tuple)):
        src = inputs[0] if len(inputs) == 1 else list(inputs)
    else:
        src = inputs
    res = export_sprites(src, out_dir, name=name, formats=_csv(formats), fps=int(fps), gif_scale=int(gif_scale))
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
    min_iou: float = 0.60,
    max_colors: int | None = None,
    check_interior_black: bool = False,
    fix: bool = False,
    out: str | None = None,
) -> ToolResult:
    from .lint import fix_sprite_image, lint_sprite

    pal = _palette(palette)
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
        min_iou=float(min_iou),
        max_colors=max_colors,
        check_interior_black=bool(check_interior_black),
    )
    if fix_report is not None:
        res["fixed"] = fix_report
        res["out"] = target
    return res, []


def tool_pixelize(
    src: str,
    out: str,
    size=None,
    palette: str | None = None,
    colors: int | None = None,
    bg: str | None = None,
    metric: str = "redmean",
    dither: str = "none",
) -> ToolResult:
    from .pixelize import load_palette, pixelize

    pal_path = _palette(palette)
    res = pixelize(
        src,
        out,
        size=_size(size),
        palette=load_palette(pal_path) if pal_path else None,
        colors=colors,
        bg=bg,
        metric=metric,
        dither=dither,
    )
    return res, [(out, None)]


def tool_doctor(comfy_url: str | None = None, preset: str = "all") -> ToolResult:
    from .doctor import run_doctor

    res = run_doctor(comfy_url=comfy_url, preset=preset)
    presets = res.get("presets", {})
    res["ready"] = bool(res.get("reachable")) and (
        all(bool(v) for v in presets.values()) if preset == "all" else bool(presets.get(preset))
    )
    return res, []


def tool_verify(
    assets_dir: str | None = None,
    palette: str | None = None,
    project_dir: str | None = None,
    probe_scene: str | None = None,
    max_dx: float = 2.5,
) -> ToolResult:
    from .verify import run_verify

    res = run_verify(
        assets_dir=assets_dir,
        palette=_palette(palette),
        project_dir=project_dir,
        probe_scene=probe_scene,
        max_dx=float(max_dx),
    )
    return res, []


# --------------------------------------------------------------------------------------------
# Tool schemas
# --------------------------------------------------------------------------------------------

_STR = {"type": "string"}
_OPT_STR = {"type": ["string", "null"]}
_SIZE = {
    "description": "Optional WxH override, as 'WxH' or [W, H].",
    "anyOf": [{"type": "string"}, {"type": "array", "items": {"type": "integer"}, "minItems": 2, "maxItems": 2}, {"type": "null"}],
}
_PALETTE = {"type": ["string", "null"], "description": "Palette file path or bundled palette name (see mode8://palettes)."}
_STR_OR_LIST = {"anyOf": [{"type": "string"}, {"type": "array", "items": {"type": "string"}}, {"type": "null"}]}


def _schema(props: dict, required: list[str]) -> dict:
    return {"type": "object", "properties": props, "required": required, "additionalProperties": False}


def _tool_specs() -> dict[str, dict]:
    from .anim import RIGS
    from .drafts import ARCHETYPES
    from .gen import ART_TYPE_ORDER
    from .gen import PRESETS as GEN_PRESETS
    from .pixelize import DITHERS, METRICS
    from .tile import TILE_KINDS

    gen_presets = list(GEN_PRESETS)
    return {
        "mode8_draft": {
            "fn": tool_draft,
            "description": "Generate a 1x side-profile archetype pose draft PNG colored from a palette. "
            "Returns JSON plus a 4x nearest-neighbor preview.",
            "schema": _schema(
                {
                    "archetype": {"type": "string", "enum": list(ARCHETYPES)},
                    "out": {**_STR, "description": "Output PNG path."},
                    "palette": _PALETTE,
                    "size": _SIZE,
                },
                ["archetype", "out"],
            ),
        },
        "mode8_gen": {
            "fn": tool_gen,
            "description": "Generate pixel art via a local ComfyUI server: renders N candidates, auto-lints and "
            "keeps the best. art_type picks a genre profile (sprite, portrait, isometric, topdown, scene, icon, "
            "tile) for preset/size/background/outline/metric/dither/tiling defaults; explicit options override it. "
            "Give a palette, or colors=N for an auto palette. Returns JSON plus the contact sheet (or zoomed winner).",
            "schema": _schema(
                {
                    "prompt": _STR,
                    "out": {**_STR, "description": "Output PNG path for the winning sprite."},
                    "palette": {**_OPT_STR, "description": "Palette file path or bundled palette name "
                                "(optional when colors is given)."},
                    "art_type": {"type": ["string", "null"], "enum": [*ART_TYPE_ORDER, None],
                                 "description": "Asset-type profile supplying defaults."},
                    "colors": {"type": ["integer", "null"], "minimum": 1,
                               "description": "Auto-palette color count (used when no palette is given)."},
                    "metric": {"type": ["string", "null"], "enum": [*METRICS, None]},
                    "dither": {"type": ["string", "null"], "enum": [*DITHERS, None]},
                    "tile_x": {"type": ["boolean", "null"], "description": "Seamless horizontal wrap."},
                    "tile_y": {"type": ["boolean", "null"], "description": "Seamless vertical wrap."},
                    "bg": {"type": ["string", "null"], "enum": ["none", "corners", "opaque", None],
                           "description": "corners: key the flat background to alpha; opaque: never key."},
                    "preset": {"type": ["string", "null"], "enum": [*gen_presets, None],
                               "description": "Default: the art_type preset, else kleinedit."},
                    "draft": {**_OPT_STR, "description": "1x pose draft PNG (required for kleinedit/zctrl)."},
                    "ref": {**_OPT_STR, "description": "Optional style reference image."},
                    "size": _SIZE,
                    "n": {"type": "integer", "minimum": 1, "default": 3},
                    "seed": {"type": ["integer", "null"]},
                    "outline_black": {"type": ["boolean", "null"],
                                      "description": "1px black outer outline. Default: the art_type profile, "
                                      "else true."},
                    "sheet": {**_OPT_STR, "description": "Optional contact sheet PNG path."},
                    "keep_candidates": {**_OPT_STR, "description": "Directory to keep all candidates."},
                },
                ["prompt", "out"],
            ),
        },
        "mode8_anim": {
            "fn": tool_anim,
            "description": "Generate zero-boiling, pixel-locked animation frames from an approved master sprite "
            "using a built-in rig or a JSON rig file. Returns JSON plus the animation strip.",
            "schema": _schema(
                {
                    "master": {**_STR, "description": "Master sprite PNG."},
                    "out_dir": _STR,
                    "rig": {"type": ["string", "null"], "enum": [*RIGS, None]},
                    "rig_file": {**_OPT_STR, "description": "Custom JSON rig spec (overrides rig)."},
                    "prefix": _OPT_STR,
                    "facing": {"type": ["string", "null"], "enum": ["left", "right", None]},
                    "frames": {**_STR_OR_LIST, "description": "Frame or animation names, e.g. 'idle,walk'."},
                    "sheet": {**_OPT_STR, "description": "Optional zoomed animation strip PNG path."},
                },
                ["master", "out_dir"],
            ),
        },
        "mode8_tile": {
            "fn": tool_tile,
            "description": "Generate a deterministic tile, prop, weapon, or HUD portrait. Returns JSON plus a zoomed preview.",
            "schema": _schema(
                {
                    "kind": {"type": "string", "enum": list(TILE_KINDS)},
                    "out": _STR,
                    "palette": _PALETTE,
                    "size": _SIZE,
                    "src": {**_OPT_STR, "description": "Source sprite (required for hud_portrait)."},
                },
                ["kind", "out"],
            ),
        },
        "mode8_export": {
            "fn": tool_export,
            "description": "Pack sprite frames into an atlas + JSON, a Godot SpriteFrames .tres, and a preview GIF. "
            "Returns JSON plus the atlas image.",
            "schema": _schema(
                {
                    "inputs": {
                        "description": "Directory, glob, file prefix, a single PNG, or a list of PNG paths.",
                        "anyOf": [{"type": "string"}, {"type": "array", "items": {"type": "string"}}],
                    },
                    "out_dir": _STR,
                    "name": {"type": "string", "default": "sprite"},
                    "formats": {**_STR_OR_LIST, "description": "Any of atlas,godot,gif.", "default": "atlas,godot,gif"},
                    "fps": {"type": "integer", "minimum": 1, "default": 8},
                    "gif_scale": {"type": "integer", "minimum": 1, "default": 4},
                },
                ["inputs", "out_dir"],
            ),
        },
        "mode8_lint": {
            "fn": tool_lint,
            "description": "Lint a sprite against the pixel-art contract (binary alpha, size, palette, colors, "
            "silhouette IoU vs draft, interior black). Issues include structured `pixels` [[x, y], ...]. "
            "fix=True auto-repairs alpha, stray islands and off-palette pixels first (writes `out` or in place).",
            "schema": _schema(
                {
                    "sprite": _STR,
                    "size": _SIZE,
                    "palette": _PALETTE,
                    "draft": _OPT_STR,
                    "min_iou": {"type": "number", "default": 0.60},
                    "max_colors": {"type": ["integer", "null"]},
                    "check_interior_black": {"type": "boolean", "default": False},
                    "fix": {"type": "boolean", "default": False},
                    "out": {**_OPT_STR, "description": "Output path for fix=True (defaults to overwriting sprite)."},
                },
                ["sprite"],
            ),
        },
        "mode8_pixelize": {
            "fn": tool_pixelize,
            "description": "Grid-snap an existing image, key the background before quantization, and map it onto "
            "a palette (or k colors). Returns JSON plus a zoomed preview.",
            "schema": _schema(
                {
                    "src": _STR,
                    "out": _STR,
                    "size": _SIZE,
                    "palette": _PALETTE,
                    "colors": {"type": ["integer", "null"]},
                    "bg": {"type": ["string", "null"], "enum": ["corners", None]},
                    "metric": {"type": "string", "enum": list(METRICS), "default": "redmean"},
                    "dither": {"type": "string", "enum": list(DITHERS), "default": "none"},
                },
                ["src", "out"],
            ),
        },
        "mode8_doctor": {
            "fn": tool_doctor,
            "description": "Check ComfyUI reachability, required node classes and installed models per preset. "
            "Returns a JSON readiness report (`ready` summarizes it).",
            "schema": _schema(
                {
                    "comfy_url": {**_OPT_STR, "description": "Default: COMFY_URL or http://127.0.0.1:8188."},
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
                    "project_dir": _OPT_STR,
                    "probe_scene": _OPT_STR,
                    "max_dx": {"type": "number", "default": 2.5},
                },
                [],
            ),
        },
    }


TOOL_NAMES = (
    "mode8_draft",
    "mode8_gen",
    "mode8_anim",
    "mode8_tile",
    "mode8_export",
    "mode8_lint",
    "mode8_pixelize",
    "mode8_doctor",
    "mode8_verify",
)

# Tools that may block on network or long renders run in a worker thread.
_THREADED_TOOLS = {"mode8_gen", "mode8_doctor", "mode8_verify"}


# --------------------------------------------------------------------------------------------
# Resources
# --------------------------------------------------------------------------------------------

def _palette_dirs() -> list[str]:
    pkg = os.path.dirname(os.path.abspath(__file__))
    return [os.path.join(os.path.dirname(pkg), "artkit", "palettes"), os.path.join(pkg, "palettes")]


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
        "description": "Bundled palettes with their RGB hex colors.",
        "fn": list_palettes,
    },
    "mode8://archetypes": {
        "name": "archetypes",
        "description": "Supported draft archetypes, tile kinds, and animation rigs.",
        "fn": list_archetypes,
    },
}


def read_resource_json(uri: str) -> str:
    uri = str(uri)
    if uri not in RESOURCES:
        raise ValueError(f"unknown resource {uri!r}; available: {', '.join(RESOURCES)}")
    return json.dumps(_jsonable(RESOURCES[uri]["fn"]()), indent=2)


# --------------------------------------------------------------------------------------------
# Dispatch (SDK-independent core)
# --------------------------------------------------------------------------------------------

def call_tool_sync(name: str, arguments: dict | None) -> tuple[dict, list[Preview], bool]:
    """Run a tool and return (json_report, previews, is_error). Exceptions become error reports."""
    specs = _tool_specs()
    if name not in specs:
        return {"ok": False, "error": {"type": "UnknownTool", "msg": f"unknown tool {name!r}; available: {', '.join(specs)}"}}, [], True
    fn: Callable[..., ToolResult] = specs[name]["fn"]
    args = {k: v for k, v in (arguments or {}).items() if v is not None}
    try:
        report, previews = fn(**args)
    except Exception as exc:  # noqa: BLE001 - surface every failure as structured JSON to the agent
        return {"ok": False, "tool": name, "error": {"type": type(exc).__name__, "msg": str(exc)}}, [], True
    report = {"ok": True, "tool": name, **report}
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
    return hasattr(_McpServer, "call_tool") and callable(getattr(_McpServer, "call_tool"))


def create_server():
    """Build the `mode8` MCP server (tools + resources) without starting a transport."""
    _require_mcp()
    if not _uses_decorator_api():
        return _McpServer(
            SERVER_NAME,
            version=__version__,
            instructions=SERVER_INSTRUCTIONS,
            on_list_tools=handle_list_tools,
            on_call_tool=handle_call_tool,
            on_list_resources=handle_list_resources,
            on_read_resource=handle_read_resource,
        )

    # Legacy (mcp 1.x) decorator API.
    server = _McpServer(SERVER_NAME, version=__version__, instructions=SERVER_INSTRUCTIONS)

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
