#!/usr/bin/env python3
"""Build every image listed in docs/manual/media_manifest.json.

Usage (from the repository root, with an interpreter that can import ``mode8``)::

    python docs/manual/_tools/media.py --kind cpu
    python docs/manual/_tools/media.py --kind capture
    python docs/manual/_tools/media.py --kind screenshot
    python docs/manual/_tools/media.py --kind gpu --comfy-dir /tmp/m8_manual_comfy
    python docs/manual/_tools/media.py --only terrain --force

Every pixel-art image is composed at 1x with nearest-neighbor sampling, binary alpha, and the
built-in ``mode8.font`` bitmap font (zero anti-aliasing). Engine captures use headless Godot 4
(``mode8.godot_project`` under ``xvfb-run``), headless Chromium (``tests/browser_harness.py`` with
the locally vendored PixiJS 8 and Phaser 3 bundles), and LÖVE / Lua. Studio screenshots drive a
live ``mode8 studio`` instance in headless Chromium.
"""
from __future__ import annotations

import argparse
import base64
import functools
import io
import json
import math
import os
import random
import re
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import zlib
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw

REPO = Path(__file__).resolve().parents[3]
MANUAL = REPO / "docs" / "manual"
MANIFEST = MANUAL / "media_manifest.json"
FIXTURES = Path(__file__).resolve().parent / "fixtures"
DEFAULT_SITE_MEDIA = REPO / "site" / "tools" / "media"
NODE_MODULES = REPO / "tests" / "conformance" / "node_modules"

if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))
if str(REPO / "tests") not in sys.path:
    sys.path.insert(0, str(REPO / "tests"))

from mode8.font import GLYPH_H, LINE_HEIGHT, draw_text, text_width  # noqa: E402
from mode8.sheet import wrap_label  # noqa: E402

DARK_BG = (20, 22, 34, 255)
CELL_DARK_BG = (28, 32, 48, 255)
CHECKER_A = (36, 40, 56, 255)
CHECKER_B = (46, 51, 70, 255)
LABEL_COLOR = (205, 215, 238)
KEPT_COLOR = (120, 235, 160)
GROUND_LINE = (84, 92, 122, 255)


# ============================================================================================ sandbox

