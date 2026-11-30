"""mode8.engines: Pluggable multi-engine export seam.

`mode8.export.export_sprites` packs the atlas once and then hands every engine exporter the same
immutable `ExportContext`. Each engine lives in its own module (`mode8.engines.<fmt>`), imported
lazily on first use, and exposes::

    def write(ctx: ExportContext) -> dict
    def validate(ctx: ExportContext) -> None     # optional

returning a JSON-friendly report (conventionally including a `files` list of written paths).
`validate` (when an engine defines it) raises `ValueError` for inputs the engine would reject;
`export_sprites` runs it for every requested engine before writing any file, so a bad option or
an atlas that cannot be exported leaves `out_dir` untouched.
"""
from __future__ import annotations

from ..errors import InputError

import importlib
from dataclasses import dataclass

from PIL import Image

ENGINE_FORMATS = ("pixi", "phaser", "love2d", "css", "indexed", "unity")
EXPERIMENTAL_ENGINE_FORMATS = ("unity",)


@dataclass(frozen=True)
class ExportContext:
    """Everything an engine exporter needs, computed once by `export_sprites`.

    `atlas` / `atlas_png` / `meta` are the packed RGBA atlas, its written PNG path and its
    TexturePacker-style JSON hash (`frames`, `meta`, `animations`). `pivot` is the shared feet
    pivot `[x, y]` in sprite pixels (`y` is one past the last opaque row) -- the same pivot the
    Godot scene uses (`boxes.pivot_from_master` of `master`, else the `idle` frame, else the first
    frame). `palette` is the resolved RGB palette (only resolved when `indexed` is requested), or
    None. `options` carries engine-specific knobs such as `{"pixels_per_unit": 16}`.

    Pivot rule for frames of different sizes (see `frame_pivot`): like Godot's SpriteFrames /
    AnimatedSprite2D (`centered = false`, `offset = -pivot`), every frame is aligned at its own
    top-left corner, so the shared pivot is the same pixel `[x, y]` in each frame's own canvas.
    Engines that need a pivot *inside* the sprite (normalized anchors / Unity custom pivots) clamp
    it per frame to `[0, w] x [0, h]`, i.e. anchors to `[0, 1]`; frames whose pivot had to be
    clamped are listed by `clamped_frames`. Without a pivot, each frame uses its own bottom-centre
    `[w // 2, h]`.
    """

    name: str
    out_dir: str
    frames: dict[str, Image.Image]
    atlas: Image.Image
    atlas_png: str
    meta: dict
    animations: dict
    fps: int
    palette: list[tuple[int, int, int]] | None
    pivot: list[int] | None
    options: dict


def _check(fmt: str) -> str:
    if fmt not in ENGINE_FORMATS:
        raise InputError(f"unknown engine format {fmt!r}; choose from {', '.join(ENGINE_FORMATS)}", param="formats")
    return fmt


def is_experimental(fmt: str) -> bool:
    """True when `fmt` is an engine format whose output layout may still change."""
    return _check(fmt) in EXPERIMENTAL_ENGINE_FORMATS


def format_stability() -> dict[str, str]:
    """Map every engine format to `"stable"` or `"experimental"`."""
    return {f: "experimental" if f in EXPERIMENTAL_ENGINE_FORMATS else "stable" for f in ENGINE_FORMATS}


def frame_pivot(ctx: ExportContext, w: int, h: int) -> tuple[float, float]:
    """The pivot `(x, y)` in the pixels of one `w` x `h` frame, clamped into the frame.

    Frames are top-left aligned (as in the Godot export), so this is `ctx.pivot` clamped to
    `[0, w] x [0, h]`; bottom-centre `(w // 2, h)` when the context carries no pivot.
    """
    if ctx.pivot is None:
        return float(w // 2), float(h)
    px, py = float(ctx.pivot[0]), float(ctx.pivot[1])
    return min(max(px, 0.0), float(w)), min(max(py, 0.0), float(h))


def frame_anchor(ctx: ExportContext, w: int, h: int) -> tuple[float, float]:
    """`frame_pivot` normalized by the frame size: a top-left-origin anchor in `[0, 1]`."""
    px, py = frame_pivot(ctx, w, h)
    return (px / w if w else 0.5), (py / h if h else 1.0)


def clamped_frames(ctx: ExportContext) -> list[str]:
    """Names of packed frames whose shared pivot falls outside the frame and was clamped."""
    if ctx.pivot is None:
        return []
    px, py = float(ctx.pivot[0]), float(ctx.pivot[1])
    out = []
    for fname, entry in (ctx.meta.get("frames") or {}).items():
        w, h = int(entry["frame"]["w"]), int(entry["frame"]["h"])
        if not (0 <= px <= w and 0 <= py <= h):
            out.append(str(fname))
    return out


def _num(value):
    f = float(value)
    return int(f) if f.is_integer() else f


def context_animations(ctx: ExportContext, known: list[str]) -> dict[str, dict]:
    """`{name: {"frames", "fps", "loop", "ticks"}}` from the context, else the atlas metadata, else
    its Aseprite-style `frameTags`; frames the atlas does not contain are dropped (with their ticks).

    `ticks` is each frame's length in steps of the animation's fps (``animations[*].durations``,
    1 when absent): a 2 holds that frame twice as long.
    """
    out: dict[str, dict] = {}
    source = ctx.animations or ctx.meta.get("animations")
    if source:
        have = set(known)
        for aname, anim in source.items():
            spec = anim if isinstance(anim, dict) else {"frames": anim}
            raw = [str(f) for f in (spec.get("frames") or [])]
            dur = spec.get("durations") or [1] * len(raw)
            pairs = [(f, int(t)) for f, t in zip(raw, dur) if f in have]
            if pairs:
                out[str(aname)] = {"frames": [f for f, _ in pairs], "fps": _num(spec.get("fps", ctx.fps)),
                                   "loop": bool(spec.get("loop", True)), "ticks": [t for _, t in pairs]}
        return out
    for tag in (ctx.meta.get("meta") or {}).get("frameTags") or []:
        seq = known[int(tag["from"]) : int(tag["to"]) + 1]
        if tag.get("direction") == "reverse":
            seq = seq[::-1]
        if seq:
            out[str(tag["name"])] = {"frames": seq, "fps": _num(ctx.fps), "loop": True, "ticks": [1] * len(seq)}
    return out


def validate(fmt: str, ctx: ExportContext) -> None:
    """Run the engine's optional `validate(ctx)` hook (raises `ValueError`); writes nothing."""
    mod = importlib.import_module(f"{__name__}.{_check(fmt)}")
    check = getattr(mod, "validate", None)
    if check is not None:
        check(ctx)


def write(fmt: str, ctx: ExportContext) -> dict:
    """Lazy-import `mode8.engines.<fmt>` and return its `write(ctx)` report."""
    mod = importlib.import_module(f"{__name__}.{_check(fmt)}")
    out = mod.write(ctx)
    if not isinstance(out, dict):
        raise TypeError(f"engine {fmt!r} write() must return a dict, got {type(out).__name__}")
    # Every surface (CLI, MCP, Studio) reports the same stability tag for an engine.
    out.setdefault("stability", "experimental" if is_experimental(fmt) else "stable")
    return out


__all__ = [
    "ENGINE_FORMATS",
    "EXPERIMENTAL_ENGINE_FORMATS",
    "ExportContext",
    "clamped_frames",
    "context_animations",
    "format_stability",
    "frame_anchor",
    "frame_pivot",
    "is_experimental",
    "validate",
    "write",
]
