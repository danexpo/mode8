"""Terrain review sheets (gate 1 tool, folded into the review set by T1-9).

* ``tiles_mixed_<palette>.png``: each terrain kind with 3 variants scattered at random over a 16x10 (16 px) or 8x5
  (32 px) field at 2x, so a lattice (every variant putting its features in the same place) shows.
* ``autotile_maps_<palette>.png``: painted maps (a blob, an L and a ring) built from each kind's blob47 autotile
  atlas at 3x, so edges, corners and inner corners show in use.

Both drive the CLI (``mode8 tile`` / ``mode8 autotile``) in a subprocess, so they review exactly what a user gets.
"""
from __future__ import annotations

import json
import os
import random
import subprocess
import sys
from pathlib import Path

from PIL import Image, ImageDraw

BG = (54, 56, 64)
LABEL = (235, 238, 245)
CLI = [sys.executable, "-c", "import sys; from mode8.cli import main; sys.exit(main())"]
MIXED = {"snes_16bit_overworld": ("grass", "dirt", "water", "cobble", "brick", "ground_fill", "wall_back"),
         "nes_master_gothic": ("grass", "dirt", "water", "cobble", "brick", "ground_fill", "wall_back")}
AUTOTILE = {"snes_16bit_overworld": ("grass", "dirt", "water", "cobble"),
            "nes_master_gothic": ("brick", "cobble", "ground_top")}
MAPS = {"blob": ["..........", ".###..##..", ".####.##..", ".#######..", "..#####...", "...###....", ".........."],
        "L": ["..........", ".##.......", ".##.......", ".##.......", ".######...", ".######...", ".........."],
        "ring": ["..........", ".#######..", ".#.....#..", ".#.###.#..", ".#.....#..", ".#######..", ".........."]}


def run_cli(*args: str) -> dict:
    """One CLI call with ``--json``; the parsed envelope (``{}`` when it printed none)."""
    r = subprocess.run([*CLI, *args, "--json"], capture_output=True, text=True, timeout=300)
    out = r.stdout.strip()
    try:
        return json.loads(out) if out.startswith("{") else {"ok": False, "error": {"msg": (r.stderr or out)[-400:]}}
    except ValueError:
        return {"ok": False, "error": {"msg": out[-400:]}}


