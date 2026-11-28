"""mode8.cli: Unified CLI for Mode 8 offline agentic pixel-art workflows."""
from __future__ import annotations

import argparse
import contextlib
import inspect
import json
import os
import pathlib
import sys

from PIL import Image

from . import __version__
from .anim import RIGS, animate_sprite, load_rig_file, save_anim_sheet
from .aseprite import export_aseprite_to_pngs, write_aseprite, write_aseprite_layers
from .autotile import export_autotile
from .doctor import run_doctor, setup_models
from .drafts import ARCHETYPES, make_draft
from .engines import ENGINE_FORMATS, EXPERIMENTAL_ENGINE_FORMATS
from .engines.unity import MAX_PIXELS_PER_UNIT, validate_pixels_per_unit
from .export import EXPORT_FORMATS, export_sprites
from .font import FONT_EXPORT_FORMATS, MAX_EXPORT_SCALE, export_font
from .fx import FX_KINDS, generate_fx
from .gen import ART_TYPE_ORDER, generate_asset
from .inpaint import generate_cast, inpaint_region
from .lint import fix_sprite_image, lint_sprite
from .mcp_server import UI_MAX_SIDE, run_stdio_server
from .parts import default_parts_map, propose_parts_from_draft, render_parts_overlay, render_parts_rig, save_parts_map
from .pixelize import load_palette, pixelize, resolve_palette
from .project import ACTORS, ConflictError, LayeredAssetError, Mode8Project, init_project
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
    """Comma-separated `--format` list validated against `allowed` (ValueError -> exit 3)."""
    formats = _parse_csv(spec)
    unknown = [f for f in formats or [] if f not in allowed]
    if unknown:
        raise ValueError(f"unknown {what} format(s) {', '.join(unknown)}; choose from {', '.join(allowed)}")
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
        "min_chroma": args.emissive_min_chroma,
        "min_lightness": args.emissive_min_lightness,
        "exclude": _parse_csv(args.emissive_exclude),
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
        raise ValueError(f"unknown --quality-rules {bad}; choose from {', '.join(QUALITY_RULES)}")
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