class Sandbox:
    """Isolated working folder with ``mode8`` on PATH and fixtures symlinked."""

    def __init__(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="m8-media-")
        self.root = Path(self._tmp.name)
        self.work = self.root / "work"
        self.home = self.root / "home"
        self.bin = self.root / "bin"
        for d in (self.work, self.home, self.bin):
            d.mkdir(parents=True, exist_ok=True)
        launcher = self.bin / "mode8"
        launcher.write_text(
            "#!/bin/sh\nexec " + shlex.quote(sys.executable)
            + " -c 'import sys; from mode8.cli import main; sys.exit(main())' \"$@\"\n",
            encoding="utf-8",
        )
        launcher.chmod(0o755)
        if FIXTURES.is_dir():
            dst = self.work / "docs" / "manual" / "_tools" / "fixtures"
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.symlink_to(FIXTURES)
        short_tmp = "/tmp" if os.path.isdir("/tmp") and os.access("/tmp", os.W_OK) else str(self.root)
        self.env = {
            **os.environ,
            "PATH": os.pathsep.join([str(self.bin), str(Path(sys.executable).parent), os.environ.get("PATH", "")]),
            "HOME": str(self.home),
            "TMPDIR": short_tmp,
            "PYTHONPATH": str(REPO),
            "PYTHONHASHSEED": "0",
            "PYTHONUNBUFFERED": "1",
            "PYTHONIOENCODING": "utf-8",
            "PYTHONDONTWRITEBYTECODE": "1",
            "NO_COLOR": "1",
            "DBUS_SESSION_BUS_ADDRESS": "disabled:",
        }
        self.env.pop("MODE8_FORMAT", None)

    def close(self) -> None:
        self._tmp.cleanup()

    def __enter__(self) -> "Sandbox":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def sh(self, cmd: str, cwd: Path | None = None, timeout: int = 240) -> subprocess.CompletedProcess:
        proc = subprocess.run(
            ["bash", "-euo", "pipefail", "-c", cmd],
            cwd=cwd or self.work,
            env=self.env,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        if proc.returncode != 0:
            raise RuntimeError(
                f"command failed (exit {proc.returncode}): {cmd}\n"
                f"stdout: {proc.stdout[-800:]}\nstderr: {proc.stderr[-800:]}"
            )
        return proc

    def mode8_json(self, *args: str, cwd: Path | None = None) -> dict:
        proc = subprocess.run(
            [str(self.bin / "mode8"), "--json", *args],
            cwd=cwd or self.work,
            env=self.env,
            capture_output=True,
            text=True,
            timeout=240,
        )
        if proc.returncode != 0:
            raise RuntimeError(
                f"mode8 {' '.join(args)} failed (exit {proc.returncode}):\n"
                f"{proc.stdout[-800:]}\n{proc.stderr[-800:]}"
            )
        return json.loads(proc.stdout)

    def run_recipe(self, commands: list[str]) -> None:
        for cmd in commands:
            self.sh(cmd)


# ============================================================================================ canvas / sheet

def make_backdrop(w: int, h: int, bg: str = "dark") -> Image.Image:
    if bg == "transparent":
        return Image.new("RGBA", (w, h), (0, 0, 0, 0))
    if bg == "checker":
        im = Image.new("RGBA", (w, h), CHECKER_A)
        tile = 8
        px = im.load()
        for y in range(h):
            ry = (y // tile) & 1
            for x in range(w):
                if ((x // tile) & 1) ^ ry:
                    px[x, y] = CHECKER_B
        return im
    return Image.new("RGBA", (w, h), DARK_BG)


def save_png(im: Image.Image, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    im.save(dest, optimize=True)


def load_rgba(path: Path) -> Image.Image:
    with Image.open(path) as im:
        return im.convert("RGBA")


def scale_item(im: Image.Image, *, zoom: int = 1, scale_to_height: int | None = None, smooth: bool = False) -> Image.Image:
    if scale_to_height is not None:
        w = max(1, round(im.width * (scale_to_height / im.height)))
        resample = Image.Resampling.LANCZOS if smooth else Image.Resampling.NEAREST
        return im.resize((w, scale_to_height), resample)
    if zoom > 1:
        return im.resize((im.width * zoom, im.height * zoom), Image.Resampling.NEAREST)
    return im


def _draw_label_lines(canvas: Image.Image, lines: list[str], cx: int, y: int, color: tuple[int, int, int]) -> None:
    for i, ln in enumerate(lines):
        w = text_width(ln, scale=1)
        x = max(2, cx - w // 2)
        draw_text(canvas, (x, y + i * LINE_HEIGHT), ln, color=color, scale=1)


def compose_grid(
    items: list[dict[str, Any]],
    *,
    cols: int | None = None,
    gap: int = 8,
    pad: int = 8,
    bg: str = "dark",
    align_bottom: bool = True,
    uniform_cols: bool = False,
) -> Image.Image:
    """Lay out labeled 1x items in a crisp grid.

    Each item dict has ``img`` (PIL RGBA), ``label`` (str | None), and optional ``color`` (RGB).
    """
    if not items:
        raise ValueError("compose_grid needs at least one item")
    n = len(items)
    ncols = min(n, cols) if cols else n
    nrows = math.ceil(n / ncols)

    # Prepare wrapped labels so nothing clips horizontally.
    cells: list[dict[str, Any]] = []
    for it in items:
        im: Image.Image = it["img"]
        lbl = it.get("label") or ""
        color = it.get("color") or LABEL_COLOR
        max_w = max(im.width, it.get("min_label_w", 0))
        if lbl:
            lines = wrap_label(lbl, max(max_w, 48), max_lines=2) if text_width(lbl) > max(max_w, 48) else [lbl]
            lw = max(text_width(ln) for ln in lines)
            lh = (len(lines) - 1) * LINE_HEIGHT + GLYPH_H
        else:
            lines, lw, lh = [], 0, 0
        cells.append({"img": im, "lines": lines, "lw": lw, "lh": lh, "color": color, "cw": max(im.width, lw)})

    col_w = [0] * ncols
    row_img_h = [0] * nrows
    row_lbl_h = [0] * nrows
    for idx, c in enumerate(cells):
        r, col = divmod(idx, ncols)
        col_w[col] = max(col_w[col], c["cw"])
        row_img_h[r] = max(row_img_h[r], c["img"].height)
        row_lbl_h[r] = max(row_lbl_h[r], c["lh"])
    if uniform_cols:
        mw = max(col_w)
        col_w = [mw] * ncols

    lbl_gap = 3
    row_h = [row_img_h[r] + (row_lbl_h[r] + lbl_gap if row_lbl_h[r] else 0) for r in range(nrows)]
    total_w = 2 * pad + sum(col_w) + gap * (ncols - 1)
    total_h = 2 * pad + sum(row_h) + gap * (nrows - 1)
    canvas = make_backdrop(total_w, total_h, bg)

    y = pad
    for r in range(nrows):
        x = pad
        for col in range(ncols):
            idx = r * ncols + col
            if idx >= n:
                break
            c = cells[idx]
            im = c["img"]
            cw = col_w[col]
            ix = x + (cw - im.width) // 2
            iy = y + (row_img_h[r] - im.height) if align_bottom else y + (row_img_h[r] - im.height) // 2
            canvas.alpha_composite(im, (ix, iy))
            if c["lines"]:
                _draw_label_lines(canvas, c["lines"], x + cw // 2, y + row_img_h[r] + lbl_gap, c["color"])
            x += cw + gap
        y += row_h[r] + gap
    return canvas


def compose_rows(
    rows: list[list[dict[str, Any]]],
    *,
    gap: int = 8,
    row_gap: int = 10,
    pad: int = 8,
    bg: str = "dark",
    align_bottom: bool = True,
) -> Image.Image:
    """Lay out explicit rows of labeled items (variable items per row)."""
    prepared: list[tuple[list[dict[str, Any]], int, int, int]] = []
    for row in rows:
        if not row:
            continue
        cells = []
        for it in row:
            im: Image.Image = it["img"]
            lbl = it.get("label") or ""
            color = it.get("color") or LABEL_COLOR
            if lbl:
                lines = wrap_label(lbl, max(im.width, 44), max_lines=2) if text_width(lbl) > max(im.width, 44) else [lbl]
                lw = max(text_width(ln) for ln in lines)
                lh = (len(lines) - 1) * LINE_HEIGHT + GLYPH_H
            else:
                lines, lw, lh = [], 0, 0
            cw = max(im.width, lw)
            cells.append({"img": im, "lines": lines, "lw": lw, "lh": lh, "color": color, "cw": cw})
        rw = sum(c["cw"] for c in cells) + gap * (len(cells) - 1)
        img_h = max(c["img"].height for c in cells)
        lbl_h = max(c["lh"] for c in cells)
        prepared.append((cells, rw, img_h, lbl_h))

    lbl_gap = 3
    total_w = 2 * pad + max(rw for _, rw, _, _ in prepared)
    total_h = 2 * pad + sum(ih + (lh + lbl_gap if lh else 0) for _, _, ih, lh in prepared) + row_gap * (len(prepared) - 1)
    canvas = make_backdrop(total_w, total_h, bg)

    y = pad
    for cells, _rw, img_h, lbl_h in prepared:
        x = pad
        for c in cells:
            im = c["img"]
            ix = x + (c["cw"] - im.width) // 2
            iy = y + (img_h - im.height) if align_bottom else y + (img_h - im.height) // 2
            canvas.alpha_composite(im, (ix, iy))
            if c["lines"]:
                _draw_label_lines(canvas, c["lines"], x + c["cw"] // 2, y + img_h + lbl_gap, c["color"])
            x += c["cw"] + gap
        y += img_h + (lbl_h + lbl_gap if lbl_h else 0) + row_gap
    return canvas


def pack_into_rows(items: list[dict[str, Any]], max_width: int, gap: int = 8) -> list[list[dict[str, Any]]]:
    rows: list[list[dict[str, Any]]] = []
    cur: list[dict[str, Any]] = []
    cur_w = 0
    for it in items:
        im = it["img"]
        lbl = it.get("label") or ""
        lw = max((text_width(ln) for ln in (wrap_label(lbl, max(im.width, 44), max_lines=2) if lbl else [""])), default=0)
        cw = max(im.width, lw)
        add = cw if not cur else gap + cw
        if cur and cur_w + add > max_width:
            rows.append(cur)
            cur = [it]
            cur_w = cw
        else:
            cur.append(it)
            cur_w += add
    if cur:
        rows.append(cur)
    return rows


# ============================================================================================ autotile / map

def _pick(x: int, y: int, n: int) -> int:
    return zlib.crc32(f"{x},{y}".encode()) % n


def _blob_cells(doc: dict, same) -> list[list[int]]:
    b = doc["bits"]
    n = bool(same(0, -1))
    e = bool(same(1, 0))
    s = bool(same(0, 1))
    w = bool(same(-1, 0))
    mask = (b.get("n", 0) if n else 0) | (b.get("e", 0) if e else 0) | (b.get("s", 0) if s else 0) | (b.get("w", 0) if w else 0)
    full_mask = b.get("n", 0) | b.get("e", 0) | b.get("s", 0) | b.get("w", 0)
    if "ne" in b:
        if n and e and same(1, -1):
            mask |= b["ne"]
        if s and e and same(1, 1):
            mask |= b["se"]
        if s and w and same(-1, 1):
            mask |= b["sw"]
        if n and w and same(-1, -1):
            mask |= b["nw"]
        full_mask |= b["ne"] | b["se"] | b["sw"] | b["nw"]
    m2t = doc["mask_to_tile"]
    cell = m2t.get(str(mask))
    if cell is None:
        # Fallback to cardinal-only mask if diagonal combo omitted
        cmask = (b.get("n", 0) if n else 0) | (b.get("e", 0) if e else 0) | (b.get("s", 0) if s else 0) | (b.get("w", 0) if w else 0)
        cell = m2t.get(str(cmask), next(iter(m2t.values())))
    cells = [cell]
    if mask == full_mask:
        for v in doc.get("variants", []):
            if "atlas" in v:
                cells.append(v["atlas"])
    return cells


def paint_autotile_patch(sheet_dir: Path, name: str, grid_rows: list[str], *, transparent: bool = True) -> Image.Image:
    doc = json.loads((sheet_dir / f"{name}_autotile.json").read_text(encoding="utf-8"))
    sheet = load_rgba(sheet_dir / doc["image"])
    ts = doc["tile_size"]
    tw, th = (ts[0], ts[1]) if isinstance(ts, list) else (int(ts), int(ts))
    rows, cols = len(grid_rows), len(grid_rows[0])
    out = Image.new("RGBA", (cols * tw, rows * th), (0, 0, 0, 0) if transparent else DARK_BG)
    for y in range(rows):
        for x in range(cols):
            if grid_rows[y][x] != "x":
                continue
            same = lambda dx, dy, x=x, y=y: 0 <= y + dy < rows and 0 <= x + dx < cols and grid_rows[y + dy][x + dx] == "x"
            cells = _blob_cells(doc, same)
            cx, cy = cells[_pick(x, y, len(cells))]
            tile = sheet.crop((cx * tw, cy * th, (cx + 1) * tw, (cy + 1) * th))
            out.alpha_composite(tile, (x * tw, y * th))
    return out


# ============================================================================================ BMFont specimen

def parse_fnt(fnt_path: Path) -> dict:
    text = fnt_path.read_text(encoding="utf-8")
    page_file = None
    line_height = 11
    chars: dict[int, dict[str, int]] = {}
    kernings: dict[tuple[int, int], int] = {}
    for line in text.splitlines():
        if line.startswith("common "):
            kv = dict(re.findall(r"(\w+)=(-?\d+)", line))
            line_height = int(kv.get("lineHeight", line_height))
        elif line.startswith("page "):
            m = re.search(r'file="([^"]+)"', line)
            if m:
                page_file = fnt_path.parent / m.group(1)
        elif line.startswith("char "):
            kv = {k: int(v) for k, v in re.findall(r"(\w+)=(-?\d+)", line)}
            chars[kv["id"]] = kv
        elif line.startswith("kerning "):
            kv = {k: int(v) for k, v in re.findall(r"(\w+)=(-?\d+)", line)}
            kernings[(kv["first"], kv["second"])] = kv["amount"]
    atlas = load_rgba(page_file) if page_file else None
    return {"line_height": line_height, "chars": chars, "kernings": kernings, "atlas": atlas}


def measure_bmfont_line(font: dict, text: str) -> int:
    chars, kerns = font["chars"], font["kernings"]
    x = 0
    prev = None
    for ch in text:
        cid = ord(ch)
        if cid not in chars:
            cid = ord("?") if ord("?") in chars else ord(" ")
        if cid not in chars:
            continue
        if prev is not None:
            x += kerns.get((prev, cid), 0)
        x += chars[cid]["xadvance"]
        prev = cid
    return x


def draw_bmfont_line(canvas: Image.Image, font: dict, x: int, y: int, text: str) -> None:
    atlas = font["atlas"]
    chars, kerns = font["chars"], font["kernings"]
    cx = x
    prev = None
    for ch in text:
        cid = ord(ch)
        if cid not in chars:
            cid = ord("?") if ord("?") in chars else ord(" ")
        if cid not in chars:
            continue
        if prev is not None:
            cx += kerns.get((prev, cid), 0)
        g = chars[cid]
        if g["width"] > 0 and g["height"] > 0:
            glyph = atlas.crop((g["x"], g["y"], g["x"] + g["width"], g["y"] + g["height"]))
            canvas.alpha_composite(glyph, (cx + g["xoffset"], y + g["yoffset"]))
        cx += g["xadvance"]
        prev = cid


# ============================================================================================ CPU builders

def build_cpu(entry: dict, sb: Sandbox) -> Path | Image.Image:
    rel = entry["path"]
    comp = entry["compose"]
    ctype = comp["type"]

    # --- 1. quickstart-assets.png
    if rel == "images/start/quickstart-assets.png":
        sb.run_recipe(entry["recipe"])
        assets_dir = sb.work / "my-game" / "assets"
        preferred = [
            "hero", "slime",
            "ground", "wall", "window", "pillar", "ledge_left", "ledge", "ledge_right", "stairs",
            "door", "torch", "crate", "chest", "coin", "potion",
            "ui_dialog_box", "ui_panel", "ui_button", "ui_slot_frame", "ui_health_bar",
            "ui_checkbox", "ui_slider", "ui_tab", "ui_tooltip", "ui_cursor",
        ]
        found = {p.name: p / "master.png" for p in sorted(assets_dir.iterdir()) if (p / "master.png").is_file()}
        order = [k for k in preferred if k in found] + [k for k in sorted(found) if k not in preferred]
        chars = [{"img": load_rgba(found[k]), "label": k} for k in order if k in ("hero", "slime")]
        world = [{"img": load_rgba(found[k]), "label": k} for k in order if k not in ("hero", "slime") and not k.startswith("ui_")]
        uis = [{"img": load_rgba(found[k]), "label": k} for k in order if k.startswith("ui_")]
        rows = [chars + world[:6]] + pack_into_rows(world[6:], 464, gap=8) + pack_into_rows(uis, 464, gap=8)
        return compose_rows(rows, gap=8, row_gap=8, pad=8, bg="dark")

    # --- 2. first-character-draft.png
    if rel == "images/start/first-character-draft.png":
        sb.run_recipe(entry["recipe"])
        return load_rgba(sb.work / comp["from"])

    # --- 3. sprites-archetypes.png
    if rel == "images/make/sprites-archetypes.png":
        arch_rep = sb.mode8_json("list", "archetypes")
        archetypes = arch_rep["archetypes"]
        (sb.work / "drafts").mkdir(parents=True, exist_ok=True)
        for a in archetypes:
            sb.mode8_json("draft", a, "--out", f"drafts/{a}.png")
        bosses = [a for a in archetypes if a.startswith("boss_")]
        others = [a for a in archetypes if not a.startswith("boss_")]
        rows = pack_into_rows([{"img": load_rgba(sb.work / "drafts" / f"{a}.png"), "label": a} for a in others], 368, gap=8)
        if bosses:
            rows.append([{"img": load_rgba(sb.work / "drafts" / f"{a}.png"), "label": a} for a in bosses])
        return compose_rows(rows, gap=8, row_gap=10, pad=8, bg="checker")

    # --- 4. sprites-draft-source.png & 5. sprites-pixelize.png
    if rel in ("images/make/sprites-draft-source.png", "images/make/sprites-pixelize.png"):
        sb.run_recipe(entry["recipe"])
        items = []
        for it in comp["items"]:
            im = load_rgba(sb.work / it["file"])
            im = scale_item(
                im,
                zoom=int(it.get("zoom", 1)),
                scale_to_height=it.get("scale_to_height"),
                smooth=bool(it.get("smooth", False)),
            )
            items.append({"img": im, "label": it["label"]})
        return compose_grid(items, cols=2, gap=comp.get("gap", 16), pad=8, bg=comp.get("bg", "dark"))

    # --- 6. animation-hero-walk.gif & 23. effects-explosion.gif & 27. exporting-walk.gif
    if ctype == "gif":
        sb.run_recipe(entry["recipe"])
        return sb.work / comp["from"]

    # --- 7. animation-hero-strip.png
    if rel == "images/make/animation-hero-strip.png":
        sb.run_recipe(entry["recipe"])
        fdir = sb.work / "my-game" / "frames" / "hero"
        anim = json.loads((fdir / "hero.anim.json").read_text(encoding="utf-8"))
        items = [{"img": load_rgba(fdir / fname), "label": name} for name, fname in anim["frames"].items()]
        return compose_grid(items, cols=comp.get("cols", 5), gap=comp.get("gap", 6), pad=8, bg=comp.get("bg", "checker"))

    # --- 8. animation-parts-overlay.png
    if rel == "images/make/animation-parts-overlay.png":
        sb.run_recipe(entry["recipe"])
        master = load_rgba(sb.work / "my-game" / "assets" / "hero" / "master.png")
        overlay = load_rgba(sb.work / "my-game" / "shots" / "hero-parts.png")
        if overlay.size != master.size:
            overlay = overlay.resize(master.size, Image.Resampling.NEAREST)
        items = [{"img": master, "label": "master"}, {"img": overlay, "label": "part map"}]
        return compose_grid(items, cols=2, gap=comp.get("gap", 8), pad=8, bg=comp.get("bg", "checker"))

    # --- 9. terrain-sample.png
    if rel == "images/make/terrain-sample.png":
        sb.run_recipe(entry["recipe"])
        # 15x9 grid of 16x16 tiles = 240x144
        grid = [
            ".......dd......",
            ".......dd......",
            "..www..dd......",
            ".wwwww.dd......",
            ".wwwww.dddd....",
            "..wwww...dddd..",
            "...........dd..",
            "...........dd..",
            "...........dd..",
        ]
        tw, th = 16, 16
        rows, cols = len(grid), len(grid[0])
        out = Image.new("RGBA", (cols * tw, rows * th), (0, 0, 0, 255))

        def load_set(name: str):
            sdir = sb.work / "sets" / name
            doc = json.loads((sdir / f"{name}_autotile.json").read_text(encoding="utf-8"))
            return load_rgba(sdir / doc["image"]), doc

        grass_img, grass_doc = load_set("grass")
        dirt_img, dirt_doc = load_set("dirt")
        water_img, water_doc = load_set("water")

        # Base grass everywhere (all interior mask)
        grass_cells = _blob_cells(grass_doc, lambda dx, dy: True)
        for y in range(rows):
            for x in range(cols):
                cx, cy = grass_cells[_pick(x, y, len(grass_cells))]
                out.paste(grass_img.crop((cx * tw, cy * th, (cx + 1) * tw, (cy + 1) * th)), (x * tw, y * th))

        def at(x: int, y: int) -> str:
            return grid[min(max(y, 0), rows - 1)][min(max(x, 0), cols - 1)]

        for ch, (simg, sdoc) in (("d", (dirt_img, dirt_doc)), ("w", (water_img, water_doc))):
            for y in range(rows):
                for x in range(cols):
                    if grid[y][x] != ch:
                        continue
                    cells = _blob_cells(sdoc, lambda dx, dy, x=x, y=y, ch=ch: at(x + dx, y + dy) == ch)
                    cx, cy = cells[_pick(x, y, len(cells))]
                    tile = simg.crop((cx * tw, cy * th, (cx + 1) * tw, (cy + 1) * th))
                    out.alpha_composite(tile, (x * tw, y * th))

        # Place 3 trees, a signpost, and a chest (back to front by bottom y)
        props = [
            ("tree", 204, 40),
            ("tree", 26, 118),
            ("signpost", 148, 60),
            ("chest", 198, 108),
            ("tree", 84, 132),
        ]
        for kind, px, bottom in sorted(props, key=lambda p: p[2]):
            pim = load_rgba(sb.work / "props" / f"{kind}.png")
            out.alpha_composite(pim, (px - pim.width // 2, bottom - pim.height))
        return out

    # --- 10. terrain-variants.png
    if rel == "images/make/terrain-variants.png":
        rep = sb.mode8_json("tile", "grass", "--palette", "snes_16bit_overworld", "--variants", "3", "--out", "tiles/grass.png")
        weights = rep.get("weights") or [0.6, 0.25, 0.15]
        tiles = [load_rgba(sb.work / f) for f in rep["files"]]
        items = []
        for field in comp["fields"]:
            gw, gh = field["grid"]
            tw, th = tiles[0].size
            patch = Image.new("RGBA", (gw * tw, gh * th), (0, 0, 0, 255))
            if len(field["tiles"]) > 1:
                rng = random.Random(field.get("seed", 1))
                idxs = list(range(len(tiles)))
                for y in range(gh):
                    for x in range(gw):
                        pick = rng.choices(idxs, weights=weights[:len(tiles)], k=1)[0]
                        patch.paste(tiles[pick], (x * tw, y * th))
            else:
                for y in range(gh):
                    for x in range(gw):
                        patch.paste(tiles[0], (x * tw, y * th))
            items.append({"img": patch, "label": field["label"]})
        return compose_grid(items, cols=2, gap=comp.get("gap", 16), pad=8, bg=comp.get("bg", "dark"))

    # --- 11. terrain-top-down.png
    if rel == "images/make/terrain-top-down.png":
        kinds = ["grass", "dirt", "water", "cobble", "brick", "scifi_panel"]
        col_imgs = []
        for k in kinds:
            rep = sb.mode8_json("tile", k, "--palette", "snes_16bit_overworld", "--size", "32x32", "--variants", "3", "--out", f"top/{k}.png")
            stills = [sb.work / f for f in rep["files"] if not re.search(r"_\d+\.png$", f)]
            if len(stills) < 3:
                # Animated tiles may append _0, _1, ... per variant; take first frame of each variant
                stills = [sb.work / f for f in rep["files"] if f.endswith("_0.png") or not re.search(r"_\d+\.png$", f)][:3]
            vims = [load_rgba(p) for p in stills[:3]]
            vgap = 2
            stack = Image.new("RGBA", (32, 32 * len(vims) + vgap * (len(vims) - 1)), (0, 0, 0, 0))
            for i, vim in enumerate(vims):
                stack.alpha_composite(vim, (0, i * (32 + vgap)))
            col_imgs.append({"img": stack, "label": k})
        return compose_grid(col_imgs, cols=6, gap=comp.get("gap", 8), pad=8, bg=comp.get("bg", "dark"))

    # --- 12. terrain-side-view.png
    if rel == "images/make/terrain-side-view.png":
        kinds = ["ground_top", "ground_fill", "wall_back", "ledge", "pillar", "stair_step", "window_arch", "door"]
        items = []
        for k in kinds:
            rep = sb.mode8_json("tile", k, "--palette", "nes_master_gothic", "--size", "32x32", "--out", f"side/{k}.png")
            items.append({"img": load_rgba(sb.work / rep["files"][0]), "label": k})
        return compose_grid(items, cols=8, gap=comp.get("gap", 8), pad=8, bg=comp.get("bg", "dark"), align_bottom=True)

    # --- 13. terrain-props.png
    if rel == "images/make/terrain-props.png":
        props_row = ["platform", "stair_up", "stair_down", "gate", "torch", "sconce", "crate", "chest", "signpost", "tree"]
        pickups_row = ["coin", "energy_cell", "potion", "gem", "heart", "flask", "shard"]
        weapons_row = ["sword", "knife", "whip", "whip_power", "iso_tile"]
        imgs: dict[str, Image.Image] = {}
        for k in props_row + pickups_row + weapons_row:
            rep = sb.mode8_json("tile", k, "--palette", "nes_master_gothic", "--out", f"props/{k}.png")
            imgs[k] = load_rgba(sb.work / rep["files"][0])
        sb.mode8_json("init", "my-game", "--template", "platformer")
        rep = sb.mode8_json("tile", "hud_portrait", "--source", "my-game/assets/hero/master.png",
                            "--palette", "nes_master_gothic", "--out", "props/hud_portrait.png")
        imgs["hud_portrait"] = load_rgba(sb.work / rep["files"][0])
        rows = [
            *pack_into_rows([{"img": imgs[k], "label": k} for k in props_row], 356, gap=8),
            [{"img": imgs[k], "label": k} for k in pickups_row],
            [{"img": imgs[k], "label": k} for k in weapons_row + ["hud_portrait"]],
        ]
        return compose_rows(rows, gap=8, row_gap=10, pad=8, bg="checker", align_bottom=True)

    # --- 14. terrain-autotile-grass.png
    if rel == "images/make/terrain-autotile-grass.png":
        sb.run_recipe(entry["recipe"])
        sdir = sb.work / "tiles" / "grass_set"
        sheet_im = load_rgba(sdir / "terrain_autotile.png")
        patch_grid = [
            ".......",
            ".xxxxx.",
            ".xx.xx.",
            ".xxxxx.",
            ".......",
        ]
        patch = paint_autotile_patch(sdir, "terrain", patch_grid, transparent=True)
        items = [
            {"img": sheet_im, "label": "blob16 sheet"},
            {"img": patch, "label": "painted"},
        ]
        return compose_grid(items, cols=2, gap=comp.get("gap", 16), pad=8, bg=comp.get("bg", "checker"), align_bottom=False)

    # --- 15. terrain-autotile-ground.png
    if rel == "images/make/terrain-autotile-ground.png":
        sb.run_recipe(entry["recipe"])
        sdir = sb.work / "level" / "ground_set"
        im = load_rgba(sdir / "ground_autotile.png")
        doc = json.loads((sdir / "ground_autotile.json").read_text(encoding="utf-8"))
        ts = doc["tile_size"]
        tw, th = (ts[0], ts[1]) if isinstance(ts, list) else (int(ts), int(ts))
        if im.width <= 256:
            return im
        # Rewrap non-empty tiles at 8 tiles per row (256 px wide)
        src_cols = im.width // tw
        src_rows = im.height // th
        tiles = []
        for r in range(src_rows):
            for c in range(src_cols):
                t = im.crop((c * tw, r * th, (c + 1) * tw, (r + 1) * th))
                if t.getbbox() is not None:
                    tiles.append(t)
        ncols = 8
        nrows = math.ceil(len(tiles) / ncols)
        out = Image.new("RGBA", (ncols * tw, nrows * th), (0, 0, 0, 0))
        for i, t in enumerate(tiles):
            r, c = divmod(i, ncols)
            out.paste(t, (c * tw, r * th))
        return out

    # --- 16. palettes-knight-16.png
    if rel == "images/make/palettes-knight-16.png":
        sb.mode8_json("init", "my-game", "--template", "platformer")
        pals = [p["name"] for p in sb.mode8_json("list", "palettes")["palettes"]]
        items = []
        for p in pals:
            sb.mode8_json("recolor", "my-game/assets/hero/master.png", "--target-palette", p, "--out-dir", f"swaps/{p}")
            items.append({"img": load_rgba(sb.work / "swaps" / p / "master.png"), "label": p})
        return compose_grid(items, cols=4, gap=8, pad=8, bg="dark", uniform_cols=True)

    # --- 17. palettes-bundled.png
    if rel == "images/make/palettes-bundled.png":
        pals = sb.mode8_json("list", "palettes")["palettes"]
        pad = 8
        swatch = 6
        row_h = 13
        max_per_row = 48
        labels = [f"{p['name']} ({p['count']})" for p in pals]
        name_w = max(text_width(lbl) for lbl in labels) + 8
        strip_w = max_per_row * swatch
        total_w = 2 * pad + name_w + strip_w
        total_rows = sum(max(1, math.ceil(len(p["colors"]) / max_per_row)) for p in pals)
        total_h = 2 * pad + total_rows * row_h
        canvas = make_backdrop(total_w, total_h, "dark")
        draw = ImageDraw.Draw(canvas)
        y = pad
        for p, lbl in zip(pals, labels):
            draw_text(canvas, (pad, y + 2), lbl, color=LABEL_COLOR, scale=1)
            colors = p["colors"]
            for idx, hx in enumerate(colors):
                sub_r, sub_c = divmod(idx, max_per_row)
                rgb = (int(hx[1:3], 16), int(hx[3:5], 16), int(hx[5:7], 16), 255)
                sx = pad + name_w + sub_c * swatch
                sy = y + sub_r * row_h + 3
                draw.rectangle([sx, sy, sx + swatch - 1, sy + swatch - 1], fill=rgb)
            y += max(1, math.ceil(len(colors) / max_per_row)) * row_h
        return canvas

    # --- 18. palettes-swaps.png
    if rel == "images/make/palettes-swaps.png":
        sb.run_recipe(entry["recipe"])
        items = [{"img": load_rgba(sb.work / it["file"]), "label": it["label"]} for it in comp["items"]]
        return compose_grid(items, cols=5, gap=comp.get("gap", 8), pad=8, bg=comp.get("bg", "dark"), align_bottom=True)

    # --- 19. ui-and-fonts-styles.png
    if rel == "images/make/ui-and-fonts-styles.png":
        styles = ["bevel", "flat", "rounded", "scifi"]
        items = []
        for st in styles:
            sb.mode8_json(
                "ui", "--out-dir", f"ui-{st}", "--style", st, "--palette", "nes_master_gothic",
                "--preview", f"ui-{st}/mock.png", "--preview-scale", "1",
            )
            items.append({"img": load_rgba(sb.work / f"ui-{st}" / "mock.png"), "label": st})
        return compose_grid(items, cols=2, gap=8, pad=8, bg="dark")

    # --- 20. ui-and-fonts-sheet.png
    if rel == "images/make/ui-and-fonts-sheet.png":
        sb.run_recipe(entry["recipe"])
        items = [{"img": load_rgba(sb.work / it["file"]), "label": it["label"]} for it in comp["items"]]
        return compose_grid(items, cols=comp.get("cols", 5), gap=comp.get("gap", 6), pad=8, bg=comp.get("bg", "checker"), align_bottom=False)

    # --- 21. ui-and-fonts-font.png
    if rel == "images/make/ui-and-fonts-font.png":
        sb.run_recipe(entry["recipe"])
        f1 = parse_fnt(sb.work / comp["font"])
        f2 = parse_fnt(sb.work / comp["then"]["font"])
        lines1 = comp["lines"]
        lines2 = comp["then"]["lines"]
        pad = 8
        gap_between = 6
        w1 = max(measure_bmfont_line(f1, ln) for ln in lines1)
        w2 = max(measure_bmfont_line(f2, ln) for ln in lines2)
        total_w = max(320, 2 * pad + max(w1, w2))
        total_h = 2 * pad + len(lines1) * f1["line_height"] + gap_between + len(lines2) * f2["line_height"]
        canvas = make_backdrop(total_w, total_h, comp.get("bg", "dark"))
        y = pad
        for ln in lines1:
            draw_bmfont_line(canvas, f1, pad, y, ln)
            y += f1["line_height"]
        y += gap_between
        for ln in lines2:
            draw_bmfont_line(canvas, f2, pad, y, ln)
            y += f2["line_height"]
        return canvas

    # --- 22. effects-standalone.png & 24. effects-sprite.png
    if rel in ("images/make/effects-standalone.png", "images/make/effects-sprite.png"):
        sb.run_recipe(entry["recipe"])
        return load_rgba(sb.work / comp["from"])

    # --- 25. importing-sheet.png
    if rel == "images/make/importing-sheet.png":
        sb.run_recipe(entry["recipe"])
        sheet_im = load_rgba(sb.work / "my-game" / "incoming" / "knight_atlas.png")
        fdir = sb.work / "my-game" / "assets" / "knight2" / "frames"
        m8 = json.loads((sb.work / "my-game" / "assets" / "knight2" / "master.m8.json").read_text(encoding="utf-8"))
        fnames = list((m8.get("frames") or {}).get("order") or sorted(p.stem for p in fdir.glob("*.png")))
        grid_items = [{"img": load_rgba(fdir / f"{fn}.png"), "label": fn} for fn in fnames if (fdir / f"{fn}.png").is_file()]
        right_panel = compose_grid(grid_items, cols=4, gap=4, pad=4, bg="transparent", uniform_cols=True)
        return compose_grid(
            [{"img": sheet_im, "label": "the sheet"}, {"img": right_panel, "label": "the asset's frames, by name"}],
            cols=2, gap=12, pad=8, bg="checker", align_bottom=False,
        )

    # --- 26. exporting-atlas.png
    if rel == "images/ship/exporting-atlas.png":
        sb.run_recipe(entry["recipe"])
        atlas = load_rgba(sb.work / comp["from"])
        canvas = make_backdrop(atlas.width, atlas.height, comp.get("bg", "checker"))
        canvas.alpha_composite(atlas, (0, 0))
        return canvas

    # --- 28. unity-slices.png
    if rel == "images/ship/unity-slices.png":
        sb.run_recipe(entry["recipe"])
        atlas = load_rgba(sb.work / "my-game" / "out" / "hero_atlas.png")
        meta_text = (sb.work / "my-game" / "out" / "hero_atlas.png.meta").read_text(encoding="utf-8")
        canvas = make_backdrop(atlas.width, atlas.height, comp.get("bg", "checker"))
        canvas.alpha_composite(atlas, (0, 0))
        draw = ImageDraw.Draw(canvas)
        block = meta_text.split("    sprites:\n", 1)[1]
        box_col = (251, 212, 82, 255)
        piv_col = (80, 210, 240, 255)
        shadow = (16, 20, 32, 255)
        for chunk in block.split("    - serializedVersion: 2\n")[1:]:
            get = lambda k, c=chunk: re.search(rf"^ +{k}: (\S+)$", c, re.M).group(1)
            piv = re.search(r"^      pivot: \{x: ([-\d.]+), y: ([-\d.]+)\}$", chunk, re.M)
            name = get("name")
            rx, ry, rw, rh = int(get("x")), int(get("y")), int(get("width")), int(get("height"))
            px_f, py_f = float(piv.group(1)), float(piv.group(2))
            top_y = atlas.height - (ry + rh)
            draw.rectangle([rx, top_y, rx + rw - 1, top_y + rh - 1], outline=box_col)
            # Label with 1px dark drop shadow
            draw_text(canvas, (rx + 3, top_y + 3), name, color=shadow[:3], scale=1)
            draw_text(canvas, (rx + 2, top_y + 2), name, color=box_col[:3], scale=1)
            # 3px plus at pivot
            cx = rx + int(round(px_f * rw))
            cy = min(atlas.height - 1, top_y + int(round((1.0 - py_f) * rh)))
            for dx, dy in ((-1, 0), (0, 0), (1, 0), (0, -1), (0, 1)):
                qx, qy = cx + dx, cy + dy
                if 0 <= qx < canvas.width and 0 <= qy < canvas.height:
                    canvas.putpixel((qx, qy), piv_col)
        return canvas

    # --- 29. lighting-maps.png, 30. lighting-relief.png, 31. checks-fix.png
    if ctype == "sheet" and isinstance(comp.get("items"), list):
        sb.run_recipe(entry["recipe"])
        items = [{"img": load_rgba(sb.work / it["file"]), "label": it["label"]} for it in comp["items"]]
        return compose_grid(
            items,
            cols=comp.get("cols", len(items)),
            gap=comp.get("gap", 8),
            pad=8,
            bg=comp.get("bg", "dark"),
        )

    raise RuntimeError(f"unhandled CPU entry: {rel}")


# ============================================================================================ capture builders

class _QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, *args) -> None:
        pass


def _serve_dir(directory: Path) -> tuple[ThreadingHTTPServer, int]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(_QuietHandler, directory=str(directory)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, server.server_address[1]


def _make_radial_light_png(path: Path, size: int = 192) -> None:
    """Smooth radial light falloff texture for Godot PointLight2D."""
    im = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    px = im.load()
    half = (size - 1) / 2.0
    for y in range(size):
        dy = (y - half) / half
        for x in range(size):
            dx = (x - half) / half
            d = math.hypot(dx, dy)
            v = max(0.0, 1.0 - d) ** 1.6
            c = int(round(v * 255))
            px[x, y] = (c, c, c, c)
    im.save(path)


def _godot_capture_with_flags(
    project_dir: Path,
    scene: str,
    shots: dict[str, int],
    out_dir: Path,
    *,
    extra_args: list[str] | None = None,
    scale: int = 1,
) -> dict[str, Path]:
    """Run Godot 4 via xvfb-run + Mesa software GL using mode8.godot_project.CAPTURE_RUNNER."""
    from mode8 import godot_project as gp

    ok, why = gp.render_support()
    if not ok:
        raise RuntimeError(f"Godot capture unavailable: {why}")
    if not extra_args:
        rep = gp.capture(project_dir, scene, shots, out_dir, scale=scale)
        if not rep["ok"]:
            raise RuntimeError(f"Godot capture failed for {scene}: {rep.get('errors') or rep.get('log', [])[-15:]}")
        return {k: Path(v) for k, v in rep["files"].items()}

    # Custom flags (e.g. --debug-collisions): run import + runner directly
    godot = gp.find_godot()
    home = project_dir / ".m8_home"
    home.mkdir(parents=True, exist_ok=True)
    env = {
        **os.environ,
        "HOME": str(home),
        "XDG_DATA_HOME": str(home / "data"),
        "XDG_CONFIG_HOME": str(home / "config"),
        "XDG_CACHE_HOME": str(home / "cache"),
        "LIBGL_ALWAYS_SOFTWARE": "1",
    }
    subprocess.run([godot, "--headless", "--path", str(project_dir), "--import"],
                   env=env, capture_output=True, text=True, timeout=120)
    runner = project_dir / "mode8_capture_runner.gd"
    runner.write_text(gp.CAPTURE_RUNNER, encoding="utf-8")
    out_dir.mkdir(parents=True, exist_ok=True)
    shot_arg = ",".join(f"{name}:{frame}" for name, frame in shots.items())
    cmd = [
        "xvfb-run", "-a", "-s", "-screen 0 1280x720x24",
        godot, "--path", str(project_dir), "--rendering-driver", "opengl3",
        "--fixed-fps", "60", *extra_args, "--script", "res://mode8_capture_runner.gd",
        "--", f"--mode8-scene={scene}", f"--mode8-out={out_dir}", f"--mode8-scale={scale}",
        f"--mode8-shots={shot_arg}",
    ]
    try:
        proc = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=180)
    finally:
        runner.unlink(missing_ok=True)
    files = {name: out_dir / f"{name}.png" for name in shots}
    if proc.returncode != 0 or not all(p.is_file() for p in files.values()):
        raise RuntimeError(f"Godot capture failed (exit {proc.returncode}):\n{proc.stdout[-800:]}\n{proc.stderr[-800:]}")
    return files


def _set_godot_viewport(project_dir: Path, w: int, h: int) -> None:
    pfile = project_dir / "project.godot"
    text = pfile.read_text(encoding="utf-8")
    text = re.sub(r"window/size/viewport_width=\d+", f"window/size/viewport_width={w}", text)
    text = re.sub(r"window/size/viewport_height=\d+", f"window/size/viewport_height={h}", text)
    text = re.sub(r"window/size/window_width_override=\d+", f"window/size/window_width_override={w}", text)
    text = re.sub(r"window/size/window_height_override=\d+", f"window/size/window_height_override={h}", text)
    pfile.write_text(text, encoding="utf-8")


def build_capture(entry: dict, sb: Sandbox) -> Image.Image:
    rel = entry["path"]

    # --- 1. platformer-godot.png (480x270 full starter frame showing hero, ground, stairs, torch, slime, HUD)
    if rel == "images/start/platformer-godot.png":
        sb.run_recipe(entry["recipe"])
        proj = sb.work / "my-game" / "godot"
        files = _godot_capture_with_flags(proj, "res://main.tscn", {"frame": 90}, sb.work / "cap")
        return load_rgba(files["frame"])

    # --- 2. starters-all.png (960x540, 2x2 grid of 480x270)
    if rel == "images/start/starters-all.png":
        sb.run_recipe(entry["recipe"])
        shots = []
        for t in ("platformer", "topdown", "isometric", "scifi"):
            files = _godot_capture_with_flags(sb.work / t / "godot", "res://main.tscn", {"f": 90}, sb.work / f"cap_{t}")
            im = load_rgba(files["f"])
            if im.size != (480, 270):
                im = im.resize((480, 270), Image.Resampling.NEAREST)
            shots.append(im)
        out = Image.new("RGBA", (960, 540), DARK_BG)
        positions = [(0, 0), (480, 0), (0, 270), (480, 270)]
        for im, pos in zip(shots, positions):
            out.paste(im, pos)
        return out

    # --- 3. godot-scene.png (256x144, hero.tscn on starter ground, Visible Collision Shapes, attack frame)
    if rel == "images/ship/godot-scene.png":
        sb.run_recipe(entry["recipe"])
        proj = sb.work / "my-game" / "godot"
        shutil.copyfile(sb.work / "my-game" / "assets" / "wall" / "master.png", proj / "art" / "tiles" / "wall.png")
        shutil.copyfile(sb.work / "my-game" / "assets" / "ground" / "master.png", proj / "art" / "tiles" / "ground_top.png")
        _set_godot_viewport(proj, 256, 144)
        (proj / "test_room.gd").write_text(
            'extends Node2D\n'
            'var hero: Node2D\n'
            'func _ready() -> void:\n'
            '\tget_tree().debug_collisions_hint = true\n'
            '\tvar wall_tex: Texture2D = load("res://art/tiles/wall.png")\n'
            '\tvar ground_tex: Texture2D = load("res://art/tiles/ground_top.png")\n'
            '\tfor gy in range(0, 112, 32):\n'
            '\t\tfor gx in range(0, 256, 32):\n'
            '\t\t\tvar s := Sprite2D.new()\n'
            '\t\t\ts.texture = wall_tex\n'
            '\t\t\ts.centered = false\n'
            '\t\t\ts.position = Vector2(gx, gy)\n'
            '\t\t\tadd_child(s)\n'
            '\tfor gx in range(0, 256, 32):\n'
            '\t\tvar s := Sprite2D.new()\n'
            '\t\ts.texture = ground_tex\n'
            '\t\ts.centered = false\n'
            '\t\ts.position = Vector2(gx, 112)\n'
            '\t\tadd_child(s)\n'
            '\tvar packed: PackedScene = load("res://art/hero/hero.tscn")\n'
            '\thero = packed.instantiate()\n'
            '\thero.position = Vector2(116, 112)\n'
            '\tadd_child(hero)\n'
            '\tif hero.has_method("play_animation"):\n'
            '\t\thero.play_animation(&"attack")\n'
            '\tvar ap: AnimationPlayer = hero.get_node_or_null("AnimationPlayer")\n'
            '\tif ap != null and ap.has_animation(&"attack"):\n'
            '\t\tap.play(&"attack")\n'
            '\t\tap.seek(0.28, true)\n'
            '\t\tap.pause()\n'
            '\tvar sp: AnimatedSprite2D = hero.get_node_or_null("AnimatedSprite2D")\n'
            '\tif sp != null:\n'
            '\t\tsp.animation = &"attack"\n'
            '\t\tsp.frame = 1\n'
            '\t\tsp.pause()\n'
            '\tvar hb: CollisionShape2D = hero.get_node_or_null("Hitbox/CollisionShape2D")\n'
            '\tif hb != null:\n'
            '\t\thb.disabled = false\n',
            encoding="utf-8",
        )
        (proj / "test_room.tscn").write_text(
            '[gd_scene load_steps=2 format=3]\n\n'
            '[ext_resource type="Script" path="test_room.gd" id="1"]\n\n'
            '[node name="TestRoom" type="Node2D"]\n'
            'script = ExtResource("1")\n',
            encoding="utf-8",
        )
        files = _godot_capture_with_flags(
            proj, "res://test_room.tscn", {"attack": 8}, sb.work / "cap",
            extra_args=["--debug-collisions"],
        )
        return load_rgba(files["attack"])

    # --- 4. lighting-godot.png (256x144, dark room with torch PointLight2D + hero normal/emission)
    if rel == "images/ship/lighting-godot.png":
        sb.run_recipe(entry["recipe"])
        proj = sb.work / "my-game" / "godot"
        shutil.copyfile(sb.work / "my-game" / "assets" / "wall" / "master.png", proj / "art" / "tiles" / "wall.png")
        shutil.copyfile(sb.work / "my-game" / "assets" / "ground" / "master.png", proj / "art" / "tiles" / "ground_top.png")
        _set_godot_viewport(proj, 256, 144)
        _make_radial_light_png(proj / "point_light.png", 192)
        (proj / "lit_room.gd").write_text(
            'extends Node2D\n'
            'func _ready() -> void:\n'
            '\tvar wall_tex: Texture2D = load("res://art/tiles/wall.png")\n'
            '\tvar ground_tex: Texture2D = load("res://art/tiles/ground_top.png")\n'
            '\tfor gy in range(0, 112, 32):\n'
            '\t\tfor gx in range(0, 256, 32):\n'
            '\t\t\tvar s := Sprite2D.new()\n'
            '\t\t\ts.texture = wall_tex\n'
            '\t\t\ts.centered = false\n'
            '\t\t\ts.position = Vector2(gx, gy)\n'
            '\t\t\tadd_child(s)\n'
            '\tfor gx in range(0, 256, 32):\n'
            '\t\tvar s := Sprite2D.new()\n'
            '\t\ts.texture = ground_tex\n'
            '\t\ts.centered = false\n'
            '\t\ts.position = Vector2(gx, 112)\n'
            '\t\tadd_child(s)\n'
            '\tvar mod := CanvasModulate.new()\n'
            '\tmod.color = Color(0.16, 0.17, 0.26, 1.0)\n'
            '\tadd_child(mod)\n'
            '\tvar torch_scene: PackedScene = load("res://art/torch/torch.tscn")\n'
            '\tvar torch: Node2D = torch_scene.instantiate()\n'
            '\ttorch.position = Vector2(168, 86)\n'
            '\tadd_child(torch)\n'
            '\tvar light := PointLight2D.new()\n'
            '\tlight.texture = load("res://point_light.png")\n'
            '\tlight.color = Color(1.0, 0.78, 0.44, 1.0)\n'
            '\tlight.energy = 2.6\n'
            '\tlight.texture_scale = 1.1\n'
            '\tlight.height = 24.0\n'
            '\tlight.position = Vector2(168, 70)\n'
            '\tadd_child(light)\n'
            '\tvar hero_scene: PackedScene = load("res://art/hero/hero.tscn")\n'
            '\tvar hero: Node2D = hero_scene.instantiate()\n'
            '\thero.position = Vector2(108, 112)\n'
            '\tadd_child(hero)\n',
            encoding="utf-8",
        )
        (proj / "lit_room.tscn").write_text(
            '[gd_scene load_steps=2 format=3]\n\n'
            '[ext_resource type="Script" path="lit_room.gd" id="1"]\n\n'
            '[node name="LitRoom" type="Node2D"]\n'
            'script = ExtResource("1")\n',
            encoding="utf-8",
        )
        files = _godot_capture_with_flags(proj, "res://lit_room.tscn", {"lit": 60}, sb.work / "cap")
        return load_rgba(files["lit"])

    # --- 5. pixijs-walk.png (384x96)
    if rel == "images/ship/pixijs-walk.png":
        from browser_harness import BrowserSession

        sb.run_recipe(entry["recipe"])
        web = sb.work / "my-game" / "web"
        pixi_js = NODE_MODULES / "pixi.js" / "dist" / "pixi.min.js"
        if not pixi_js.is_file():
            raise RuntimeError(f"vendored PixiJS bundle not found: {pixi_js}")
        shutil.copyfile(pixi_js, web / "pixi.min.js")
        (web / "index.html").write_text('<!doctype html><html><body><script src="pixi.min.js"></script></body></html>', encoding="utf-8")
        server, port = _serve_dir(web)
        try:
            with BrowserSession(viewport=(420, 140)) as browser:
                browser.goto(f"http://127.0.0.1:{port}/index.html")
                browser.wait_for("typeof PIXI === 'object'", timeout=20)
                script = """
                (async () => {
                  PIXI.TextureSource.defaultOptions.scaleMode = 'nearest';
                  const app = new PIXI.Application();
                  await app.init({width: 384, height: 96, background: '#1a1c2c', antialias: false, resolution: 1,
                                  preference: 'webgl', preserveDrawingBuffer: true});
                  const g = new PIXI.Graphics();
                  g.rect(0, 84, 384, 1).fill(0x545c7a);
                  app.stage.addChild(g);
                  const sheet = await PIXI.Assets.load('assets/hero_pixi.json');
                  const walk = sheet.data.animations.walk;
                  const picks = walk.length >= 6 ? [walk[0], walk[1], walk[3], walk[4]] : walk.slice(0, 4);
                  picks.forEach((frame, i) => {
                    const s = new PIXI.Sprite(sheet.textures[frame]);
                    s.position.set(48 + i * 96, 84);
                    app.stage.addChild(s);
                  });
                  app.render();
                  return app.canvas.toDataURL('image/png');
                })()
                """
                data_url = browser.evaluate(script, timeout=30)
                return Image.open(io.BytesIO(base64.b64decode(data_url.split(",", 1)[1]))).convert("RGBA")
        finally:
            server.shutdown()
            server.server_close()

    # --- 6. phaser-walk.png (384x96)
    if rel == "images/ship/phaser-walk.png":
        from browser_harness import BrowserSession

        sb.run_recipe(entry["recipe"])
        web = sb.work / "my-game" / "web"
        phaser_js = NODE_MODULES / "phaser" / "dist" / "phaser.min.js"
        if not phaser_js.is_file():
            raise RuntimeError(f"vendored Phaser bundle not found: {phaser_js}")
        shutil.copyfile(phaser_js, web / "phaser.min.js")
        (web / "index.html").write_text('<!doctype html><html><body><script src="phaser.min.js"></script></body></html>', encoding="utf-8")
        server, port = _serve_dir(web)
        try:
            with BrowserSession(viewport=(420, 140)) as browser:
                browser.goto(f"http://127.0.0.1:{port}/index.html")
                browser.wait_for("typeof Phaser === 'object'", timeout=20)
                script = """
                new Promise((resolve) => {
                  new Phaser.Game({
                    type: Phaser.WEBGL, width: 384, height: 96, backgroundColor: '#1a1c2c',
                    pixelArt: true, render: {preserveDrawingBuffer: true},
                    banner: false, audio: {noAudio: true},
                    scene: {
                      preload() {
                        this.load.atlas('hero', 'assets/hero_atlas.png', 'assets/hero_phaser_atlas.json');
                        this.load.animation('hero_anims', 'assets/hero_phaser_anims.json');
                      },
                      create() {
                        const g = this.add.graphics();
                        g.fillStyle(0x545c7a, 1);
                        g.fillRect(0, 84, 384, 1);
                        const anim = this.anims.get('hero_walk');
                        const fnames = anim.frames.map((f) => f.textureFrame);
                        const picks = fnames.length >= 6 ? [fnames[0], fnames[1], fnames[3], fnames[4]] : fnames.slice(0, 4);
                        picks.forEach((frame, i) => {
                          this.add.sprite(48 + i * 96, 84, 'hero', frame);
                        });
                        this.game.events.once('postrender', () => resolve(this.game.canvas.toDataURL('image/png')));
                      }
                    }
                  });
                })
                """
                data_url = browser.evaluate(script, timeout=30)
                return Image.open(io.BytesIO(base64.b64decode(data_url.split(",", 1)[1]))).convert("RGBA")
        finally:
            server.shutdown()
            server.server_close()

    # --- 7. love2d-walk.png (384x96)
    if rel == "images/ship/love2d-walk.png":
        sb.run_recipe(entry["recipe"])
        game = sb.work / "my-game" / "game"
        love_bin = shutil.which("love")
        if love_bin and shutil.which("xvfb-run"):
            (game / "conf.lua").write_text(
                "function love.conf(t)\n  t.window.width = 384\n  t.window.height = 96\n  t.modules.audio = false\nend\n",
                encoding="utf-8",
            )
            (game / "main.lua").write_text(
                'local sheet = love.filesystem.load("assets/hero.lua")()\n'
                'local image, quads, picks\n'
                'local captured = false\n'
                'function love.load()\n'
                '  love.graphics.setDefaultFilter("nearest", "nearest")\n'
                '  image = love.graphics.newImage("assets/" .. sheet.image)\n'
                '  quads = {}\n'
                '  for name, f in pairs(sheet.frames) do\n'
                '    quads[name] = love.graphics.newQuad(f.x, f.y, f.w, f.h, sheet.width, sheet.height)\n'
                '  end\n'
                '  local w = sheet.animations.walk.frames\n'
                '  picks = (#w >= 6) and {w[1], w[2], w[4], w[5]} or {w[1], w[2], w[3], w[4]}\n'
                'end\n'
                'function love.draw()\n'
                '  love.graphics.clear(0x1a/255, 0x1c/255, 0x2c/255, 1)\n'
                '  love.graphics.setColor(0x54/255, 0x5c/255, 0x7a/255, 1)\n'
                '  love.graphics.rectangle("fill", 0, 84, 384, 1)\n'
                '  love.graphics.setColor(1, 1, 1, 1)\n'
                '  for i, fn in ipairs(picks) do\n'
                '    love.graphics.draw(image, quads[fn], 48 + (i - 1) * 96, 84, 0, 1, 1, sheet.pivot.x, sheet.pivot.y)\n'
                '  end\n'
                '  if not captured then\n'
                '    captured = true\n'
                '    love.graphics.captureScreenshot(function(imgdata)\n'
                '      imgdata:encode("png", "shot.png")\n'
                '      love.event.quit()\n'
                '    end)\n'
                '  end\n'
                'end\n',
                encoding="utf-8",
            )
            env = {**sb.env, "LIBGL_ALWAYS_SOFTWARE": "1"}
            subprocess.run(["xvfb-run", "-a", love_bin, str(game)], env=env, timeout=60, check=True)
            shot = next(Path(sb.home).rglob("shot.png"))
            return load_rgba(shot)

        # Fallback: execute the real exported hero.lua in /usr/bin/lua with a love.graphics draw recorder
        lua_bin = shutil.which("lua")
        if not lua_bin:
            raise RuntimeError("neither `love` nor `lua` found on PATH for love2d-walk.png")
        harness = (
            'local sheet = dofile("assets/hero.lua")\n'
            'local w = sheet.animations.walk.frames\n'
            'local picks = (#w >= 6) and {w[1], w[2], w[4], w[5]} or {w[1], w[2], w[3], w[4]}\n'
            'io.write(sheet.image, "\\n")\n'
            'io.write(sheet.pivot.x, " ", sheet.pivot.y, "\\n")\n'
            'for i, fn in ipairs(picks) do\n'
            '  local f = sheet.frames[fn]\n'
            '  io.write(string.format("%d %d %d %d %d %d\\n", f.x, f.y, f.w, f.h, 48 + (i - 1) * 96, 84))\n'
            'end\n'
        )
        proc = subprocess.run([lua_bin, "-e", harness], cwd=game, capture_output=True, text=True, check=True)
        lines = proc.stdout.strip().splitlines()
        atlas = load_rgba(game / "assets" / lines[0])
        px, py = (int(v) for v in lines[1].split())
        out = Image.new("RGBA", (384, 96), (0x1A, 0x1C, 0x2C, 255))
        draw = ImageDraw.Draw(out)
        draw.rectangle([0, 84, 383, 84], fill=(0x54, 0x5C, 0x7A, 255))
        for ln in lines[2:]:
            fx, fy, fw, fh, dx, dy = (int(v) for v in ln.split())
            quad = atlas.crop((fx, fy, fx + fw, fy + fh))
            out.alpha_composite(quad, (dx - px, dy - py))
        return out

    raise RuntimeError(f"unhandled capture entry: {rel}")


# ============================================================================================ screenshot builders

def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _start_studio(sb: Sandbox, project_dir: Path) -> tuple[subprocess.Popen, str]:
    port = _free_port()
    proc = subprocess.Popen(
        [str(sb.bin / "mode8"), "--json", "studio", str(project_dir), "--no-browser", "--port", str(port)],
        cwd=sb.work,
        env=sb.env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    line = proc.stdout.readline()
    if not line:
        err = proc.stderr.read()
        proc.terminate()
        raise RuntimeError(f"mode8 studio printed nothing: {err}")
    hello = json.loads(line)
    if not hello.get("ok"):
        proc.terminate()
        raise RuntimeError(f"mode8 studio failed to start: {hello}")
    for _ in range(60):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.25).close()
            break
        except OSError:
            time.sleep(0.2)
    return proc, hello["url"]


def _open_studio(browser, url: str, asset: str = "hero", theme: str = "dark") -> None:
    sep = "&" if "?" in url else "?"
    browser.goto(f"{url}{sep}selftest=1&asset={asset}")
    browser.wait_for("!!window.__mode8", timeout=20)
    browser.evaluate("window.__mode8.ready", timeout=30)
    browser.evaluate(f"window.__mode8shell.setDisplay({{theme: {json.dumps(theme)}, scale: 1}})")
    browser.evaluate("window.__mode8.settle ? window.__mode8.settle() : null", timeout=20)
    time.sleep(0.3)


def _data_url(path: Path) -> str:
    return "data:image/png;base64," + base64.b64encode(path.read_bytes()).decode("ascii")


def build_screenshot(entry: dict, sb: Sandbox, site_media: Path) -> Image.Image:
    from browser_harness import BrowserSession

    rel = entry["path"]
    comp = entry["compose"]
    vw, vh = entry.get("viewport") or comp.get("viewport") or entry["size"]
    theme = entry.get("theme") or comp.get("theme") or "dark"

    # --- other-formats-css-demo.png
    if rel == "images/ship/other-formats-css-demo.png":
        sb.run_recipe(entry["recipe"])
        sdir = sb.work / "my-game" / "site" / "sprites"
        server, port = _serve_dir(sdir)
        try:
            with BrowserSession(viewport=(vw, vh)) as browser:
                browser.goto(f"http://127.0.0.1:{port}/hero_demo.html")
                time.sleep(1.0)
                png = browser.screenshot()
                return Image.open(io.BytesIO(png)).convert("RGBA")
        finally:
            server.shutdown()
            server.server_close()

    # --- Studio screenshots
    sb.mode8_json("init", "my-game", "--template", "platformer")
    proc, url = _start_studio(sb, sb.work / "my-game")
    try:
        with BrowserSession(viewport=(vw, vh)) as browser:
            _open_studio(browser, url, asset="hero", theme=theme)

            if rel == "images/start/quickstart-studio.png":
                browser.key("b")
                browser.key("0")
                time.sleep(0.2)
                # Paint 3 bright pixels onto the cloak via real trusted clicks on the stage canvas
                # Pick a vibrant crimson swatch in the palette first, then click 3 adjacent sprite pixels
                browser.evaluate("""(() => {
                    const sw = [...document.querySelectorAll('#palette-grid .swatch, .palette .swatch, [data-color]')];
                    const red = sw.find((el) => (el.dataset.color || el.title || '').toLowerCase().includes('c22823'))
                             || sw.find((el) => (el.dataset.color || el.title || '').toLowerCase().includes('e26847'))
                             || sw[12];
                    if (red) red.click();
                })()""")
                # Compute exact client coordinates of 3 cloak pixels using Studio's pixelToClient
                pts = browser.evaluate("""(() => {
                    const p = window.__mode8.pixelToClient;
                    return [p(20, 42), p(21, 42), p(22, 43)];
                })()""")
                if pts:
                    for x, y in pts:
                        browser.click(x, y)
                browser.evaluate("window.__mode8.flushSaves ? window.__mode8.flushSaves() : null", timeout=20)
                browser.evaluate("window.__mode8.settle ? window.__mode8.settle() : null", timeout=20)
                # Expand timeline so 'Out of date' badge shows cleanly
                browser.evaluate("""(() => {
                    const tl = document.querySelector('#timeline');
                    if (tl && tl.dataset.collapsed === 'true') {
                        window.__mode8.timeline && window.__mode8.timeline.setCollapsed ? window.__mode8.timeline.setCollapsed(false) : null;
                    }
                })()""")
                browser.key("0")
                time.sleep(0.4)
                return Image.open(io.BytesIO(browser.screenshot())).convert("RGBA")

            if rel == "images/make/studio-editor.png":
                browser.key("b")
                browser.key("0")
                time.sleep(0.3)
                return Image.open(io.BytesIO(browser.screenshot())).convert("RGBA")

            if rel == "images/make/studio-generate.png":
                browser.click_element('#insp-tabs [data-tab="ai"]')
                browser.click_element("#ai-prompt")
                browser.evaluate("document.querySelector('#ai-prompt').value = ''")
                browser.type_text("armored knight with a crimson cloak and a red plume")
                browser.evaluate('document.querySelector(\'#opt-ai-n [data-n="2"]\').click()')
                # Populate the real candidate tray with real Mode 8 generated knight candidates
                c1 = site_media / "knight.cands" / "cand_1.png"
                c2 = site_media / "knight.cands" / "cand_2.png"
                if not (c1.is_file() and c2.is_file()):
                    raise RuntimeError(f"site knight candidates missing under {site_media}/knight.cands")
                job = {
                    "id": "manual-gen-demo",
                    "job_id": "manual-gen-demo",
                    "status": "completed",
                    "asset": "hero",
                    "mode": "gen",
                    "candidates_total": 2,
                    "candidates": [
                        {"index": 1, "url": _data_url(c1), "pass": True, "pose_match": 0.91, "failed_rules": []},
                        {"index": 2, "url": _data_url(c2), "pass": True, "pose_match": 0.87, "failed_rules": []},
                    ],
                }
                browser.evaluate(f"window.__mode8.tray.render({json.dumps(job)})")
                browser.wait_for(
                    "document.querySelectorAll('#tray .cand').length === 2 &&"
                    " [...document.querySelectorAll('#tray .cand')].every((c) => !c.classList.contains('pending'))",
                    timeout=15,
                )
                browser.evaluate("window.__mode8.tray.cardEl(1).click()")
                browser.evaluate("window.__mode8.settle ? window.__mode8.settle() : null", timeout=20)
                time.sleep(0.4)
                return Image.open(io.BytesIO(browser.screenshot())).convert("RGBA")

            if rel == "images/make/studio-export.png":
                browser.click_element('#insp-tabs [data-tab="export"]')
                browser.evaluate("""(() => {
                    const want = new Set(['atlas', 'godot', 'gif', 'godot_scene']);
                    for (const cb of document.querySelectorAll('#pane-export input[type="checkbox"][data-format]')) {
                        const should = want.has(cb.dataset.format);
                        if (cb.checked !== should) cb.click();
                    }
                })()""")
                browser.click_element("#btn-export")
                browser.wait_for(
                    "!document.querySelector('#export-result').hidden &&"
                    " document.querySelector('#export-files').children.length > 0",
                    timeout=30,
                )
                # Expand the file list disclosure so exported files are visible in the result card
                browser.evaluate("const d = document.querySelector('#export-files-wrap'); if (d) d.open = true;")
                time.sleep(0.5)
                return Image.open(io.BytesIO(browser.screenshot())).convert("RGBA")

            raise RuntimeError(f"unhandled screenshot entry: {rel}")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()


# ============================================================================================ GPU composers

def _compose_gif_grid(
    cells: list[dict[str, Any]],
    rows_layout: list[list[int]],
    *,
    gap: int = 8,
    pad: int = 8,
    bg: str = "dark",
    fps: int = 12,
    duration_sec: float = 2.4,
) -> list[Image.Image]:
    """Compose a multi-cell animated GIF where each cell loops its own frames at its own fps."""
    total_frames = max(1, int(round(fps * duration_sec)))
    # Pre-measure layout from first frame of each cell
    sample_rows = [[{"img": cells[i]["frames"][0], "label": cells[i]["label"]} for i in r] for r in rows_layout]
    base = compose_rows(sample_rows, gap=gap, row_gap=10, pad=pad, bg=bg)
    w, h = base.size

    # Render each animation tick cleanly using compose_rows
    out_frames: list[Image.Image] = []
    for fidx in range(total_frames):
        t = fidx / fps
        cur_rows = []
        for r in rows_layout:
            row_items = []
            for i in r:
                c = cells[i]
                fi = int(math.floor(t * c["fps"])) % len(c["frames"])
                row_items.append({"img": c["frames"][fi], "label": c["label"]})
            cur_rows.append(row_items)
        frame = compose_rows(cur_rows, gap=gap, row_gap=10, pad=pad, bg=bg)
        if frame.size != (w, h):
            fixed = make_backdrop(w, h, bg)
            fixed.alpha_composite(frame, (0, 0))
            frame = fixed
        out_frames.append(frame.convert("P", palette=Image.Palette.ADAPTIVE, colors=255))
    return out_frames


def build_gpu(entry: dict, sb: Sandbox, comfy_dir: Path | None, site_media: Path) -> Path | Image.Image:
    rel = entry["path"]
    comp = entry["compose"]

    # --- 1. first-character-candidates.png
    if rel == "images/start/first-character-candidates.png":
        if not comfy_dir:
            raise FileNotFoundError("--comfy-dir is required for first-character-candidates.png")
        base = comfy_dir / "start" / "first-character" / "main" / "my-game"
        draft = base / "drafts" / "hero.png"
        shots = base / "shots" / "hero"
        cands = sorted(shots.glob("cand_*.png")) or sorted(p for p in shots.glob("*.png") if "sheet" not in p.name)
        if not draft.is_file() or not cands:
            raise FileNotFoundError(f"missing comfy outputs under {base}")
        chosen = None
        for rpt in sorted(shots.glob("*.json")):
            doc = json.loads(rpt.read_text(encoding="utf-8"))
            if "chosen_index" in doc:
                chosen = int(doc["chosen_index"])
                break
        items = [{"img": load_rgba(draft), "label": "draft"}]
        for idx, p in enumerate(cands[:4], start=1):
            is_kept = (chosen == idx)
            items.append({
                "img": load_rgba(p),
                "label": "kept" if is_kept else f"seed {1000 + idx}",
                "color": KEPT_COLOR if is_kept else LABEL_COLOR,
            })
        return compose_grid(items, cols=5, gap=comp.get("gap", 8), pad=8, bg=comp.get("bg", "dark"))

    # --- 2. first-character-frames.png
    if rel == "images/start/first-character-frames.png":
        if not comfy_dir:
            raise FileNotFoundError("--comfy-dir is required for first-character-frames.png")
        fdir = comfy_dir / "start" / "first-character" / "main" / "my-game" / "frames" / "hero"
        anim = json.loads((fdir / "hero.anim.json").read_text(encoding="utf-8"))
        items = [{"img": load_rgba(fdir / fname), "label": name} for name, fname in anim["frames"].items()]
        return compose_grid(items, cols=comp.get("cols", 5), gap=comp.get("gap", 6), pad=8, bg=comp.get("bg", "checker"))

    # --- 3. first-character-walk.gif
    if rel == "images/start/first-character-walk.gif":
        if not comfy_dir:
            raise FileNotFoundError("--comfy-dir is required for first-character-walk.gif")
        fdir = comfy_dir / "start" / "first-character" / "main" / "my-game" / "frames" / "hero"
        if not fdir.is_dir():
            raise FileNotFoundError(f"missing comfy frames dir: {fdir}")
        sb.mode8_json("export", str(fdir), "--out-dir", "walk", "--name", "hero",
                      "--formats", "gif", "--gif-scale", "1", "--gif-transparent")
        return sb.work / "walk" / "hero_walk.gif"

    # --- 4. sprites-knight-candidates.png
    if rel == "images/make/sprites-knight-candidates.png":
        sb.mode8_json("draft", "knight_right", "--palette", "nes_master_gothic", "--out", "draft.png")
        cdir = site_media / "knight.cands"
        rpt_file = site_media / "knight.report.json"
        cands = [cdir / f"cand_{i}.png" for i in range(1, 5)]
        if not all(p.is_file() for p in cands):
            raise FileNotFoundError(f"missing site knight candidates under {cdir}")
        chosen = None
        if rpt_file.is_file():
            doc = json.loads(rpt_file.read_text(encoding="utf-8"))
            chosen = doc.get("kept", doc.get("chosen_index"))
        items = [{"img": load_rgba(sb.work / "draft.png"), "label": "draft"}]
        for idx, p in enumerate(cands, start=1):
            is_kept = (chosen == idx)
            items.append({
                "img": load_rgba(p),
                "label": "kept" if is_kept else str(idx),
                "color": KEPT_COLOR if is_kept else LABEL_COLOR,
            })
        return compose_grid(items, cols=5, gap=comp.get("gap", 8), pad=8, bg=comp.get("bg", "dark"))

    # --- 5. sprites-art-types.png
    if rel == "images/make/sprites-art-types.png":
        ids = ["knight", "ranger", "portrait", "cottage", "scene"]
        icons = ["icon_potion", "icon_key", "icon_gem", "icon_heart", "icon_coin", "icon_sword", "icon_shield", "icon_scroll"]
        for name in ids + icons:
            if not (site_media / f"{name}.png").is_file():
                raise FileNotFoundError(f"missing site media file: {site_media / (name + '.png')}")
        icon_imgs = [load_rgba(site_media / f"{ic}.png") for ic in icons]
        iw, ih = max(im.width for im in icon_imgs), max(im.height for im in icon_imgs)
        igap = 4
        icon_grid = Image.new("RGBA", (4 * iw + 3 * igap, 2 * ih + igap), (0, 0, 0, 0))
        for idx, im in enumerate(icon_imgs):
            r, c = divmod(idx, 4)
            icon_grid.alpha_composite(im, (c * (iw + igap) + (iw - im.width) // 2, r * (ih + igap) + (ih - im.height) // 2))
        row1 = [
            {"img": load_rgba(site_media / "knight.png"), "label": "sprite"},
            {"img": load_rgba(site_media / "ranger.png"), "label": "topdown"},
            {"img": load_rgba(site_media / "portrait.png"), "label": "portrait"},
            {"img": load_rgba(site_media / "cottage.png"), "label": "isometric"},
        ]
        row2 = [
            {"img": load_rgba(site_media / "scene.png"), "label": "scene"},
            {"img": icon_grid, "label": "icon"},
        ]
        return compose_rows([row1, row2], gap=comp.get("gap", 8), row_gap=10, pad=8, bg=comp.get("bg", "dark"))

    # --- 6. animation-rigs.gif
    if rel == "images/make/animation-rigs.gif":
        sb.mode8_json("init", "a", "--template", "platformer")
        sb.mode8_json("init", "b", "--template", "scifi")
        masters: dict[str, Path] = {
            "humanoid": sb.work / "a" / "assets" / "hero" / "master.png",
            "mech": sb.work / "b" / "assets" / "mech" / "master.png",
            "quadruped": site_media / "wolf.png",
            "topdown": site_media / "ranger.png",
        }
        for rig_name, fname in (("boss_quadruped", "boss_master.png"), ("flyer", "flyer_master.png"), ("vehicle", "vehicle_master.png")):
            cand = None
            if comfy_dir:
                for sub in (comfy_dir / fname, comfy_dir / "rigs" / fname, comfy_dir / f"{rig_name}.png"):
                    if sub.is_file():
                        cand = sub
                        break
            if not cand:
                raise FileNotFoundError(f"missing GPU master {fname} for rig {rig_name} under --comfy-dir")
            masters[rig_name] = cand

        cell_specs = comp["cells"]
        cells = []
        for spec in cell_specs:
            rig = spec["rig"]
            anim_name = spec["anim"]
            out_dir = sb.work / "frames" / rig
            sb.mode8_json("anim", str(masters[rig]), "--rig", rig, "--prefix", rig, "--out-dir", str(out_dir))
            doc = json.loads((out_dir / f"{rig}.anim.json").read_text(encoding="utf-8"))
            a = doc["animations"][anim_name]
            frames = [load_rgba(out_dir / doc["frames"][fn]) for fn in a["frames"]]
            cells.append({"label": rig, "frames": frames, "fps": float(a.get("fps", 8))})
        gif_frames = _compose_gif_grid(cells, [[0, 1, 2], [3, 4, 5, 6]], gap=comp.get("gap", 8), bg=comp.get("bg", "dark"))
        out_gif = sb.work / "animation-rigs.gif"
        gif_frames[0].save(
            out_gif, save_all=True, append_images=gif_frames[1:],
            duration=round(1000 / 12), loop=0, optimize=False, disposal=2,
        )
        return out_gif

    raise RuntimeError(f"unhandled GPU entry: {rel}")


# ============================================================================================ main

def build_entry(entry: dict, comfy_dir: Path | None, site_media: Path) -> Path:
    dest = MANUAL / entry["path"]
    kind = entry["kind"]
    with Sandbox() as sb:
        if kind == "cpu":
            result = build_cpu(entry, sb)
        elif kind == "capture":
            result = build_capture(entry, sb)
        elif kind == "screenshot":
            result = build_screenshot(entry, sb, site_media)
        elif kind == "gpu":
            result = build_gpu(entry, sb, comfy_dir, site_media)
        else:
            raise RuntimeError(f"unknown media kind: {kind}")

        dest.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(result, Path):
            shutil.copyfile(result, dest)
        elif isinstance(result, Image.Image):
            save_png(result, dest)
        else:
            raise RuntimeError(f"unexpected builder return type for {entry['path']}: {type(result)}")
    return dest


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Build Mode 8 manual media from docs/manual/media_manifest.json.")
    ap.add_argument("--kind", choices=["all", "cpu", "capture", "screenshot", "gpu"], default="all",
                    help="Which media kind to build (default: all)")
    ap.add_argument("--only", default="", help="Only build entries whose path contains SUBSTR")
    ap.add_argument("--comfy-dir", type=Path, default=None,
                    help="Directory kept by `transcripts.py --write --comfy --keep DIR` (for GPU entries)")
    ap.add_argument("--site-media", type=Path, default=DEFAULT_SITE_MEDIA,
                    help="Directory with committed site media (default: site/tools/media)")
    ap.add_argument("--force", action="store_true", help="Rebuild even if the output file already exists")
    args = ap.parse_args(argv)

    doc = json.loads(MANIFEST.read_text(encoding="utf-8"))
    entries = doc.get("media", [])
    selected = [
        e for e in entries
        if (args.kind == "all" or e["kind"] == args.kind)
        and (not args.only or args.only in e["path"])
    ]
    comfy_dir = args.comfy_dir.resolve() if args.comfy_dir else None
    site_media = args.site_media.resolve()

    started = time.time()
    built, skipped, failed = [], [], []
    for entry in selected:
        rel = entry["path"]
        dest = MANUAL / rel
        if dest.is_file() and not args.force:
            skipped.append(rel)
            print(f"skip  {rel} (exists)", file=sys.stderr)
            continue
        t0 = time.time()
        try:
            out_path = build_entry(entry, comfy_dir, site_media)
            with Image.open(out_path) as im:
                sz = f"{im.width}x{im.height}"
            built.append({"path": rel, "size": sz, "seconds": round(time.time() - t0, 2)})
            print(f"ok    {rel} ({sz}, {time.time() - t0:.1f}s)", file=sys.stderr)
        except Exception as exc:
            failed.append({"path": rel, "error": str(exc)})
            print(f"FAIL  {rel}: {exc}", file=sys.stderr)

    print(json.dumps({
        "ok": not failed,
        "kind": args.kind,
        "selected": len(selected),
        "built": len(built),
        "skipped": len(skipped),
        "failed": len(failed),
        "errors": failed,
        "seconds": round(time.time() - started, 1),
    }))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
