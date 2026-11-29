"""mode8.drafts: Reusable 1x archetype pose drafts (side-profile, top-down, portrait, isometric, sci-fi)
mapped to any non-black palette.

Gives coding agents clean, anatomically proportioned 1x pose drafts for FLUX.2 Klein 4B (`kleinedit`)
and ControlNet (`zctrl`) without needing to hand-code pixel silhouettes from scratch.
"""
from __future__ import annotations

import os
from PIL import Image, ImageDraw

from .errors import InputError
from .limits import check_size
from .pixelize import load_palette

ARCHETYPES = (
    "humanoid_right",
    "humanoid_left",
    "quadruped_left",
    "quadruped_right",
    "boss_quadruped_left",
    "boss_quadruped_right",
    "flyer",
    "shrine",
    "slime",
    "knight_right",
    "knight_left",
    "adventurer_right",
    "adventurer_left",
    "topdown_hero",
    "portrait_bust",
    "isometric_block",
    "isometric_tower",
    "mech_right",
    "mech_left",
    "starfighter",
)


def _ramp_from_palette(palette_path: str | None) -> tuple[tuple[int, int, int, int], ...]:
    """Sort palette colors dark->light into 4 RGBA slots (shadow, base, accent, highlight)."""
    if palette_path is None:
        return (
            (68, 12, 24, 255),
            (200, 32, 16, 255),
            (248, 184, 32, 255),
            (252, 220, 196, 255),
        )
    arr = load_palette(palette_path)
    cols = [tuple(int(v) for v in row) for row in arr if tuple(int(v) for v in row) != (0, 0, 0)]
    if not cols:
        cols = [(68, 12, 24), (200, 32, 16), (248, 184, 32), (252, 220, 196)]
    cols.sort(key=lambda c: 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2])
    while len(cols) < 4:
        cols.append(cols[-1])
    picks = [cols[0], cols[len(cols) // 3], cols[(2 * len(cols)) // 3], cols[-1]]
    return tuple((*c, 255) for c in picks)


def _draw_humanoid_right(sh, base, acc, hi) -> Image.Image:
    im = Image.new("RGBA", (32, 36), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    # Flowing cloak trailing left
    d.polygon([(12, 11), (6, 17), (3, 27), (5, 31), (12, 29), (15, 16)], fill=base)
    d.polygon([(9, 14), (5, 24), (6, 29), (10, 27), (12, 16)], fill=sh)
    # Hooded head in strict right side-profile
    d.polygon([(11, 5), (15, 2), (20, 3), (21, 7), (19, 11), (11, 11)], fill=base)
    d.rectangle([16, 5, 20, 10], fill=hi)
    d.point((19, 7), fill=sh)
    d.rectangle([11, 6, 15, 10], fill=sh)
    # Torso, belt & shoulder trim
    d.rectangle([12, 11, 20, 22], fill=base)
    d.rectangle([13, 12, 18, 14], fill=acc)
    d.rectangle([12, 18, 20, 20], fill=acc)
    d.rectangle([12, 12, 14, 22], fill=sh)
    # Front arm reaching right holding weapon/tool
    d.polygon([(18, 13), (24, 15), (25, 17), (19, 17)], fill=base)
    d.rectangle([24, 15, 26, 17], fill=hi)
    d.line([(26, 14), (28, 18), (27, 22)], fill=acc, width=1)
    # Two separated striding legs + boots planted at y=34
    d.polygon([(13, 22), (10, 30), (13, 30), (16, 22)], fill=sh)
    d.rectangle([9, 30, 13, 34], fill=sh)
    d.rectangle([12, 33, 14, 34], fill=acc)
    d.polygon([(17, 22), (20, 30), (23, 30), (20, 22)], fill=base)
    d.rectangle([19, 30, 24, 34], fill=sh)
    d.rectangle([22, 32, 24, 34], fill=acc)
    return im


def _draw_quadruped_left(sh, base, acc, hi) -> Image.Image:
    im = Image.new("RGBA", (40, 28), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.polygon([(11, 4), (13, 8), (9, 8)], fill=base)
    d.polygon([(13, 5), (15, 9), (12, 9)], fill=sh)
    d.polygon([(3, 11), (7, 8), (14, 8), (15, 14), (6, 14)], fill=base)
    d.polygon([(3, 12), (7, 12), (8, 14), (4, 14)], fill=sh)
    d.rectangle([7, 9, 9, 10], fill=hi)
    d.point((4, 13), fill=hi)
    d.polygon([(12, 11), (20, 10), (31, 11), (32, 17), (25, 18), (13, 18)], fill=base)
    d.polygon([(14, 11), (26, 11), (29, 14), (15, 14)], fill=acc)
    d.polygon([(14, 16), (29, 16), (28, 18), (15, 18)], fill=sh)
    d.line([(31, 12), (35, 9), (37, 6)], fill=acc, width=2)
    d.line([(14, 17), (10, 22), (8, 26)], fill=acc, width=3)
    d.line([(17, 17), (15, 22), (15, 26)], fill=sh, width=2)
    d.line([(27, 17), (26, 22), (25, 26)], fill=sh, width=2)
    d.line([(30, 16), (33, 21), (32, 26)], fill=base, width=3)
    return im


def _draw_boss_quadruped_left(sh, base, acc, hi) -> Image.Image:
    im = Image.new("RGBA", (72, 72), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    # Horns / crown crest arching up & back
    d.line([(19, 21), (15, 12), (21, 5), (30, 3)], fill=hi, width=3)
    d.line([(17, 14), (10, 9), (8, 5)], fill=hi, width=2)
    d.line([(21, 9), (26, 12), (35, 7)], fill=acc, width=2)
    d.line([(22, 21), (26, 13), (36, 9), (44, 5)], fill=acc, width=3)
    d.line([(31, 11), (35, 4)], fill=hi, width=2)
    # Head facing left
    d.polygon([(5, 28), (11, 22), (22, 20), (25, 27), (18, 32), (7, 32)], fill=hi)
    d.polygon([(6, 29), (16, 29), (17, 32), (8, 32)], fill=acc)
    d.rectangle([11, 24, 14, 26], fill=base)
    # Neck & chest armor
    d.polygon([(18, 26), (30, 24), (36, 36), (22, 42), (16, 34)], fill=base)
    d.polygon([(19, 28), (28, 27), (31, 36), (21, 39)], fill=acc)
    # Armored torso
    d.polygon([(24, 33), (38, 31), (57, 33), (62, 42), (56, 49), (32, 49), (22, 43)], fill=base)
    d.polygon([(26, 33), (54, 34), (58, 39), (27, 40)], fill=acc)
    d.polygon([(28, 44), (55, 44), (53, 49), (31, 49)], fill=sh)
    for rx in (34, 40, 46, 52):
        d.line([(rx, 38), (rx - 2, 46)], fill=hi, width=2)
    d.line([(61, 38), (66, 42), (68, 47)], fill=acc, width=3)
    # 4 separated legs planted at y=69
    d.polygon([(24, 45), (29, 45), (25, 58), (21, 68), (17, 68), (20, 57)], fill=acc)
    d.rectangle([16, 66, 22, 69], fill=hi)
    d.polygon([(31, 47), (36, 47), (34, 59), (32, 68), (28, 68), (30, 58)], fill=sh)
    d.rectangle([28, 66, 33, 69], fill=acc)
    d.polygon([(47, 47), (52, 47), (50, 59), (47, 68), (43, 68), (46, 58)], fill=sh)
    d.rectangle([43, 66, 48, 69], fill=acc)
    d.polygon([(54, 45), (60, 45), (63, 57), (59, 68), (54, 68), (57, 57)], fill=base)
    d.polygon([(55, 46), (59, 46), (61, 56), (58, 66), (56, 66)], fill=acc)
    d.rectangle([53, 66, 60, 69], fill=hi)
    return im


def _draw_flyer(sh, base, acc, hi) -> Image.Image:
    im = Image.new("RGBA", (24, 24), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.rectangle([11, 1, 12, 6], fill=acc)
    d.polygon([(8, 7), (12, 4), (15, 7)], fill=acc)
    d.rectangle([7, 7, 16, 9], fill=sh)
    d.rectangle([6, 9, 17, 16], fill=base)
    d.rectangle([8, 10, 15, 15], fill=acc)
    d.rectangle([10, 11, 13, 14], fill=hi)
    d.rectangle([6, 9, 7, 16], fill=sh)
    d.rectangle([16, 9, 17, 16], fill=sh)
    d.polygon([(6, 16), (17, 16), (14, 20), (9, 20)], fill=acc)
    d.polygon([(9, 20), (14, 20), (12, 22), (11, 22)], fill=sh)
    return im


def _draw_shrine(sh, base, acc, hi) -> Image.Image:
    im = Image.new("RGBA", (24, 40), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.rectangle([11, 1, 12, 5], fill=hi)
    d.rectangle([9, 3, 14, 4], fill=hi)
    d.polygon([(3, 13), (12, 5), (20, 13)], fill=base)
    d.line([(3, 13), (11, 5)], fill=hi, width=2)
    d.rectangle([4, 13, 19, 35], fill=base)
    d.rectangle([4, 13, 6, 35], fill=hi)
    d.rectangle([17, 13, 19, 35], fill=sh)
    d.rectangle([7, 14, 16, 30], fill=sh)
    d.rectangle([11, 14, 12, 17], fill=acc)
    d.polygon([(9, 18), (14, 18), (16, 26), (7, 26)], fill=acc)
    d.rectangle([11, 26, 12, 28], fill=hi)
    d.rectangle([2, 34, 21, 38], fill=base)
    d.rectangle([2, 34, 21, 35], fill=hi)
    d.rectangle([3, 37, 20, 38], fill=sh)
    return im


def _draw_slime(sh, base, acc, hi) -> Image.Image:
    """24x20 squat blob resting on y=18: shaded dome, glossy highlight, two eyes."""
    im = Image.new("RGBA", (24, 20), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.ellipse([2, 4, 21, 32], fill=sh)
    d.ellipse([3, 4, 20, 26], fill=base)
    d.ellipse([5, 5, 16, 15], fill=acc)
    d.rectangle([0, 19, 23, 19], fill=(0, 0, 0, 0))
    d.rectangle([3, 17, 20, 18], fill=sh)
    d.rectangle([7, 7, 9, 8], fill=hi)
    d.point((6, 9), fill=hi)
    for ex in (9, 14):
        d.rectangle([ex, 11, ex + 1, 14], fill=sh)
        d.point((ex, 11), fill=hi)
    d.line([(11, 16), (13, 16)], fill=sh)
    return im


def _draw_knight_right(sh, base, acc, hi) -> Image.Image:
    """32x36 armored knight in right side-profile: plumed great helm, kite shield, thrust sword."""
    im = Image.new("RGBA", (32, 36), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    # Plume trailing back off the helm crest
    d.polygon([(14, 3), (10, 1), (6, 3), (8, 6), (12, 5)], fill=acc)
    d.line([(7, 4), (11, 3)], fill=hi)
    # Flat-topped great helm with a dark visor slit
    d.polygon([(13, 3), (19, 3), (21, 5), (21, 11), (12, 11), (12, 5)], fill=hi)
    d.rectangle([12, 5, 14, 11], fill=base)
    d.line([(16, 7), (21, 7)], fill=sh)
    d.point((19, 9), fill=sh)
    d.line([(13, 3), (19, 3)], fill=acc)
    # Gorget, breastplate, belt & tassets
    d.rectangle([14, 11, 19, 12], fill=sh)
    d.rectangle([12, 12, 20, 21], fill=hi)
    d.rectangle([12, 12, 13, 21], fill=base)
    d.rectangle([12, 21, 20, 22], fill=acc)
    d.rectangle([12, 23, 20, 24], fill=base)
    # Far arm thrusting a straight sword forward (stays inside the rig's arm band)
    d.rectangle([20, 15, 24, 17], fill=base)
    d.rectangle([23, 15, 24, 18], fill=sh)
    d.rectangle([25, 13, 26, 19], fill=acc)
    d.rectangle([27, 15, 29, 17], fill=hi)
    d.line([(27, 17), (29, 17)], fill=base)
    d.point((30, 16), fill=hi)
    # Near-side pauldron + kite shield carried over the torso
    d.polygon([(14, 13), (21, 13), (21, 20), (18, 25), (17, 25), (14, 20)], fill=base)
    d.polygon([(15, 14), (20, 14), (20, 19), (18, 23), (17, 23), (15, 19)], fill=acc)
    d.line([(17, 15), (17, 21)], fill=hi)
    d.line([(16, 17), (19, 17)], fill=hi)
    d.rectangle([11, 11, 15, 13], fill=acc)
    d.line([(11, 11), (14, 11)], fill=hi)
    # Two separated plated legs + sabatons planted at y=34
    d.polygon([(13, 24), (10, 30), (13, 30), (16, 24)], fill=sh)
    d.rectangle([9, 30, 13, 34], fill=base)
    d.rectangle([12, 33, 14, 34], fill=acc)
    d.polygon([(17, 24), (20, 30), (23, 30), (20, 24)], fill=hi)
    d.rectangle([19, 27, 21, 28], fill=acc)
    d.rectangle([19, 30, 24, 34], fill=base)
    d.rectangle([22, 32, 24, 34], fill=acc)
    return im


def _draw_adventurer_right(sh, base, acc, hi) -> Image.Image:
    """32x36 uncloaked adventurer in right side-profile: short hair, tunic, belt, boots, neutral stance."""
    im = Image.new("RGBA", (32, 36), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    # Short hair cap swept back, face profile looking right
    d.polygon([(12, 5), (14, 2), (19, 2), (21, 4), (21, 5), (12, 9)], fill=sh)
    d.rectangle([15, 5, 20, 10], fill=hi)
    d.point((21, 7), fill=hi)
    d.rectangle([12, 4, 14, 9], fill=sh)
    d.line([(15, 4), (19, 4)], fill=acc)
    d.point((18, 7), fill=sh)
    d.point((15, 7), fill=acc)
    d.rectangle([16, 11, 18, 11], fill=acc)
    # Far arm hanging behind the torso
    d.rectangle([11, 13, 12, 20], fill=sh)
    # Tunic torso with collar, belt + buckle and a flared hem
    d.rectangle([13, 12, 20, 23], fill=base)
    d.rectangle([13, 12, 14, 23], fill=sh)
    d.line([(16, 12), (19, 12)], fill=acc)
    d.rectangle([13, 19, 20, 20], fill=acc)
    d.point((18, 19), fill=hi)
    d.line([(12, 23), (21, 23)], fill=base)
    # Near arm relaxed at the side, hand just past the hem line
    d.rectangle([18, 13, 21, 19], fill=base)
    d.line([(21, 13), (21, 19)], fill=sh)
    d.rectangle([19, 20, 21, 21], fill=hi)
    # Two straight legs in a neutral stance + boots planted at y=34
    d.rectangle([13, 24, 16, 30], fill=sh)
    d.rectangle([17, 24, 20, 30], fill=base)
    d.line([(20, 24), (20, 30)], fill=sh)
    d.rectangle([12, 30, 16, 34], fill=sh)
    d.rectangle([15, 33, 16, 34], fill=acc)
    d.rectangle([17, 30, 22, 34], fill=sh)
    d.rectangle([21, 33, 22, 34], fill=acc)
    d.line([(17, 30), (20, 30)], fill=acc)
    return im


def _draw_topdown_hero(sh, base, acc, hi) -> Image.Image:
    """32x32 3/4 top-down RPG hero facing down (symmetric): rounded hair, face, tunic, arms, feet."""
    im = Image.new("RGBA", (32, 32), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    # Drawn as the left half, then mirrored onto the right half around x = 15.5.
    # Rounded hair volume + fringe
    d.ellipse([8, 2, 23, 15], fill=sh)
    d.rectangle([11, 3, 15, 4], fill=base)
    d.point((10, 5), fill=base)
    # Face highlight with eyes and cheek shading
    d.rectangle([10, 8, 15, 13], fill=hi)
    d.rectangle([10, 7, 11, 8], fill=sh)
    d.rectangle([12, 9, 13, 10], fill=sh)
    d.point((10, 12), fill=acc)
    # Tunic torso with collar and belt
    d.rectangle([10, 14, 15, 23], fill=base)
    d.rectangle([13, 14, 15, 15], fill=acc)
    d.rectangle([10, 20, 15, 21], fill=acc)
    d.point((15, 20), fill=hi)
    d.line([(10, 15), (10, 23)], fill=sh)
    # Side arm with a hand at the hip
    d.rectangle([7, 15, 9, 21], fill=base)
    d.line([(7, 15), (7, 21)], fill=sh)
    d.rectangle([7, 22, 9, 23], fill=hi)
    # Leg + planted foot
    d.rectangle([11, 24, 14, 27], fill=sh)
    d.rectangle([10, 27, 14, 29], fill=base)
    d.line([(10, 29), (14, 29)], fill=sh)
    left = im.crop((0, 0, 16, 32))
    im.paste(left.transpose(Image.FLIP_LEFT_RIGHT), (16, 0))
    return im


def _draw_portrait_bust(sh, base, acc, hi) -> Image.Image:
    """64x64 head-and-shoulders dialogue portrait: shoulders/collar, neck, face, hair volume."""
    im = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    # Shoulders + garment filling the bottom of the frame
    d.polygon([(4, 62), (7, 52), (14, 47), (24, 44), (40, 44), (50, 47), (57, 52), (59, 62)], fill=base)
    d.polygon([(4, 62), (7, 52), (14, 47), (20, 46), (16, 62)], fill=sh)
    d.line([(44, 47), (52, 50), (56, 55)], fill=acc)
    # Neck with a shadow under the jaw
    d.rectangle([27, 37, 36, 46], fill=hi)
    d.rectangle([27, 37, 36, 40], fill=acc)
    # Open V collar + trim
    d.polygon([(24, 44), (32, 54), (40, 44), (37, 44), (32, 50), (27, 44)], fill=acc)
    d.polygon([(27, 44), (32, 50), (37, 44)], fill=hi)
    d.line([(31, 54), (31, 61)], fill=sh)
    d.point((32, 57), fill=acc)
    # Hair volume behind the head, with side locks framing the face
    d.ellipse([14, 4, 49, 30], fill=sh)
    d.polygon([(14, 16), (20, 16), (21, 34), (16, 39), (13, 28)], fill=sh)
    d.polygon([(43, 16), (49, 16), (50, 28), (47, 39), (42, 34)], fill=sh)
    # Face oval with a shaded crescent on the far side
    d.ellipse([19, 12, 44, 41], fill=acc)
    d.ellipse([21, 12, 44, 41], fill=hi)
    # Fringe with a jagged lower edge, lit strands on the crown
    d.polygon([(19, 20), (22, 14), (26, 18), (30, 13), (34, 18), (38, 13), (41, 17), (44, 20), (44, 10), (19, 10)], fill=sh)
    d.line([(21, 8), (29, 6)], fill=base)
    d.line([(34, 6), (42, 8)], fill=base)
    d.line([(17, 13), (19, 9)], fill=base)
    d.point((46, 12), fill=base)
    # Eyes with glints, brows, nose shading and mouth
    for ex in (25, 35):
        d.line([(ex - 1, 22), (ex + 3, 22)], fill=sh)
        d.rectangle([ex, 25, ex + 3, 27], fill=sh)
        d.point((ex + 1, 25), fill=hi)
    d.line([(32, 28), (33, 31)], fill=acc)
    d.line([(29, 35), (34, 35)], fill=sh)
    return im


def _iso_diamond(cx: int, top: int, hh: int) -> list[tuple[int, int, int]]:
    """Rows of a pixel-exact 2:1 dimetric diamond: [(y, x0, x1)] with 4px width growth per row.

    The diamond is `4 * hh` px wide and `2 * hh` rows tall, centred between columns cx-1 and cx.
    """
    rows = []
    for k in range(hh):
        rows.append((top + k, cx - 2 * k - 2, cx + 2 * k + 1))
    for k in range(hh):
        rows.append((top + hh + k, cx - 2 * (hh - 1 - k) - 2, cx + 2 * (hh - 1 - k) + 1))
    return rows


def _iso_prism(d: ImageDraw.ImageDraw, cx: int, top: int, hh: int, height: int, top_fill, left_fill, right_fill) -> dict[int, int]:
    """Draw a 2:1 dimetric box (top diamond + two vertical faces); returns {column: lowest top-face row}."""
    bottom: dict[int, int] = {}
    for y, x0, x1 in _iso_diamond(cx, top, hh):
        d.line([(x0, y), (x1, y)], fill=top_fill)
        for x in range(x0, x1 + 1):
            bottom[x] = max(bottom.get(x, y), y)
    for x, yb in bottom.items():
        d.line([(x, yb + 1), (x, yb + height)], fill=left_fill if x < cx else right_fill)
    return bottom


def _draw_isometric_block(sh, base, acc, hi) -> Image.Image:
    """64x64 2:1 dimetric cube/building: highlight top diamond, base left face, shadow right face."""
    im = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    cx, top, hh, height = 32, 4, 14, 26
    bottom = _iso_prism(d, cx, top, hh, height, hi, base, sh)
    # Front rim of the top face + inset roof slab
    for x, yb in bottom.items():
        d.point((x, yb), fill=acc)
    for y, x0, x1 in _iso_diamond(cx, top + 5, hh - 5):
        d.line([(x0, y), (x1, y)], fill=acc)
    for y, x0, x1 in _iso_diamond(cx, top + 6, hh - 6):
        d.line([(x0, y), (x1, y)], fill=hi)
    # Face details drawn per column so they follow the 2:1 face slope
    for x, yb in bottom.items():
        if 11 <= x <= 18:  # door on the left face
            d.line([(x, yb + 12), (x, yb + height - 1)], fill=sh)
        if 22 <= x <= 27:  # window on the left face
            d.line([(x, yb + 5), (x, yb + 10)], fill=acc)
        if 37 <= x <= 42 or 49 <= x <= 54:  # windows on the right face
            d.line([(x, yb + 5), (x, yb + 10)], fill=base)
        if x in (cx - 1, cx):  # lit front vertical edge
            d.line([(x, yb + 1), (x, yb + height)], fill=acc if x < cx else base)
    return im


def _draw_isometric_tower(sh, base, acc, hi) -> Image.Image:
    """64x80 tall 2:1 dimetric tower with arrow slits, a door, overhanging eaves and a peaked roof."""
    im = Image.new("RGBA", (64, 80), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    cx, top, hh, height = 32, 30, 9, 30
    bottom = _iso_prism(d, cx, top, hh, height, base, base, sh)
    for x, yb in bottom.items():
        if 20 <= x <= 22 or 41 <= x <= 43:  # arrow slits
            d.line([(x, yb + 7), (x, yb + 14)], fill=sh if x < cx else base)
        if 25 <= x <= 29:  # arched door
            d.line([(x, yb + 20 - (1 if x in (26, 27, 28) else 0)), (x, yb + height - 1)], fill=sh)
        if x in (cx - 1, cx):
            d.line([(x, yb + 1), (x, yb + height)], fill=acc if x < cx else base)
    # Overhanging peaked roof: left face highlight, right face accent, shaded eave line
    apex, ry, rw, rh = (cx, 6), 38, 22, 11
    left_v, front_v, right_v = (cx - rw, ry), (cx, ry + rh), (cx + rw - 1, ry)
    d.polygon([apex, left_v, (cx - 1, ry + rh)], fill=hi)
    d.polygon([apex, front_v, right_v], fill=acc)
    d.line([left_v, (cx - 1, ry + rh)], fill=acc)
    d.line([front_v, right_v], fill=base)
    d.line([apex, (cx - 1, ry + rh)], fill=hi)
    # Finial spike on the apex
    d.rectangle([cx - 1, 2, cx, 6], fill=hi)
    d.point((cx, 3), fill=acc)
    return im


def _draw_mech_right(sh, base, acc, hi) -> Image.Image:
    """48x48 boxy bipedal mech facing right: cockpit visor, pauldrons, arm cannon, heavy legs."""
    im = Image.new("RGBA", (48, 48), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    # Antenna + cockpit head with a bright visor
    d.line([(20, 2), (20, 5)], fill=acc)
    d.rectangle([18, 5, 30, 13], fill=base)
    d.rectangle([18, 5, 20, 13], fill=sh)
    d.rectangle([24, 8, 30, 10], fill=hi)
    d.line([(24, 10), (30, 10)], fill=acc)
    d.line([(21, 5), (29, 5)], fill=acc)
    # Back shoulder pauldron + back arm (in shadow)
    d.rectangle([9, 14, 16, 21], fill=sh)
    d.line([(9, 14), (15, 14)], fill=acc)
    d.rectangle([10, 22, 14, 28], fill=sh)
    d.rectangle([9, 28, 14, 30], fill=base)
    # Hull with chest plate and vents
    d.rectangle([15, 13, 32, 28], fill=base)
    d.rectangle([15, 13, 17, 28], fill=sh)
    d.rectangle([19, 15, 28, 20], fill=acc)
    d.line([(20, 16), (27, 16)], fill=hi)
    for vy in (23, 25):
        d.line([(19, vy), (27, vy)], fill=sh)
    # Front pauldron
    d.rectangle([28, 14, 37, 20], fill=acc)
    d.line([(28, 14), (37, 14)], fill=hi)
    d.line([(37, 15), (37, 20)], fill=sh)
    # Arm cannon: forearm housing + barrel with a muzzle ring
    d.rectangle([31, 20, 37, 26], fill=base)
    d.line([(31, 26), (37, 26)], fill=sh)
    d.rectangle([38, 21, 43, 24], fill=sh)
    d.line([(38, 21), (43, 21)], fill=acc)
    d.rectangle([44, 20, 45, 25], fill=acc)
    # Pelvis
    d.rectangle([17, 28, 31, 31], fill=sh)
    d.line([(18, 29), (30, 29)], fill=base)
    # Back leg: thigh, knee joint, shin, wide foot
    d.polygon([(17, 31), (23, 31), (22, 37), (15, 37)], fill=sh)
    d.rectangle([14, 37, 20, 43], fill=base)
    d.rectangle([15, 37, 17, 38], fill=acc)
    d.rectangle([11, 43, 22, 45], fill=sh)
    d.line([(20, 44), (22, 44)], fill=acc)
    # Front leg (nearer, lit): thigh, knee cap, shin, wide foot
    d.polygon([(25, 31), (31, 31), (33, 37), (27, 37)], fill=base)
    d.rectangle([28, 36, 32, 38], fill=acc)
    d.rectangle([28, 39, 34, 43], fill=base)
    d.line([(34, 39), (34, 43)], fill=sh)
    d.rectangle([26, 43, 38, 45], fill=sh)
    d.line([(27, 43), (37, 43)], fill=acc)
    d.point((38, 45), fill=base)
    return im


def _draw_starfighter(sh, base, acc, hi) -> Image.Image:
    """32x32 top-down starfighter facing up (symmetric): nose, canopy, swept wings, twin thrusters."""
    im = Image.new("RGBA", (32, 32), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    # Left half, mirrored onto the right half around x = 15.5.
    # Swept wing with a lit leading edge and a wingtip cannon
    d.polygon([(13, 12), (4, 21), (4, 24), (13, 22)], fill=base)
    d.line([(13, 12), (4, 21)], fill=hi)
    d.line([(5, 24), (12, 22)], fill=sh)
    d.rectangle([3, 17, 4, 24], fill=acc)
    d.point((3, 16), fill=hi)
    # Thruster pod + exhaust glow
    d.rectangle([10, 21, 13, 26], fill=sh)
    d.line([(10, 21), (13, 21)], fill=base)
    d.rectangle([11, 27, 12, 27], fill=acc)
    d.point((11, 28), fill=hi)
    # Fuselage, nose cone and canopy
    d.rectangle([13, 8, 15, 25], fill=base)
    d.line([(13, 9), (13, 25)], fill=sh)
    d.polygon([(15, 2), (15, 8), (13, 8)], fill=acc)
    d.point((15, 2), fill=hi)
    d.rectangle([14, 9, 15, 13], fill=hi)
    d.point((14, 13), fill=sh)
    d.rectangle([14, 17, 15, 19], fill=acc)
    left = im.crop((0, 0, 16, 32))
    im.paste(left.transpose(Image.FLIP_LEFT_RIGHT), (16, 0))
    return im


# archetype -> (drawing function, mirror horizontally)
_DRAWERS = {
    "humanoid_right": (_draw_humanoid_right, False),
    "humanoid_left": (_draw_humanoid_right, True),
    "quadruped_left": (_draw_quadruped_left, False),
    "quadruped_right": (_draw_quadruped_left, True),
    "boss_quadruped_left": (_draw_boss_quadruped_left, False),
    "boss_quadruped_right": (_draw_boss_quadruped_left, True),
    "flyer": (_draw_flyer, False),
    "shrine": (_draw_shrine, False),
    "slime": (_draw_slime, False),
    "knight_right": (_draw_knight_right, False),
    "knight_left": (_draw_knight_right, True),
    "adventurer_right": (_draw_adventurer_right, False),
    "adventurer_left": (_draw_adventurer_right, True),
    "topdown_hero": (_draw_topdown_hero, False),
    "portrait_bust": (_draw_portrait_bust, False),
    "isometric_block": (_draw_isometric_block, False),
    "isometric_tower": (_draw_isometric_tower, False),
    "mech_right": (_draw_mech_right, False),
    "mech_left": (_draw_mech_right, True),
    "starfighter": (_draw_starfighter, False),
}


def make_draft_image(
    archetype: str,
    palette_path: str | None = None,
    size: tuple[int, int] | None = None,
) -> Image.Image:
    """Return a 1x archetype pose draft (RGBA, binary alpha) colored from palette_path."""
    if archetype not in ARCHETYPES:
        raise InputError(f"unknown archetype '{archetype}'; choose from {', '.join(ARCHETYPES)}")
    size = check_size(size)
    sh, base, acc, hi = _ramp_from_palette(palette_path)
    draw, mirror = _DRAWERS[archetype]
    im = draw(sh, base, acc, hi)
    if mirror:
        im = im.transpose(Image.FLIP_LEFT_RIGHT)
    if size is not None and im.size != tuple(size):
        im = im.resize(tuple(size), Image.NEAREST)
    return im


def make_draft(
    archetype: str,
    out_path: str,
    palette_path: str | None = None,
    size: tuple[int, int] | None = None,
) -> dict:
    """Create a 1x archetype pose draft colored from palette_path and save to out_path."""
    im = make_draft_image(archetype, palette_path, size)
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    im.save(out_path)
    return {"out": out_path, "archetype": archetype, "size": [im.width, im.height]}