def _build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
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
    p_init.add_argument("--palette", default=None,
                        help="Default palette (default: nes_crimson_hero; set by the template with --template)")
    p_init.add_argument("--size", default=None, help="Default asset size WxH (default: 32x36)")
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
    p_dr.add_argument("--size", default=None, help="Optional WxH override")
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
    p_g.add_argument("--size", default=None)
    p_g.add_argument("--bg", default=None, choices=["corners", "none", "opaque"],
                     help="corners: key the flat background to alpha; opaque: never key")
    p_g.add_argument("--n", type=int, default=3)
    p_g.add_argument("--seed", type=int, default=None)
    p_g.add_argument("--strength", type=float, default=0.78)
    p_g.add_argument("--res", type=int, default=1024)
    p_g.add_argument("--key-tol", type=int, default=55, help="Chroma-key tolerance (default: 55)")
    p_g.add_argument("--key", default="auto",
                     help="Chroma-key color: auto, magenta, green, cyan, blue, yellow, orange, or #rrggbb")
    p_g.add_argument("--no-despill", action="store_true",
                     help="Keep chroma-key blended edge pixels (skip edge despill before palette snapping)")
    g_outline = p_g.add_mutually_exclusive_group()
    g_outline.add_argument("--outline-black", "--outline", dest="outline_black", action="store_const", const=True,
                           default=None, help="Force a 1px black outer outline")
    g_outline.add_argument("--no-outline", dest="outline_black", action="store_const", const=False,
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
    p_inp.add_argument("--n", type=int, default=3)
    p_inp.add_argument("--seed", type=int, default=None)
    p_inp.add_argument("--no-outline-black", action="store_true")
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
    p_t.add_argument("--size", default=None)
    p_t.add_argument("--src", default=None, help="Source sprite (for hud_portrait)")

    # mode8 autotile
    p_at = sub.add_parser("autotile", help="Generate 16-tile or 47-tile blob autotiles + Godot TileSet / Tiled TSX")
    p_at.add_argument("source", help="Base tile PNG path OR a tile kind (e.g. 'brick')")
    p_at.add_argument("--out-dir", required=True)
    p_at.add_argument("--name", default="terrain")
    p_at.add_argument("--palette", default=None, help="Palette path or bundled name")
    p_at.add_argument("--layout", default="blob16", choices=["blob16", "blob47"])
    p_at.add_argument("--format", default="godot,tiled", help="Comma-separated extra exports: godot,tiled")
    p_at.add_argument("--godot-res-prefix", default="res://assets")
    p_at.add_argument("--border-px", type=int, default=2)

    # mode8 aseprite
    p_ase = sub.add_parser("aseprite", help="Import or export Aseprite (.ase/.aseprite) files")
    ase_sub = p_ase.add_subparsers(dest="ase_cmd", required=True)
    p_ase_exp = ase_sub.add_parser("export", help="Write PNG frame(s) or directory into an .aseprite file, or a "
                                   "project asset (--project/--asset, --layers for its layer stack)")
    p_ase_exp.add_argument("inputs", nargs="*", help="Directory of PNGs or explicit frame PNG paths")
    p_ase_exp.add_argument("--project", default=None, help="Project root (with --asset: export a project asset)")
    p_ase_exp.add_argument("--asset", default=None, help="Project asset name (assets/<name>/)")
    p_ase_exp.add_argument("--layers", action="store_true",
                           help="With --project/--asset: write the asset's layer stack as real Aseprite layers")
    p_ase_exp.add_argument("--out", required=True, help="Output .aseprite path")
    p_ase_exp.add_argument("--fps", type=int, default=8)
    p_ase_exp.add_argument("--palette", default=None)
    p_ase_exp.add_argument("--depth", type=int, default=32, choices=[8, 32])
    p_ase_imp = ase_sub.add_parser("import", help="Extract frames from an .ase/.aseprite file to PNGs")
    p_ase_imp.add_argument("src", help="Input .ase or .aseprite path")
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
    p_l.add_argument("--no-allow-outline-black", action="store_true", help="Disallow #000000 even on outer outline")
    p_l.add_argument("--fix", action="store_true", help="Auto-fix alpha, stray islands, and off-palette pixels")
    p_l.add_argument("--out", default=None, help="Output path for --fix (defaults to overwriting sprite)")
    p_l.add_argument("--metric", default="redmean", choices=["redmean", "oklab"])
    _add_quality_args(p_l)

    # mode8 pixelize
    p_p = sub.add_parser("pixelize", help="Grid-snap, pre-key alpha, and palette-quantize an existing image")
    p_p.add_argument("src")
    p_p.add_argument("--out", required=True)
    p_p.add_argument("--size", default=None)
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
    p_e.add_argument("--format", default="atlas,godot,gif", help=_export_format_help())
    p_e.add_argument("--palette", default=None,
                     help="Palette path or bundled name for the engine formats (indexed: the exact color table)")
    p_e.add_argument("--pixels-per-unit", type=_positive_int, default=None,
                     help=f"Engine option pixels_per_unit for unity, 1..{MAX_PIXELS_PER_UNIT} (default: 16)")
    p_e.add_argument("--unity-guid-namespace", default=None, metavar="NAME",
                     help="Engine option guid_namespace for unity: seeds the .meta GUIDs so exports from different "
                     "projects do not collide (default: none)")
    p_e.add_argument("--fps", type=int, default=8)
    p_e.add_argument("--gif-scale", type=int, default=4)
    p_e.add_argument("--godot-res-prefix", default="res://assets")
    p_e.add_argument("--padding", type=int, default=1)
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
                      "With --from, name the single piece key instead, e.g. panel or button_hover")
    p_ui.add_argument("--out-dir", required=True)
    p_ui.add_argument("--palette", default=None, help="Palette path or bundled name")
    p_ui.add_argument("--style", default=None, choices=list(UI_STYLES),
                      help="Generated kit style (default: bevel; not used with --from)")
    p_ui.add_argument("--name", default="ui", help="Base name for the written files (default: ui)")
    p_ui.add_argument("--format", default=",".join(UI_FORMATS),
                      help=f"Comma-separated outputs: {','.join(UI_FORMATS)} (default: all)")
    p_ui.add_argument("--size", default=None,
                      help=f"Optional WxH override for every requested kind, each side 1..{UI_MAX_SIDE} "
                      "(not used with --from)")
    p_ui.add_argument("--from", dest="source", default=None, metavar="PNG",
                      help="Re-export a hand-edited piece PNG instead of generating (needs --margins)")
    p_ui.add_argument("--margins", type=_parse_margins, default=None, metavar="L,T,R,B",
                      help="9-slice margins for --from, e.g. 4,4,4,4")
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
    p_fn.add_argument("--format", default=",".join(FONT_EXPORT_FORMATS),
                      help=f"Comma-separated outputs: {','.join(FONT_EXPORT_FORMATS)} (default: all)")

    # mode8 import
    p_imp = sub.add_parser("import", help="Import a sprite sheet/strip PNG, a directory of PNG frames, or an "
                           ".ase/.aseprite file as a Mode 8 project asset")
    p_imp.add_argument("src", help="Sprite sheet PNG, directory of frame PNGs, or .ase/.aseprite file")
    p_imp.add_argument("--project", default=".", help="Project root (auto-initialized if needed; default: .)")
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
    p_maps.add_argument("--name", default=None, help="Base name for the written files")

    # mode8 recolor
    p_rc = sub.add_parser("recolor", help="Palette-swap sprites deterministically and/or export a Godot palette shader")
    p_rc.add_argument("inputs", nargs="+", help="Sprite PNG(s) or directories of PNGs")
    p_rc.add_argument("--out-dir", required=True)
    p_rc.add_argument("--from", dest="from_palette", default=None,
                      help="Source palette (default: the sprites' own opaque non-black colors)")
    p_rc.add_argument("--to", dest="to_palette", default=None, help="Target palette path or bundled name")
    p_rc.add_argument("--map", dest="color_map", default=None, help='JSON color map file {"#rrggbb": "#rrggbb"}')
    p_rc.add_argument("--shader", action="store_true",
                      help="Also write a Godot 4 palette-swap shader + lookup texture + ShaderMaterial")
    p_rc.add_argument("--variants", default=None,
                      help="Comma-separated name=palette pairs for --shader (default: the --to palette)")
    p_rc.add_argument("--name", default="sprite", help="Base name for --shader exports (default: sprite)")
    p_rc.add_argument("--godot-res-prefix", default="res://assets")

    # mode8 fx
    p_fx = sub.add_parser("fx", help="Generate deterministic palette-locked VFX frames (sprite or standalone effects)")
    p_fx.add_argument("--kinds", required=True, help=f"Comma-separated effects: {', '.join(FX_KINDS)}")
    p_fx.add_argument("--out-dir", required=True)
    p_fx.add_argument("--src", default=None, help="Master sprite PNG (required for sprite-derived effects)")
    p_fx.add_argument("--palette", default=None, help="Palette path or bundled name")
    p_fx.add_argument("--frames", type=_positive_int, default=6)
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
    p_v.add_argument("--project-dir", default=None, help="Optional Godot 4 project directory for live probe")
    p_v.add_argument("--probe-scene", default=None, help="Optional Godot probe scene (must emit 'SYNC_CHECK dx=<float>')")
    p_v.add_argument("--max-dx", type=float, default=2.5, help="Max allowed sprite-to-actor drift in pixels")
    p_v.add_argument("--godot-bin", default=None, help="Godot 4 binary (default: GODOT_BIN or 'godot')")
    p_v.add_argument("--check-anim", action="store_true",
                     help="Check animation frame stability per frame subdirectory")
    p_v.add_argument("--max-foot-drift", type=int, default=2,
                     help="With --check-anim: max allowed foot-line drift in pixels (default 2)")
    p_v.add_argument("--max-bbox-jitter", type=int, default=4,
                     help="With --check-anim: max allowed bbox size/center jitter in pixels (default 4)")
    p_v.add_argument("--anim-include-root", action="store_true",
                     help="With --check-anim: also treat loose PNGs directly in --assets-dir as one animation")
    _add_quality_args(p_v)

    # mode8 layers
    p_ly = sub.add_parser("layers", help="Inspect and edit a project asset's layer stack (journaled, undoable)")
    ly_common = argparse.ArgumentParser(add_help=False)
    ly_common.add_argument("--project", required=True, help="Project root (contains mode8.toml)")
    ly_common.add_argument("--asset", required=True, help="Asset name (assets/<name>/)")
    ly_common.add_argument("--expected-sha256", default=None,
                           help="Refuse the edit (ConflictError) unless master.png still has this SHA-256")
    ly_common.add_argument("--actor", default="cli", choices=list(ACTORS), help="Journal actor (default: cli)")
    ly_sub = p_ly.add_subparsers(dest="layers_cmd", required=True)
    ly_sub.add_parser("list", parents=[ly_common], help="Print the layer stack (bottom -> top) and master SHA-256")
    ly_add = ly_sub.add_parser("add", parents=[ly_common],
                               help="Add a layer (blank unless --image); a flat asset becomes a stack first")
    ly_add.add_argument("--image", default=None, help="Layer PNG (canvas size); default: blank transparent layer")
    ly_add.add_argument("--name", default=None, help="Layer display name")
    ly_add.add_argument("--id", dest="layer_id", default=None, help="Layer id (default: auto layer-N)")
    ly_add.add_argument("--opacity", type=int, default=255, help="Opacity 0..255 (default: 255)")
    ly_add.add_argument("--hidden", action="store_true", help="Add the layer hidden")
    ly_pos = ly_add.add_mutually_exclusive_group()
    ly_pos.add_argument("--above", default=None, metavar="ID", help="Insert directly above layer ID")
    ly_pos.add_argument("--below", default=None, metavar="ID", help="Insert directly below layer ID")
    ly_set = ly_sub.add_parser("set", parents=[ly_common], help="Change a layer's pixels and/or properties")
    ly_set.add_argument("--layer", required=True, help="Layer id")
    ly_set.add_argument("--name", default=None, help="New display name")
    ly_set.add_argument("--opacity", type=int, default=None, help="New opacity 0..255")
    ly_vis = ly_set.add_mutually_exclusive_group()
    ly_vis.add_argument("--visible", dest="visible", action="store_const", const=True, default=None,
                        help="Show the layer")
    ly_vis.add_argument("--hidden", dest="visible", action="store_const", const=False, help="Hide the layer")
    ly_set.add_argument("--image", default=None, help="Replace the layer's pixels with this PNG (canvas size)")
    ly_set.add_argument("--expected-layer-sha256", default=None,
                        help="Refuse the edit (ConflictError) unless the layer PNG still has this SHA-256")
    ly_rm = ly_sub.add_parser("remove", parents=[ly_common], help="Delete a layer (never the last one)")
    ly_rm.add_argument("--layer", required=True, help="Layer id")
    ly_ord = ly_sub.add_parser("order", parents=[ly_common], help="Reorder the stack")
    ly_ord.add_argument("--order", required=True, help="Comma-separated layer ids, bottom -> top (all of them)")
    ly_mg = ly_sub.add_parser("merge", parents=[ly_common], help="Merge a layer down into the layer below it")
    ly_mg.add_argument("--layer", required=True, help="Layer id to merge down")
    ly_sub.add_parser("flatten", parents=[ly_common], help="Drop the layer stack, keeping the flattened master")

    # mode8 mcp
    sub.add_parser("mcp", help="Run the Mode 8 stdio MCP server for coding agents")

    # mode8 studio
    p_st = sub.add_parser("studio", help="Launch the local Mode 8 Studio pixel-art editor & AI workbench GUI")
    p_st.add_argument("directory", nargs="?", default=".", help="Project root directory (auto-initializes if needed)")
    p_st.add_argument("--host", default="127.0.0.1", help="Bind address (default: 127.0.0.1)")
    p_st.add_argument("--port", type=int, default=8420, help="Port number (default: 8420)")
    p_st.add_argument("--no-browser", action="store_true", help="Do not automatically open the browser")
    p_st.add_argument("--comfy-url", default=None, help="Optional ComfyUI server URL override")
    p_st.add_argument("--allow-host", default=None,
                      help="Comma-separated extra Host header names/IPs to accept (e.g. a LAN hostname)")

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
        raise FileNotFoundError("no PNG frame files found")
    frames: dict[str, Image.Image] = {}
    for p in paths:
        frames[p.stem] = Image.open(p).convert("RGBA")
    return frames


