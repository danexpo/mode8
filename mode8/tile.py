"""mode8.tile: Deterministic procedural 8-bit/16-bit tiles, props, weapons, & HUD portrait icons.

Diffusion excels at characters and parallax backdrops, but deterministic pixel synthesis produces
100% seamless repeating bricks, stairs, platforms, sconces, gates, and tiny 12-16px weapons/pickups,
plus multi-genre terrain (grass, dirt, animated water, cobble, sci-fi panels), a 2:1 dimetric
isometric floor tile, and generic props (tree, coin, energy cell).

Opaque seamless tiles (brick, crate, gate, grass, dirt, water, cobble, scifi_panel) wrap on every
edge and never contain `#000000`; transparent props get one crisp 1px `#000000` outer outline.

Palette contract: when `palette_path` is given, EVERY interior color of EVERY kind is taken from
that palette (pure `#000000` appears only as the 1px outer outline). Without a palette each kind
uses its built-in default colors.
"""
from __future__ import annotations

import os

from PIL import Image, ImageDraw

from .errors import InputError, require_file
from .limits import check_size
from .lint import add_outer_outline
from .pixelize import load_palette, palette_colors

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
    "sword",
    "potion",
    "gem",
    "crate",
    "chest",
    "torch",
    "grass",
    "dirt",
    "water",
    "cobble",
    "scifi_panel",
    "iso_tile",
    "tree",
    "coin",
    "energy_cell",
)

# Kinds that emit a second animation frame (written as `<stem>_2.png`).
ANIMATED_KINDS = ("sconce", "torch", "water")

RGB = tuple[int, int, int]
RGBA = tuple[int, int, int, int]

# Default material ramps, dark -> light.
STONE: list[RGB] = [(16, 24, 52), (28, 44, 108), (56, 88, 176), (156, 184, 232)]
IRON: list[RGB] = [(16, 24, 52), (52, 60, 92), (124, 136, 168), (204, 212, 228)]
STEEL: list[RGB] = [(52, 60, 92), (124, 136, 168), (204, 212, 228)]
FLAME: list[RGB] = [(168, 36, 0), (244, 132, 28), (248, 200, 32), (252, 252, 252)]
WOOD: list[RGB] = [(72, 48, 40), (128, 84, 52), (196, 108, 56)]
GOLD: list[RGB] = [(244, 132, 28), (248, 200, 32), (252, 244, 184)]
WHITE: RGB = (252, 252, 252)
MIDNIGHT: RGB = (8, 8, 24)
GRASS: list[RGB] = [(32, 92, 52), (48, 140, 60), (100, 184, 76), (176, 212, 104)]
DIRT: list[RGB] = [(84, 56, 40), (140, 88, 48), (196, 132, 72), (232, 184, 112)]
WATER: list[RGB] = [(24, 48, 92), (48, 112, 184), (92, 148, 208), (168, 232, 252)]
COBBLE: list[RGB] = [(44, 48, 76), (88, 96, 132), (148, 160, 192), (204, 216, 236)]
TECH: list[RGB] = [(32, 44, 76), (64, 68, 88), (120, 132, 156), (48, 236, 240)]
TERRA: list[RGB] = [(104, 72, 60), (148, 96, 68), (192, 128, 84), (244, 204, 148)]
ENERGY: list[RGB] = [(32, 180, 204), (48, 236, 240), (120, 252, 232)]


def _lum(c: RGB) -> float:
    return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]


def _dist(a: RGB, b: RGB) -> float:
    """Perceptually weighted ("redmean") RGB distance."""
    rm = (a[0] + b[0]) / 2.0
    dr, dg, db = a[0] - b[0], a[1] - b[1], a[2] - b[2]
    return (2 + rm / 256.0) * dr * dr + 4 * dg * dg + (2 + (255 - rm) / 256.0) * db * db


