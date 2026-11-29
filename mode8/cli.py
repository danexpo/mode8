"""mode8.cli: Unified CLI for Mode 8 offline agentic pixel-art workflows."""
from __future__ import annotations

import argparse
import contextlib
import inspect
import json
import os
import pathlib
import re
import sys

from PIL import Image

from .errors import (InputError, NotFoundError, as_input_error, load_json_file, require_dir, require_file,
                     require_output_file, require_path, validate_output_name)
from . import __version__
from .exitcodes import CHECK_FAILED, OK, RUNTIME, USAGE
from .limits import check_size
from .limits import MAX_CANDIDATES, MAX_CANVAS_SIDE, MAX_FPS, MAX_PADDING, MAX_RENDER_RES, MAX_SCALE
from .anim import RIGS, animate_sprite, load_rig_file, save_anim_sheet
from .aseprite import export_aseprite_to_pngs, write_aseprite, write_aseprite_layers
from .autotile import AUTOTILE_FORMATS, export_autotile
from .doctor import run_doctor, setup_models
from .drafts import ARCHETYPES, make_draft
from .engines import ENGINE_FORMATS, EXPERIMENTAL_ENGINE_FORMATS
from .engines.unity import MAX_PIXELS_PER_UNIT, validate_pixels_per_unit
from .export import EXPORT_FORMATS, export_sprites, load_animations_file
from .font import FONT_EXPORT_FORMATS, MAX_EXPORT_SCALE, export_font
from .fx import FX_KINDS, generate_fx
from .gen import ART_TYPE_ORDER, generate_asset
from .inpaint import generate_cast, inpaint_region
from .lint import fix_sprite_image, lint_sprite
from .mcp_server import UI_MAX_SIDE, run_stdio_server
from .parts import default_parts_map, propose_parts_from_draft, render_parts_overlay, render_parts_rig, save_parts_map
from .pixelize import load_palette, pixelize, resolve_palette
from .errors import ConflictError, error_payload
from .project import ACTORS, Mode8Project, init_project
from .recolor import collect_sprite_paths, export_palette_shader, recolor_sprites, sprite_colors
from .tile import TILE_KINDS, generate_tile
from .ui import UI_FORMATS, UI_KINDS, UI_STYLES, generate_ui
from . import verify as verify_mod
from .verify import run_verify


def _parse_size(s: str | None) -> tuple[int, int] | None:
    if not s:
        return None
    parts = s.lower().split("x")
    if len(parts) != 2:
        raise argparse.ArgumentTypeError(f"size must be WxH, got '{s}'")
    try:
        w, h = int(parts[0]), int(parts[1])
    except ValueError:
        raise argparse.ArgumentTypeError(f"size must be WxH with integer dimensions, got '{s}'") from None
    if w <= 0 or h <= 0:
        raise argparse.ArgumentTypeError(f"size dimensions must be positive, got '{s}'")
    return (w, h)


def _positive_int(s: str) -> int:
    try:
        v = int(s)
    except (TypeError, ValueError):
        raise argparse.ArgumentTypeError(f"expected a positive integer, got '{s}'") from None
    if v < 1:
        raise argparse.ArgumentTypeError(f"expected a positive integer (>= 1), got '{s}'")
    return v


def _parse_csv(s: str | None) -> list[str] | None:
    if not s:
        return None
    items = [p.strip() for p in s.split(",") if p.strip()]
    return items or None


def _emissive_arg(value: str | None) -> str | list[str]:
    """`auto` / one color stay a string; `#a,#b` becomes a list."""
    items = _parse_csv(value)
    if not items:
        return "auto"
    return items[0] if len(items) == 1 else items


def _resolve_opt_palette(p: str | None) -> str | None:
    return resolve_palette(p) if p else None


def _parse_margins(s: str) -> tuple[int, int, int, int]:
    """`L,T,R,B` 9-slice margins (non-negative integers)."""
    parts = [p.strip() for p in str(s).split(",")]
    if len(parts) != 4:
        raise argparse.ArgumentTypeError(f"margins must be L,T,R,B (four integers), got '{s}'")
    try:
        values = tuple(int(p) for p in parts)
    except ValueError:
        raise argparse.ArgumentTypeError(f"margins must be L,T,R,B with integer values, got '{s}'") from None
    if any(v < 0 for v in values):
        raise argparse.ArgumentTypeError(f"margins must be non-negative, got '{s}'")
    return values  # type: ignore[return-value]


def _check_formats(spec: str | None, allowed: tuple[str, ...], what: str) -> list[str] | None:
    """Comma-separated `--formats` list validated against `allowed` (InputError -> exit 2).

    An explicitly empty selection (``--formats ""`` / ``,``) is an error, not "the default" (same rule
    as MCP and Studio); ``None`` (flag omitted) stays ``None``.
    """
    formats = _parse_csv(spec)
    if spec is not None and not formats:
        raise InputError(f"no {what} formats given; omit --formats for the default or choose from {', '.join(allowed)}")
    unknown = [f for f in formats or [] if f not in allowed]
    if unknown:
        raise InputError(f"unknown {what} format(s) {', '.join(unknown)}; choose from {', '.join(allowed)}")
    return formats


# `mode8.starters` is imported lazily (only `mode8 init --template` / `--list-templates` need it); this
# mirrors its TEMPLATES for --help text only. Validation always uses the real module.
STARTER_TEMPLATES = ("platformer", "topdown", "isometric", "scifi")


def _starters():
    from . import starters

    return starters


def _export_format_help() -> str:
    stable = ",".join(f for f in ENGINE_FORMATS if f not in EXPERIMENTAL_ENGINE_FORMATS)
    experimental = ",".join(f for f in ENGINE_FORMATS if f in EXPERIMENTAL_ENGINE_FORMATS)
    engines = f"engine exports {stable}" + (f", plus {experimental} (experimental)" if experimental else "")
    return ("Comma-separated formats: atlas,godot,gif,godot_scene,normal,emission; "
            f"{engines} (default: atlas,godot,gif)")


EMISSIVE_HELP = ("Emission-map glow selection: a preset (auto: bright saturated accents, foliage-safe; neon: cool "
                 "neon/magic hues; flame: warm fire/embers/gold; none: no emission) and/or comma-separated #rrggbb "
                 "colors, e.g. auto | neon | flame | none | #rrggbb[,...] | neon,#ffcc00")


def _add_emissive_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--emissive", default="auto", help=EMISSIVE_HELP + " (default: auto)")
    p.add_argument("--emissive-min-chroma", type=float, default=0.13,
                   help="Minimum OKLab chroma for preset-detected emissive pixels (default: 0.13)")
    p.add_argument("--emissive-min-lightness", type=float, default=0.58,
                   help="Minimum OKLab lightness 0..1 for preset-detected emissive pixels (default: 0.58)")
    p.add_argument("--emissive-exclude", default=None,
                   help="Comma-separated #rrggbb colors that never glow (e.g. a bright skin or UI color)")


def _emissive_kwargs(args: argparse.Namespace) -> dict:
    return {
        "emissive": _emissive_arg(args.emissive),
        "emissive_min_chroma": args.emissive_min_chroma,
        "emissive_min_lightness": args.emissive_min_lightness,
        "emissive_exclude": _parse_csv(args.emissive_exclude),
    }


def _add_sheet_cols(p: argparse.ArgumentParser) -> None:
    p.add_argument("--sheet-cols", type=_positive_int, default=12,
                   help="Contact sheet columns before wrapping to a new row (default: 12)")


def _add_quality_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--quality", action="store_true",
                   help="Also run the advisory pixel-art quality checks (orphan pixels, jaggies, ramp harmony)")
    p.add_argument("--quality-strict", action="store_true",
                   help="Like --quality, but quality warnings fail the command (exit 1)")
    p.add_argument("--quality-rules", default=None,
                   help="Comma-separated subset of orphan_pixels,jaggies,ramp_harmony (implies --quality)")


def _quality_rules(args: argparse.Namespace) -> list[str] | None:
    from .quality import QUALITY_RULES

    rules = _parse_csv(args.quality_rules)
    bad = [r for r in rules or [] if r not in QUALITY_RULES]
    if bad:
        raise InputError(f"unknown --quality-rules {bad}; choose from {', '.join(QUALITY_RULES)}")
    return rules


def _quality_requested(args: argparse.Namespace) -> bool:
    return bool(args.quality or args.quality_strict or args.quality_rules)


@contextlib.contextmanager
def _review_sheet_cols(fn, sheet_cols: int):
    """Make `mode8.gen` review sheets wrap at `sheet_cols` for one `fn` call that has no such option.

    Yields the extra kwargs to pass to `fn` (``{"sheet_cols": n}`` when it supports the option itself).
    Otherwise the review-sheet renderer is wrapped for the duration of the call (CLI: one call per process).
    """
    try:
        supported = "sheet_cols" in inspect.signature(fn).parameters
    except (TypeError, ValueError):
        supported = False
    if supported:
        yield {"sheet_cols": sheet_cols}
        return
    if sheet_cols == 12:
        yield {}
        return
    from . import sheet as sheet_mod

    original = sheet_mod.render_contact_sheet

    def wrapped(*a, **kw):
        kw.setdefault("max_cols", sheet_cols)
        return original(*a, **kw)

    sheet_mod.render_contact_sheet = wrapped
    try:
        yield {}
    finally:
        sheet_mod.render_contact_sheet = original