def _parse_variants(spec: str | None) -> dict[str, str]:
    out: dict[str, str] = {}
    for item in _parse_csv(spec) or []:
        name, sep, pal = item.partition("=")
        if not sep or not name.strip() or not pal.strip():
            raise ValueError(f"--variants entries must be name=palette, got {item!r}")
        out[name.strip()] = resolve_palette(pal.strip())
    return out


def _cmd_recolor(args: argparse.Namespace) -> int:
    from_pal = _resolve_opt_palette(args.from_palette)
    to_pal = _resolve_opt_palette(args.to_palette)
    if not (to_pal or args.color_map or args.shader):
        raise ValueError("mode8 recolor needs --to PALETTE, --map MAP.json and/or --shader")
    res: dict = {}
    if to_pal or args.color_map:
        res = recolor_sprites(args.inputs, args.out_dir, from_palette=from_pal, to_palette=to_pal,
                              color_map=args.color_map)
    if args.shader:
        variants = _parse_variants(args.variants)
        if not variants and to_pal:
            variants = {os.path.splitext(os.path.basename(to_pal))[0]: to_pal}
        if not variants:
            raise ValueError("--shader needs --variants name=palette[,...] or a --to palette")
        src = from_pal or sprite_colors(collect_sprite_paths(args.inputs))
        res["shader"] = export_palette_shader(src, variants, args.out_dir, name=args.name,
                                              godot_res_prefix=args.godot_res_prefix)
    print(json.dumps(res))
    return 0