class _Colors:
    """Resolve default design colors onto an optional locked palette.

    With no palette the defaults are returned untouched. With a palette every returned color is a
    member of it; pure black is never chosen because it is reserved for the outer outline.
    """

    def __init__(self, palette_path: str | None) -> None:
        self.cols: list[RGB] | None = None
        if palette_path is not None:
            cols = [tuple(int(v) for v in row) for row in palette_colors(palette_path)]
            usable = [c for c in dict.fromkeys(cols) if c != (0, 0, 0)]
            if not usable:
                raise InputError(f"palette {palette_path} has no non-black colors to draw with")
            self.cols = sorted(usable, key=_lum)

    def one(self, default: RGB) -> RGBA:
        """The palette color closest to `default`."""
        if self.cols is None:
            return (*default, 255)
        return (*min(self.cols, key=lambda c: _dist(c, default)), 255)

    def ramp(self, defaults: list[RGB]) -> list[RGBA]:
        """A structural dark->light ramp spread across the whole palette (bricks, stone, iron)."""
        if self.cols is None:
            return [(*c, 255) for c in defaults]
        n, k = len(self.cols), len(defaults)
        if k == 1:
            return [(*self.cols[0], 255)]
        return [(*self.cols[min(n - 1, round(i * (n - 1) / (k - 1)))], 255) for i in range(k)]

    def mat(self, defaults: list[RGB]) -> list[RGBA]:
        """A material ramp: the palette colors closest to `defaults`, kept distinct and ordered
        dark->light whenever the palette has enough colors (flame, steel, wood, liquid, ...)."""
        if self.cols is None:
            return [(*c, 255) for c in defaults]
        k = len(defaults)
        best = sorted(self.cols, key=lambda c: min(_dist(c, d) for d in defaults))[:k]
        best.sort(key=_lum)
        n = len(best)
        order = sorted(range(k), key=lambda i: _lum(defaults[i]))
        out: list[RGBA] = [(0, 0, 0, 0)] * k
        for rank, i in enumerate(order):
            out[i] = (*best[min(n - 1, rank * n // k)], 255)
        return out


def _canvas(w: int, h: int) -> tuple[Image.Image, ImageDraw.ImageDraw]:
    im = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    return im, ImageDraw.Draw(im)


def make_brick(palette_path: str | None = None, size: tuple[int, int] = (16, 16)) -> Image.Image:
    """Seamless running-bond brick tile synthesized directly at any size (multiples of 8 tile cleanly)."""
    c0, c1, c2, c3 = _Colors(palette_path).ramp(STONE)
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


def make_platform(palette_path: str | None = None) -> Image.Image:
    c0, c1, c2, c3 = _Colors(palette_path).ramp(STONE)
    im, d = _canvas(16, 10)
    d.rectangle([0, 0, 15, 0], fill=c3)
    d.rectangle([0, 1, 15, 3], fill=c2)
    d.rectangle([0, 4, 15, 5], fill=c1)
    for sx in (0, 7, 15):
        d.line([(sx, 1), (sx, 5)], fill=c0)
    d.rectangle([2, 6, 4, 8], fill=c1)
    d.rectangle([3, 6, 3, 7], fill=c2)
    d.rectangle([11, 6, 13, 8], fill=c1)
    d.rectangle([12, 6, 12, 7], fill=c2)
    d.line([(0, 6), (15, 6)], fill=c0)
    return im


def make_stair(palette_path: str | None = None, up_right: bool = True) -> Image.Image:
    c0, c1, c2, c3 = _Colors(palette_path).ramp(STONE)
    im, d = _canvas(16, 16)
    for step in range(4):
        sy = 12 - step * 4 if up_right else step * 4
        sx0 = step * 4
        d.rectangle([sx0, sy, sx0 + 3, sy], fill=c3)
        d.rectangle([sx0, sy + 1, sx0 + 3, min(15, sy + 3)], fill=c2)
        if sy + 4 <= 15:
            d.rectangle([sx0, sy + 4, sx0 + 3, min(15, sy + 6)], fill=c1)
        d.point((sx0, sy + 1), fill=c0)
        d.line([(sx0, min(15, sy + 4)), (sx0 + 3, min(15, sy + 4))], fill=c0)
    if up_right:
        d.line([(0, 9), (15, -6)], fill=c2)
        for rx, ry in [(3, 6), (11, 0)]:
            d.line([(rx, ry), (rx, min(15, ry + 5))], fill=c1)
    else:
        d.line([(0, -6), (15, 9)], fill=c2)
        for rx, ry in [(4, 0), (12, 6)]:
            d.line([(rx, ry), (rx, min(15, ry + 5))], fill=c1)
    return add_outer_outline(im)


def _draw_flame(d: ImageDraw.ImageDraw, fire: list[RGBA], ox: int, oy: int, frame: int) -> None:
    """8px-wide two-frame flame whose base row sits at y = oy + 7."""
    f0, f1, f2, f3 = fire
    fx = 0 if frame == 0 else 1
    d.polygon(
        [(ox, oy + 7), (ox + 1 + fx, oy + 2), (ox + 3, oy if frame == 0 else oy + 1), (ox + 5, oy + 3), (ox + 5, oy + 7)],
        fill=f0,
    )
    d.polygon([(ox + 1, oy + 7), (ox + 2 + fx, oy + 3), (ox + 4, oy + 3), (ox + 4, oy + 7)], fill=f1)
    d.rectangle([ox + 2, oy + 4, ox + 3 + (1 - fx), oy + 7], fill=f2)
    d.point((ox + 2 + fx, oy + 5), fill=f3)


def make_sconce(palette_path: str | None = None, frame: int = 0) -> Image.Image:
    col = _Colors(palette_path)
    fire = col.mat(FLAME)
    st_d, st_m, st_l = col.mat(STEEL)
    im, d = _canvas(12, 20)
    d.rectangle([4, 10, 7, 12], fill=st_m)
    d.rectangle([3, 10, 8, 10], fill=st_l)
    d.rectangle([5, 13, 6, 17], fill=st_d)
    d.rectangle([4, 17, 7, 18], fill=st_m)
    _draw_flame(d, fire, 3, 2, frame)
    return add_outer_outline(im)


def make_torch(palette_path: str | None = None, frame: int = 0) -> Image.Image:
    """Hand/wall torch: wooden shaft, steel collar, two-frame flame."""
    col = _Colors(palette_path)
    fire = col.mat(FLAME)
    st_d, st_m, st_l = col.mat(STEEL)
    wd_d, wd_m, wd_l = col.mat(WOOD)
    im, d = _canvas(10, 22)
    d.rectangle([4, 11, 5, 20], fill=wd_m)
    d.line([(5, 12), (5, 20)], fill=wd_d)
    d.point((4, 13), fill=wd_l)
    d.point((4, 17), fill=wd_l)
    d.rectangle([2, 9, 7, 10], fill=st_m)
    d.line([(2, 9), (7, 9)], fill=st_l)
    d.point((7, 10), fill=st_d)
    _draw_flame(d, fire, 2, 1, frame)
    return add_outer_outline(im)


def make_gate(palette_path: str | None = None) -> Image.Image:
    c0, c1, c2, c3 = _Colors(palette_path).ramp(IRON)
    im, d = _canvas(16, 16)
    for bx in (2, 7, 12):
        d.rectangle([bx, 0, bx + 2, 15], fill=c1)
        d.line([(bx, 0), (bx, 15)], fill=c2)
        d.line([(bx + 2, 0), (bx + 2, 15)], fill=c0)
    d.rectangle([0, 6, 15, 8], fill=c1)
    d.line([(0, 6), (15, 6)], fill=c3)
    d.line([(0, 8), (15, 8)], fill=c0)
    return im


def make_whip(power: bool = False, palette_path: str | None = None) -> Image.Image:
    col = _Colors(palette_path)
    w, h = (48, 12) if power else (36, 10)
    im, d = _canvas(w, h)
    mid = h // 2
    if power:
        c_sh, c_link, c_hi = col.mat([GOLD[0], GOLD[1], WHITE])
    else:
        c_sh, c_link, c_hi = col.mat([STEEL[0], STEEL[2], WHITE])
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


def make_knife(palette_path: str | None = None) -> Image.Image:
    col = _Colors(palette_path)
    hilt = col.one(GOLD[1])
    _, blade, edge = col.mat([STEEL[1], STEEL[2], WHITE])
    im, d = _canvas(16, 8)
    d.rectangle([2, 3, 4, 4], fill=hilt)
    d.rectangle([5, 2, 6, 5], fill=hilt)
    d.polygon([(7, 2), (13, 3), (14, 3), (13, 4), (7, 5)], fill=blade)
    d.line([(7, 3), (13, 3)], fill=edge)
    return add_outer_outline(im)


def make_sword(palette_path: str | None = None) -> Image.Image:
    """Straight sword pointing right: pommel, wrapped grip, crossguard, two-tone blade."""
    col = _Colors(palette_path)
    g_d, g_m, g_l = col.mat(GOLD)
    grip = col.one(WOOD[1])
    st_d, st_m, st_l = col.mat(STEEL)
    im, d = _canvas(26, 9)
    d.rectangle([1, 3, 2, 5], fill=g_m)
    d.point((1, 3), fill=g_l)
    d.rectangle([3, 4, 6, 4], fill=grip)
    d.point((4, 4), fill=g_d)
    d.rectangle([7, 1, 8, 7], fill=g_m)
    d.line([(7, 1), (7, 7)], fill=g_l)
    d.point((8, 7), fill=g_d)
    d.rectangle([9, 3, 21, 5], fill=st_m)
    d.line([(9, 3), (21, 3)], fill=st_l)
    d.line([(9, 5), (20, 5)], fill=st_d)
    d.rectangle([22, 4, 23, 4], fill=st_l)
    d.point((22, 3), fill=st_l)
    d.point((22, 5), fill=st_m)
    d.point((24, 4), fill=st_l)
    return add_outer_outline(im)


def make_flask(palette_path: str | None = None) -> Image.Image:
    col = _Colors(palette_path)
    cap = col.one(GOLD[1])
    neck = col.one(STEEL[2])
    liq_d, liq_l, glint = col.mat([(24, 120, 208), (96, 220, 252), WHITE])
    im, d = _canvas(12, 14)
    d.rectangle([4, 2, 7, 3], fill=cap)
    d.rectangle([5, 4, 6, 5], fill=neck)
    d.polygon([(3, 7), (5, 5), (6, 5), (8, 7), (9, 11), (2, 11)], fill=liq_d)
    d.rectangle([3, 8, 8, 11], fill=liq_l)
    d.point((4, 8), fill=glint)
    return add_outer_outline(im)


def make_potion(palette_path: str | None = None) -> Image.Image:
    """Round-bottomed corked bottle half-filled with red tonic."""
    col = _Colors(palette_path)
    cork = col.one(WOOD[1])
    gl_d, gl_l = col.mat([STEEL[1], STEEL[2]])
    liq_d, liq_m, liq_l = col.mat([(152, 24, 32), (224, 48, 40), (252, 244, 184)])
    im, d = _canvas(12, 15)
    d.rectangle([5, 1, 6, 2], fill=cork)
    d.rectangle([4, 3, 7, 3], fill=gl_l)
    d.rectangle([5, 4, 6, 5], fill=gl_d)
    d.ellipse([2, 5, 9, 13], fill=gl_d)
    d.rectangle([3, 6, 4, 7], fill=gl_l)
    d.chord([2, 5, 9, 13], 0, 180, fill=liq_d)
    d.rectangle([3, 9, 8, 10], fill=liq_m)
    d.rectangle([4, 11, 7, 11], fill=liq_m)
    d.point((4, 10), fill=liq_l)
    return add_outer_outline(im)


def make_shard(palette_path: str | None = None) -> Image.Image:
    col = _Colors(palette_path)
    outer, inner, core = col.mat([(200, 32, 16), (248, 200, 32), (252, 244, 184)])
    im, d = _canvas(12, 12)
    d.polygon([(5, 1), (10, 5), (6, 10), (1, 6)], fill=outer)
    d.polygon([(5, 2), (8, 5), (6, 8), (3, 6)], fill=inner)
    d.rectangle([5, 4, 6, 6], fill=core)
    return add_outer_outline(im)


def make_gem(palette_path: str | None = None) -> Image.Image:
    """Brilliant-cut gem: flat table, bevelled crown, pointed pavilion."""
    col = _Colors(palette_path)
    g_d, g_m, g_l, g_w = col.mat([(24, 48, 92), (48, 112, 184), (60, 188, 252), (168, 232, 252)])
    im, d = _canvas(13, 12)
    d.polygon([(3, 1), (9, 1), (11, 4), (6, 10), (1, 4)], fill=g_m)
    d.polygon([(6, 4), (11, 4), (6, 10)], fill=g_d)
    d.polygon([(3, 1), (9, 1), (8, 3), (4, 3)], fill=g_l)
    d.line([(1, 4), (3, 2)], fill=g_l)
    d.line([(2, 4), (10, 4)], fill=g_l)
    d.rectangle([4, 2, 5, 2], fill=g_w)
    d.point((3, 5), fill=g_w)
    return add_outer_outline(im)


def make_heart(palette_path: str | None = None) -> Image.Image:
    col = _Colors(palette_path)
    outer, inner, glint = col.mat([(244, 132, 28), (248, 200, 32), WHITE])
    im, d = _canvas(12, 14)
    d.polygon([(3, 4), (5, 3), (6, 5), (7, 3), (9, 4), (9, 7), (6, 11), (3, 7)], fill=outer)
    d.polygon([(4, 5), (5, 4), (6, 6), (7, 4), (8, 5), (8, 7), (6, 9), (4, 7)], fill=inner)
    d.point((4, 5), fill=glint)
    return add_outer_outline(im)


def make_signpost(palette_path: str | None = None) -> Image.Image:
    col = _Colors(palette_path)
    base_m, base_l = col.mat([STONE[2], STONE[3]])
    st_d, st_m, st_l = col.mat(STEEL)
    warm_d, warm_m, warm_l = col.mat(FLAME[:3])
    im, d = _canvas(24, 44)
    d.rectangle([8, 38, 15, 42], fill=base_m)
    d.rectangle([8, 38, 15, 39], fill=base_l)
    d.rectangle([11, 6, 12, 38], fill=st_m)
    d.rectangle([10, 5, 13, 6], fill=st_l)
    d.polygon([(8, 11), (19, 11), (22, 14), (19, 17), (8, 17)], fill=warm_d)
    d.rectangle([9, 12, 18, 15], fill=warm_m)
    d.line([(10, 13), (17, 13)], fill=warm_l)
    d.polygon([(15, 20), (5, 20), (2, 23), (5, 26), (15, 26)], fill=st_d)
    d.rectangle([6, 21, 14, 24], fill=st_m)
    d.line([(7, 22), (13, 22)], fill=st_l)
    return add_outer_outline(im)


def make_crate(palette_path: str | None = None) -> Image.Image:
    """Opaque 16x16 wooden crate tile: dark frame, vertical planks, diagonal brace, corner studs."""
    col = _Colors(palette_path)
    wd_d, wd_m, wd_l = col.mat(WOOD)
    stud = col.one(STEEL[2])
    im = Image.new("RGBA", (16, 16), wd_m)
    d = ImageDraw.Draw(im)
    for x in (5, 10):
        d.line([(x, 2), (x, 13)], fill=wd_d)
    d.line([(3, 12), (12, 3)], fill=wd_l)
    d.line([(3, 13), (13, 3)], fill=wd_d)
    d.rectangle([0, 0, 15, 15], outline=wd_d)
    d.rectangle([1, 1, 14, 14], outline=wd_l)
    d.line([(2, 14), (14, 14)], fill=wd_d)
    d.line([(14, 2), (14, 14)], fill=wd_d)
    for sx, sy in ((1, 1), (14, 1), (1, 14), (14, 14)):
        d.point((sx, sy), fill=stud)
    return im


def make_chest(palette_path: str | None = None) -> Image.Image:
    """Closed treasure chest: domed lid, gold bands and lock plate."""
    col = _Colors(palette_path)
    wd_d, wd_m, wd_l = col.mat(WOOD)
    g_d, g_m, g_l = col.mat(GOLD)
    im, d = _canvas(18, 15)
    d.rectangle([2, 2, 15, 6], fill=wd_m)
    d.rectangle([1, 3, 16, 6], fill=wd_m)
    d.line([(3, 2), (14, 2)], fill=wd_l)
    d.line([(2, 3), (2, 3)], fill=wd_l)
    d.rectangle([1, 7, 16, 13], fill=wd_m)
    d.rectangle([1, 11, 16, 13], fill=wd_d)
    d.line([(1, 7), (16, 7)], fill=g_d)
    for bx in (3, 13):
        d.rectangle([bx, 2, bx + 1, 13], fill=g_m)
        d.line([(bx, 2), (bx, 13)], fill=g_l)
        d.point((bx + 1, 13), fill=g_d)
    d.rectangle([7, 6, 10, 9], fill=g_m)
    d.line([(7, 6), (10, 6)], fill=g_l)
    d.rectangle([8, 8, 9, 8], fill=g_d)
    return add_outer_outline(im)


def _wrap_tile(size: tuple[int, int], shade) -> Image.Image:
    """Opaque tile whose every pixel is `shade(x, y)`; seamless when `shade` is periodic in w/h."""
    w, h = size
    im = Image.new("RGBA", (w, h))
    px = im.load()
    for y in range(h):
        for x in range(w):
            px[x, y] = shade(x, y)
    return im


def make_grass(palette_path: str | None = None) -> Image.Image:
    """Seamless 16x16 grass: mid-green field with lit blade tufts and dark roots (no black)."""
    g0, g1, g2, g3 = _Colors(palette_path).mat(GRASS)
    im = Image.new("RGBA", (16, 16), g1)
    px = im.load()
    tufts = ((2, 2), (9, 1), (13, 6), (5, 8), (11, 11), (1, 13), (7, 14))
    for i, (tx, ty) in enumerate(tufts):
        px[tx % 16, ty % 16] = g3 if i % 2 == 0 else g2
        px[tx % 16, (ty + 1) % 16] = g2
        px[(tx + 1) % 16, (ty + 1) % 16] = g2
        px[(tx - 1) % 16, (ty + 2) % 16] = g0
        px[(tx + 1) % 16, (ty + 2) % 16] = g0
    for sx, sy in ((14, 1), (4, 4), (0, 9), (9, 7), (14, 14)):
        px[sx, sy] = g0
    return im


def make_dirt(palette_path: str | None = None) -> Image.Image:
    """Seamless 16x16 dirt: packed earth with shaded pebbles and dark specks (no black)."""
    d0, d1, d2, d3 = _Colors(palette_path).mat(DIRT)
    im = Image.new("RGBA", (16, 16), d1)
    px = im.load()
    for x0, y0 in ((2, 2), (10, 4), (5, 10), (13, 12), (15, 7)):
        px[x0 % 16, y0 % 16] = d3
        px[(x0 + 1) % 16, y0 % 16] = d2
        px[x0 % 16, (y0 + 1) % 16] = d2
        px[(x0 + 1) % 16, (y0 + 1) % 16] = d0
    for sx, sy in ((7, 1), (1, 6), (8, 8), (12, 0), (3, 14), (10, 14)):
        px[sx, sy] = d0
    for sx, sy in ((6, 5), (14, 10), (0, 12)):
        px[sx, sy] = d2
    return im


def make_water(palette_path: str | None = None, frame: int = 0) -> Image.Image:
    """Seamless 16x16 water with two ripple frames (ripples drift 2px between frames; no black)."""
    w0, w1, w2, w3 = _Colors(palette_path).mat(WATER)
    shift = 2 * frame
    ripples = ((1, 3, 5), (9, 6, 4), (4, 11, 6), (12, 13, 3))

    def shade(x: int, y: int) -> RGBA:
        for i, (rx, ry, length) in enumerate(ripples):
            ox = (rx + (shift if i % 2 == 0 else -shift)) % 16
            lx = (x - ox) % 16
            if y == ry and lx < length:
                return w3 if lx == 1 else w2
            if y == (ry + 1) % 16 and 1 <= lx < length + 1:
                return w0
        return w1

    return _wrap_tile((16, 16), shade)


def make_cobble(palette_path: str | None = None) -> Image.Image:
    """Seamless 16x16 cobblestone: three staggered courses of rounded stones in dark mortar (no black)."""
    c0, c1, c2, c3 = _Colors(palette_path).mat(COBBLE)
    courses = ((0, 6, (0, 6, 11)), (6, 5, (3, 9, 13)), (11, 5, (1, 7, 12)))  # (y0, height, stone starts)

    def shade(x: int, y: int) -> RGBA:
        for y0, hgt, starts in courses:
            if y0 <= y < y0 + hgt:
                ly = y - y0
                for i, st in enumerate(starts):
                    width = (starts[(i + 1) % 3] - st) % 16 or 16
                    lx = (x - st) % 16
                    if lx < width:
                        break
                if lx == width - 1 or ly == hgt - 1 or (lx, ly) in ((0, 0), (width - 2, hgt - 2)):
                    return c0
                if (lx, ly) == (1, 1):
                    return c3
                if ly == 0 and lx < width - 2:
                    return c2
                return c1
        return c1

    return _wrap_tile((16, 16), shade)


def make_scifi_panel(palette_path: str | None = None) -> Image.Image:
    """Seamless 16x16 sci-fi hull panel: seams, bevels, rivets, vent slots and a glowing light (no black)."""
    t0, t1, t2, t3 = _Colors(palette_path).mat(TECH)
    im = Image.new("RGBA", (16, 16), t1)
    d = ImageDraw.Draw(im)
    d.line([(0, 0), (15, 0)], fill=t0)
    d.line([(0, 0), (0, 15)], fill=t0)
    d.line([(1, 1), (15, 1)], fill=t2)
    d.line([(1, 1), (1, 15)], fill=t2)
    d.line([(3, 7), (12, 7)], fill=t0)
    d.line([(3, 8), (12, 8)], fill=t2)
    for rx, ry in ((3, 3), (13, 3), (3, 13), (13, 13)):
        d.point((rx, ry), fill=t2)
        d.point((rx + 1, ry + 1), fill=t0)
    for vy in (10, 12):
        d.line([(5, vy), (10, vy)], fill=t0)
    d.rectangle([7, 3, 9, 4], fill=t3)
    d.point((10, 4), fill=t0)
    return im


def make_iso_tile(palette_path: str | None = None) -> Image.Image:
    """32x16 2:1 dimetric isometric floor diamond: transparent corners, lit back rims, shaded front rims."""
    i0, i1, i2, i3 = _Colors(palette_path).mat(TERRA)
    im, d = _canvas(32, 16)
    hh, cx, top = 7, 16, 1
    rows = []
    for k in range(hh):
        rows.append((top + k, cx - 2 * k - 2, cx + 2 * k + 1))
    for k in range(hh):
        rows.append((top + hh + k, cx - 2 * (hh - 1 - k) - 2, cx + 2 * (hh - 1 - k) + 1))
    for i, (y, x0, x1) in enumerate(rows):
        d.line([(x0, y), (x1, y)], fill=i2)
        if i < hh:  # back edges catch the light
            d.line([(x0, y), (x0 + 1, y)], fill=i3)
            d.line([(x1 - 1, y), (x1, y)], fill=i3)
        else:  # front edges fall into shade
            d.line([(x0, y), (x0 + 1, y)], fill=i1)
            d.line([(x1 - 1, y), (x1, y)], fill=i0)
    # Subtle inset joint lines crossing the floor
    for k in range(-3, 4):
        d.point((cx - 1 + 2 * k, 7 + (k if k > 0 else -k) // 2 - 1), fill=i1)
    d.point((cx - 6, 5), fill=i3)
    d.point((cx + 5, 9), fill=i1)
    return add_outer_outline(im)


def make_tree(palette_path: str | None = None) -> Image.Image:
    """24x32 round-canopy tree: layered leaf clusters, highlight crown, shaded underside, trunk + roots."""
    col = _Colors(palette_path)
    l0, l1, l2, l3 = col.mat(GRASS)
    wd_d, wd_m, wd_l = col.mat(WOOD)
    im, d = _canvas(24, 32)
    # Trunk + root flare
    d.rectangle([10, 19, 13, 29], fill=wd_m)
    d.line([(13, 19), (13, 29)], fill=wd_d)
    d.line([(10, 21), (10, 27)], fill=wd_l)
    d.rectangle([8, 29, 15, 30], fill=wd_m)
    d.line([(8, 30), (15, 30)], fill=wd_d)
    # Canopy: dark base mass, mid clusters, lit crown, sparkles
    d.ellipse([2, 4, 21, 23], fill=l0)
    d.ellipse([2, 3, 19, 20], fill=l1)
    d.ellipse([10, 7, 21, 20], fill=l1)
    d.ellipse([4, 2, 15, 12], fill=l2)
    d.ellipse([12, 6, 18, 12], fill=l2)
    d.ellipse([6, 3, 10, 7], fill=l3)
    d.point((14, 7), fill=l3)
    for sx, sy in ((5, 15), (9, 18), (15, 16), (18, 14), (12, 13)):
        d.point((sx, sy), fill=l0)
    return add_outer_outline(im)


def make_coin(palette_path: str | None = None) -> Image.Image:
    """12x12 gold coin: darker rim, raised face, embossed bar and a glint."""
    g_d, g_m, g_l = _Colors(palette_path).mat(GOLD)
    im, d = _canvas(12, 12)
    d.ellipse([1, 1, 10, 10], fill=g_d)
    d.ellipse([2, 2, 9, 9], fill=g_m)
    d.rectangle([5, 4, 6, 7], fill=g_d)
    d.point((5, 4), fill=g_l)
    d.rectangle([3, 3, 4, 3], fill=g_l)
    d.point((3, 4), fill=g_l)
    return add_outer_outline(im)


def make_energy_cell(palette_path: str | None = None) -> Image.Image:
    """12x16 sci-fi energy cell: steel casing + terminal, glowing charge window with a glint."""
    col = _Colors(palette_path)
    st_d, st_m, st_l = col.mat(STEEL)
    e_d, e_m, e_l = col.mat(ENERGY)
    im, d = _canvas(12, 16)
    d.rectangle([5, 1, 6, 2], fill=st_l)
    d.rectangle([3, 3, 8, 14], fill=st_m)
    d.line([(3, 3), (8, 3)], fill=st_l)
    d.line([(8, 4), (8, 14)], fill=st_d)
    d.line([(3, 14), (8, 14)], fill=st_d)
    d.rectangle([4, 5, 7, 12], fill=e_d)
    d.rectangle([4, 8, 7, 12], fill=e_m)
    d.line([(5, 8), (5, 11)], fill=e_l)
    d.point((6, 6), fill=e_m)
    return add_outer_outline(im)


_SIMPLE_MAKERS = {
    "grass": make_grass,
    "dirt": make_dirt,
    "cobble": make_cobble,
    "scifi_panel": make_scifi_panel,
    "iso_tile": make_iso_tile,
    "tree": make_tree,
    "coin": make_coin,
    "energy_cell": make_energy_cell,
}


def make_hud_portrait(
    src_sprite: str | Image.Image,
    size: tuple[int, int] = (14, 14),
    bg: RGB | RGBA = MIDNIGHT,
    palette_path: str | None = None,
) -> Image.Image:
    """Crop the top-center head region of an approved master sprite into a crisp HUD portrait.

    With `palette_path` the backdrop and every non-black sprite pixel are snapped onto that palette.
    """
    col = _Colors(palette_path)
    src = Image.open(src_sprite) if isinstance(src_sprite, (str, os.PathLike)) else src_sprite
    im = src.convert("RGBA")
    bbox = im.getbbox()
    if bbox:
        x0, y0, x1, _ = bbox
        cx = (x0 + x1) // 2
        half = size[0] // 2
        left = max(0, cx - half)
        crop = im.crop((left, max(0, y0), left + size[0], max(0, y0) + size[1]))
    else:
        crop = im.crop((0, 0, size[0], size[1]))
    bg_rgba = col.one(tuple(bg[:3]))
    out = Image.new("RGBA", size, bg_rgba)
    sp, op = crop.load(), out.load()
    cache: dict[RGB, RGBA] = {}
    for y in range(size[1]):
        for x in range(size[0]):
            r, g, b, a = sp[x, y]
            if a < 128:
                continue
            rgb = (r, g, b)
            if rgb == (0, 0, 0):
                op[x, y] = (0, 0, 0, 255)
            else:
                if rgb not in cache:
                    cache[rgb] = col.one(rgb)
                op[x, y] = cache[rgb]
    return out


def generate_tile_image(
    kind: str,
    palette=None,
    size: tuple[int, int] | None = None,
    source: Image.Image | None = None,
) -> tuple[Image.Image, list[tuple[str, Image.Image]], dict]:
    """Synthesize a tile/prop in memory and return `(primary_image, extra_frames, meta)`.

    `palette` is a bundled palette name, a palette file path or a color list / array; `source` is the
    sprite a ``hud_portrait`` is cut from.

    `extra_frames` is a list of `(suffix, image)` for animated kinds (e.g. `[("_2", frame2)]` for
    `sconce` / `torch` / `water`), empty otherwise. `brick` and `hud_portrait` are synthesized directly at
    `size`; fixed-layout kinds are drawn at their native size and scaled with nearest-neighbor.
    """
    palette_path = palette
    if kind not in TILE_KINDS:
        raise InputError(f"unknown tile kind '{kind}'; choose from {', '.join(TILE_KINDS)}")
    size = check_size(size)

    extras: list[tuple[str, Image.Image]] = []
    if kind == "brick":
        im = make_brick(palette_path, size or (16, 16))
    elif kind == "hud_portrait":
        if source is None:
            raise InputError("hud_portrait requires a source sprite (--source master.png)")
        im = make_hud_portrait(source, size or (14, 14), palette_path=palette_path)
    elif kind == "platform":
        im = make_platform(palette_path)
    elif kind == "stair_up":
        im = make_stair(palette_path, True)
    elif kind == "stair_down":
        im = make_stair(palette_path, False)
    elif kind == "sconce":
        im = make_sconce(palette_path, 0)
        extras.append(("_2", make_sconce(palette_path, 1)))
    elif kind == "torch":
        im = make_torch(palette_path, 0)
        extras.append(("_2", make_torch(palette_path, 1)))
    elif kind == "water":
        im = make_water(palette_path, 0)
        extras.append(("_2", make_water(palette_path, 1)))
    elif kind in _SIMPLE_MAKERS:
        im = _SIMPLE_MAKERS[kind](palette_path)
    elif kind == "gate":
        im = make_gate(palette_path)
    elif kind == "signpost":
        im = make_signpost(palette_path)
    elif kind == "whip":
        im = make_whip(False, palette_path)
    elif kind == "whip_power":
        im = make_whip(True, palette_path)
    elif kind == "knife":
        im = make_knife(palette_path)
    elif kind == "sword":
        im = make_sword(palette_path)
    elif kind == "flask":
        im = make_flask(palette_path)
    elif kind == "potion":
        im = make_potion(palette_path)
    elif kind == "shard":
        im = make_shard(palette_path)
    elif kind == "gem":
        im = make_gem(palette_path)
    elif kind == "heart":
        im = make_heart(palette_path)
    elif kind == "crate":
        im = make_crate(palette_path)
    else:
        im = make_chest(palette_path)

    native = [im.width, im.height]
    if size is not None and im.size != size:
        im = im.resize(size, Image.NEAREST)
        extras = [(sfx, fr.resize(size, Image.NEAREST)) for sfx, fr in extras]

    meta = {
        "kind": kind,
        "size": [im.width, im.height],
        "native_size": native,
        "palette": os.fspath(palette_path) if isinstance(palette_path, (str, os.PathLike)) else None,
        "animated": bool(extras),
        "frames": 1 + len(extras),
        "frame_suffixes": [""] + [sfx for sfx, _ in extras],
    }
    return im, extras, meta


def generate_tile(
    kind: str,
    out_path: str,
    palette_path: str | None = None,
    size: tuple[int, int] | None = None,
    source: str | None = None,
) -> dict:
    """Generate a tile/prop and write it to `out_path` (plus `<stem>_2.png` for animated kinds).

    Returns `{"out", "files", "kind", "size", ...}` where `files` lists EVERY PNG written.
    """
    if kind not in TILE_KINDS:
        raise InputError(f"unknown tile kind '{kind}'; choose from {', '.join(TILE_KINDS)}")
    if not str(out_path).lower().endswith(".png"):
        raise InputError(f"tile output must be a .png file, got {out_path!r}")
    src_image = None
    if kind == "hud_portrait":
        if not source:
            raise InputError("hud_portrait requires a source sprite (--source master.png)")
        with Image.open(require_file(source, "source sprite")) as im:
            src_image = im.convert("RGBA")
    im, extras, meta = generate_tile_image(kind, palette_path, size, src_image)

    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    im.save(out_path)
    files = [out_path]
    stem, ext = os.path.splitext(out_path)
    for suffix, frame in extras:
        fp = f"{stem}{suffix}{ext or '.png'}"
        frame.save(fp)
        files.append(fp)
    return {
        "out": out_path,
        "files": files,
        "kind": kind,
        "size": meta["size"],
        "animated": meta["animated"],
        "frames": meta["frames"],
    }
