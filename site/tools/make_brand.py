#!/usr/bin/env python3
"""Build the Mode 8 logo files in site/brand/ - with Mode 8 itself.

The mark is a real ``mode8 ui`` piece (the ``rounded`` button, 15x16, in the four-color brand
palette ``site/brand/mode8_brand.gpl``) with the ``8`` glyph of Mode 8's built-in 5x7 bitmap font
(``mode8 font``) set on it. The wordmark sets ``MODE`` in the same font at 2x beside the mark.
This script only places those pixels next to each other and writes them out as PNG (several
integer scales), SVG (one <rect> per pixel run) and favicon files.

    python site/tools/make_brand.py            # logo, favicons
    python site/tools/make_brand.py --og-card  # also render og-card.png from brand/src/og-card.html
                                               # (headless Chromium)
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

try:
    from PIL import Image
except ImportError:  # pragma: no cover
    sys.exit("make_brand.py needs Pillow (it is installed with Mode 8).")

ROOT = Path(__file__).resolve().parents[2]
BRAND = ROOT / "site" / "brand"
PALETTE = BRAND / "mode8_brand.gpl"
INK = "#06231d"          # the 8 on the key (mint ink)
ON_DARK = "#e9ecf7"      # wordmark letters on dark backgrounds
ON_LIGHT = "#0d0f18"     # wordmark letters on light backgrounds
MARK_SIZE = (15, 16)
# Class names on the SVG paths, so a page can restyle the key (the site's logo cycles palettes on hover).
SVG_CLASSES = {"#000000": "k-line", "#06231d": "k-ink", "#0f5a4c": "k-shadow", "#5ee6c8": "k-body", "#f0fffa": "k-light"}


def find_mode8(explicit: str | None) -> str:
    beside = Path(sys.executable).parent / "mode8"
    found = explicit or (str(beside) if beside.exists() else shutil.which("mode8"))
    if not found:
        sys.exit("mode8 not found: install it (pip install -e .) or pass --mode8 /path/to/mode8")
    return found


def mode8(exe: str, cwd: Path, *args: str) -> dict:
    proc = subprocess.run([exe, *args], cwd=cwd, capture_output=True, text=True)
    report = json.loads(proc.stdout)
    if proc.returncode != 0 or not report.get("ok"):
        sys.exit(f"mode8 {' '.join(args)} failed:\n{proc.stdout}")
    return report


def font(exe: str, work: Path, name: str, color: str, scale: int):
    """Export the built-in font and return (atlas image, {char: (x, y, w, h, advance)})."""
    mode8(exe, work, "font", "--out-dir", name, "--name", name, "--color", color, "--scale", str(scale))
    glyphs = {}
    for line in (work / name / f"{name}.fnt").read_text().splitlines():
        if line.startswith("char "):
            f = {k: int(v) for k, v in re.findall(r"(\w+)=(-?\d+)", line)}
            glyphs[chr(f["id"])] = (f["x"], f["y"], f["width"], f["height"], f["xadvance"])
    return Image.open(work / name / f"{name}.png").convert("RGBA"), glyphs


def ink_box(atlas: Image.Image, glyph) -> Image.Image:
    """One glyph cropped to its inked pixels."""
    x, y, w, h, _ = glyph
    cell = atlas.crop((x, y, x + w, y + h))
    return cell.crop(cell.getbbox())


def svg(im: Image.Image, path: Path, title: str, current_color: str | None = None, pad_x: float = 0) -> None:
    """Write an image as crisp SVG rects. Pixels of ``current_color`` become ``currentColor``."""
    px = im.load()
    runs: dict[str, list[str]] = {}
    for y in range(im.height):
        x = 0
        while x < im.width:
            r, g, b, a = px[x, y]
            if a == 0:
                x += 1
                continue
            start = x
            while x < im.width and px[x, y] == (r, g, b, a):
                x += 1
            runs.setdefault("#%02x%02x%02x" % (r, g, b), []).append(f"M{start} {y}h{x - start}v1h-{x - start}z")
    width = im.width + 2 * pad_x
    body = "".join(
        f'<path class="{SVG_CLASSES.get(color, "k-word")}" '
        f'fill="{"currentColor" if color == current_color else color}" d="{"".join(d)}"/>'
        for color, d in sorted(runs.items()))
    group = f'<g transform="translate({pad_x:g} 0)">{body}</g>' if pad_x else body
    path.write_text(
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width:g} {im.height}" '
        f'width="{width * 8:g}" height="{im.height * 8}" shape-rendering="crispEdges" role="img">'
        f"<title>{title}</title>{group}</svg>\n")


def scaled(im: Image.Image, scale: int) -> Image.Image:
    return im.resize((im.width * scale, im.height * scale), Image.NEAREST)


def square(mark: Image.Image, scale: int, background=None) -> Image.Image:
    """The 15x16 mark centered on a 16x16 canvas, at an integer scale."""
    big = scaled(mark, scale)
    canvas = Image.new("RGBA", (16 * scale, 16 * scale), background or (0, 0, 0, 0))
    canvas.alpha_composite(big, ((canvas.width - big.width) // 2, 0))
    return canvas


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--mode8", help="mode8 executable (default: next to this Python, else on PATH)")
    ap.add_argument("--og-card", action="store_true", help="also render og-card.png with headless Chromium")
    ap.add_argument("--chromium", default=os.environ.get("CHROMIUM_BIN") or shutil.which("chromium") or "chromium")
    args = ap.parse_args()
    exe = find_mode8(args.mode8)
    work = Path(tempfile.mkdtemp(prefix="mode8-brand-"))
    try:
        # The key: a real 9-slice button from `mode8 ui`, in the brand palette.
        mode8(exe, work, "ui", "--kinds", "button", "--style", "rounded", "--palette", str(PALETTE),
              "--size", f"{MARK_SIZE[0]}x{MARK_SIZE[1]}", "--formats", "png", "--out-dir", "key", "--name", "key")
        mark = Image.open(work / "key" / "key_button_normal.png").convert("RGBA")
        assert mark.size == MARK_SIZE, mark.size

        # The 8: Mode 8's built-in 5x7 font.
        atlas, glyphs = font(exe, work, "ink", INK, 1)
        eight = ink_box(atlas, glyphs["8"])
        mark.alpha_composite(eight, ((mark.width - eight.width) // 2, 3))

        BRAND.mkdir(parents=True, exist_ok=True)
        mark.save(BRAND / "mark.png", optimize=True)
        svg(mark, BRAND / "mark.svg", "Mode 8", pad_x=0.5)
        for scale in (2, 4, 8, 16, 32):
            square(mark, scale).save(BRAND / f"mark-{16 * scale}.png", optimize=True)
        svg(mark, BRAND / "favicon.svg", "Mode 8", pad_x=0.5)
        # exact 1x / 2x / 3x renders in one .ico (Pillow uses the appended images for the matching sizes)
        square(mark, 3).save(BRAND / "favicon.ico", sizes=[(16, 16), (32, 32), (48, 48)],
                             append_images=[square(mark, 1), square(mark, 2)])
        ink_bg = (13, 15, 24, 255)
        touch = Image.new("RGBA", (180, 180), ink_bg)
        key = scaled(mark, 9)
        touch.alpha_composite(key, ((180 - key.width) // 2, (180 - key.height) // 2))
        touch.convert("RGB").save(BRAND / "apple-touch-icon.png", optimize=True)

        # The wordmark: MODE at 2x beside the key.
        for variant, color in (("on-dark", ON_DARK), ("on-light", ON_LIGHT)):
            atlas2, glyphs2 = font(exe, work, f"w_{variant.replace('-', '_')}", color, 2)
            letters = [ink_box(atlas2, glyphs2[c]) for c in "MODE"]
            gap, key_gap = 2, 4
            text_w = sum(l.width for l in letters) + gap * (len(letters) - 1)
            word = Image.new("RGBA", (text_w + key_gap + mark.width, mark.height), (0, 0, 0, 0))
            x = 0
            for letter in letters:
                word.alpha_composite(letter, (x, 1))
                x += letter.width + gap
            word.alpha_composite(mark, (text_w + key_gap, 0))
            word.save(BRAND / f"wordmark-{variant}.png", optimize=True)
            for scale in (2, 4, 8):
                scaled(word, scale).save(BRAND / f"wordmark-{variant}@{scale}x.png", optimize=True)
            svg(word, BRAND / f"wordmark-{variant}.svg", "Mode 8")
            if variant == "on-dark":   # one themeable file: the letters follow CSS `color`
                svg(word, BRAND / "wordmark.svg", "Mode 8", current_color=color)
    finally:
        shutil.rmtree(work, ignore_errors=True)

    if args.og_card:
        # same launch flags as tests/browser_harness.py
        shot = BRAND / "og-card.png"
        short_tmp = "/tmp" if (os.name == "posix" and os.path.isdir("/tmp") and os.access("/tmp", os.W_OK)) else None
        profile = tempfile.mkdtemp(prefix="mode8-og-", dir=short_tmp)
        env = {**os.environ, "DBUS_SESSION_BUS_ADDRESS": "disabled:"}
        if short_tmp:
            env["TMPDIR"] = short_tmp
        try:
            subprocess.run(
                [args.chromium, "--headless=new", "--no-sandbox", "--disable-gpu", "--disable-dev-shm-usage",
                 "--disable-extensions", "--disable-background-networking", "--disable-component-update",
                 "--disable-sync", "--no-first-run", "--no-default-browser-check", "--hide-scrollbars",
                 "--force-device-scale-factor=1", "--window-size=1200,630", "--virtual-time-budget=4000",
                 "--allow-file-access-from-files", f"--user-data-dir={profile}", f"--screenshot={shot}",
                 (BRAND / "src" / "og-card.html").as_uri()],
                check=True, capture_output=True, timeout=120,
                env=env)
        finally:
            shutil.rmtree(profile, ignore_errors=True)
        Image.open(shot).convert("RGB").save(shot, optimize=True)
    print(json.dumps({"ok": True, "out": str(BRAND), "files": sorted(p.name for p in BRAND.iterdir() if p.is_file())}))


if __name__ == "__main__":
    main()