def _open_cli_project(root: str) -> Mode8Project:
    project = Mode8Project(root)
    project.load_config()  # FileNotFoundError when mode8.toml is missing
    return project


def _layer_image(project: Mode8Project, name: str, layer: dict) -> Image.Image:
    with Image.open(project.resolve_path(project._layers_rel(name, layer["file"]))) as im:
        return im.convert("RGBA")


def _aseprite_export_asset(args: argparse.Namespace, pal_list) -> dict:
    """`mode8 aseprite export --project DIR --asset NAME [--layers] --out FILE`."""
    if not args.project or not args.asset:
        raise ValueError("exporting a project asset needs both --project DIR and --asset NAME")
    if args.inputs:
        raise ValueError("pass either frame PNG inputs or --project/--asset, not both")
    project = _open_cli_project(args.project)
    with project._locked():
        layers = project.get_layers(args.asset)
        if args.layers:
            if layers is None:
                raise ValueError(f"asset {args.asset!r} has no layers; drop --layers to export its flat master")
            images = {layer["id"]: _layer_image(project, args.asset, layer) for layer in layers}
            res = write_aseprite_layers(args.out, layers, images, palette=pal_list, color_depth=args.depth)
        else:
            with Image.open(project.asset_dir(args.asset) / "master.png") as im:
                master = im.convert("RGBA")
            res = write_aseprite(args.out, {args.asset: master}, fps=args.fps, palette=pal_list,
                                 color_depth=args.depth)
    res = dict(res)
    res.update({"project": str(project.root), "asset": args.asset, "layered": layers is not None,
                "layer_count": len(layers) if layers else 0, "layers_exported": bool(args.layers)})
    return res


