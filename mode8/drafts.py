"""mode8.drafts: Reusable 1x side-profile archetype pose drafts mapped to any non-black palette.

Gives coding agents clean, anatomically proportioned 1x pose drafts for FLUX.2 Klein 4B (`kleinedit`)
and ControlNet (`zctrl`) without needing to hand-code pixel silhouettes from scratch.
"""
from __future__ import annotations

import os
from PIL import Image, ImageDraw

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
}


def make_draft_image(
    archetype: str,
    palette_path: str | None = None,
    size: tuple[int, int] | None = None,
) -> Image.Image:
    """Return a 1x archetype pose draft (RGBA, binary alpha) colored from palette_path."""
    if archetype not in ARCHETYPES:
        raise ValueError(f"unknown archetype '{archetype}'; choose from {', '.join(ARCHETYPES)}")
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
