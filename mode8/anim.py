"""mode8.anim: Zero-boiling pixel-locked part-rigged sprite animator.

Takes ONE approved master sprite PNG and synthesizes smooth, consistent multi-frame animation
cycles by locking the exact master head/torso/palette pixels and articulating legs, capes, arms,
tails, and boss crests using proportional body-part bands (works on any sprite size without
manual pixel-map inspection), then re-inking a crisp 1px #000000 outer outline.
"""
from __future__ import annotations

import os
import pathlib

from PIL import Image, ImageDraw

from .lint import add_outer_outline

RIGS = ("humanoid", "quadruped", "boss_quadruped", "flyer")


def _strip_outline(im: Image.Image) -> Image.Image:
    im = im.convert("RGBA").copy()
    w, h = im.size
    px = im.load()
    for y in range(h):
        for x in range(w):
            if px[x, y][:3] == (0, 0, 0) or px[x, y][3] < 128:
                px[x, y] = (0, 0, 0, 0)
    return im


def _copy_region(src: Image.Image, dst: Image.Image, box: tuple[int, int, int, int], dx: int = 0, dy: int = 0) -> None:
    x0, y0, x1, y1 = box
    w, h = dst.size
    sp, dp = src.load(), dst.load()
    for y in range(max(0, y0), min(src.height, y1)):
        ny = y + dy
        if not (1 <= ny < h - 1):
            continue
        for x in range(max(0, x0), min(src.width, x1)):
            c = sp[x, y]
            if c[3] >= 128:
                nx = x + dx
                if 1 <= nx < w - 1:
                    dp[nx, ny] = c


def _shear_region(
    src: Image.Image,
    dst: Image.Image,
    box: tuple[int, int, int, int],
    y_pivot: int,
    shear_x: float,
    dx: int = 0,
    dy: int = 0,
) -> None:
    x0, y0, x1, y1 = box
    w, h = dst.size
    sp, dp = src.load(), dst.load()
    for y in range(max(0, y0), min(src.height, y1)):
        sx = int(round((y - y_pivot) * shear_x)) + dx
        ny = y + dy
        if not (1 <= ny < h - 1):
            continue
        for x in range(max(0, x0), min(src.width, x1)):
            c = sp[x, y]
            if c[3] >= 128:
                nx = x + sx
                if 1 <= nx < w - 1:
                    dp[nx, ny] = c


