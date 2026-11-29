"""Phaser 3 engine writer: Animation Manager JSON for the packed atlas.

Writes two files next to the shared atlas PNG:

* `<name>_phaser_atlas.json` -- the shared TexturePacker JSON-hash atlas (`<name>_atlas.json`)
  plus a per-frame normalized `anchor` `{x, y}` derived from the feet pivot (`frame_anchor`).
  Phaser 3's JSON-hash parser turns `anchor` into the frame's custom pivot (`customPivot`,
  `pivotX`, `pivotY`), so sprites built from it stand on their feet instead of using the default
  centre origin. The shared `<name>_atlas.json` itself is left untouched (byte-identical to the
  default `atlas` export).
* `<name>_phaser_anims.json` -- Animation Manager JSON, loadable with `this.load.animation`
  (or `this.anims.fromJSON(data)`)::

    preload() {
      this.load.atlas("hero", "hero_atlas.png", "hero_phaser_atlas.json");
      this.load.animation("hero_anims", "hero_phaser_anims.json");
    }
    create() {
      this.add.sprite(160, 120, "hero").play("hero_walk");
    }

The texture key is the export name and every animation key is `<name>_<animation>`. Looping
animations repeat forever (`repeat: -1`); one-shot animations play once (`repeat: 0`). Animation
order follows the `pack_atlas` metadata, so the output is byte-for-byte deterministic.
"""
from __future__ import annotations

import copy
import os

from ..errors import InputError
from .. import _fsio
from . import ExportContext, clamped_frames, frame_anchor


def _num(value):
    f = float(value)
    return int(f) if f.is_integer() else f


def _animations(ctx: ExportContext, known: list[str]) -> dict[str, dict]:
    """`{name: {"frames", "fps", "loop"}}` from the context, else the atlas metadata, else its
    Aseprite-style `frameTags`; frames the atlas does not contain are dropped."""
    out: dict[str, dict] = {}
    source = ctx.animations or ctx.meta.get("animations")
    if source:
        have = set(known)
        for aname, anim in source.items():
            spec = anim if isinstance(anim, dict) else {"frames": anim}
            seq = [str(f) for f in (spec.get("frames") or []) if str(f) in have]
            if seq:
                out[str(aname)] = {"frames": seq, "fps": _num(spec.get("fps", ctx.fps)),
                                   "loop": bool(spec.get("loop", True))}
        return out
    for tag in (ctx.meta.get("meta") or {}).get("frameTags") or []:
        seq = known[int(tag["from"]) : int(tag["to"]) + 1]
        if tag.get("direction") == "reverse":
            seq = seq[::-1]
        if seq:
            out[str(tag["name"])] = {"frames": seq, "fps": _num(ctx.fps), "loop": True}
    return out


def build(ctx: ExportContext) -> dict:
    """Return the Animation Manager data for `ctx` as a plain dict (what `write` serializes)."""
    known = [str(n) for n in (ctx.meta.get("frames") or {})]
    if not known:
        raise InputError("phaser export needs at least one packed frame", param="inputs")
    anims = []
    for aname, anim in _animations(ctx, known).items():
        anims.append({
            "key": f"{ctx.name}_{aname}",
            "type": "frame",
            "frames": [{"key": ctx.name, "frame": f} for f in anim["frames"]],
            "frameRate": anim["fps"],
            "repeat": -1 if anim["loop"] else 0,
        })
    return {"anims": anims, "globalTimeScale": 1}


def build_atlas(ctx: ExportContext) -> dict:
    """The shared JSON-hash atlas with a normalized per-frame `anchor` (Phaser's custom pivot)."""
    atlas = copy.deepcopy(ctx.meta)
    frames = atlas.get("frames") or {}
    if not frames:
        raise InputError("phaser export needs at least one packed frame", param="inputs")
    for entry in frames.values():
        fr = entry["frame"]
        ax, ay = frame_anchor(ctx, int(fr["w"]), int(fr["h"]))
        entry["anchor"] = {"x": round(ax, 6), "y": round(ay, 6)}
    return atlas


def _dump(path: str, data: dict) -> None:
    _fsio.write_json(path, data)


def write(ctx: ExportContext) -> dict:
    """Write `<name>_phaser_atlas.json` + `<name>_phaser_anims.json` and return the report."""
    data = build(ctx)
    atlas_path = os.path.join(ctx.out_dir, f"{ctx.name}_phaser_atlas.json")
    path = os.path.join(ctx.out_dir, f"{ctx.name}_phaser_anims.json")
    _dump(atlas_path, build_atlas(ctx))
    _dump(path, data)
    return {
        "atlas_json": atlas_path,
        "anims_json": path,
        "files": [atlas_path, path],
        "animations": [a["key"] for a in data["anims"]],
        "pivot_clamped": clamped_frames(ctx),
    }


__all__ = ["build", "build_atlas", "write"]
