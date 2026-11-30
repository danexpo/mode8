"""PixiJS engine writer: a Spritesheet JSON describing the packed atlas.

Writes `<name>_pixi.json` next to the atlas. The file follows the PixiJS Spritesheet layout
(`frames`, `animations`, `meta`), so it loads unchanged in PixiJS v7 and v8::

    const sheet = await Assets.load("hero_pixi.json");   // or new Spritesheet(texture, data).parse()
    const walk = new AnimatedSprite(sheet.animations.walk);
    walk.animationSpeed = sheet.data.meta.mode8.animations.walk.fps / 60;

Every frame carries a normalized `anchor` derived from the shared feet pivot, so sprites built from
the sheet stand on their feet without extra code. `animations` lists frame names in playback order;
the per-animation `fps` / `loop` (which the Spritesheet format has no slot for) live under
`meta.mode8`, with `durations` (each frame's length in ticks of that fps) when a frame is held longer:
``new AnimatedSprite(list.map((texture, i) => ({texture, time: 1000 * durations[i] / fps})))``. Frame and animation order follow the `pack_atlas` metadata, so the output is
byte-for-byte deterministic.
"""
from __future__ import annotations

import os

from ..errors import InputError
from .. import _fsio
from . import ExportContext, clamped_frames, context_animations, frame_anchor


def _frame_rects(ctx: ExportContext) -> dict[str, dict]:
    rects: dict[str, dict] = {}
    for fname, entry in (ctx.meta.get("frames") or {}).items():
        fr = entry["frame"]
        rects[str(fname)] = {k: int(fr[k]) for k in ("x", "y", "w", "h")}
    if not rects:
        raise InputError("pixi export needs at least one packed frame", param="inputs")
    return rects


def _num(value):
    f = float(value)
    return int(f) if f.is_integer() else f


def _animations(ctx: ExportContext, known: list[str]) -> dict[str, dict]:
    """:func:`mode8.engines.context_animations` (frames, fps, loop and per-frame ticks)."""
    return context_animations(ctx, known)


def _anchor(ctx: ExportContext, rect: dict) -> dict:
    """Normalized `[0..1]` anchor of the shared pivot inside one frame (`pivot.x / w`, `pivot.y / h`,
    frames top-left aligned and clamped into the frame -- see `ExportContext`); bottom-centre when
    the context carries no pivot."""
    ax, ay = frame_anchor(ctx, rect["w"], rect["h"])
    return {"x": round(ax, 6), "y": round(ay, 6)}


def build(ctx: ExportContext) -> dict:
    """Return the Spritesheet data for `ctx` as a plain dict (what `write` serializes)."""
    rects = _frame_rects(ctx)
    anims = _animations(ctx, list(rects))
    size = (ctx.meta.get("meta") or {}).get("size") or {}

    frames: dict[str, dict] = {}
    for fname, r in rects.items():
        frames[fname] = {
            "frame": dict(r),
            "rotated": False,
            "trimmed": False,
            "spriteSourceSize": {"x": 0, "y": 0, "w": r["w"], "h": r["h"]},
            "sourceSize": {"w": r["w"], "h": r["h"]},
            "anchor": _anchor(ctx, r),
        }
    return {
        "frames": frames,
        "animations": {aname: list(anim["frames"]) for aname, anim in anims.items()},
        "meta": {
            "app": "mode8",
            "format": "RGBA8888",
            "image": os.path.basename(ctx.atlas_png),
            "size": {"w": int(size.get("w", ctx.atlas.width)), "h": int(size.get("h", ctx.atlas.height))},
            "scale": "1",
            "mode8": {
                "fps": _num(ctx.fps),
                "pivot": [int(v) for v in ctx.pivot] if ctx.pivot is not None else None,
                "animations": {a: {"fps": anim["fps"], "loop": anim["loop"],
                                   **({"durations": anim["ticks"]} if any(t != 1 for t in anim["ticks"]) else {})}
                               for a, anim in anims.items()},
            },
        },
    }


def write(ctx: ExportContext) -> dict:
    """Write `<name>_pixi.json` into `ctx.out_dir` and return its report."""
    data = build(ctx)
    path = os.path.join(ctx.out_dir, f"{ctx.name}_pixi.json")
    _fsio.write_json(path, data)
    return {
        "spritesheet_json": path,
        "files": [path],
        "frame_count": len(data["frames"]),
        "animations": list(data["animations"]),
        "pivot_clamped": clamped_frames(ctx),
    }


__all__ = ["build", "write"]