def _extract_accent_colors(core: Image.Image) -> tuple[tuple[int, int, int, int], ...]:
    """Extract sorted dark->bright colors directly from the master sprite for seamless articulated limbs."""
    counts: dict[tuple[int, int, int], int] = {}
    px = core.load()
    w, h = core.size
    for y in range(h):
        for x in range(w):
            r, g, b, a = px[x, y]
            if a >= 128 and (r, g, b) != (0, 0, 0):
                counts[(r, g, b)] = counts.get((r, g, b), 0) + 1
    cols = sorted(counts.keys(), key=lambda c: 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2])
    if not cols:
        cols = [(68, 12, 24), (200, 32, 16), (248, 184, 32), (252, 220, 196)]
    while len(cols) < 4:
        cols.append(cols[-1])
    return (
        (*cols[0], 255),
        (*cols[len(cols) // 3], 255),
        (*cols[(2 * len(cols)) // 3], 255),
        (*cols[-1], 255),
    )


def _anim_humanoid(master: Image.Image, facing: str = "right") -> dict[str, Image.Image]:
    """Generic proportional humanoid rig (canonicalized facing right, flipped back if facing left)."""
    flip = facing == "left"
    src = master.transpose(Image.FLIP_LEFT_RIGHT) if flip else master
    core = _strip_outline(src)
    w, h = core.size
    sh, base, acc, hi = _extract_accent_colors(core)

    # Proportional split coordinates (works for 24x32, 32x36, 48x48, etc.)
    y_neck = int(round(h * 0.33))
    y_hip = int(round(h * 0.69))
    x_cape = int(round(w * 0.40))
    x_mid = int(round(w * 0.53))
    x_arm = int(round(w * 0.72))

    def _walk(bob: int, cape_sh: float, ll: tuple[float, int, int], lr: tuple[float, int, int], arm_dy: int) -> Image.Image:
        f = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        _shear_region(core, f, (1, y_neck, x_cape, h - 4), y_pivot=y_neck, shear_x=cape_sh, dx=0, dy=bob)
        _shear_region(core, f, (max(1, x_cape - 4), y_hip, x_mid, h - 1), y_pivot=y_hip, shear_x=ll[0], dx=ll[1], dy=ll[2])
        _shear_region(core, f, (x_mid, y_hip, min(w - 1, x_arm + 3), h - 1), y_pivot=y_hip, shear_x=lr[0], dx=lr[1], dy=lr[2])
        _copy_region(core, f, (max(1, x_cape - 3), 1, x_arm + 1, y_hip + 1), dx=0, dy=bob)
        _copy_region(core, f, (x_arm, y_neck, w - 1, y_hip), dx=0, dy=bob + arm_dy)
        return add_outer_outline(f)

    w1 = _walk(0, -0.16, (-0.36, -1, 0), (+0.34, +1, 0), 0)
    w2 = _walk(-1, -0.05, (+0.12, +1, -1), (-0.10, -1, 0), 1)
    w3 = _walk(0, -0.20, (+0.40, +2, 0), (-0.38, -2, 0), -1)
    w4 = _walk(-1, -0.08, (-0.12, 0, 0), (+0.12, 0, -1), 0)

    # Jump: knees tucked up, cloak streaming horizontally back
    jmp = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    _shear_region(core, jmp, (1, y_neck, x_cape + 1, h - 5), y_pivot=y_neck, shear_x=-0.36, dx=-1, dy=-2)
    _shear_region(core, jmp, (max(1, x_cape - 4), y_hip, x_mid, h - 3), y_pivot=y_hip, shear_x=-0.24, dx=0, dy=-3)
    _shear_region(core, jmp, (x_mid, y_hip, min(w - 1, x_arm + 3), h - 3), y_pivot=y_hip, shear_x=+0.28, dx=1, dy=-4)
    _copy_region(core, jmp, (max(1, x_cape - 3), 1, x_arm + 1, y_hip + 1), dx=0, dy=-2)
    _copy_region(core, jmp, (x_arm, y_neck, w - 1, y_hip - 2), dx=0, dy=-3)
    jmp = add_outer_outline(jmp)

    # Windup: arm raised back over shoulder
    wu = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    _shear_region(core, wu, (1, y_neck, x_cape, h - 4), y_pivot=y_neck, shear_x=-0.10, dx=0, dy=0)
    _shear_region(core, wu, (max(1, x_cape - 4), y_hip, x_mid, h - 1), y_pivot=y_hip, shear_x=-0.28, dx=-1, dy=0)
    _shear_region(core, wu, (x_mid, y_hip, min(w - 1, x_arm + 3), h - 1), y_pivot=y_hip, shear_x=+0.22, dx=1, dy=0)
    _copy_region(core, wu, (max(1, x_cape - 3), 1, x_arm + 1, y_hip + 1), dx=0, dy=0)
    d = ImageDraw.Draw(wu)
    d.line([(x_cape, y_neck + 1), (max(4, x_cape - 5), max(4, y_neck - 3)), (max(3, x_cape - 7), max(4, y_neck - 3))], fill=base, width=3)
    d.rectangle([max(2, x_cape - 8), max(3, y_neck - 4), max(4, x_cape - 6), max(5, y_neck - 2)], fill=hi)
    d.line([(max(3, x_cape - 7), max(5, y_neck - 2)), (max(2, x_cape - 9), y_neck + 4), (max(2, x_cape - 8), y_hip - 2)], fill=acc, width=2)
    wu = add_outer_outline(wu)

    # Attack lunge: arm extended horizontally forward
    atk = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    _shear_region(core, atk, (1, y_neck, x_cape, h - 4), y_pivot=y_neck, shear_x=-0.26, dx=-1, dy=1)
    _shear_region(core, atk, (max(1, x_cape - 4), y_hip, x_mid, h - 1), y_pivot=y_hip, shear_x=-0.38, dx=-2, dy=0)
    _shear_region(core, atk, (x_mid, y_hip, min(w - 1, x_arm + 3), h - 1), y_pivot=y_hip, shear_x=+0.34, dx=2, dy=0)
    _copy_region(core, atk, (max(1, x_cape - 3), 1, x_arm + 1, y_hip + 1), dx=1, dy=1)
    d2 = ImageDraw.Draw(atk)
    ay = y_neck + 2
    d2.rectangle([x_arm - 2, ay, w - 4, ay + 3], fill=base)
    d2.rectangle([x_arm - 2, ay + 2, w - 5, ay + 3], fill=sh)
    d2.rectangle([w - 4, ay, w - 2, ay + 3], fill=hi)
    atk = add_outer_outline(atk)

    # Hurt recoil
    hrt = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    _shear_region(core, hrt, (1, y_neck, x_cape, h - 4), y_pivot=y_neck, shear_x=+0.10, dx=-1, dy=-1)
    _shear_region(core, hrt, (max(1, x_cape - 4), y_hip, x_mid, h - 2), y_pivot=y_hip, shear_x=-0.15, dx=0, dy=-2)
    _shear_region(core, hrt, (x_mid, y_hip, min(w - 1, x_arm + 3), h - 2), y_pivot=y_hip, shear_x=+0.25, dx=1, dy=-2)
    _copy_region(core, hrt, (max(1, x_cape - 3), 1, x_arm + 1, y_hip + 1), dx=-1, dy=-1)
    _copy_region(core, hrt, (x_arm, y_neck, w - 1, y_hip - 2), dx=-1, dy=-3)
    hrt = add_outer_outline(hrt)

    frames = {"walk1": w1, "walk2": w2, "walk3": w3, "walk4": w4, "jump": jmp, "windup": wu, "attack": atk, "hurt": hrt}
    if flip:
        frames = {k: v.transpose(Image.FLIP_LEFT_RIGHT) for k, v in frames.items()}
    return frames


def _anim_quadruped(master: Image.Image, facing: str = "left") -> dict[str, Image.Image]:
    """Generic proportional quadruped rig (canonicalized facing left)."""
    flip = facing == "right"
    src = master.transpose(Image.FLIP_LEFT_RIGHT) if flip else master
    core = _strip_outline(src)
    w, h = core.size
    y_leg = int(round(h * 0.61))
    x_fl = int(round(w * 0.36))
    x_fr = int(round(w * 0.50))
    x_br = int(round(w * 0.78))
    x_tail = int(round(w * 0.85))

    def _gallop(bdy: int, tdy: int, fl, fr, bl, br) -> Image.Image:
        f = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        _shear_region(core, f, (x_fl, y_leg, x_fr, h - 1), y_pivot=y_leg, shear_x=fr[0], dx=fr[1], dy=fr[2])
        _shear_region(core, f, (x_fr, y_leg, x_br, h - 1), y_pivot=y_leg, shear_x=br[0], dx=br[1], dy=br[2])
        _shear_region(core, f, (1, y_leg, x_fl + 1, h - 1), y_pivot=y_leg, shear_x=fl[0], dx=fl[1], dy=fl[2])
        _shear_region(core, f, (x_br, y_leg - 1, w - 1, h - 1), y_pivot=y_leg - 1, shear_x=bl[0], dx=bl[1], dy=bl[2])
        _copy_region(core, f, (1, 1, x_tail + 1, y_leg + 1), dx=0, dy=bdy)
        _copy_region(core, f, (x_tail, 1, w - 1, y_leg), dx=0, dy=bdy + tdy)
        return add_outer_outline(f)

    r1 = _gallop(-1, 1, (-0.52, -2, -1), (-0.24, -1, 0), (+0.42, +1, -1), (+0.20, 0, 0))
    r2 = _gallop(0, 0, (+0.24, +1, 0), (+0.38, +2, 0), (-0.34, -2, 0), (-0.20, -1, 0))
    r3 = _gallop(0, -1, (+0.42, +2, -1), (+0.10, 0, 0), (-0.42, -2, -1), (-0.10, 0, 0))
    r4 = _gallop(-1, 0, (-0.34, -1, -2), (-0.14, 0, -1), (+0.34, +1, -2), (+0.14, 0, -1))
    frames = {"run1": r1, "run2": r2, "run3": r3, "run4": r4}
    if flip:
        frames = {k: v.transpose(Image.FLIP_LEFT_RIGHT) for k, v in frames.items()}
    return frames


def _anim_boss_quadruped(master: Image.Image, facing: str = "left") -> dict[str, Image.Image]:
    """Generic proportional boss quadruped rig (idle breath + 4-frame lowered-head gallop + rear-up cast)."""
    flip = facing == "right"
    src = master.transpose(Image.FLIP_LEFT_RIGHT) if flip else master
    core = _strip_outline(src)
    w, h = core.size
    y_head = int(round(h * 0.50))
    y_body0 = int(round(h * 0.42))
    y_leg = int(round(h * 0.65))
    x_head = int(round(w * 0.52))
    x_torso0 = int(round(w * 0.30))
    x_fl = int(round(w * 0.36))
    x_fr = int(round(w * 0.51))
    x_br = int(round(w * 0.72))

    def _pose(hdx: int, hdy: int, bdy: int, fl, fr, br, bl) -> Image.Image:
        f = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        _shear_region(core, f, (x_fl, y_leg, x_fr, h - 1), y_pivot=y_leg, shear_x=fr[0], dx=fr[1], dy=fr[2])
        _shear_region(core, f, (x_fr, y_leg, x_br, h - 1), y_pivot=y_leg, shear_x=br[0], dx=br[1], dy=br[2])
        _shear_region(core, f, (1, y_leg - 1, x_fl + 1, h - 1), y_pivot=y_leg - 1, shear_x=fl[0], dx=fl[1], dy=fl[2])
        _shear_region(core, f, (x_br, y_leg - 1, w - 1, h - 1), y_pivot=y_leg - 1, shear_x=bl[0], dx=bl[1], dy=bl[2])
        _copy_region(core, f, (x_torso0, y_body0, w - 1, y_leg + 3), dx=0, dy=bdy)
        if hdy != 0:
            _copy_region(core, f, (int(w * 0.22), int(h * 0.36), int(w * 0.45), int(h * 0.56)), dx=hdx // 2, dy=hdy // 2)
        _copy_region(core, f, (1, 1, x_head, y_head), dx=hdx, dy=hdy)
        return add_outer_outline(f)

    sc = max(1.0, h / 72.0)
    d6 = int(round(6 * sc))
    d7 = int(round(7 * sc))
    d8 = int(round(8 * sc))
    frames = {
        "breath": _pose(0, -1, -1, (0, 0, 0), (0, 0, 0), (0, 0, 0), (0, 0, 0)),
        "charge1": _pose(-3, d6, 1, (-0.30, -2, -2), (0, 0, 0), (0, 0, 0), (+0.15, +1, 0)),
        "charge2": _pose(-4, d7, -1, (-0.42, -3, -3), (-0.18, -1, -1), (+0.22, +1, -1), (+0.38, +2, -2)),
        "charge3": _pose(-4, d8, 1, (+0.22, +2, 0), (+0.32, +2, 0), (-0.28, -2, 0), (-0.20, -1, 0)),
        "charge4": _pose(-3, d6, 0, (+0.36, +3, -1), (+0.10, +1, 0), (-0.35, -2, -2), (-0.15, -1, -1)),
        "cast": _pose(1, -3, -2, (-0.28, -2, -5), (-0.12, -1, -3), (+0.08, 0, 0), (+0.12, +1, 0)),
    }
    if flip:
        frames = {k: v.transpose(Image.FLIP_LEFT_RIGHT) for k, v in frames.items()}
    return frames


def _anim_flyer(master: Image.Image) -> dict[str, Image.Image]:
    """2-frame hover bob + bright flare variant for floating/hanging sprites."""
    core = _strip_outline(master)
    w, h = core.size
    _, _, acc, hi = _extract_accent_colors(core)

    bob = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    _copy_region(core, bob, (1, 1, w - 1, h - 1), dx=0, dy=-1)
    bob = add_outer_outline(bob)

    flare = master.convert("RGBA").copy()
    px = flare.load()
    for y in range(h // 3, (2 * h) // 3):
        for x in range(w // 3, (2 * w) // 3):
            if px[x, y][3] >= 128 and px[x, y][:3] == acc[:3]:
                px[x, y] = hi
    return {"bob": bob, "flare": flare}


def animate_sprite(
    master_path: str,
    rig: str,
    out_dir: str,
    prefix: str | None = None,
    facing: str | None = None,
    sheet_path: str | None = None,
) -> dict:
    """Generate pixel-locked animation frames from a single master sprite PNG."""
    if rig not in RIGS:
        raise ValueError(f"unknown rig '{rig}'; choose from {', '.join(RIGS)}")
    mp = pathlib.Path(master_path)
    master = Image.open(mp).convert("RGBA")
    stem = prefix or mp.stem
    os.makedirs(out_dir, exist_ok=True)

    if rig == "humanoid":
        frames = _anim_humanoid(master, facing=facing or "right")
    elif rig == "quadruped":
        frames = _anim_quadruped(master, facing=facing or "left")
    elif rig == "boss_quadruped":
        frames = _anim_boss_quadruped(master, facing=facing or "left")
    else:
        frames = _anim_flyer(master)

    written: list[str] = []
    for suffix, im in frames.items():
        fp = os.path.join(out_dir, f"{stem}_{suffix}.png")
        im.save(fp)
        written.append(fp)

    if sheet_path:
        items = [(stem, master)] + [(f"{stem}_{k}", v) for k, v in frames.items()]
        sc = 3 if max(master.size) <= 44 else 2
        pad = 10
        cw = master.width * sc + 6
        ch = master.height * sc + 6
        sheet = Image.new("RGB", (pad + len(items) * (cw + pad), pad + ch + 28 + pad), (16, 18, 28))
        dr = ImageDraw.Draw(sheet)
        x = pad
        for lbl, im in items:
            dr.text((x, pad), lbl, fill=(215, 225, 245))
            box = Image.new("RGBA", (cw, ch), (8, 8, 24, 255))
            z = im.resize((im.width * sc, im.height * sc), Image.NEAREST)
            box.alpha_composite(z, (3, ch - z.height - 2))
            dr.rectangle([x - 1, pad + 17, x + cw, pad + 18 + ch], outline=(55, 62, 92))
            sheet.paste(box.convert("RGB"), (x, pad + 18))
            x += cw + pad
        os.makedirs(os.path.dirname(os.path.abspath(sheet_path)), exist_ok=True)
        sheet.save(sheet_path)

    return {"master": master_path, "rig": rig, "frames": written, "sheet": sheet_path}
