"""mode8.cli: Unified CLI for Mode 8 offline agentic pixel-art workflows."""
from __future__ import annotations

import argparse
import inspect
import json
import os
import pathlib
import sys

from PIL import Image

from . import __version__
from .anim import RIGS, animate_sprite, load_rig_file, save_anim_sheet
from .aseprite import export_aseprite_to_pngs, write_aseprite
from .autotile import export_autotile
from .doctor import run_doctor, setup_models
from .drafts import ARCHETYPES, make_draft
from .export import export_sprites
from .fx import FX_KINDS, generate_fx
from .gen import ART_TYPE_ORDER, generate_asset
from .inpaint import generate_cast, inpaint_region
from .lint import fix_sprite_image, lint_sprite
from .mcp_server import run_stdio_server
from .parts import default_parts_map, propose_parts_from_draft, render_parts_overlay, render_parts_rig, save_parts_map
from .pixelize import load_palette, pixelize, resolve_palette
from .project import init_project
from .recolor import collect_sprite_paths, export_palette_shader, recolor_sprites, sprite_colors
from .tile import TILE_KINDS, generate_tile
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


def _build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="mode8",
        description="Mode 8: Offline, agent-first draft-guided pixel-art & zero-boiling sprite animation pipeline.",
    )
    ap.add_argument("--version", action="version", version=f"mode8 {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)

    # mode8 init
    p_init = sub.add_parser("init", help="Initialize a Mode 8 project directory (mode8.toml, assets/, .mode8/)")
    p_init.add_argument("directory", nargs="?", default=".", help="Project root directory (default: .)")
    p_init.add_argument("--name", default=None)
    p_init.add_argument("--palette", default="nes_crimson_hero")
    p_init.add_argument("--size", default="32x36")
    p_init.add_argument("--comfy-url", default="http://127.0.0.1:8188")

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
    p_ase_exp = ase_sub.add_parser("export", help="Write PNG frame(s) or directory into an .aseprite file")
    p_ase_exp.add_argument("inputs", nargs="+", help="Directory of PNGs or explicit frame PNG paths")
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
    p_e.add_argument("--format", default="atlas,godot,gif",
                     help="Comma-separated formats: atlas,godot,gif,godot_scene,normal,emission "
                     "(default: atlas,godot,gif)")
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
    p_e.add_argument("--emissive", default="auto",
                     help="Emissive colors for the emission map: auto, or comma-separated #rrggbb colors")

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

    # mode8 maps
    p_maps = sub.add_parser("maps", help="Generate 2D lighting maps (normal map + emission) for sprite frames")
    p_maps.add_argument("inputs", nargs="+", help="Sprite PNG(s) or directories of PNGs")
    p_maps.add_argument("--out-dir", required=True)
    p_maps.add_argument("--parts", default=None, help="Indexed part-label map PNG")
    p_maps.add_argument("--bevel", type=float, default=2.5, help="Bevel radius in pixels (default: 2.5)")
    p_maps.add_argument("--strength", type=float, default=2.0, help="Normal strength (default: 2.0)")
    p_maps.add_argument("--levels", type=int, default=8, help="Normal quantization levels (default: 8)")
    p_maps.add_argument("--emissive", default="auto",
                        help="Emissive colors: auto, or comma-separated #rrggbb colors")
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


def _dispatch(args: argparse.Namespace) -> int:
    if args.cmd == "init":
        res = init_project(
            args.directory,
            name=args.name,
            default_palette=args.palette,
            default_size=_parse_size(args.size) or (32, 36),
            comfy_url=args.comfy_url,
        )
        print(json.dumps(res))
        return 0

    if args.cmd == "draft":
        pal = _resolve_opt_palette(args.palette)
        res = make_draft(args.archetype, args.out, pal, _parse_size(args.size))
        print(json.dumps(res))
        return 0

    if args.cmd == "gen":
        if args.palette is None and args.colors is None:
            raise ValueError("mode8 gen needs --palette PALETTE or --colors N (auto palette)")
        pal = resolve_palette(args.palette) if args.palette else None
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
        )
        print(json.dumps(res))
        return 0 if res["lint_pass"] else 1

    if args.cmd == "inpaint":
        pal = resolve_palette(args.palette)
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
                save_anim_sheet(master_im, frames, stem, args.sheet)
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
            res = animate_sprite(
                args.master,
                args.rig,
                args.out_dir,
                prefix=args.prefix,
                facing=args.facing,
                sheet_path=args.sheet,
                rig_file=args.rig_file,
                frames_filter=_parse_csv(args.frames),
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
            frames = _load_frame_dict(args.inputs)
            pal_list = None
            if args.palette:
                pal_arr = load_palette(resolve_palette(args.palette))
                pal_list = [tuple(int(v) for v in row) for row in pal_arr]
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
        print(json.dumps(res))
        return 0 if res["pass"] else 1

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
        src = args.inputs[0] if len(args.inputs) == 1 else args.inputs
        res = export_sprites(
            src,
            args.out_dir,
            name=args.name,
            formats=_parse_csv(args.format),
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
            emissive=_emissive_arg(args.emissive),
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
            emissive=_emissive_arg(args.emissive),
            name=args.name,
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
        print(json.dumps({
            "ok": False,
            "error": {
                "type": type(exc).__name__,
                "msg": str(exc),
            },
        }))
        return 3


if __name__ == "__main__":
    sys.exit(main())
