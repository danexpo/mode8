"""mode8.tile: Deterministic procedural 8-bit/16-bit tiles, props, weapons, & HUD portrait icons.

Diffusion excels at characters and parallax backdrops, but deterministic pixel synthesis produces
100% seamless repeating bricks, stairs, platforms, sconces, gates, and tiny 12-16px weapons/pickups.
"""
from __future__ import annotations

import os
from PIL import Image, ImageDraw

from .lint import add_outer_outline
from .pixelize import load_palette

TILE_KINDS = (
    "brick",
    "platform",
    "stair_up",
    "stair_down",
    "sconce",
    "gate",
    "signpost",
    "whip",
    "whip_power",
    "knife",
    "flask",
    "shard",
    "heart",
    "hud_portrait",
)

BLK = (0, 0, 0, 255)


def _ramp(palette_path: str | None, fallback: list[tuple[int, int, int]]) -> list[tuple[int, int, int, int]]:
    if palette_path is None:
        return [(*c, 255) for c in fallback]
    arr = load_palette(palette_path)
    cols = sorted(
        (tuple(int(v) for v in row) for row in arr),
        key=lambda c: 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2],
    )
    while len(cols) < 4:
        cols.append(cols[-1])
    return [(*cols[0], 255), (*cols[len(cols) // 3], 255), (*cols[(2 * len(cols)) // 3], 255), (*cols[-1], 255)]


def make_brick(palette_path: str | None, size: tuple[int, int] = (16, 16)) -> Image.Image:
    c0, c1, c2, c3 = _ramp(palette_path, [(0, 0, 0), (28, 44, 108), (56, 88, 176), (156, 184, 232)])
    w, h = size
    im = Image.new("RGBA", (w, h), c0)
    px = im.load()
    for y in range(h):
        row = (y // 8) % 2
        ly = y % 8
        for x in range(w):
            sx = (x + (4 if row == 1 else 0)) % 8
            if ly == 7 or sx == 7:
                col = c0
            elif ly == 0:
                col = c3 if sx in (0, 1, 2) else c2
            elif sx == 0:
                col = c2
            elif ly == 6 or sx == 6:
                col = c0 if (sx == 6 and ly >= 5) else c1
            elif (ly == 3 and sx == 4) or (ly == 2 and sx == 2 and row == 0):
                col = c2
            elif ly == 4 and sx == 3 and row == 1:
                col = c0
            else:
                col = c1
            px[x, y] = col
    return im


def make_platform(palette_path: str | None) -> Image.Image:
    _, c1, c2, c3 = _ramp(palette_path, [(0, 0, 0), (28, 44, 108), (56, 88, 176), (156, 184, 232)])
    im = Image.new("RGBA", (16, 10), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.rectangle([0, 0, 15, 0], fill=c3)
    d.rectangle([0, 1, 15, 3], fill=c2)
    d.rectangle([0, 4, 15, 5], fill=c1)
    for sx in (0, 7, 15):
        d.line([(sx, 1), (sx, 5)], fill=BLK)
    d.rectangle([2, 6, 4, 8], fill=c1)
    d.rectangle([3, 6, 3, 7], fill=c2)
    d.rectangle([11, 6, 13, 8], fill=c1)
    d.rectangle([12, 6, 12, 7], fill=c2)
    d.line([(0, 6), (15, 6)], fill=BLK)
    return im


def make_stair(palette_path: str | None, up_right: bool) -> Image.Image:
    _, c1, c2, c3 = _ramp(palette_path, [(0, 0, 0), (28, 44, 108), (56, 88, 176), (156, 184, 232)])
    im = Image.new("RGBA", (16, 16), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    for step in range(4):
        sy = 12 - step * 4 if up_right else step * 4
        sx0 = step * 4
        d.rectangle([sx0, sy, sx0 + 3, sy], fill=c3)
        d.rectangle([sx0, sy + 1, sx0 + 3, min(15, sy + 3)], fill=c2)
        if sy + 4 <= 15:
            d.rectangle([sx0, sy + 4, sx0 + 3, min(15, sy + 6)], fill=c1)
        d.point((sx0, sy + 1), fill=BLK)
        d.line([(sx0, min(15, sy + 4)), (sx0 + 3, min(15, sy + 4))], fill=BLK)
    if up_right:
        d.line([(0, 9), (15, -6)], fill=c2)
        for rx, ry in [(3, 6), (11, 0)]:
            d.line([(rx, ry), (rx, min(15, ry + 5))], fill=c1)
    else:
        d.line([(0, -6), (15, 9)], fill=c2)
        for rx, ry in [(4, 0), (12, 6)]:
            d.line([(rx, ry), (rx, min(15, ry + 5))], fill=c1)
    return add_outer_outline(im)


def make_sconce(palette_path: str | None, frame: int = 0) -> Image.Image:
    c0, c1, c2, c3 = _ramp(palette_path, [(168, 36, 0), (244, 132, 28), (248, 200, 32), (252, 252, 252)])
    st_d, st_m, st_l = (52, 60, 92, 255), (124, 136, 168, 255), (204, 212, 228, 255)
    im = Image.new("RGBA", (12, 20), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.rectangle([4, 10, 7, 12], fill=st_m)
    d.rectangle([3, 10, 8, 10], fill=st_l)
    d.rectangle([5, 13, 6, 17], fill=st_d)
    d.rectangle([4, 17, 7, 18], fill=st_m)
    fx = 0 if frame == 0 else 1
    d.polygon([(3, 9), (4 + fx, 4), (6, 2 if frame == 0 else 3), (8, 5), (8, 9)], fill=c0)
    d.polygon([(4, 9), (5 + fx, 5), (7, 5), (7, 9)], fill=c1)
    d.rectangle([5, 6, 6 + (1 - fx), 9], fill=c2)
    d.point((5 + fx, 7), fill=c3)
    return add_outer_outline(im)


def make_gate(palette_path: str | None) -> Image.Image:
    _, c1, c2, c3 = _ramp(palette_path, [(0, 0, 0), (52, 60, 92), (124, 136, 168), (204, 212, 228)])
    im = Image.new("RGBA", (16, 16), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    for bx in (2, 7, 12):
        d.rectangle([bx, 0, bx + 2, 15], fill=c1)
        d.line([(bx, 0), (bx, 15)], fill=c2)
        d.line([(bx + 2, 0), (bx + 2, 15)], fill=BLK)
    d.rectangle([0, 6, 15, 8], fill=c1)
    d.line([(0, 6), (15, 6)], fill=c3)
    d.line([(0, 8), (15, 8)], fill=BLK)
    return im


def make_whip(power: bool = False) -> Image.Image:
    w, h = (48, 12) if power else (36, 10)
    im = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    mid = h // 2
    c_link = (248, 200, 32, 255) if power else (204, 212, 228, 255)
    c_hi = (252, 252, 252, 255)
    c_sh = (244, 132, 28, 255) if power else (52, 60, 92, 255)
    d.rectangle([1, mid - 2, 4, mid + 1], fill=c_sh)
    x = 5
    while x < w - 11:
        d.rectangle([x, mid - 1, x + 3, mid + 1], fill=c_link)
        d.point((x + 1, mid - 1), fill=c_hi)
        d.point((x + 2, mid + 1), fill=c_sh)
        if x + 4 < w - 11:
            d.rectangle([x + 4, mid - 1, x + 5, mid], fill=c_sh)
        x += 6
    fx = w - 8
    d.ellipse([fx - 3, mid - 3, fx + 3, mid + 3], fill=c_link)
    d.rectangle([fx - 2, mid - 2, fx + 1, mid], fill=c_hi)
    for sx, sy in [(fx + 4, mid), (fx + 3, mid - 3), (fx + 3, mid + 3), (fx, mid - 4), (fx, mid + 4)]:
        if 0 < sx < w - 1 and 0 < sy < h - 1:
            d.point((sx, sy), fill=c_hi)
    return add_outer_outline(im)


def make_knife() -> Image.Image:
    im = Image.new("RGBA", (16, 8), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.rectangle([2, 3, 4, 4], fill=(248, 200, 32, 255))
    d.rectangle([5, 2, 6, 5], fill=(248, 200, 32, 255))
    d.polygon([(7, 2), (13, 3), (14, 3), (13, 4), (7, 5)], fill=(204, 212, 228, 255))
    d.line([(7, 3), (13, 3)], fill=(252, 252, 252, 255))
    return add_outer_outline(im)


def make_flask() -> Image.Image:
    im = Image.new("RGBA", (12, 14), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.rectangle([4, 2, 7, 3], fill=(248, 200, 32, 255))
    d.rectangle([5, 4, 6, 5], fill=(204, 212, 228, 255))
    d.polygon([(3, 7), (5, 5), (6, 5), (8, 7), (9, 11), (2, 11)], fill=(24, 120, 208, 255))
    d.rectangle([3, 8, 8, 11], fill=(96, 220, 252, 255))
    d.point((4, 8), fill=(252, 252, 252, 255))
    return add_outer_outline(im)


def make_shard() -> Image.Image:
    im = Image.new("RGBA", (12, 12), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.polygon([(5, 1), (10, 5), (6, 10), (1, 6)], fill=(200, 32, 16, 255))
    d.polygon([(5, 2), (8, 5), (6, 8), (3, 6)], fill=(248, 200, 32, 255))
    d.rectangle([5, 4, 6, 6], fill=(252, 244, 184, 255))
    return add_outer_outline(im)


def make_heart() -> Image.Image:
    im = Image.new("RGBA", (12, 14), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.polygon([(3, 4), (5, 3), (6, 5), (7, 3), (9, 4), (9, 7), (6, 11), (3, 7)], fill=(244, 132, 28, 255))
    d.polygon([(4, 5), (5, 4), (6, 6), (7, 4), (8, 5), (8, 7), (6, 9), (4, 7)], fill=(248, 200, 32, 255))
    d.point((4, 5), fill=(252, 252, 252, 255))
    return add_outer_outline(im)


def make_signpost(palette_path: str | None) -> Image.Image:
    _, bk_m, bk_l, _ = _ramp(palette_path, [(0, 0, 0), (56, 88, 176), (156, 184, 232), (252, 252, 252)])
    im = Image.new("RGBA", (24, 44), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.rectangle([8, 38, 15, 42], fill=bk_m)
    d.rectangle([8, 38, 15, 39], fill=bk_l)
    d.rectangle([11, 6, 12, 38], fill=(124, 136, 168, 255))
    d.rectangle([10, 5, 13, 6], fill=(204, 212, 228, 255))
    d.polygon([(8, 11), (19, 11), (22, 14), (19, 17), (8, 17)], fill=(168, 36, 0, 255))
    d.rectangle([9, 12, 18, 15], fill=(244, 132, 28, 255))
    d.line([(10, 13), (17, 13)], fill=(248, 200, 32, 255))
    d.polygon([(15, 20), (5, 20), (2, 23), (5, 26), (15, 26)], fill=(52, 60, 92, 255))
    d.rectangle([6, 21, 14, 24], fill=(124, 136, 168, 255))
    d.line([(7, 22), (13, 22)], fill=(204, 212, 228, 255))
    return add_outer_outline(im)


def make_hud_portrait(src_sprite: str, size: tuple[int, int] = (14, 14), bg=(8, 8, 24, 255)) -> Image.Image:
    """Crop the top-center head region of an approved master sprite into a crisp HUD portrait."""
    im = Image.open(src_sprite).convert("RGBA")
    bbox = im.getbbox()
    if bbox:
        x0, y0, x1, _ = bbox
        cx = (x0 + x1) // 2
        half = size[0] // 2
        crop = im.crop((max(0, cx - half), max(0, y0), max(0, cx - half) + size[0], max(0, y0) + size[1]))
    else:
        crop = im.crop((0, 0, size[0], size[1]))
    out = Image.new("RGBA", size, bg)
    out.alpha_composite(crop, (0, 0))
    return out


def generate_tile(
    kind: str,
    out_path: str,
    palette_path: str | None = None,
    size: tuple[int, int] | None = None,
    src_sprite: str | None = None,
) -> dict:
    if kind not in TILE_KINDS:
        raise ValueError(f"unknown tile kind '{kind}'; choose from {', '.join(TILE_KINDS)}")
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    if kind == "brick":
        im = make_brick(palette_path, size or (16, 16))
    elif kind == "platform":
        im = make_platform(palette_path)
    elif kind == "stair_up":
        im = make_stair(palette_path, True)
    elif kind == "stair_down":
        im = make_stair(palette_path, False)
    elif kind == "sconce":
        im = make_sconce(palette_path, 0)
        im2 = make_sconce(palette_path, 1)
        stem, ext = os.path.splitext(out_path)
        im2.save(f"{stem}_2{ext or '.png'}")
    elif kind == "gate":
        im = make_gate(palette_path)
    elif kind == "signpost":
        im = make_signpost(palette_path)
    elif kind == "whip":
        im = make_whip(False)
    elif kind == "whip_power":
        im = make_whip(True)
    elif kind == "knife":
        im = make_knife()
    elif kind == "flask":
        im = make_flask()
    elif kind == "shard":
        im = make_shard()
    elif kind == "heart":
        im = make_heart()
    elif kind == "hud_portrait":
        if not src_sprite:
            raise ValueError("hud_portrait requires --src <master_sprite.png>")
        im = make_hud_portrait(src_sprite, size or (14, 14))
    else:
        raise ValueError(kind)

    im.save(out_path)
    return {"out": out_path, "kind": kind, "size": [im.width, im.height]}