def mixed_fields(out: Path, work: Path) -> list[str]:
    sheets = []
    for pal, kinds in MIXED.items():
        cells = []
        for kind in kinds:
            for size in (16, 32):
                path = work / f"{pal}_{kind}_{size}.png"
                rep = run_cli("tile", kind, "--palette", pal, "--size", f"{size}x{size}", "--variants", "3",
                              "--out", str(path))
                variants = [Image.open(p).convert("RGB") for p in (path, path.with_name(path.stem + "_v1.png"),
                                                                   path.with_name(path.stem + "_v2.png")) if p.exists()]
                cols, rows = (16, 10) if size == 16 else (8, 5)
                field = Image.new("RGB", (cols * size, rows * size), (255, 0, 255))
                rnd = random.Random(7)
                for y in range(rows):
                    for x in range(cols):
                        if variants:
                            field.paste(rnd.choice(variants), (x * size, y * size))
                note = "" if variants else f" ERROR {rep.get('error', {}).get('msg', '')[:60]}"
                cells.append((f"{kind} {size}px, {len(variants)} variants mixed, x2{note}", field))
        w = 2 * (256 * 2 + 16) + 16
        h = ((len(cells) + 1) // 2) * (160 * 2 + 28) + 10
        sheet = Image.new("RGB", (w, h), BG)
        d = ImageDraw.Draw(sheet)
        for i, (label, field) in enumerate(cells):
            cx, cy = 16 + (i % 2) * (256 * 2 + 16), 6 + (i // 2) * (160 * 2 + 28)
            d.text((cx, cy), label, fill=LABEL)
            sheet.paste(field.resize((field.width * 2, field.height * 2), Image.NEAREST), (cx, cy + 16))
        p = out / f"tiles_mixed_{pal}.png"
        sheet.save(p)
        sheets.append(str(p))
    return sheets


def _tile_at(atlas: Image.Image, cell, ts) -> Image.Image:
    return atlas.crop((cell[0] * ts[0], cell[1] * ts[1], (cell[0] + 1) * ts[0], (cell[1] + 1) * ts[1]))


def autotile_maps(out: Path, work: Path) -> list[str]:
    sheets = []
    for pal, kinds in AUTOTILE.items():
        panels = []
        for kind in kinds:
            od = work / f"auto_{pal}_{kind}"
            rep = run_cli("autotile", kind, "--palette", pal, "--layout", "blob47", "--out-dir", str(od),
                          "--name", kind)
            meta_p, atlas_p = od / f"{kind}_autotile.json", od / f"{kind}_autotile.png"
            if not (meta_p.exists() and atlas_p.exists()):
                im = Image.new("RGBA", (160, 112), (90, 30, 30, 255))
                panels.append((f"{kind}: ERROR {rep.get('error', {}).get('msg', '')[:50]}", im))
                continue
            meta = json.loads(meta_p.read_text())
            with Image.open(atlas_p) as a:
                atlas = a.convert("RGBA")
            ts = meta.get("tile_size", [16, 16])
            ts = ts if isinstance(ts, list) else [ts, ts]
            m2t = meta.get("mask_to_tile") or {}
            for mname, rows in MAPS.items():
                h, w = len(rows), len(rows[0])
                im = Image.new("RGBA", (w * ts[0], h * ts[1]), (30, 32, 40, 255))

                def on(x: int, y: int) -> bool:
                    return 0 <= x < w and 0 <= y < h and rows[y][x] == "#"

                for y in range(h):
                    for x in range(w):
                        if not on(x, y):
                            continue
                        n, e, s, wv = on(x, y - 1), on(x + 1, y), on(x, y + 1), on(x - 1, y)
                        mask = (1 if n else 0) | (4 if e else 0) | (16 if s else 0) | (64 if wv else 0)
                        if n and e and on(x + 1, y - 1):
                            mask |= 2
                        if e and s and on(x + 1, y + 1):
                            mask |= 8
                        if s and wv and on(x - 1, y + 1):
                            mask |= 32
                        if wv and n and on(x - 1, y - 1):
                            mask |= 128
                        im.alpha_composite(_tile_at(atlas, m2t.get(str(mask)) or [0, 0], ts), (x * ts[0], y * ts[1]))
                panels.append((f"{kind} {mname}", im))
        k = 3
        cw, ch = 10 * 16 * k + 12, 7 * 16 * k + 22
        sheet = Image.new("RGB", (3 * cw + 12, ((len(panels) + 2) // 3) * ch + 8), BG)
        d = ImageDraw.Draw(sheet)
        for i, (label, im) in enumerate(panels):
            x, y = 12 + (i % 3) * cw, 4 + (i // 3) * ch
            d.text((x, y), label + " x3", fill=LABEL)
            z = im.resize((im.width * k, im.height * k), Image.NEAREST).convert("RGB")
            if z.width > cw - 12:
                z = im.resize((im.width * k // 2, im.height * k // 2), Image.NEAREST).convert("RGB")
            sheet.paste(z, (x, y + 14))
        p = out / f"autotile_maps_{pal}.png"
        sheet.save(p)
        sheets.append(str(p))
    return sheets


def section(out: Path) -> list[str]:
    work = out / "work" / "tiles"
    work.mkdir(parents=True, exist_ok=True)
    return mixed_fields(out, work) + autotile_maps(out, work)


if __name__ == "__main__":
    dest = Path(sys.argv[1] if len(sys.argv) > 1 else "review_tiles")
    dest.mkdir(parents=True, exist_ok=True)
    os.environ.setdefault("MODE8_FORMAT", "json")
    print(section(dest))