_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


class _Mode8ArgumentParser(argparse.ArgumentParser):
    """argparse parser whose usage errors are also reported as one JSON object on stdout.

    The human-readable usage + message still go to stderr, and the exit code stays 2 (USAGE):
    ``{"ok": false, "error": {"type": "UsageError", "msg": ..., "usage": ...}}``.

    Prefix abbreviations of long flags are disabled (on every subparser, which inherits this class),
    so only the documented flag names are part of the frozen CLI contract.
    """

    def __init__(self, *args, **kwargs) -> None:
        kwargs.setdefault("allow_abbrev", False)
        super().__init__(*args, **kwargs)

    def error(self, message: str):  # type: ignore[override]
        usage = _ANSI_RE.sub("", self.format_usage()).strip()  # Python 3.14+ may colorize usage
        msg = _ANSI_RE.sub("", message)
        print(json.dumps({"ok": False, "error": {"type": "UsageError", "msg": msg, "usage": usage}}),
              flush=True)
        self.print_usage(sys.stderr)
        self.exit(USAGE, f"{self.prog}: error: {message}\n")


def _build_parser() -> argparse.ArgumentParser:
    ap = _Mode8ArgumentParser(
        prog="mode8",
        description="Mode 8: Offline, agent-first draft-guided pixel-art & zero-boiling sprite animation pipeline.",
    )
    ap.add_argument("--version", action="version", version=f"mode8 {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)

    # mode8 init
    p_init = sub.add_parser("init", help="Initialize a Mode 8 project directory (mode8.toml, assets/, .mode8/), "
                            "optionally from a starter template with ready-made assets")
    p_init.add_argument("directory", nargs="?", default=".", help="Project root directory (default: .)")
    p_init.add_argument("--name", default=None)
    p_init.add_argument("--default-palette", default=None,
                        help="mode8.toml default_palette (default: nes_crimson_hero; set by the template with "
                        "--template)")
    p_init.add_argument("--default-size", default=None,
                        help=f"mode8.toml default_size, as WxH, each side 1..{MAX_CANVAS_SIDE} (default: 32x36)")
    p_init.add_argument("--comfy-url", default=None, help="ComfyUI server URL (default: http://127.0.0.1:8188)")
    p_init.add_argument("--template", default=None, metavar="TEMPLATE",
                        help="Scaffold a starter project with deterministic assets: " + ", ".join(STARTER_TEMPLATES))
    p_init.add_argument("--force", action="store_true",
                        help="With --template: overwrite existing template assets instead of skipping them")
    p_init.add_argument("--list-templates", action="store_true", help="Print the starter templates and exit")

    # mode8 draft
    p_dr = sub.add_parser("draft", help="Generate a 1x side-profile archetype pose draft")
    p_dr.add_argument("archetype", choices=ARCHETYPES)
    p_dr.add_argument("--palette", default=None, help="Palette path or bundled name (.gpl/.hex/.txt)")
    p_dr.add_argument("--size", default=None, help=f"Optional WxH override, each side 1..{MAX_CANVAS_SIDE}")
    p_dr.add_argument("--out", required=True)

    # mode8 gen
    p_g = sub.add_parser("gen", help="Generate draft-guided pixel art via local ComfyUI")
    p_g.add_argument("prompt")
    p_g.add_argument("--out", required=True)
    p_g.add_argument("--palette", default=None,
                     help="Palette path or bundled name (or use --colors N for an auto palette)")
    p_g.add_argument("--art-type", default=None, choices=list(ART_TYPE_ORDER),
                     help="Asset-type profile supplying preset/size/bg/outline/metric/dither/tiling defaults")
    p_g.add_argument("--colors", type=_positive_int, default=None,
                     help="Auto-palette color count when no --palette is given")
    p_g.add_argument("--metric", default=None, choices=["redmean", "oklab"])
    p_g.add_argument("--dither", default=None, choices=["none", "bayer2", "bayer4", "checker"])
    g_tx = p_g.add_mutually_exclusive_group()
    g_tx.add_argument("--tile-x", dest="tile_x", action="store_const", const=True, default=None,
                      help="Make the result tile seamlessly left/right")
    g_tx.add_argument("--no-tile-x", dest="tile_x", action="store_const", const=False,
                      help="Disable horizontal tiling (even for --art-type tile)")
    g_ty = p_g.add_mutually_exclusive_group()
    g_ty.add_argument("--tile-y", dest="tile_y", action="store_const", const=True, default=None,
                      help="Make the result tile seamlessly up/down")
    g_ty.add_argument("--no-tile-y", dest="tile_y", action="store_const", const=False,
                      help="Disable vertical tiling (even for --art-type tile)")
    p_g.add_argument("--preset", default=None, choices=["kleinedit", "zctrl", "style"],
                     help="Default: the --art-type preset, else kleinedit")
    p_g.add_argument("--draft", default=None)
    p_g.add_argument("--ref", default=None)
    p_g.add_argument("--size", default=None, help=f"Target WxH, each side 1..{MAX_CANVAS_SIDE}")
    p_g.add_argument("--bg", default=None, choices=["corners", "none", "opaque"],
                     help="corners: key the flat background to alpha; opaque: never key")
    p_g.add_argument("--n", type=int, default=3, help=f"Candidates to render, 1..{MAX_CANDIDATES} (default: 3)")
    p_g.add_argument("--seed", type=int, default=None)
    p_g.add_argument("--strength", type=float, default=0.78)
    p_g.add_argument("--res", type=int, default=1024, help=f"Render resolution, 1..{MAX_RENDER_RES} (default: 1024)")
    p_g.add_argument("--key-tol", type=int, default=55, help="Chroma-key tolerance (default: 55)")
    p_g.add_argument("--key-color", default="auto",
                     help="Chroma-key color: auto, magenta, green, cyan, blue, yellow, orange, or #rrggbb")
    p_g.add_argument("--no-despill", dest="despill", action="store_false",
                     help="Keep chroma-key blended edge pixels (skip edge despill before palette snapping)")
    g_outline = p_g.add_mutually_exclusive_group()
    g_outline.add_argument("--outline-black", dest="outline_black", action="store_const", const=True,
                           default=None, help="Force a 1px black outer outline")
    g_outline.add_argument("--no-outline-black", dest="outline_black", action="store_const", const=False,
                           help="Disable the black outline (even if the --art-type profile uses one)")
    p_g.add_argument("--midnight-sky", action="store_true")
    p_g.add_argument("--sheet", default=None, help="Save zoomed contact sheet PNG for inline review")
    _add_sheet_cols(p_g)
    p_g.add_argument("--keep-candidates", default=None, help="Directory to retain all candidate and raw PNGs")
    p_g.add_argument("--workflow", default=None, help="Custom ComfyUI API workflow JSON template path")

    # mode8 inpaint
    p_inp = sub.add_parser("inpaint", help="Regenerate only a masked region while preserving pinned hand-painted pixels")
    p_inp.add_argument("master", help="Master sprite PNG")
    p_inp.add_argument("prompt", help="Prompt describing the regenerated region")
    p_inp.add_argument("--mask", required=True, help="Mask PNG (opaque/bright pixels = editable region)")
    p_inp.add_argument("--palette", required=True, help="Palette path or bundled name")
    p_inp.add_argument("--out", required=True)
    p_inp.add_argument("--pins", default=None, help="Optional pinned-pixel mask PNG (preserved verbatim)")
    p_inp.add_argument("--preset", default="kleinedit", choices=["kleinedit", "zctrl"])
    p_inp.add_argument("--n", type=int, default=3, help=f"Candidates to render, 1..{MAX_CANDIDATES} (default: 3)")
    p_inp.add_argument("--seed", type=int, default=None)
    p_inp.add_argument("--no-outline-black", dest="outline_black", action="store_false",
                       help="Do not add the 1px black outer outline")
    p_inp.add_argument("--key-tol", type=int, default=55)
    p_inp.add_argument("--sheet", default=None)
    _add_sheet_cols(p_inp)
    p_inp.add_argument("--keep-candidates", default=None)
    p_inp.add_argument("--workflow", default=None)

    # mode8 cast
    p_cast = sub.add_parser("cast", help="Batch-generate a style-locked character cast from a JSON/TOML manifest")
    p_cast.add_argument("manifest", help="Cast manifest JSON or TOML file")
    p_cast.add_argument("--out-dir", required=True)
    p_cast.add_argument("--style-ref", default=None, help="Optional approved master sprite to lock style across cast")
    p_cast.add_argument("--dry-run", action="store_true", help="Validate manifest and print planned jobs without ComfyUI")

    # mode8 parts
    p_parts = sub.add_parser("parts", help="Generate a default or auto-proposed indexed part-label map PNG")
    p_parts.add_argument("image", help="Master sprite or 1x draft PNG")
    p_parts.add_argument("--out", required=True, help="Output indexed parts.png path")
    p_parts.add_argument("--rig", default="humanoid", choices=RIGS)
    p_parts.add_argument("--facing", default="right", choices=["left", "right"])
    p_parts.add_argument("--propose", action="store_true", help="Auto-infer parts from a 1x draft by color & bands")
    p_parts.add_argument("--overlay", default=None, help="Optional colorized RGBA overlay preview PNG")

    # mode8 anim
    p_a = sub.add_parser("anim", help="Generate zero-boiling pixel-locked animation frames from a master sprite")
    p_a.add_argument("master", help="Approved master sprite PNG")
    p_a.add_argument("--rig", default=None, choices=RIGS, help="Built-in proportional rig")
    p_a.add_argument("--rig-file", default=None, help="Custom JSON rig specification file")
    p_a.add_argument("--parts", default=None, help="Optional indexed parts.png label map to drive part articulation")
    p_a.add_argument("--out-dir", required=True)
    p_a.add_argument("--prefix", default=None)
    p_a.add_argument("--facing", default=None, choices=["left", "right"])
    p_a.add_argument("--frames", default=None, help="Comma-separated frame or animation names (e.g. idle,walk)")
    p_a.add_argument("--sheet", default=None, help="Optional zoomed animation strip PNG")
    _add_sheet_cols(p_a)

    # mode8 tile
    p_t = sub.add_parser("tile", help="Generate deterministic 8-bit/16-bit tiles, weapons, props, or HUD portraits")
    p_t.add_argument("kind", choices=TILE_KINDS)
    p_t.add_argument("--out", required=True)
    p_t.add_argument("--palette", default=None, help="Palette path or bundled name")
    p_t.add_argument("--size", default=None, help=f"Optional WxH, each side 1..{MAX_CANVAS_SIDE}")
    p_t.add_argument("--source", default=None, help="Source sprite PNG (for hud_portrait)")

    # mode8 autotile
    p_at = sub.add_parser("autotile", help="Generate 16-tile or 47-tile blob autotiles + Godot TileSet / Tiled TSX")
    p_at.add_argument("source", help="Base tile PNG path OR a tile kind (e.g. 'brick')")
    p_at.add_argument("--out-dir", required=True)
    p_at.add_argument("--name", default="terrain")
    p_at.add_argument("--palette", default=None, help="Palette path or bundled name")
    p_at.add_argument("--layout", default="blob16", choices=["blob16", "blob47"])
    p_at.add_argument("--formats", default="godot,tiled", help="Comma-separated extra exports: godot,tiled")
    p_at.add_argument("--godot-res-prefix", default="res://assets")
    p_at.add_argument("--border-px", type=int, default=2)

    # mode8 aseprite
    p_ase = sub.add_parser("aseprite", help="Import or export Aseprite (.ase/.aseprite) files")
    ase_sub = p_ase.add_subparsers(dest="ase_cmd", required=True)
    p_ase_exp = ase_sub.add_parser("export", help="Write PNG frame(s) or directory into an .aseprite file, or a "
                                   "project asset (--project-root/--asset, --layered for its layer stack)")
    p_ase_exp.add_argument("inputs", nargs="*", help="Directory of PNGs or explicit frame PNG paths")
    p_ase_exp.add_argument("--project-root", default=None,
                           help="Project root (with --asset: export a project asset)")
    p_ase_exp.add_argument("--asset", default=None, help="Project asset name (assets/<name>/)")
    p_ase_exp.add_argument("--layered", action="store_true",
                           help="With --project-root/--asset: write the asset's layer stack as real Aseprite "
                           "layers")
    p_ase_exp.add_argument("--out", required=True, help="Output .aseprite path")
    p_ase_exp.add_argument("--fps", type=int, default=8)
    p_ase_exp.add_argument("--palette", default=None)
    p_ase_exp.add_argument("--color-depth", type=int, default=32, choices=[8, 32],
                           help="Aseprite color depth: 32 (RGBA, default) or 8 (indexed)")
    p_ase_imp = ase_sub.add_parser("import", help="Extract frames from an .ase/.aseprite file to PNGs")
    p_ase_imp.add_argument("source", help="Input .ase or .aseprite path")
    p_ase_imp.add_argument("--out-dir", required=True)
    p_ase_imp.add_argument("--prefix", default=None)

    # mode8 lint
    p_l = sub.add_parser("lint", help="Lint a sprite for binary alpha, size, palette, silhouette IoU, and facing")
    p_l.add_argument("sprite")
    p_l.add_argument("--size", default=None)
    p_l.add_argument("--palette", default=None, help="Palette path or bundled name")
    p_l.add_argument("--draft", default=None)
    p_l.add_argument("--min-iou", type=float, default=0.60)
    p_l.add_argument("--max-colors", type=int, default=None)
    p_l.add_argument("--check-interior-black", action="store_true", help="Fail if #000000 appears inside sprite interior")
    p_l.add_argument("--no-allow-outline-black", dest="allow_outline_black", action="store_false",
                     help="Disallow #000000 even on outer outline")
    p_l.add_argument("--fix", action="store_true", help="Auto-fix alpha, stray islands, and off-palette pixels")
    p_l.add_argument("--out", default=None, help="Output path for --fix (defaults to overwriting sprite)")
    p_l.add_argument("--metric", default="redmean", choices=["redmean", "oklab"])
    _add_quality_args(p_l)

    # mode8 pixelize
    p_p = sub.add_parser("pixelize", help="Grid-snap, pre-key alpha, and palette-quantize an existing image")
    p_p.add_argument("source", help="Image to pixelize")
    p_p.add_argument("--out", required=True)
    p_p.add_argument("--size", default=None, help=f"Target grid WxH, each side 1..{MAX_CANVAS_SIDE}")
    p_p.add_argument("--palette", default=None, help="Palette path or bundled name")
    p_p.add_argument("--colors", type=_positive_int, default=None)
    p_p.add_argument("--bg", default=None, choices=["corners"])
    p_p.add_argument("--metric", default="redmean", choices=["redmean", "oklab"])
    p_p.add_argument("--dither", default="none", choices=["none", "bayer2", "bayer4", "checker"])
    p_p.add_argument("--preview", type=int, default=0)

    # mode8 export
    p_e = sub.add_parser("export", help="Export sprite frames into packed atlas + JSON, Godot SpriteFrames, and GIF")
    p_e.add_argument("inputs", nargs="+", help="Directory of PNGs or explicit frame PNG paths")
    p_e.add_argument("--out-dir", required=True)
    p_e.add_argument("--name", default="sprite", help="Base name for exported files")
    p_e.add_argument("--formats", default="atlas,godot,gif", help=_export_format_help())
    p_e.add_argument("--palette", default=None,
                     help="Palette path or bundled name for the engine formats (indexed: the exact color table)")
    p_e.add_argument("--pixels-per-unit", type=_positive_int, default=None,
                     help=f"Engine option pixels_per_unit for unity, 1..{MAX_PIXELS_PER_UNIT} (default: 16)")
    p_e.add_argument("--guid-namespace", default=None, metavar="NAME",
                     help="Engine option guid_namespace for unity: seeds the .meta GUIDs so exports from different "
                     "projects do not collide (default: none)")
    p_e.add_argument("--fps", type=int, default=8, help=f"Frame rate, 1..{MAX_FPS} (default: 8)")
    p_e.add_argument("--animations", default=None, metavar="FILE",
                     help="JSON animations {anim: {frames, fps, loop}} or a Mode 8 asset sidecar "
                     "(assets/<name>/master.m8.json: its recorded frames.animations, the timing Studio uses); "
                     "default: inferred from the frame names")
    p_e.add_argument("--gif-scale", type=int, default=4, help=f"GIF upscale, 1..{MAX_SCALE} (default: 4)")
    p_e.add_argument("--godot-res-prefix", default="res://assets")
    p_e.add_argument("--padding", type=int, default=1, help=f"Atlas frame padding in pixels, 0..{MAX_PADDING} (default: 1)")
    p_e.add_argument("--parts", default=None, help="Indexed part-label map PNG (refines boxes and lighting maps)")
    p_e.add_argument("--master", default=None, help="Master sprite PNG the parts map was painted on")
    p_e.add_argument("--facing", default=None, choices=["left", "right"], help="Sprite facing for godot_scene boxes")
    p_e.add_argument("--bevel", type=float, default=2.5, help="Normal-map bevel radius in pixels (default: 2.5)")
    p_e.add_argument("--strength", type=float, default=2.0, help="Normal-map strength (default: 2.0)")
    p_e.add_argument("--levels", type=int, default=8, help="Normal-map quantization levels (default: 8)")
    _add_emissive_args(p_e)

    # mode8 ui
    p_ui = sub.add_parser("ui", help="Generate a palette-locked 9-slice UI kit (dialog boxes, panels, buttons, slots, "
                          "health bars) + JSON metadata + Godot StyleBoxTexture/Theme .tres")
    p_ui.add_argument("--kinds", default="all", help=f"Comma-separated UI kinds or 'all' (default): "
                      f"{', '.join(UI_KINDS)}; button emits every state and health_bar its frame and fill. "
                      "With --source, name the single piece key instead, e.g. panel or button_hover")
    p_ui.add_argument("--out-dir", required=True)
    p_ui.add_argument("--palette", default=None, help="Palette path or bundled name")
    p_ui.add_argument("--style", default=None, choices=list(UI_STYLES),
                      help="Generated kit style (default: bevel; not used with --source)")
    p_ui.add_argument("--name", default="ui", help="Base name for the written files (default: ui)")
    p_ui.add_argument("--formats", default=",".join(UI_FORMATS),
                      help=f"Comma-separated outputs: {','.join(UI_FORMATS)} (default: all)")
    p_ui.add_argument("--size", default=None,
                      help=f"Optional WxH override for every requested kind, each side 1..{UI_MAX_SIDE} "
                      "(not used with --source)")
    p_ui.add_argument("--source", default=None, metavar="PNG",
                      help="Re-export a hand-edited piece PNG instead of generating (needs --margins)")
    p_ui.add_argument("--margins", type=_parse_margins, default=None, metavar="L,T,R,B",
                      help="9-slice margins for --source, e.g. 4,4,4,4")
    p_ui.add_argument("--sheet", default=None, help="Optional labeled contact sheet PNG")
    p_ui.add_argument("--godot-res-prefix", default="res://assets")

    # mode8 font
    p_fn = sub.add_parser("font", help="Export the built-in 5x7 pixel font as an AngelCode BMFont .fnt + PNG atlas "
                          "+ JSON")
    p_fn.add_argument("--out-dir", required=True)
    p_fn.add_argument("--name", default="font", help="Base name for the written files (default: font)")
    p_fn.add_argument("--color", default="#ffffff", help="Glyph color #rrggbb (default: #ffffff)")
    p_fn.add_argument("--outline", default=None, help="Optional 1px (x scale) outline color #rrggbb")
    p_fn.add_argument("--shadow", default=None, help="Optional drop-shadow color #rrggbb")
    p_fn.add_argument("--scale", type=_positive_int, default=1, help=f"Integer scale 1..{MAX_EXPORT_SCALE} (default: 1)")
    p_fn.add_argument("--formats", default=",".join(FONT_EXPORT_FORMATS),
                      help=f"Comma-separated outputs: {','.join(FONT_EXPORT_FORMATS)} (default: all)")

    # mode8 import
    p_imp = sub.add_parser("import", help="Import a sprite sheet/strip PNG, a directory of PNG frames, or an "
                           ".ase/.aseprite file as a Mode 8 project asset")
    p_imp.add_argument("source", help="Sprite sheet PNG, directory of frame PNGs, or .ase/.aseprite file")
    p_imp.add_argument("--project-root", default=".", help="Project root (auto-initialized if needed; default: .)")
    p_imp.add_argument("--name", required=True, help="Asset name (assets/<name>/)")
    p_imp.add_argument("--cell-size", type=_parse_size, default=None, help="Sheet cell size WxH")
    p_imp.add_argument("--cols", type=_positive_int, default=None, help="Sheet grid columns")
    p_imp.add_argument("--rows", type=_positive_int, default=None, help="Sheet grid rows")
    p_imp.add_argument("--margin", type=int, default=0, help="Sheet border margin in pixels")
    p_imp.add_argument("--spacing", type=int, default=0, help="Pixels between sheet cells")
    p_imp.add_argument("--keep-empty", action="store_true", help="Keep fully transparent sheet cells")
    p_imp.add_argument("--frame-names", default=None, help="Comma-separated frame names, one per imported frame")
    p_imp.add_argument("--palette", default=None,
                       help="Existing project/bundled palette name; otherwise palettes/<palette or name>.gpl is "
                       "extracted from the art")
    p_imp.add_argument("--master-frame", default=None, help="Frame to use as master (default: idle, else first)")
    p_imp.add_argument("--fps", type=int, default=8, help="Animation fps for PNG sources (Aseprite uses its own)")
    p_imp.add_argument("--art-type", default=None, choices=ART_TYPE_ORDER, help="Asset-type profile to record")
    p_imp.add_argument("--layers", default="flatten", choices=["keep", "flatten"],
                       help="Aseprite sources: keep the master frame's layers as the asset's layer stack, or "
                       "flatten to composited pixels (default: flatten)")

    # mode8 maps
    p_maps = sub.add_parser("maps", help="Generate 2D lighting maps (normal map + emission) for sprite frames")
    p_maps.add_argument("inputs", nargs="+", help="Sprite PNG(s) or directories of PNGs")
    p_maps.add_argument("--out-dir", required=True)
    p_maps.add_argument("--parts", default=None, help="Indexed part-label map PNG")
    p_maps.add_argument("--bevel", type=float, default=2.5, help="Bevel radius in pixels (default: 2.5)")
    p_maps.add_argument("--strength", type=float, default=2.0, help="Normal strength (default: 2.0)")
    p_maps.add_argument("--levels", type=int, default=8, help="Normal quantization levels (default: 8)")
    _add_emissive_args(p_maps)
    p_maps.add_argument("--name", default=None,
                        help="Base name for the written files: <name>_n.png / <name>_e.png for a single sprite, "
                        "<name>_<stem>_n.png / _e.png per sprite when the inputs hold several (default: <stem>)")

    # mode8 recolor
    p_rc = sub.add_parser("recolor", help="Palette-swap sprites deterministically and/or export a Godot palette shader")
    p_rc.add_argument("inputs", nargs="+", help="Sprite PNG(s) or directories of PNGs")
    p_rc.add_argument("--out-dir", required=True)
    p_rc.add_argument("--source-palette", default=None,
                      help="Source palette (default: the sprites' own opaque non-black colors)")
    p_rc.add_argument("--target-palette", default=None, help="Target palette path or bundled name")
    p_rc.add_argument("--color-map", default=None, help='JSON color map file {"#rrggbb": "#rrggbb"}')
    p_rc.add_argument("--shader", action="store_true",
                      help="Also write a Godot 4 palette-swap shader + lookup texture + ShaderMaterial")
    p_rc.add_argument("--variants", default=None,
                      help="Comma-separated name=palette pairs for --shader (default: the --target-palette)")
    p_rc.add_argument("--name", default="sprite", help="Base name for --shader exports (default: sprite)")
    p_rc.add_argument("--godot-res-prefix", default="res://assets")

    # mode8 fx
    p_fx = sub.add_parser("fx", help="Generate deterministic palette-locked VFX frames (sprite or standalone effects)")
    p_fx.add_argument("--kinds", required=True, help=f"Comma-separated effects: {', '.join(FX_KINDS)}")
    p_fx.add_argument("--out-dir", required=True)
    p_fx.add_argument("--source", default=None, help="Master sprite PNG (required for sprite-derived effects)")
    p_fx.add_argument("--palette", default=None, help="Palette path or bundled name")
    p_fx.add_argument("--frame-count", type=_positive_int, default=6, help="Frames per effect (default: 6)")
    p_fx.add_argument("--size", default=None, help="WxH canvas for standalone effects")
    p_fx.add_argument("--seed", type=int, default=0)
    p_fx.add_argument("--prefix", default=None)
    p_fx.add_argument("--sheet", default=None, help="Optional zoomed contact sheet PNG")
    _add_sheet_cols(p_fx)

    # mode8 doctor
    p_doc = sub.add_parser("doctor", help="Check ComfyUI reachability, required nodes, and installed models")
    p_doc.add_argument("--comfy-url", default=None, help="ComfyUI server URL (default: COMFY_URL or http://127.0.0.1:8188)")
    p_doc.add_argument("--preset", default="all", choices=["all", "kleinedit", "zctrl", "style"])

    # mode8 setup
    p_set = sub.add_parser("setup", help="Download required Apache-2.0 models into a ComfyUI directory")
    p_set.add_argument("--comfy-dir", required=True, help="Path to local ComfyUI installation directory")
    p_set.add_argument("--preset", default="kleinedit", choices=["kleinedit", "zctrl", "style", "all"])
    p_set.add_argument("--dry-run", action="store_true", help="Print planned downloads without downloading files")

    # mode8 verify
    p_v = sub.add_parser("verify", help="Verify exported sprite assets and optional headless Godot render probe")
    p_v.add_argument("--assets-dir", default=None, help="Directory of exported pixel-art PNGs")
    p_v.add_argument("--palette", default=None, help="Optional master palette path or bundled name")
    p_v.add_argument("--check-interior-black", action="store_true")
    p_v.add_argument("--exclude", default=None, help="Comma-separated filename globs to exclude (e.g. '*_sheet.png,*_atlas.png')")
    p_v.add_argument("--godot-project", default=None, help="Optional Godot 4 project directory for live probe")
    p_v.add_argument("--probe-scene", default=None, help="Optional Godot probe scene (must emit 'SYNC_CHECK dx=<float>')")
    p_v.add_argument("--max-dx", type=float, default=2.5, help="Max allowed sprite-to-actor drift in pixels")
    p_v.add_argument("--godot-bin", default=None, help="Godot 4 binary (default: GODOT_BIN or 'godot')")
    p_v.add_argument("--check-anim", action="store_true",
                     help="Check animation frame stability per frame subdirectory")
    p_v.add_argument("--max-foot-drift", type=int, default=2,
                     help="With --check-anim: max allowed foot-line drift in pixels (default 2)")
    p_v.add_argument("--max-bbox-jitter", type=int, default=4,
                     help="With --check-anim: max allowed bbox size/center jitter in pixels (default 4)")
    p_v.add_argument("--include-root", action="store_true",
                     help="With --check-anim: also treat loose PNGs directly in --assets-dir as one animation")
    _add_quality_args(p_v)

    # mode8 layers
    p_ly = sub.add_parser("layers", help="Inspect and edit a project asset's layer stack (journaled, undoable)")
    ly_common = argparse.ArgumentParser(add_help=False)
    ly_common.add_argument("--project-root", required=True, help="Project root (contains mode8.toml)")
    ly_common.add_argument("--asset", required=True, help="Asset name (assets/<name>/)")
    ly_common.add_argument("--expected-sha256", default=None,
                           help="Refuse the edit (ConflictError) unless master.png still has this SHA-256")
    ly_common.add_argument("--actor", default="cli", choices=list(ACTORS), help="Journal actor (default: cli)")
    ly_sub = p_ly.add_subparsers(dest="layers_cmd", required=True)
    ly_sub.add_parser("list", parents=[ly_common], help="Print the layer stack (bottom -> top) and master SHA-256")
    ly_add = ly_sub.add_parser("add", parents=[ly_common],
                               help="Add a layer (blank unless --image-path); a flat asset becomes a stack first")
    ly_add.add_argument("--image-path", default=None,
                        help="Layer PNG (canvas size); default: blank transparent layer")
    ly_add.add_argument("--name", default=None, help="Layer display name")
    ly_add.add_argument("--layer-id", default=None, help="Layer id (default: auto layer-N)")
    ly_add.add_argument("--opacity", type=int, default=255, help="Opacity 0..255 (default: 255)")
    ly_add_vis = ly_add.add_mutually_exclusive_group()
    ly_add_vis.add_argument("--visible", dest="visible", action="store_const", const=True, default=True,
                            help="Add the layer visible (default)")
    ly_add_vis.add_argument("--hidden", dest="visible", action="store_const", const=False,
                            help="Add the layer hidden")
    ly_add.add_argument("--position", default="top", metavar="POSITION",
                        help="Where to insert: top (default), bottom, above:<id> or below:<id>")
    ly_set = ly_sub.add_parser("set", parents=[ly_common], help="Change a layer's pixels and/or properties")
    ly_set.add_argument("--layer-id", required=True, help="Layer id")
    ly_set.add_argument("--name", default=None, help="New display name")
    ly_set.add_argument("--opacity", type=int, default=None, help="New opacity 0..255")
    ly_vis = ly_set.add_mutually_exclusive_group()
    ly_vis.add_argument("--visible", dest="visible", action="store_const", const=True, default=None,
                        help="Show the layer")
    ly_vis.add_argument("--hidden", dest="visible", action="store_const", const=False, help="Hide the layer")
    ly_set.add_argument("--image-path", default=None, help="Replace the layer's pixels with this PNG (canvas size)")
    ly_set.add_argument("--expected-layer-sha256", default=None,
                        help="Refuse the edit (ConflictError) unless the layer PNG still has this SHA-256")
    ly_rm = ly_sub.add_parser("delete", parents=[ly_common], help="Delete a layer (never the last one)")
    ly_rm.add_argument("--layer-id", required=True, help="Layer id")
    ly_ord = ly_sub.add_parser("reorder", parents=[ly_common], help="Reorder the stack")
    ly_ord.add_argument("--order", required=True, help="Comma-separated layer ids, bottom -> top (all of them)")
    ly_mg = ly_sub.add_parser("merge-down", parents=[ly_common], help="Merge a layer down into the layer below it")
    ly_mg.add_argument("--layer-id", required=True, help="Layer id to merge down")
    ly_sub.add_parser("flatten", parents=[ly_common], help="Drop the layer stack, keeping the flattened master")

    # mode8 mcp
    sub.add_parser("mcp", help="Run the Mode 8 stdio MCP server for coding agents")

    # mode8 studio
    p_st = sub.add_parser("studio", help="Launch the local Mode 8 Studio pixel-art editor & AI workbench GUI")
    p_st.add_argument("directory", nargs="?", default=".", help="Project root directory (auto-initializes if needed)")
    p_st.add_argument("--host", default="127.0.0.1", help="Bind address (default: 127.0.0.1)")
    p_st.add_argument("--port", type=int, default=8420, help="Port number 1..65535 (default: 8420)")
    p_st.add_argument("--no-browser", action="store_true", help="Do not automatically open the browser")
    p_st.add_argument("--comfy-url", default=None, help="Optional ComfyUI server URL override")
    p_st.add_argument("--allow-host", default=None,
                      help="Comma-separated extra Host header names/IPs to accept (e.g. a LAN hostname)")

    # mode8 schema
    from .schema import SECTIONS as SCHEMA_SECTIONS

    p_sc = sub.add_parser("schema", help="Print the machine-readable Mode 8 contract (CLI commands, MCP tools, exit "
                          "codes, formats, project format, Studio routes, limits) as one JSON document")
    p_sc.add_argument("--section", default=None, choices=list(SCHEMA_SECTIONS),
                      help="Print only this section (default: all)")

    return ap


def _load_frame_dict(inputs: list[str]) -> dict[str, Image.Image]:
    paths: list[pathlib.Path] = []
    for raw in inputs:
        p = pathlib.Path(raw)
        if p.is_dir():
            paths.extend(sorted(p.glob("*.png")))
        else:
            paths.append(p)
    if not paths:
        raise NotFoundError("no PNG frame files found")
    frames: dict[str, Image.Image] = {}
    for p in paths:
        frames[p.stem] = Image.open(p).convert("RGBA")
    return frames


def _parse_variants(spec: str | None) -> dict[str, str]:
    out: dict[str, str] = {}
    for item in _parse_csv(spec) or []:
        name, sep, pal = item.partition("=")
        if not sep or not name.strip() or not pal.strip():
            raise InputError(f"--variants entries must be name=palette, got {item!r}")
        out[name.strip()] = resolve_palette(pal.strip())
    return out


def _cmd_recolor(args: argparse.Namespace) -> int:
    validate_output_name(args.name, "--name")
    from_pal = _resolve_opt_palette(args.source_palette)
    to_pal = _resolve_opt_palette(args.target_palette)
    if not (to_pal or args.color_map or args.shader):
        raise InputError("mode8 recolor needs --target-palette PALETTE, --color-map MAP.json and/or --shader")
    color_map = load_json_file(args.color_map, "--color-map file") if args.color_map else None
    res: dict = {}
    if to_pal or color_map is not None:
        res = recolor_sprites(args.inputs, args.out_dir, source_palette=from_pal, target_palette=to_pal,
                              color_map=color_map)
    if args.shader:
        variants = _parse_variants(args.variants)
        if not variants and to_pal:
            variants = {os.path.splitext(os.path.basename(to_pal))[0]: to_pal}
        if not variants:
            raise InputError("--shader needs --variants name=palette[,...] or a --target-palette")
        src = from_pal or sprite_colors(collect_sprite_paths(args.inputs))
        res["shader"] = export_palette_shader(src, variants, args.out_dir, name=args.name,
                                              godot_res_prefix=args.godot_res_prefix)
    _emit(res)
    return OK


def _open_cli_project(root: str) -> Mode8Project:
    project = Mode8Project(root)
    project.load_config()  # FileNotFoundError when mode8.toml is missing
    return project


def _layer_image(project: Mode8Project, name: str, layer: dict) -> Image.Image:
    with Image.open(project.resolve_path(project._layers_rel(name, layer["file"]))) as im:
        return im.convert("RGBA")


def _aseprite_export_asset(args: argparse.Namespace, pal_list) -> dict:
    """`mode8 aseprite export --project-root DIR --asset NAME [--layered] --out FILE`."""
    if not args.project_root or not args.asset:
        raise InputError("exporting a project asset needs both --project-root DIR and --asset NAME")
    if args.inputs:
        raise InputError("pass either frame PNG inputs or --project-root/--asset, not both")
    project = _open_cli_project(args.project_root)
    with project._locked():
        layers = project.get_layers(args.asset)
        if args.layered:
            if layers is None:
                raise NotFoundError(f"asset {args.asset!r} has no layers; drop --layered to export its flat master",
                                    asset=args.asset)
            images = {layer["id"]: _layer_image(project, args.asset, layer) for layer in layers}
            res = write_aseprite_layers(args.out, layers, images, palette=pal_list, color_depth=args.color_depth)
        else:
            with Image.open(project.asset_dir(args.asset) / "master.png") as im:
                master = im.convert("RGBA")
            res = write_aseprite(args.out, {args.asset: master}, fps=args.fps, palette=pal_list,
                                 color_depth=args.color_depth)
    res = dict(res)
    res.update({"project_root": str(project.root), "asset": args.asset, "layered": layers is not None,
                "layer_count": len(layers) if layers else 0, "layers_exported": bool(args.layered)})
    return res




def _load_png(path: str) -> Image.Image:
    require_file(path, "image")
    with Image.open(path) as im:
        im.seek(0)
        return im.convert("RGBA")


def _cmd_layers(args: argparse.Namespace) -> dict:
    """`mode8 layers list|add|set|delete|reorder|merge-down|flatten` (one journal entry per edit).

    Every edit report's ``action`` is the MCP ``mode8_project_edit_layers`` action / Studio vocabulary
    (``add``, ``set``, ``delete``, ``reorder``, ``merge_down``, ``flatten``).
    """
    from .project import sha256_file

    from .mcp_server import _position_index

    project = _open_cli_project(args.project_root)
    name = args.asset
    action = args.layers_cmd.replace("-", "_")
    kw = {"expected_sha256": args.expected_sha256 or None, "actor": args.actor}
    if action == "list":
        with project._locked():
            project._require_asset(name)
            layers = project.get_layers(name)
            sha = sha256_file(project.asset_dir(name) / "master.png")
        # The MCP mode8_project_layers / Studio GET .../layers shape.
        return {"ok": True, "asset": name, "layered": layers is not None, "layer_count": len(layers) if layers else 0,
                "layers": layers, "master_sha256": sha, "can_undo": project.can_undo(name),
                "can_redo": project.can_redo(name)}
    if action == "add":
        image = _load_png(args.image_path) if args.image_path else None
        with project._locked():
            index = _position_index(project.get_layers(name), args.position)
            res = project.add_layer(name, image=image, layer_name=args.name, layer_id=args.layer_id, index=index,
                                    visible=args.visible, opacity=args.opacity, **kw)
    elif action == "set":
        props = {"layer_name": args.name, "visible": args.visible, "opacity": args.opacity}
        has_props = any(v is not None for v in props.values())
        if args.image_path is None and not has_props:
            raise InputError("mode8 layers set needs --image-path and/or --name / --opacity / --visible / --hidden")
        if args.name is not None:
            Mode8Project._check_layer_name(args.name)  # validate before any write
        if args.opacity is not None:
            Mode8Project._check_opacity(args.opacity)
        with project._locked():
            entries = []
            if args.image_path is not None:
                res = project.save_layer(name, args.layer_id, _load_png(args.image_path),
                                         expected_layer_sha256=args.expected_layer_sha256 or None, **kw)
                entries.append(res["entry_id"])
                kw["expected_sha256"] = None  # the master just changed under our own lock
            elif args.expected_layer_sha256:
                layers = project.get_layers(name)
                if layers is None:
                    raise NotFoundError(f"asset {name!r} has no layers", asset=name)
                row = next((l for l in layers if l["id"] == args.layer_id), None)
                if row is None:
                    raise NotFoundError(f"unknown layer id {args.layer_id!r}; layers: {[l['id'] for l in layers]}",
                                        layer_id=args.layer_id)
                if row["sha256"] != args.expected_layer_sha256:
                    raise ConflictError(f"assets/{name}/layers/{row['file']}", args.expected_layer_sha256,
                                        row["sha256"])
            previous = res["previous_sha256"] if entries else None
            if has_props:
                res = project.set_layer_props(name, args.layer_id, **props, **kw)
                entries.append(res["entry_id"])
            res = dict(res, entries=entries)
            if previous is not None:
                res["previous_sha256"] = previous
    elif action == "delete":
        res = project.delete_layer(name, args.layer_id, **kw)
    elif action == "reorder":
        order = _parse_csv(args.order)
        if not order:
            raise InputError("--order needs comma-separated layer ids, bottom -> top")
        res = project.reorder_layers(name, order, **kw)
    elif action == "merge_down":
        res = project.merge_layer_down(name, args.layer_id, **kw)
    elif action == "flatten":
        res = project.flatten_asset_layers(name, **kw)
    else:  # pragma: no cover - argparse enforces the choices
        raise InputError(f"unknown layers action {action!r}")
    return {"ok": True, "action": action, **res}


def _config_conflict(path: str, conflicts: dict) -> InputError:
    """`mode8 init` on an existing project with --name / --default-palette / --default-size / --comfy-url values
    that differ from its mode8.toml (an existing config is never rewritten; edit mode8.toml instead)."""
    flags = ", ".join(f"{flag} {c['given']!r} (mode8.toml {c['key']} = {c['config']!r})"
                      for flag, c in conflicts.items())
    return InputError(f"{path} already exists and differs from {flags}; init never rewrites an existing "
                      "config -- edit mode8.toml instead", path=path, conflicts=conflicts)


def _cmd_init(args: argparse.Namespace) -> dict:
    """`mode8 init [DIR]`, `mode8 init DIR --template T [--force]` and `mode8 init --list-templates`."""
    if args.list_templates:
        starters = _starters()
        res: dict = {"templates": list(starters.TEMPLATES)}
        describe = getattr(starters, "describe_templates", None)
        if describe is not None:
            res["details"] = describe()
        return res
    if args.template is None:
        if args.force:
            raise InputError("--force only applies with --template")
        root = pathlib.Path(args.directory)
        cfg_path = root / "mode8.toml"
        size = _parse_size(args.default_size)
        if cfg_path.is_file():
            current = Mode8Project(root).load_config()  # version-checked before anything else
            given = {"--name": ("name", args.name), "--default-palette": ("default_palette", args.default_palette),
                     "--default-size": ("default_size", list(size) if size else None),
                     "--comfy-url": ("comfy_url", args.comfy_url)}
            conflicts = {flag: {"key": key, "given": value, "config": current.get(key)}
                         for flag, (key, value) in given.items() if value is not None and value != current.get(key)}
            if conflicts:
                raise _config_conflict(str(cfg_path.resolve()), conflicts)
        created = not cfg_path.is_file()
        cfg = init_project(
            root,
            name=args.name,
            default_palette=args.default_palette or "nes_crimson_hero",
            default_size=size or (32, 36),
            comfy_url=args.comfy_url or "http://127.0.0.1:8188",
        )
        return {"project_root": str(root.resolve()), "created": created, "config": cfg}
    starters = _starters()
    if args.template not in starters.TEMPLATES:
        raise InputError(f"unknown template {args.template!r}; choose from {', '.join(starters.TEMPLATES)}")
    fixed = [flag for flag, value in (("--default-palette", args.default_palette),
                                      ("--default-size", args.default_size),
                                      ("--comfy-url", args.comfy_url)) if value is not None]
    if fixed:
        raise InputError(f"{', '.join(fixed)} cannot be combined with --template (the template sets the project "
                         "palette and asset sizes; edit mode8.toml afterwards)")
    return starters.scaffold_project(args.directory, args.template, name=args.name, force=args.force)


def _emit(res: dict, **dumps_kw) -> None:
    """Print one success document: every CLI JSON result carries ``"ok": true`` first."""
    print(json.dumps({"ok": True, **{k: v for k, v in res.items() if k != "ok"}}, **dumps_kw))


def _dispatch(args: argparse.Namespace) -> int:
    if args.cmd == "schema":
        from .schema import build_schema, dumps_schema

        print(dumps_schema({"ok": True, **build_schema(args.section)}))
        return OK

    if args.cmd == "init":
        res = _cmd_init(args)
        _emit(res)
        return CHECK_FAILED if res.get("pass") is False else OK

    if args.cmd == "draft":
        pal = _resolve_opt_palette(args.palette)
        res = make_draft(args.archetype, args.out, pal, _parse_size(args.size))
        _emit(res)
        return OK

    if args.cmd == "gen":
        if args.palette is None and args.colors is None:
            raise InputError("mode8 gen needs --palette PALETTE or --colors N (auto palette)")
        pal = resolve_palette(args.palette) if args.palette else None
        with _review_sheet_cols(generate_asset, args.sheet_cols) as sheet_kw:
            res = generate_asset(
                prompt=args.prompt,
                out_path=args.out,
                palette_path=pal,
                preset=args.preset,
                draft_path=args.draft,
                ref_path=args.ref,
                size=_parse_size(args.size),
                bg=args.bg,
                n=args.n,
                seed=args.seed,
                strength=args.strength,
                res=args.res,
                outline_black=args.outline_black,  # None: --art-type profile default, else off (as before)
                midnight_sky=args.midnight_sky,
                sheet_path=args.sheet,
                key_tol=args.key_tol,
                keep_candidates=args.keep_candidates,
                workflow_path=args.workflow,
                art_type=args.art_type,
                colors=args.colors,
                metric=args.metric,
                dither=args.dither,
                tile_x=args.tile_x,
                tile_y=args.tile_y,
                key_color=args.key_color,
                despill=args.despill,
                **sheet_kw,
            )
        _emit(res)
        return OK if res["pass"] else CHECK_FAILED

    if args.cmd == "inpaint":
        pal = resolve_palette(args.palette)
        with _review_sheet_cols(inpaint_region, args.sheet_cols) as sheet_kw:
            res = inpaint_region(
                args.master,
                args.mask,
                args.prompt,
                pal,
                out_path=args.out,
                pin_mask=args.pins,
                preset=args.preset,
                n=args.n,
                seed=args.seed,
                outline_black=args.outline_black,
                key_tol=args.key_tol,
                sheet_path=args.sheet,
                keep_candidates=args.keep_candidates,
                workflow_path=args.workflow,
                **sheet_kw,
            )
        _emit(res)
        return OK if res["pass"] else CHECK_FAILED

    if args.cmd == "cast":
        res = generate_cast(args.manifest, args.out_dir, style_ref=args.style_ref, dry_run=args.dry_run)
        _emit(res)
        return OK if res["pass"] else CHECK_FAILED

    if args.cmd == "parts":
        im = Image.open(args.image).convert("RGBA")
        if args.propose:
            pmap, legend = propose_parts_from_draft(im, facing=args.facing)
        else:
            pmap, legend = default_parts_map(im, rig=args.rig, facing=args.facing)
        res = save_parts_map(pmap, args.out, legend=legend)
        if args.overlay:
            ov = render_parts_overlay(pmap, legend=legend)
            os.makedirs(os.path.dirname(os.path.abspath(args.overlay)), exist_ok=True)
            ov.save(args.overlay)
            res["overlay"] = args.overlay
        _emit(res)
        return OK

    if args.cmd == "anim":
        if not args.rig and not args.rig_file:
            raise InputError("specify either --rig <name> or --rig-file <path.json>")
        if args.parts:
            master_im = Image.open(args.master).convert("RGBA")
            rig_spec = load_rig_file(args.rig_file) if args.rig_file else args.rig
            frames, meta = render_parts_rig(
                master_im,
                args.parts,
                rig_spec,
                facing=args.facing,
                frames_filter=_parse_csv(args.frames),
            )
            if args.prefix is not None:
                validate_output_name(args.prefix, "--prefix")
            stem = args.prefix or pathlib.Path(args.master).stem
            os.makedirs(args.out_dir, exist_ok=True)
            written: list[str] = []
            for fname, fim in frames.items():
                fp = os.path.join(args.out_dir, f"{stem}_{fname}.png")
                fim.save(fp)
                written.append(fp)
            if args.sheet:
                save_anim_sheet(master_im, frames, stem, args.sheet, animations=meta.get("animations"),
                                max_cols=args.sheet_cols)
            res = {
                "master": args.master,
                "parts": args.parts,
                "rig": args.rig or meta.get("name"),
                "frames": written,
                "frame_names": list(frames.keys()),
                "animations": meta.get("animations", {}),
                "size": [master_im.width, master_im.height],
                "sheet": args.sheet,
            }
        else:
            from .mcp_server import animate_with_sheet

            res = animate_with_sheet(
                args.master,
                args.rig,
                args.out_dir,
                prefix=args.prefix,
                facing=args.facing,
                sheet_path=args.sheet,
                rig_file=args.rig_file,
                frames_filter=_parse_csv(args.frames),
                sheet_cols=args.sheet_cols,
            )
        _emit(res)
        return OK

    if args.cmd == "tile":
        pal = _resolve_opt_palette(args.palette)
        res = generate_tile(args.kind, args.out, pal, _parse_size(args.size), args.source)
        _emit(res)
        return OK

    if args.cmd == "autotile":
        pal = _resolve_opt_palette(args.palette)
        res = export_autotile(
            args.source,
            args.out_dir,
            name=args.name,
            palette_path=pal,
            layout=args.layout,
            formats=_check_formats(args.formats, AUTOTILE_FORMATS, "autotile"),
            godot_res_prefix=args.godot_res_prefix,
            border_px=args.border_px,
        )
        _emit(res)
        return OK if res["pass"] else CHECK_FAILED

    if args.cmd == "aseprite":
        if args.ase_cmd == "export":
            pal_list = None
            if args.palette:
                pal_arr = load_palette(resolve_palette(args.palette))
                pal_list = [tuple(int(v) for v in row) for row in pal_arr]
            if args.project_root or args.asset or args.layered:
                res = _aseprite_export_asset(args, pal_list)
                _emit(res)
                return OK
            if not args.inputs:
                raise InputError("mode8 aseprite export needs frame PNG inputs, or --project-root DIR --asset NAME")
            frames = _load_frame_dict(args.inputs)
            res = write_aseprite(
                args.out,
                frames,
                fps=args.fps,
                palette=pal_list,
                color_depth=args.color_depth,
            )
            _emit(res)
            return OK
        res = export_aseprite_to_pngs(args.source, args.out_dir, prefix=args.prefix)
        _emit(res)
        return OK

    if args.cmd == "lint":
        pal = _resolve_opt_palette(args.palette)
        allow_outline = args.allow_outline_black
        target_path = args.sprite
        fix_report = None
        if args.fix:
            im = Image.open(args.sprite).convert("RGBA")
            fixed, fix_report = fix_sprite_image(
                im,
                palette=pal,
                allow_outline_black=allow_outline,
                metric=args.metric,
                fix_interior_black=args.check_interior_black,
            )
            target_path = args.out or args.sprite
            os.makedirs(os.path.dirname(os.path.abspath(target_path)), exist_ok=True)
            fixed.save(target_path)
        res = lint_sprite(
            target_path,
            size=_parse_size(args.size),
            palette=pal,
            draft=args.draft,
            min_iou=args.min_iou,
            max_colors=args.max_colors,
            allow_outline_black=allow_outline,
            check_interior_black=args.check_interior_black,
        )
        if fix_report is not None:
            res["fixed"] = fix_report
        quality_res = None
        if _quality_requested(args):
            from .quality import check_quality

            with Image.open(target_path) as qim:
                qim.load()
                quality_res = check_quality(qim, palette=pal, rules=_quality_rules(args))
            res["quality"] = quality_res
        _emit(res)
        if not res["pass"]:
            return CHECK_FAILED
        return CHECK_FAILED if args.quality_strict and quality_res is not None and not quality_res["pass"] else OK

    if args.cmd == "pixelize":
        pal_path = _resolve_opt_palette(args.palette)
        pal = load_palette(pal_path) if pal_path else None
        res = pixelize(
            args.source,
            args.out,
            size=_parse_size(args.size),
            palette=pal,
            colors=args.colors,
            bg=args.bg,
            preview=args.preview,
            metric=args.metric,
            dither=args.dither,
        )
        _emit(res)
        return OK

    if args.cmd == "export":
        formats = _check_formats(args.formats, EXPORT_FORMATS, "export")
        src = args.inputs[0] if len(args.inputs) == 1 else args.inputs
        engine_options: dict = {}
        if args.pixels_per_unit is not None:
            engine_options["pixels_per_unit"] = validate_pixels_per_unit(args.pixels_per_unit)
        if args.guid_namespace is not None:
            engine_options["guid_namespace"] = args.guid_namespace
        res = export_sprites(
            src,
            args.out_dir,
            name=args.name,
            formats=formats,
            palette=_resolve_opt_palette(args.palette),
            engine_options=engine_options or None,
            animations=load_animations_file(args.animations) if args.animations else None,
            fps=args.fps,
            gif_scale=args.gif_scale,
            godot_res_prefix=args.godot_res_prefix,
            padding=args.padding,
            parts=args.parts,
            master=args.master,
            facing=args.facing,
            bevel=args.bevel,
            strength=args.strength,
            levels=args.levels,
            **_emissive_kwargs(args),
        )
        _emit(res)
        return OK

    if args.cmd == "ui":
        size = _parse_size(args.size)
        if args.source is not None:
            fixed = [flag for flag, value in (("--size", args.size), ("--style", args.style)) if value is not None]
            if fixed:
                raise InputError(f"{', '.join(fixed)} cannot be combined with --source (a re-export keeps the "
                                 "hand-edited PNG's size and look)")
        size = check_size(size)
        res = generate_ui(
            args.kinds,
            args.out_dir,
            palette=_resolve_opt_palette(args.palette),  # lint needs a palette file path, not a name
            style=args.style or "bevel",
            name=args.name,
            formats=_check_formats(args.formats, UI_FORMATS, "UI") or list(UI_FORMATS),
            godot_res_prefix=args.godot_res_prefix,
            source=args.source,
            margins=args.margins,
            sheet=args.sheet,
            size=size,
        )
        _emit(res)
        return OK if res["pass"] else CHECK_FAILED

    if args.cmd == "font":
        res = export_font(
            args.out_dir,
            name=args.name,
            color=args.color,
            outline=args.outline,
            shadow=args.shadow,
            scale=args.scale,
            formats=_check_formats(args.formats, FONT_EXPORT_FORMATS, "font") or list(FONT_EXPORT_FORMATS),
        )
        _emit(res)
        return OK

    if args.cmd == "import":
        from .importer import import_to_project

        res = import_to_project(
            args.source,
            args.project_root,
            args.name,
            cell_size=args.cell_size,
            cols=args.cols,
            rows=args.rows,
            margin=args.margin,
            spacing=args.spacing,
            keep_empty=args.keep_empty,
            frame_names=_parse_csv(args.frame_names),
            palette=args.palette,
            master_frame=args.master_frame,
            fps=args.fps,
            art_type=args.art_type,
            actor="cli",
            layers=args.layers,
        )
        _emit(res)
        return OK

    if args.cmd == "maps":
        from .maps import generate_lighting_maps

        src = args.inputs[0] if len(args.inputs) == 1 else args.inputs
        res = generate_lighting_maps(
            src,
            args.out_dir,
            parts=args.parts,
            bevel=args.bevel,
            strength=args.strength,
            levels=args.levels,
            name=args.name,
            **_emissive_kwargs(args),
        )
        _emit(res, default=str)
        return OK

    if args.cmd == "recolor":
        return _cmd_recolor(args)

    if args.cmd == "fx":
        res = generate_fx(
            args.kinds,
            args.out_dir,
            source=args.source,
            palette=_resolve_opt_palette(args.palette),
            frame_count=args.frame_count,
            size=_parse_size(args.size),
            seed=args.seed,
            prefix=args.prefix,
            sheet=args.sheet,
            sheet_cols=args.sheet_cols,
        )
        _emit(res)
        return OK

    if args.cmd == "doctor":
        res = run_doctor(comfy_url=args.comfy_url, preset=args.preset)
        _emit(res)
        return OK if res["pass"] else CHECK_FAILED

    if args.cmd == "setup":
        res = setup_models(args.comfy_dir, preset=args.preset, dry_run=args.dry_run)
        _emit(res)
        return OK if res["pass"] else CHECK_FAILED

    if args.cmd == "verify":
        if not args.assets_dir and not (args.godot_project and args.probe_scene):
            raise InputError("specify --assets-dir DIR and/or --godot-project + --probe-scene")
        pal = _resolve_opt_palette(args.palette)
        kw = {}
        anim_fallback = False
        if args.check_anim:
            params = inspect.signature(run_verify).parameters
            if "check_anim" in params:
                kw["check_anim"] = True
                for key in ("max_foot_drift", "max_bbox_jitter"):
                    if key in params:
                        kw[key] = getattr(args, key)
                if "include_root" in params:
                    kw["include_root"] = bool(args.include_root)
            else:
                anim_fallback = True
        res = run_verify(
            assets_dir=args.assets_dir,
            palette=pal,
            godot_project=args.godot_project,
            probe_scene=args.probe_scene,
            max_dx=args.max_dx,
            godot_bin=args.godot_bin,
            check_interior_black=args.check_interior_black,
            exclude=_parse_csv(args.exclude),
            **kw,
            **({"quality": True, "quality_rules": _quality_rules(args), "quality_strict": bool(args.quality_strict)}
               if _quality_requested(args) else {}),
        )
        if anim_fallback:
            checker = getattr(verify_mod, "check_animation_stability", None)
            if checker is None or not args.assets_dir:
                res.setdefault("warnings", []).append("--check-anim is not supported by this verify module; skipped")
            else:
                anim = checker(args.assets_dir, max_foot_drift=args.max_foot_drift,
                               max_bbox_jitter=args.max_bbox_jitter)
                res["animation_stability"] = anim
                res["pass"] = bool(res.get("pass")) and bool(anim.get("pass", True))
        _emit(res)
        return OK if res["pass"] else CHECK_FAILED

    if args.cmd == "layers":
        res = _cmd_layers(args)
        _emit(res)
        return OK

    if args.cmd == "mcp":
        return run_stdio_server()

    if args.cmd == "studio":
        from .studio import run_studio
        return run_studio(
            project_root=args.directory,
            host=args.host,
            port=args.port,
            open_browser=not args.no_browser,
            comfy_url=args.comfy_url,
            allow_hosts=_parse_csv(args.allow_host),
        )

    return USAGE


def _subparser(ap: argparse.ArgumentParser, cmd: str) -> argparse.ArgumentParser:
    """The subparser of `cmd` (falls back to `ap`); `cmd` may be a path such as ``"layers add"``."""
    parser = ap
    for part in cmd.split():
        for action in parser._actions:
            if isinstance(action, argparse._SubParsersAction) and part in action.choices:
                parser = action.choices[part]
                break
        else:
            return parser
    return parser


# Every user-supplied *input* path argument, per command path: dest -> "file" | "dir" | "path" (either).
# A missing one is a NotFoundError (an InputError: exit 2, ``error.path``) before the command runs.
# (Output paths -- --out, --out-dir, --sheet ... -- are created; `export` / `autotile` inputs also accept
# globs, prefixes or tile kinds and are checked by the library itself, with the same NotFoundError.)
INPUT_PATHS: dict[str, dict[str, str]] = {
    "gen": {"draft": "file", "ref": "file", "workflow": "file"},
    "inpaint": {"master": "file", "mask": "file", "pins": "file", "workflow": "file"},
    "cast": {"manifest": "file", "style_ref": "file"},
    "parts": {"image": "file"},
    "anim": {"master": "file", "rig_file": "file", "parts": "file"},
    "tile": {"source": "file"},
    "aseprite export": {"inputs": "path"},
    "aseprite import": {"source": "file"},
    "lint": {"sprite": "file", "draft": "file"},
    "pixelize": {"source": "file"},
    "export": {"parts": "file", "master": "file", "animations": "file"},
    "ui": {"source": "file"},
    "import": {"source": "path"},
    "maps": {"inputs": "path", "parts": "file"},
    "recolor": {"inputs": "path", "color_map": "file"},
    "fx": {"source": "file"},
    "verify": {"assets_dir": "dir", "godot_project": "dir"},
    "layers add": {"image_path": "file"},
    "layers set": {"image_path": "file"},
}
_REQUIRE = {"file": require_file, "dir": require_dir, "path": require_path}

# Every output *file* argument whose format is fixed, per command path: dest -> accepted suffixes. An output
# that is an existing directory or has another suffix is an InputError (exit 2) before the command runs.
_PNG = (".png",)
OUTPUT_FILES: dict[str, dict[str, tuple[str, ...]]] = {
    "draft": {"out": _PNG},
    "gen": {"out": _PNG, "sheet": _PNG},
    "inpaint": {"out": _PNG, "sheet": _PNG},
    "parts": {"out": _PNG, "overlay": _PNG},
    "anim": {"sheet": _PNG},
    "tile": {"out": _PNG},
    "aseprite export": {"out": (".aseprite", ".ase")},
    "lint": {"out": _PNG},
    "pixelize": {"out": _PNG},
    "ui": {"sheet": _PNG},
    "fx": {"sheet": _PNG},
}


def _command_path(args: argparse.Namespace) -> str:
    sub = getattr(args, "ase_cmd", None) or getattr(args, "layers_cmd", None)
    return f"{args.cmd} {sub}" if sub else args.cmd


def _check_input_paths(ap: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    """Refuse a missing user-supplied input path (see :data:`INPUT_PATHS`) with a NotFoundError."""
    cmd = _command_path(args)
    wanted = INPUT_PATHS.get(cmd, {})
    outputs = OUTPUT_FILES.get(cmd, {})
    if not wanted and not outputs:
        return
    labels = {a.dest: (a.option_strings[-1] if a.option_strings else a.dest) for a in _subparser(ap, cmd)._actions}
    for dest, kind in wanted.items():
        value = getattr(args, dest, None)
        for item in value if isinstance(value, list) else [value]:
            if item is not None:
                _REQUIRE[kind](item, labels.get(dest, dest))
    for dest, exts in outputs.items():
        value = getattr(args, dest, None)
        if value is not None:
            require_output_file(value, labels.get(dest, dest), exts)


def _stdout_closed() -> int:
    """stdout's reader went away (``mode8 ... | head``): point fd 1 at devnull so the interpreter's
    final flush cannot fail again, and exit with ``RUNTIME`` (documented in :mod:`mode8.exitcodes`)."""
    with contextlib.suppress(OSError, ValueError):
        devnull = os.open(os.devnull, os.O_WRONLY)
        os.dup2(devnull, sys.stdout.fileno())
        os.close(devnull)
    return RUNTIME


def main(argv: list[str] | None = None) -> int:
    try:
        try:
            code = _main(argv)
        except SystemExit:
            sys.stdout.flush()  # argparse usage / --help / --version output: surface a broken pipe here
            raise
        sys.stdout.flush()
        return code
    except BrokenPipeError:
        return _stdout_closed()


def _main(argv: list[str] | None) -> int:
    ap = _build_parser()
    args = ap.parse_args(argv)
    for dest, flag in (("size", "--size"), ("default_size", "--default-size")):
        if getattr(args, dest, None):
            try:
                _parse_size(getattr(args, dest))
            except argparse.ArgumentTypeError as exc:
                # Report the subcommand's usage (e.g. `mode8 init`), not the top-level one.
                _subparser(ap, args.cmd).error(f"argument {flag}: {exc}")
    try:
        _check_input_paths(ap, args)
        return _dispatch(args)
    except BrokenPipeError:
        raise
    except Exception as exc:
        # InputError (an invalid user-supplied value) -> 2, like an argparse usage error; anything else -> 3.
        exc = as_input_error(exc)
        print(json.dumps(error_payload(exc)))
        return USAGE if isinstance(exc, InputError) else RUNTIME


if __name__ == "__main__":
    sys.exit(main())
