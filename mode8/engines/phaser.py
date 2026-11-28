"""Phaser 3 engine writer: Animation Manager JSON for the packed atlas.

The atlas JSON that `export_sprites` always writes for engine formats (`<name>_atlas.json`,
TexturePacker JSON-hash) is already what Phaser's atlas loader expects, so this writer reuses it and
only adds `<name>_phaser_anims.json`, loadable with `this.anims.fromJSON(data)`::

    preload() {
      this.load.atlas("hero", "hero_atlas.png", "hero_atlas.json");
      this.load.json("hero_anims", "hero_phaser_anims.json");
    }
    create() {
      this.anims.fromJSON(this.cache.json.get("hero_anims"));
      this.add.sprite(160, 120, "hero").play("hero_walk");
    }

The texture key is the export name and every animation key is `<name>_<animation>`. Looping
animations repeat forever (`repeat: -1`); one-shot animations play once (`repeat: 0`). Animation
order follows the `pack_atlas` metadata, so the output is byte-for-byte deterministic.
"""
from __future__ import annotations

import json
import os

from . import ExportContext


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
        raise ValueError("phaser export needs at least one packed frame")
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


def write(ctx: ExportContext) -> dict:
    """Write `<name>_phaser_anims.json` into `ctx.out_dir` and return its report."""
    data = build(ctx)
    path = os.path.join(ctx.out_dir, f"{ctx.name}_phaser_anims.json")
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(data, fh, indent=2)
        fh.write("\n")
    return {
        "json": path,
        "atlas_json": os.path.join(ctx.out_dir, f"{ctx.name}_atlas.json"),
        "files": [path],
        "animations": [a["key"] for a in data["anims"]],
    }


__all__ = ["build", "write"]