def _insert_index(layers: list[dict] | None, above: str | None, below: str | None) -> int | None:
    """Stack index for `mode8 layers add --above/--below` (None = top); a flat asset counts as [base]."""
    ids = [l["id"] for l in layers] if layers is not None else ["base"]
    ref = above or below
    if ref is None:
        return None
    if ref not in ids:
        raise ValueError(f"unknown layer id {ref!r}; layers: {ids}")
    return ids.index(ref) + (1 if above else 0)


def _load_png(path: str) -> Image.Image:
    if not os.path.isfile(path):
        raise FileNotFoundError(f"image not found: {path}")
    with Image.open(path) as im:
        im.seek(0)
        return im.convert("RGBA")


def _cmd_layers(args: argparse.Namespace) -> dict:
    """`mode8 layers list|add|set|remove|order|merge|flatten` (one journal entry per edit)."""
    from .project import sha256_file

    project = _open_cli_project(args.project)
    name = args.asset
    action = args.layers_cmd
    kw = {"expected_sha256": args.expected_sha256 or None, "actor": args.actor}
    if action == "list":
        with project._locked():
            project._require_asset(name)
            layers = project.get_layers(name)
            sha = sha256_file(project.asset_dir(name) / "master.png")
        return {"ok": True, "asset": name, "layers": layers, "sha256": sha}
    if action == "add":
        image = _load_png(args.image) if args.image else None
        with project._locked():
            index = _insert_index(project.get_layers(name), args.above, args.below)
            res = project.add_layer(name, image=image, layer_name=args.name, layer_id=args.layer_id, index=index,
                                    visible=not args.hidden, opacity=args.opacity, **kw)
    elif action == "set":
        props = {"layer_name": args.name, "visible": args.visible, "opacity": args.opacity}
        has_props = any(v is not None for v in props.values())
        if args.image is None and not has_props:
            raise ValueError("mode8 layers set needs --image and/or --name / --opacity / --visible / --hidden")
        if args.name is not None:
            Mode8Project._check_layer_name(args.name)  # validate before any write
        if args.opacity is not None:
            Mode8Project._check_opacity(args.opacity)
        with project._locked():
            entries = []
            if args.image is not None:
                res = project.save_layer(name, args.layer, _load_png(args.image),
                                         expected_layer_sha256=args.expected_layer_sha256 or None, **kw)
                entries.append(res["entry_id"])
                kw["expected_sha256"] = None  # the master just changed under our own lock
            elif args.expected_layer_sha256:
                layers = project.get_layers(name)
                if layers is None:
                    raise ValueError(f"asset {name!r} has no layers")
                row = next((l for l in layers if l["id"] == args.layer), None)
                if row is None:
                    raise ValueError(f"unknown layer id {args.layer!r}")
                if row["sha256"] != args.expected_layer_sha256:
                    raise ConflictError(f"assets/{name}/layers/{row['file']}", args.expected_layer_sha256,
                                        row["sha256"])
            previous = res["previous_sha256"] if entries else None
            if has_props:
                res = project.set_layer_props(name, args.layer, **props, **kw)
                entries.append(res["entry_id"])
            res = dict(res, entries=entries)
            if previous is not None:
                res["previous_sha256"] = previous
    elif action == "remove":
        res = project.delete_layer(name, args.layer, **kw)
    elif action == "order":
        order = _parse_csv(args.order)
        if not order:
            raise ValueError("--order needs comma-separated layer ids, bottom -> top")
        res = project.reorder_layers(name, order, **kw)
    elif action == "merge":
        res = project.merge_layer_down(name, args.layer, **kw)
    elif action == "flatten":
        res = project.flatten_asset_layers(name, **kw)
    else:  # pragma: no cover - argparse enforces the choices
        raise ValueError(f"unknown layers action {action!r}")
    return {"ok": True, "action": action, **res}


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
            raise ValueError("--force only applies with --template")
        return init_project(
            args.directory,
            name=args.name,
            default_palette=args.palette or "nes_crimson_hero",
            default_size=_parse_size(args.size) or (32, 36),
            comfy_url=args.comfy_url or "http://127.0.0.1:8188",
        )
    starters = _starters()
    if args.template not in starters.TEMPLATES:
        raise ValueError(f"unknown template {args.template!r}; choose from {', '.join(starters.TEMPLATES)}")
    fixed = [flag for flag, value in (("--palette", args.palette), ("--size", args.size),
                                      ("--comfy-url", args.comfy_url)) if value is not None]
    if fixed:
        raise ValueError(f"{', '.join(fixed)} cannot be combined with --template (the template sets the project "
                         "palette and asset sizes; edit mode8.toml afterwards)")
    return starters.scaffold_project(args.directory, args.template, name=args.name, force=args.force)


