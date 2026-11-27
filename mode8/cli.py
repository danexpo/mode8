"""mode8.cli: Unified CLI for Mode 8 offline agentic pixel-art workflows."""
from __future__ import annotations

import argparse
import json
import os
import sys

from PIL import Image

from . import __version__
from .anim import RIGS, animate_sprite
from .doctor import run_doctor, setup_models
from .drafts import ARCHETYPES, make_draft
from .export import export_sprites
from .gen import generate_asset
from .lint import fix_sprite_image, lint_sprite
from .pixelize import load_palette, pixelize, resolve_palette
from .tile import TILE_KINDS, generate_tile
from .verify import run_verify


def _parse_size(s: str | None) -> tuple[int, int] | None:
    if not s:
        return None
    parts = s.lower().split("x")
    if len(parts) != 2:
        raise argparse.ArgumentTypeError(f"size must be WxH, got '{s}'")
    return (int(parts[0]), int(parts[1]))


def _parse_csv(s: str | None) -> list[str] | None:
    if not s:
        return None
    items = [p.strip() for p in s.split(",") if p.strip()]
    return items or None


def _resolve_opt_palette(p: str | None) -> str | None:
    return resolve_palette(p) if p else None


def _build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="mode8",
        description="Mode 8: Offline, agent-first draft-guided pixel-art & zero-boiling sprite animation pipeline.",
    )
    ap.add_argument("--version", action="version", version=f"mode8 {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)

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
    p_g.add_argument("--palette", required=True, help="Palette path or bundled name")
    p_g.add_argument("--preset", default="kleinedit", choices=["kleinedit", "zctrl", "style"])
    p_g.add_argument("--draft", default=None)
    p_g.add_argument("--ref", default=None)
    p_g.add_argument("--size", default=None)
    p_g.add_argument("--bg", default="none", choices=["corners", "none"])
    p_g.add_argument("--n", type=int, default=3)
    p_g.add_argument("--seed", type=int, default=None)
    p_g.add_argument("--strength", type=float, default=0.78)
    p_g.add_argument("--res", type=int, default=1024)
    p_g.add_argument("--key-tol", type=int, default=55, help="Magenta chroma-key tolerance (default: 55)")
    p_g.add_argument("--outline-black", action="store_true")
    p_g.add_argument("--midnight-sky", action="store_true")
    p_g.add_argument("--sheet", default=None, help="Save zoomed contact sheet PNG for inline review")
    p_g.add_argument("--keep-candidates", default=None, help="Directory to retain all candidate and raw PNGs")
    p_g.add_argument("--workflow", default=None, help="Custom ComfyUI API workflow JSON template path")

    # mode8 anim
    p_a = sub.add_parser("anim", help="Generate zero-boiling pixel-locked animation frames from a master sprite")
    p_a.add_argument("master", help="Approved master sprite PNG")
    p_a.add_argument("--rig", default=None, choices=RIGS, help="Built-in proportional rig")
    p_a.add_argument("--rig-file", default=None, help="Custom JSON rig specification file")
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
    p_p.add_argument("--colors", type=int, default=None)
    p_p.add_argument("--bg", default=None, choices=["corners"])
    p_p.add_argument("--metric", default="redmean", choices=["redmean", "oklab"])
    p_p.add_argument("--dither", default="none", choices=["none", "bayer2", "bayer4", "checker"])
    p_p.add_argument("--preview", type=int, default=0)

    # mode8 export
    p_e = sub.add_parser("export", help="Export sprite frames into packed atlas + JSON, Godot SpriteFrames, and GIF")
    p_e.add_argument("inputs", nargs="+", help="Directory of PNGs or explicit frame PNG paths")
    p_e.add_argument("--out-dir", required=True)
    p_e.add_argument("--name", default="sprite", help="Base name for exported files")
    p_e.add_argument("--format", default="atlas,godot,gif", help="Comma-separated formats: atlas,godot,gif")
    p_e.add_argument("--fps", type=int, default=8)
    p_e.add_argument("--gif-scale", type=int, default=4)
    p_e.add_argument("--godot-res-prefix", default="res://assets")
    p_e.add_argument("--padding", type=int, default=1)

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
    p_v.add_argument("--project-dir", default=None, help="Optional Godot 4 project directory for live probe")
    p_v.add_argument("--probe-scene", default=None, help="Optional Godot probe scene (must emit 'SYNC_CHECK dx=<float>')")
    p_v.add_argument("--max-dx", type=float, default=2.5, help="Max allowed sprite-to-actor drift in pixels")
    p_v.add_argument("--godot-bin", default=None, help="Godot 4 binary (default: GODOT_BIN or 'godot')")

    return ap


def _dispatch(args: argparse.Namespace) -> int:
    if args.cmd == "draft":
        pal = _resolve_opt_palette(args.palette)
        res = make_draft(args.archetype, args.out, pal, _parse_size(args.size))
        print(json.dumps(res))
        return 0

    if args.cmd == "gen":
        pal = resolve_palette(args.palette)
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
            outline_black=args.outline_black,
            midnight_sky=args.midnight_sky,
            sheet_path=args.sheet,
            key_tol=args.key_tol,
            keep_candidates=args.keep_candidates,
            workflow_path=args.workflow,
        )
        print(json.dumps(res))
        return 0 if res["lint_pass"] else 1

    if args.cmd == "anim":
        if not args.rig and not args.rig_file:
            raise ValueError("specify either --rig <name> or --rig-file <path.json>")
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
        res = run_verify(
            assets_dir=args.assets_dir,
            palette=pal,
            project_dir=args.project_dir,
            probe_scene=args.probe_scene,
            max_dx=args.max_dx,
            godot_bin=args.godot_bin,
            check_interior_black=args.check_interior_black,
        )
        print(json.dumps(res))
        return 0 if res.get("pass") else 1

    return 2


def main(argv: list[str] | None = None) -> int:
    ap = _build_parser()
    args = ap.parse_args(argv)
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
