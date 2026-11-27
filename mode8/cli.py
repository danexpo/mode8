"""mode8.cli: Unified CLI for Mode 8 offline agentic pixel-art workflows."""
from __future__ import annotations

import argparse
import json
import sys

from . import __version__
from .anim import RIGS, animate_sprite
from .drafts import ARCHETYPES, make_draft
from .gen import generate_asset
from .lint import lint_sprite
from .pixelize import load_palette, pixelize
from .tile import TILE_KINDS, generate_tile


def _parse_size(s: str | None) -> tuple[int, int] | None:
    if not s:
        return None
    parts = s.lower().split("x")
    if len(parts) != 2:
        raise argparse.ArgumentTypeError(f"size must be WxH, got '{s}'")
    return (int(parts[0]), int(parts[1]))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="mode8",
        description="Mode 8: Offline, agent-first draft-guided pixel-art & zero-boiling sprite animation pipeline.",
    )
    ap.add_argument("--version", action="version", version=f"mode8 {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)

    # mode8 draft
    p_dr = sub.add_parser("draft", help="Generate a 1x side-profile archetype pose draft")
    p_dr.add_argument("archetype", choices=ARCHETYPES)
    p_dr.add_argument("--palette", default=None, help="Non-black interior palette (.gpl/.hex/.txt)")
    p_dr.add_argument("--size", default=None, help="Optional WxH override")
    p_dr.add_argument("--out", required=True)

    # mode8 gen
    p_g = sub.add_parser("gen", help="Generate draft-guided pixel art via local ComfyUI")
    p_g.add_argument("prompt")
    p_g.add_argument("--out", required=True)
    p_g.add_argument("--palette", required=True)
    p_g.add_argument("--preset", default="kleinedit", choices=["kleinedit", "zctrl", "style"])
    p_g.add_argument("--draft", default=None)
    p_g.add_argument("--ref", default=None)
    p_g.add_argument("--size", default=None)
    p_g.add_argument("--bg", default="none", choices=["corners", "none"])
    p_g.add_argument("--n", type=int, default=3)
    p_g.add_argument("--seed", type=int, default=None)
    p_g.add_argument("--strength", type=float, default=0.78)
    p_g.add_argument("--res", type=int, default=1024)
    p_g.add_argument("--outline-black", action="store_true")
    p_g.add_argument("--midnight-sky", action="store_true")
    p_g.add_argument("--sheet", default=None, help="Save zoomed contact sheet PNG for inline review")

    # mode8 anim
    p_a = sub.add_parser("anim", help="Generate zero-boiling pixel-locked animation frames from a master sprite")
    p_a.add_argument("master", help="Approved master sprite PNG")
    p_a.add_argument("--rig", required=True, choices=RIGS)
    p_a.add_argument("--out-dir", required=True)
    p_a.add_argument("--prefix", default=None)
    p_a.add_argument("--facing", default=None, choices=["left", "right"])
    p_a.add_argument("--sheet", default=None, help="Optional zoomed animation strip PNG")

    # mode8 tile
    p_t = sub.add_parser("tile", help="Generate deterministic 8-bit/16-bit tiles, weapons, props, or HUD portraits")
    p_t.add_argument("kind", choices=TILE_KINDS)
    p_t.add_argument("--out", required=True)
    p_t.add_argument("--palette", default=None)
    p_t.add_argument("--size", default=None)
    p_t.add_argument("--src", default=None, help="Source sprite (for hud_portrait)")

    # mode8 lint
    p_l = sub.add_parser("lint", help="Lint a sprite for binary alpha, size, palette, silhouette IoU, and facing")
    p_l.add_argument("sprite")
    p_l.add_argument("--size", default=None)
    p_l.add_argument("--palette", default=None)
    p_l.add_argument("--draft", default=None)
    p_l.add_argument("--min-iou", type=float, default=0.60)
    p_l.add_argument("--max-colors", type=int, default=None)

    # mode8 pixelize
    p_p = sub.add_parser("pixelize", help="Grid-snap, pre-key alpha, and palette-quantize an existing image")
    p_p.add_argument("src")
    p_p.add_argument("--out", required=True)
    p_p.add_argument("--size", default=None)
    p_p.add_argument("--palette", default=None)
    p_p.add_argument("--colors", type=int, default=None)
    p_p.add_argument("--bg", default=None, choices=["corners"])
    p_p.add_argument("--preview", type=int, default=0)

    args = ap.parse_args(argv)
    if args.cmd == "draft":
        res = make_draft(args.archetype, args.out, args.palette, _parse_size(args.size))
        print(json.dumps(res))
        return 0
    if args.cmd == "gen":
        res = generate_asset(
            prompt=args.prompt,
            out_path=args.out,
            palette_path=args.palette,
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
        )
        print(json.dumps(res))
        return 0 if res["lint_pass"] else 2
    if args.cmd == "anim":
        res = animate_sprite(args.master, args.rig, args.out_dir, args.prefix, args.facing, args.sheet)
        print(json.dumps(res))
        return 0
    if args.cmd == "tile":
        res = generate_tile(args.kind, args.out, args.palette, _parse_size(args.size), args.src)
        print(json.dumps(res))
        return 0
    if args.cmd == "lint":
        res = lint_sprite(
            args.sprite,
            size=_parse_size(args.size),
            palette=args.palette,
            draft=args.draft,
            min_iou=args.min_iou,
            max_colors=args.max_colors,
        )
        print(json.dumps(res))
        return 0 if res["pass"] else 1
    if args.cmd == "pixelize":
        pal = load_palette(args.palette) if args.palette else None
        res = pixelize(args.src, args.out, size=_parse_size(args.size), palette=pal, colors=args.colors, bg=args.bg, preview=args.preview)
        print(json.dumps(res))
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
