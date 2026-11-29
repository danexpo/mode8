"""Regenerate the round review sheets (plan section 8) into one folder.

    .venv/bin/python tests/quality/review_set.py --out /tmp/review            # offline sheets (CI)
    .venv/bin/python tests/quality/review_set.py --out /tmp/review --gpu      # + fixed-seed ComfyUI runs

Every sheet shows each image at 1x next to an integer zoom on a neutral background, labeled with the
quality-bar rules it fails (plan section 1). Sections:

1. blockouts: every draft archetype, default ramp and one palette
2. tiles: each terrain kind single at 8x and tiled 8x6 at 2x, props, painted autotile maps
3. FX strips, UI kit pieces in every style, font specimen
4. generation: the calibration raws re-pixelized by today's v1.0 path and the current pipeline (offline), and
   with ``--gpu`` fixed prompts and seeds per art type through ``mode8.gen.generate_asset``
5. animation strips of the knight, wolf and slime blockouts

Sections 6 to 8 (Godot captures, Studio, site) come from their own harnesses (tests/godot, the Studio browser
harness, site tools) and are listed in index.json as pointers. A section that fails is recorded with its error
and the run continues, so one broken module never hides the other sheets.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import traceback
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

FIX = Path(__file__).resolve().parent / "fixtures"
BG = (54, 56, 64)
LABEL = (235, 238, 245)
FAIL = (255, 120, 110)
OK = (150, 230, 150)

# Fixed prompts and seeds per art type (plan section 7: one queue, Z-Image group first, then Klein).
GPU_JOBS: list[dict] = [
    {"name": "portrait", "prompt": "smiling innkeeper, warm candlelight", "art_type": "portrait", "n": 2, "seed": 2001},
    {"name": "scene", "prompt": "ancient lighthouse on a cliff at sunset", "art_type": "scene", "n": 2, "seed": 2001},
    {"name": "isometric", "prompt": "small cottage with a terracotta roof", "art_type": "isometric", "n": 2, "seed": 2001},
    {"name": "icon_potion", "prompt": "blue mana potion in a round flask", "art_type": "icon", "n": 1, "seed": 2001},
    {"name": "icon_sword", "prompt": "steel short sword with a leather-wrapped hilt", "art_type": "icon", "n": 1, "seed": 2001},
    {"name": "icon_shield", "prompt": "round wooden shield with an iron rim", "art_type": "icon", "n": 1, "seed": 2001},
    {"name": "icon_key", "prompt": "ornate golden key", "art_type": "icon", "n": 1, "seed": 2001},
    {"name": "tile_cobble", "prompt": "mossy cobblestone floor", "art_type": "tile", "n": 1, "seed": 2001},
    {"name": "knight", "draft": ("knight_right", None), "art_type": "sprite", "n": 2, "seed": 1001,
     "prompt": "an armored knight: steel plate armor, crimson cloak with folds, plumed helmet with a visor, "
               "kite shield and sword, facing right"},
    {"name": "wolf", "draft": ("quadruped_left", None), "art_type": "sprite", "n": 2, "seed": 1001,
     "prompt": "a snarling brown wolf with fur texture, lighter belly, dark paws, facing left"},
    {"name": "topdown", "draft": ("topdown_hero", None), "art_type": "topdown", "n": 2, "seed": 1001,
     "prompt": "16-bit top-down RPG hero, green tunic, brown boots"},
]


# --------------------------------------------------------------------------- drawing helpers


def zoom(im: Image.Image, k: int) -> Image.Image:
    return im.resize((im.width * k, im.height * k), Image.NEAREST)


def fit_zoom(im: Image.Image, box: int) -> int:
    return max(1, min(12, box // max(im.width, im.height)))


def panel(items: list[tuple[str, Image.Image, str | None]], out: Path, box: int = 256, cols: int = 4,
          title: str | None = None, show_1x: bool = True) -> Path:
    """Lay out (label, image, status) cells: 1x beside an integer zoom, label above (red when status names a
    failing rule)."""
    cells = []
    for label, im, status in items:
        im = im.convert("RGBA")
        k = fit_zoom(im, box)
        z = zoom(im, k)
        w = z.width + (im.width + 8 if show_1x else 0)
        h = max(z.height, im.height) + 30
        cells.append((label, im, z, k, status, w, h))
    cw = max(c[5] for c in cells) + 16
    ch = max(c[6] for c in cells) + 8
    cols = max(1, min(cols, len(cells)))
    rows = (len(cells) + cols - 1) // cols
    top = 24 if title else 0
    sheet = Image.new("RGB", (cw * cols, ch * rows + top), BG)
    d = ImageDraw.Draw(sheet)
    if title:
        d.text((8, 6), title, fill=LABEL)
    for i, (label, im, z, k, status, _, _) in enumerate(cells):
        x, y = (i % cols) * cw + 8, (i // cols) * ch + top + 4
        color = LABEL if not status else (OK if status == "PASS" else FAIL)
        d.text((x, y), f"{label}  x{k}" + (f"  [{status}]" if status else ""), fill=color)
        sheet.paste(z, (x, y + 18), z)
        if show_1x:
            sheet.paste(im, (x + z.width + 8, y + 18), im)
    out.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out)
    return out


def lint_label(im: Image.Image, art_type: str, **kw) -> str:
    from mode8.lint import lint_image

    rep = lint_image(im, art_type=art_type, **kw)
    return "PASS" if rep["pass"] else ",".join(sorted({e["rule"] for e in rep["errors"]}))


def tiled(im: Image.Image, nx: int = 8, ny: int = 6) -> Image.Image:
    out = Image.new("RGBA", (im.width * nx, im.height * ny))
    for j in range(ny):
        for i in range(nx):
            out.paste(im, (i * im.width, j * im.height))
    return out


# --------------------------------------------------------------------------- sections


def section_blockouts(out: Path) -> list[str]:
    from mode8.drafts import ARCHETYPES, make_draft_image

    sheets = []
    for pal in (None, "nes_crimson_hero"):
        items = [(a, make_draft_image(a, pal), None) for a in ARCHETYPES]
        name = f"1_blockouts_{pal or 'default'}.png"
        sheets.append(str(panel(items, out / name, box=192, cols=5, title=f"blockouts, palette: {pal or 'default'}")))
    return sheets


def section_tiles(out: Path) -> list[str]:
    from mode8 import tile as T

    sheets = []
    terrain = list(getattr(T, "TERRAIN_KINDS", ())) + list(getattr(T, "SIDE_KINDS", ()))
    single, tiles6 = [], []
    for kind in terrain:
        im, _, _ = T.generate_tile_image(kind)
        status = lint_label(im, "tile") if kind in getattr(T, "TERRAIN_KINDS", ()) else None
        single.append((kind, im, status))
        tiles6.append((f"{kind} 8x6", tiled(im), None))
    sheets.append(str(panel(single, out / "2_tiles_single.png", box=128, cols=6, title="terrain tiles at 8x")))
    sheets.append(str(panel(tiles6, out / "2_tiles_tiled.png", box=256, cols=3, title="terrain tiled 8x6 at 2x",
                            show_1x=False)))
    props = [k for k in getattr(T, "TILE_KINDS", ()) if k not in terrain]
    items = []
    for kind in props:
        try:
            im, _, _ = T.generate_tile_image(kind)
            items.append((kind, im, None))
        except Exception as exc:  # noqa: BLE001 - a prop that needs a source image etc.
            items.append((f"{kind}: {type(exc).__name__}", Image.new("RGBA", (16, 16)), "error"))
    if items:
        sheets.append(str(panel(items, out / "2_props.png", box=96, cols=8, title="props")))
    try:
        from mode8.autotile import generate_autotile

        base, _, _ = T.generate_tile_image("grass")
        sheet, _ = generate_autotile(base)
        sheets.append(str(panel([("grass blob16", sheet, None)], out / "2_autotile.png", box=512, cols=1)))
    except Exception:  # noqa: BLE001
        traceback.print_exc()
    return sheets


def section_fx_ui_font(out: Path) -> list[str]:
    sheets = []
    from mode8 import fx

    items = []
    for kind in getattr(fx, "STANDALONE_FX_KINDS", ()):
        frames, _ = fx.generate_fx_frames(kind)
        strip = list(frames.values())
        w = sum(f.width for f in strip) + 2 * (len(strip) - 1)
        row = Image.new("RGBA", (w, max(f.height for f in strip)))
        x = 0
        for f in strip:
            row.paste(f, (x, 0))
            x += f.width + 2
        items.append((kind, row, None))
    if items:
        sheets.append(str(panel(items, out / "3_fx.png", box=384, cols=2, title="standalone FX strips")))
    from mode8 import ui

    items = []
    for style in getattr(ui, "UI_STYLES", ()):
        for kind in getattr(ui, "UI_KINDS", ()):
            try:
                im, _ = ui.generate_ui_image(kind, style=style)
                items.append((f"{style} {kind}", im, None))
            except Exception as exc:  # noqa: BLE001
                items.append((f"{style} {kind}: {type(exc).__name__}", Image.new("RGBA", (8, 8)), "error"))
    if items:
        sheets.append(str(panel(items, out / "3_ui.png", box=160, cols=5, title="UI kit pieces")))
    from mode8 import font

    spec = font.render_text("The quick brown fox jumps over the lazy dog.\nPACK MY BOX WITH FIVE DOZEN LIQUOR JUGS"
                            "\n0123456789 !?.,:;'\"()[]+-*/=<>#%&@ gjpqy", scale=1)
    sheets.append(str(panel([("font specimen", spec, None)], out / "3_font.png", box=1024, cols=1)))
    return sheets


def _draft_region(raw_size: tuple[int, int], draft_size: tuple[int, int]) -> tuple[int, int, int, int]:
    side = max(draft_size)
    k = max(1, round(1024 / side))
    ox, oy = ((side - draft_size[0]) // 2) * k, ((side - draft_size[1]) // 2) * k
    sc = raw_size[0] / (side * k)
    return tuple(int(round(v * sc)) for v in (ox, oy, ox + draft_size[0] * k, oy + draft_size[1] * k))


def section_generation_offline(out: Path) -> list[str]:
    """Calibration raws: today's v1.0 output beside the current pipeline at today's size and the default size."""
    from mode8.gen import ART_TYPES
    from mode8.lint import lint_image
    from mode8.pixelize import pixelize_image, pixelize_render

    man = json.loads((FIX / "manifest.json").read_text())
    sheets = []
    for name, m in man["raws"].items():
        with Image.open(FIX / "raws" / f"{name}.webp") as r:
            raw = r.convert("RGB")
        art = m["art_type"]
        prof = ART_TYPES[art]
        tr = prof["transparent"]
        draft_file = m.get("draft")
        items: list[tuple[str, Image.Image, str | None]] = []
        thumb = raw.copy()
        thumb.thumbnail((256, 256))
        items.append(("raw (scaled)", thumb, None))
        if m.get("today"):
            with Image.open(FIX / "today" / f"{m['today']}.png") as t:
                today = t.convert("RGBA")
        else:
            today, _ = pixelize_image(raw, size=tuple(m["today_size"]), palette=m["today_palette"], metric="oklab",
                                      dither=m["today_dither"])
        items.append(("v1.0", today, lint_label(today, art)))
        sizes = [tuple(m["today_size"])]
        if draft_file is None and tuple(prof["default_size"]) not in sizes:
            sizes.append(tuple(prof["default_size"]))
        for size in sizes:
            kw: dict = {"transparent": tr, "colors": prof["colors"], "outline": "auto" if prof["outline_black"] else "none"}
            if draft_file:
                kw.update(fit="region", region=_draft_region(raw.size, size), key_color=tuple(m.get("key") or (255, 0, 255)))
            elif tr:
                kw.update(fit="subject", anchor=prof["anchor"])
            im, info, ref = pixelize_render(raw, size, return_reference=True, **kw)
            draft = None
            if draft_file and size == tuple(m["today_size"]):
                with Image.open(FIX / draft_file) as d:
                    draft = d.convert("RGBA")
            rep = lint_image(im, art_type=art, reference=ref, draft=draft, key_measured=info.get("bg_color"))
            st = "PASS" if rep["pass"] else ",".join(sorted({e["rule"] for e in rep["errors"]}))
            items.append((f"new {size[0]}x{size[1]} f={rep['metrics'].get('fidelity')}", im, st))
        sheets.append(str(panel(items, out / f"4_gen_offline_{name}.png", box=320, cols=4,
                                title=f"{name}: {m['source']} ({art})")))
    return sheets


def section_generation_gpu(out: Path, only: list[str] | None = None) -> list[str]:
    from mode8 import gen
    from mode8.drafts import make_draft

    sheets = []
    ddir = out / "gpu_drafts"
    ddir.mkdir(parents=True, exist_ok=True)
    for job in GPU_JOBS:
        if only and job["name"] not in only:
            continue
        kw = {k: v for k, v in job.items() if k not in ("name", "draft")}
        if "draft" in job:
            arch, size = job["draft"]
            dpath = ddir / f"{arch}.png"
            make_draft(arch, str(dpath), None, size)
            kw["draft_path"] = str(dpath)
        jdir = out / "gpu" / job["name"]
        jdir.mkdir(parents=True, exist_ok=True)
        t0 = time.time()
        res = gen.generate_asset(out_path=str(jdir / "out.png"), sheet_path=str(jdir / "candidates.png"),
                                 keep_candidates=str(jdir / "cands"), **kw)
        res["secs"] = round(time.time() - t0, 1)
        (jdir / "report.json").write_text(json.dumps(res, indent=1, default=str))
        items = []
        raw1 = jdir / "cands" / f"raw_{res['chosen_index']}.png"
        if raw1.exists():
            with Image.open(raw1) as r:
                thumb = r.convert("RGB")
            thumb.thumbnail((256, 256))
            items.append(("raw (scaled)", thumb, None))
        with Image.open(jdir / "out.png") as o:
            items.append((f"chosen #{res['chosen_index']} f={res.get('fidelity')}", o.convert("RGBA"),
                          "PASS" if res["pass"] else ",".join(e["rule"] for e in res["lint_errors"])))
        sheets.append(str(panel(items, out / f"4_gen_gpu_{job['name']}.png", box=320, cols=3,
                                title=f"{job['name']}: {job['prompt'][:80]}")))
    return sheets


def section_animation(out: Path) -> list[str]:
    from mode8.anim import animate_image
    from mode8.drafts import make_draft_image

    items = []
    for arch, rig in (("knight_right", "humanoid"), ("quadruped_left", "quadruped"), ("slime", "slime")):
        try:
            frames, _ = animate_image(make_draft_image(arch), rig)
        except Exception as exc:  # noqa: BLE001
            items.append((f"{arch}: {type(exc).__name__}: {exc}"[:60], Image.new("RGBA", (8, 8)), "error"))
            continue
        fr = list(frames.values())
        row = Image.new("RGBA", (sum(f.width + 2 for f in fr), max(f.height for f in fr)))
        x = 0
        for f in fr:
            row.paste(f, (x, 0))
            x += f.width + 2
        items.append((f"{arch} ({rig}) {len(fr)} frames", row, None))
    return [str(panel(items, out / "5_animation.png", box=1024, cols=1, title="animation strips"))]


SECTIONS = {
    "1": ("blockouts", section_blockouts),
    "2": ("tiles", section_tiles),
    "3": ("fx_ui_font", section_fx_ui_font),
    "4": ("generation_offline", section_generation_offline),
    "5": ("animation", section_animation),
}
POINTERS = {
    "6": "Godot captures: tests/godot (T5 harness, `mode8.godot_project`)",
    "7": "Studio at 1280x800 and 1366x657: tests/browser_harness.py",
    "8": "Site at 1440 and 390 px: site/tools (T12)",
}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--out", required=True, help="Folder for the sheets and index.json")
    ap.add_argument("--gpu", action="store_true", help="Also run the fixed-seed ComfyUI jobs (section 4)")
    ap.add_argument("--sections", default="1,2,3,4,5", help="Comma-separated section numbers (default: all offline)")
    ap.add_argument("--jobs", default=None, help=f"With --gpu: only these jobs ({', '.join(j['name'] for j in GPU_JOBS)})")
    args = ap.parse_args(argv)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    index: dict = {"generated": time.strftime("%Y-%m-%d %H:%M:%S"), "sections": {}, "pointers": POINTERS}
    wanted = [s.strip() for s in args.sections.split(",") if s.strip()]
    if args.gpu and "4gpu" not in wanted:
        wanted.append("4gpu")
    ok = True
    for key in wanted:
        if key == "4gpu":
            only = [j.strip() for j in args.jobs.split(",")] if args.jobs else None
            name, fn = "generation_gpu", (lambda o, only=only: section_generation_gpu(o, only))
        elif key in SECTIONS:
            name, fn = SECTIONS[key]
        else:
            continue
        t0 = time.time()
        try:
            sheets = fn(out)
            index["sections"][name] = {"sheets": sheets, "secs": round(time.time() - t0, 1)}
            print(f"{name}: {len(sheets)} sheet(s)")
        except Exception as exc:  # noqa: BLE001 - record and continue
            ok = False
            index["sections"][name] = {"error": f"{type(exc).__name__}: {exc}", "trace": traceback.format_exc()[-2000:]}
            print(f"{name}: FAILED {type(exc).__name__}: {exc}", file=sys.stderr)
    (out / "index.json").write_text(json.dumps(index, indent=1))
    print(out / "index.json")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