def _error_payload(exc: Exception) -> dict:
    error: dict = {"type": type(exc).__name__, "msg": str(exc)}
    if isinstance(exc, ConflictError):
        error.update({"conflict": True, "path": exc.path, "expected_sha256": exc.expected_hash,
                      "actual_sha256": exc.actual_hash})
    if isinstance(exc, LayeredAssetError):
        error.update({"layered": True, "asset": exc.asset, "layer_count": exc.layer_count})
    return {"ok": False, "error": error}


def _dispatch(args: argparse.Namespace) -> int:
    if args.cmd == "init":
        res = _cmd_init(args)
        print(json.dumps(res))
        lint = res.get("lint") if args.template is not None else None
        return 1 if isinstance(lint, dict) and not lint.get("pass", True) else 0

    if args.cmd == "draft":
        pal = _resolve_opt_palette(args.palette)
        res = make_draft(args.archetype, args.out, pal, _parse_size(args.size))
        print(json.dumps(res))
        return 0

    if args.cmd == "gen":
        if args.palette is None and args.colors is None:
            raise ValueError("mode8 gen needs --palette PALETTE or --colors N (auto palette)")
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
                key_color=args.key,
                despill=not args.no_despill,
                **sheet_kw,
            )
        print(json.dumps(res))
        return 0 if res["lint_pass"] else 1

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
                outline_black=not args.no_outline_black,
                key_tol=args.key_tol,
                sheet_path=args.sheet,
                keep_candidates=args.keep_candidates,
                workflow_path=args.workflow,
                **sheet_kw,
            )
        print(json.dumps(res))
        return 0 if res.get("lint_pass") else 1

    if args.cmd == "cast":
        res = generate_cast(args.manifest, args.out_dir, style_ref=args.style_ref, dry_run=args.dry_run)
        print(json.dumps(res))
        return 0 if res.get("pass", True) else 1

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
        print(json.dumps(res))
        return 0

    if args.cmd == "anim":
        if not args.rig and not args.rig_file:
            raise ValueError("specify either --rig <name> or --rig-file <path.json>")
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
        print(json.dumps(res))
        return 0

    if args.cmd == "tile":
        pal = _resolve_opt_palette(args.palette)
        res = generate_tile(args.kind, args.out, pal, _parse_size(args.size), args.src)
        print(json.dumps(res))
        return 0

    if args.cmd == "autotile":
        pal = _resolve_opt_palette(args.palette)
        res = export_autotile(
            args.source,
            args.out_dir,
            name=args.name,
            palette_path=pal,
            layout=args.layout,
            formats=_parse_csv(args.format),
            godot_res_prefix=args.godot_res_prefix,
            border_px=args.border_px,
        )
        print(json.dumps(res))
        return 0 if res.get("pass", True) else 1

    if args.cmd == "aseprite":
        if args.ase_cmd == "export":
            pal_list = None
            if args.palette:
                pal_arr = load_palette(resolve_palette(args.palette))
                pal_list = [tuple(int(v) for v in row) for row in pal_arr]
            if args.project or args.asset or args.layers:
                res = _aseprite_export_asset(args, pal_list)
                print(json.dumps(res))
                return 0
            if not args.inputs:
                raise ValueError("mode8 aseprite export needs frame PNG inputs, or --project DIR --asset NAME")
            frames = _load_frame_dict(args.inputs)
            res = write_aseprite(
                args.out,
                frames,
                fps=args.fps,
                palette=pal_list,
                color_depth=args.depth,
            )
            print(json.dumps(res))
            return 0
        res = export_aseprite_to_pngs(args.src, args.out_dir, prefix=args.prefix)
        print(json.dumps(res))
        return 0

    if args.cmd == "lint":
        pal = _resolve_opt_palette(args.palette)
        allow_outline = not args.no_allow_outline_black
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
            quality_res["strict"] = bool(args.quality_strict)
            res["quality"] = quality_res
        print(json.dumps(res))
        if not res["pass"]:
            return 1
        return 1 if args.quality_strict and quality_res is not None and not quality_res["pass"] else 0

    if args.cmd == "pixelize":
        pal_path = _resolve_opt_palette(args.palette)
        pal = load_palette(pal_path) if pal_path else None
        res = pixelize(
            args.src,
            args.out,
            size=_parse_size(args.size),
            palette=pal,
            colors=args.colors,
            bg=args.bg,
            preview=args.preview,
            metric=args.metric,
            dither=args.dither,
        )
        print(json.dumps(res))
        return 0

    if args.cmd == "export":
        formats = _check_formats(args.format, EXPORT_FORMATS, "export")
        src = args.inputs[0] if len(args.inputs) == 1 else args.inputs
        engine_options: dict = {}
        if args.pixels_per_unit is not None:
            engine_options["pixels_per_unit"] = validate_pixels_per_unit(args.pixels_per_unit)
        if args.unity_guid_namespace is not None:
            engine_options["guid_namespace"] = args.unity_guid_namespace
        res = export_sprites(
            src,
            args.out_dir,
            name=args.name,
            formats=formats,
            palette=_resolve_opt_palette(args.palette),
            engine_options=engine_options or None,
            fps=args.fps,
            gif_scale=args.gif_scale,
            godot_res_prefix=args.godot_res_prefix,
            padding=args.padding,
            parts_path=args.parts,
            master=args.master,
            facing=args.facing,
            bevel=args.bevel,
            strength=args.strength,
            levels=args.levels,
            **_emissive_kwargs(args),
        )
        print(json.dumps(res))
        return 0

    if args.cmd == "ui":
        size = _parse_size(args.size)
        if args.source is not None:
            fixed = [flag for flag, value in (("--size", args.size), ("--style", args.style)) if value is not None]
            if fixed:
                raise ValueError(f"{', '.join(fixed)} cannot be combined with --from (a re-export keeps the "
                                 "hand-edited PNG's size and look)")
        if size is not None and max(size) > UI_MAX_SIDE:
            raise ValueError(f"UI --size sides must be within 1..{UI_MAX_SIDE}, got {size[0]}x{size[1]}")
        res = generate_ui(
            args.kinds,
            args.out_dir,
            palette_path=_resolve_opt_palette(args.palette),  # lint needs a palette file path, not a name
            style=args.style or "bevel",
            name=args.name,
            formats=_check_formats(args.format, UI_FORMATS, "UI") or list(UI_FORMATS),
            godot_res_prefix=args.godot_res_prefix,
            source=args.source,
            margins=args.margins,
            sheet_path=args.sheet,
            size=size,
        )
        print(json.dumps(res))
        return 0 if res.get("lint", {}).get("pass", True) else 1

    if args.cmd == "font":
        res = export_font(
            args.out_dir,
            name=args.name,
            color=args.color,
            outline=args.outline,
            shadow=args.shadow,
            scale=args.scale,
            formats=_check_formats(args.format, FONT_EXPORT_FORMATS, "font") or list(FONT_EXPORT_FORMATS),
        )
        print(json.dumps(res))
        return 0

    if args.cmd == "import":
        from .importer import import_to_project

        res = import_to_project(
            args.src,
            args.project,
            args.name,
            cell_size=args.cell_size,
            cols=args.cols,
            rows=args.rows,
            margin=args.margin,
            spacing=args.spacing,
            skip_empty=not args.keep_empty,
            frame_names=_parse_csv(args.frame_names),
            palette_name=args.palette,
            master_frame=args.master_frame,
            fps=args.fps,
            art_type=args.art_type,
            actor="cli",
            layers=args.layers,
        )
        print(json.dumps(res))
        return 0

    if args.cmd == "maps":
        from .maps import generate_lighting_maps

        src = args.inputs[0] if len(args.inputs) == 1 else args.inputs
        res = generate_lighting_maps(
            src,
            args.out_dir,
            parts_path=args.parts,
            bevel=args.bevel,
            strength=args.strength,
            levels=args.levels,
            name=args.name,
            **_emissive_kwargs(args),
        )
        print(json.dumps(res, default=str))
        return 0

    if args.cmd == "recolor":
        return _cmd_recolor(args)

    if args.cmd == "fx":
        res = generate_fx(
            args.kinds,
            args.out_dir,
            src=args.src,
            palette_path=_resolve_opt_palette(args.palette),
            frames=args.frames,
            size=_parse_size(args.size),
            seed=args.seed,
            prefix=args.prefix,
            sheet_path=args.sheet,
            sheet_cols=args.sheet_cols,
        )
        print(json.dumps(res))
        return 0

    if args.cmd == "doctor":
        res = run_doctor(comfy_url=args.comfy_url, preset=args.preset)
        print(json.dumps(res))
        presets_map = res.get("presets", {})
        ready = bool(res.get("reachable", False)) and (
            all(bool(v) for v in presets_map.values())
            if args.preset == "all"
            else bool(presets_map.get(args.preset, False))
        )
        return 0 if ready else 1

    if args.cmd == "setup":
        res = setup_models(args.comfy_dir, preset=args.preset, dry_run=args.dry_run)
        print(json.dumps(res))
        return 0 if res.get("ok", True) else 1

    if args.cmd == "verify":
        if not args.assets_dir and not (args.project_dir and args.probe_scene):
            raise ValueError("specify --assets-dir DIR and/or --project-dir + --probe-scene")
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
                    kw["include_root"] = bool(args.anim_include_root)
            else:
                anim_fallback = True
        res = run_verify(
            assets_dir=args.assets_dir,
            palette=pal,
            project_dir=args.project_dir,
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
        print(json.dumps(res))
        return 0 if res.get("pass") else 1

    if args.cmd == "layers":
        res = _cmd_layers(args)
        print(json.dumps(res))
        return 0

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

    return 2


def main(argv: list[str] | None = None) -> int:
    ap = _build_parser()
    args = ap.parse_args(argv)
    if getattr(args, "size", None):
        try:
            _parse_size(args.size)
        except argparse.ArgumentTypeError as exc:
            ap.error(f"argument --size: {exc}")
    try:
        return _dispatch(args)
    except Exception as exc:
        print(json.dumps(_error_payload(exc)))
        return 3


if __name__ == "__main__":
    sys.exit(main())
