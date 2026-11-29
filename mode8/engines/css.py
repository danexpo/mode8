"""CSS engine writer: a sprite stylesheet plus a self-contained demo page.

Writes `<name>.css` and `<name>_demo.html` next to the atlas. The stylesheet needs no script::

    <link rel="stylesheet" href="hero.css">
    <div class="m8-hero m8-hero--idle"></div>        <!-- one static frame -->
    <div class="m8-hero m8-hero--anim-walk"></div>   <!-- a playing animation -->

`.m8-<slug>` is the base class (frame size, atlas background, nearest-neighbour scaling),
`.m8-<slug>--<frame>` selects one frame through `background-position`, and
`.m8-<slug>--anim-<animation>` plays `@keyframes m8-<slug>-<animation>` with a `steps(1, end)`
timing function, so frames snap with no interpolation. One-shot animations play once and hold their
last frame. Class names are lowercase `[a-z0-9_-]` slugs of the export / frame / animation names.

The demo page shows every frame at 1:1 CSS pixels (each in a `[data-frame]` element with no
padding, margin, border or background of its own) and every animation at 1:1 and magnified. Frame
and animation order follow the `pack_atlas` metadata, so both files are byte-for-byte deterministic.
"""
from __future__ import annotations

import html
import os
import re
from collections import Counter
from urllib.parse import quote

from ..errors import InputError
from .. import _fsio
from . import ExportContext

DEMO_BACKGROUND = "#20222c"
_DEMO_FRAME_CELL = 96
_DEMO_ANIM_CELL = 144
_DEMO_GAP = 8


def _frame_rects(ctx: ExportContext) -> dict[str, dict]:
    rects: dict[str, dict] = {}
    for fname, entry in (ctx.meta.get("frames") or {}).items():
        fr = entry["frame"]
        rects[str(fname)] = {k: int(fr[k]) for k in ("x", "y", "w", "h")}
    if not rects:
        raise InputError("css export needs at least one packed frame", param="inputs")
    return rects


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


def css_slug(text, fallback: str = "sprite") -> str:
    """Lowercase `[a-z0-9_-]` identifier fragment for `text` (`fallback` when nothing survives)."""
    return re.sub(r"[^a-z0-9_-]+", "-", str(text).lower()).strip("-") or fallback


def _unique(slug: str, used: set[str]) -> str:
    out, k = slug, 2
    while out in used:
        out, k = f"{slug}-{k}", k + 1
    used.add(out)
    return out


def _fmt(value: float) -> str:
    """Shortest plain decimal for `value` with at most four fractional digits."""
    return f"{value:.4f}".rstrip("0").rstrip(".")


def _position(rect: dict) -> str:
    return " ".join(f"-{v}px" if v else "0" for v in (rect["x"], rect["y"]))


def _plan(ctx: ExportContext) -> dict:
    """Resolve everything both output files share: rects, sizes, class names and animations."""
    rects = _frame_rects(ctx)
    prefix = f"m8-{css_slug(ctx.name)}"
    size = (ctx.meta.get("meta") or {}).get("size") or {}
    # The base class carries the most common frame size; other frames override width / height.
    base = Counter((r["w"], r["h"]) for r in rects.values()).most_common(1)[0][0]

    used: set[str] = set()
    frame_classes = {f: f"{prefix}--{_unique(css_slug(f, 'frame'), used)}" for f in rects}
    anims = _animations(ctx, list(rects))
    anim_classes: dict[str, str] = {}
    keyframes: dict[str, str] = {}
    used_anims: set[str] = set()
    for aname in anims:
        slug = _unique(css_slug(aname, "anim"), used_anims)
        keyframes[aname] = f"{prefix}-{slug}"
        # Animation classes share the `--` modifier namespace with frame classes.
        anim_classes[aname] = f"{prefix}--{_unique(f'anim-{slug}', used)}"
    return {
        "rects": rects,
        "prefix": prefix,
        "base": base,
        "atlas_size": (int(size.get("w", ctx.atlas.width)), int(size.get("h", ctx.atlas.height))),
        "image": os.path.basename(ctx.atlas_png),
        "frame_classes": frame_classes,
        "animations": anims,
        "anim_classes": anim_classes,
        "keyframes": keyframes,
    }


def _frame_decls(rect: dict, base: tuple[int, int], sized: bool) -> str:
    decls = []
    if sized or (rect["w"], rect["h"]) != base:
        decls += [f"width: {rect['w']}px;", f"height: {rect['h']}px;"]
    decls.append(f"background-position: {_position(rect)};")
    return " ".join(decls)


def render_css(ctx: ExportContext) -> str:
    """Return the stylesheet source for `ctx` (what `write` saves as `<name>.css`)."""
    return _render_css(_plan(ctx))


def _render_css(plan: dict) -> str:
    rects, prefix, base = plan["rects"], plan["prefix"], plan["base"]
    aw, ah = plan["atlas_size"]
    lines = [
        f"/* Generated by mode8: CSS sprites for .{prefix} */",
        f".{prefix} {{",
        "  display: inline-block;",
        f"  width: {base[0]}px;",
        f"  height: {base[1]}px;",
        # Percent-encoding leaves nothing that could end the quoted URL.
        f'  background-image: url("{quote(plan["image"])}");',
        "  background-repeat: no-repeat;",
        f"  background-size: {aw}px {ah}px;",
        "  image-rendering: crisp-edges;",  # fallback first: the last value the browser supports wins
        "  image-rendering: pixelated;",
        "}",
        "",
    ]
    for fname, cls in plan["frame_classes"].items():
        lines.append(f".{cls} {{ {_frame_decls(rects[fname], base, False)} }}")

    for aname, anim in plan["animations"].items():
        seq = [rects[f] for f in anim["frames"]]
        # A size set by one stop would otherwise stick for the rest of the cycle.
        sized = any((r["w"], r["h"]) != base for r in seq)
        n = len(seq)
        lines += ["", f"@keyframes {plan['keyframes'][aname]} {{"]
        for i, r in enumerate(seq):
            # The last frame also owns 100%, which is the state a one-shot animation holds.
            stops = f"{_fmt(i * 100 / n)}%" + (", 100%" if i == n - 1 else "")
            lines.append(f"  {stops} {{ {_frame_decls(r, base, sized)} }}")
        lines += [
            "}",
            f".{plan['anim_classes'][aname]} {{",
            f"  {_frame_decls(seq[0], base, sized)}",
            f"  animation-name: {plan['keyframes'][aname]};",
            f"  animation-duration: {_fmt(n * 1000 / anim['fps'])}ms;",
            "  animation-timing-function: steps(1, end);",
            f"  animation-iteration-count: {'infinite' if anim['loop'] else '1'};",
        ]
        if not anim["loop"]:
            lines.append("  animation-fill-mode: forwards;")
        lines.append("}")
    lines.append("")
    return "\n".join(lines)


def _demo_zoom(plan: dict) -> int:
    largest = max(max(r["w"], r["h"]) for r in plan["rects"].values())
    return 4 if largest <= 64 else 2 if largest <= 128 else 1


def render_demo(ctx: ExportContext) -> str:
    """Return the demo page source for `ctx` (what `write` saves as `<name>_demo.html`)."""
    return _render_demo(ctx, _plan(ctx))


def _render_demo(ctx: ExportContext, plan: dict) -> str:
    rects, prefix = plan["rects"], plan["prefix"]
    esc = html.escape
    zoom = _demo_zoom(plan)
    max_w = max(r["w"] for r in rects.values())
    # Fixed integer column widths keep every sprite on whole CSS pixels.
    frame_col = max(_DEMO_FRAME_CELL, max_w)
    anim_col = max(_DEMO_ANIM_CELL, max_w * zoom)
    title = esc(f"{ctx.name} - mode8 CSS sprites")
    lines = [
        "<!DOCTYPE html>",
        '<html lang="en">',
        "<head>",
        '<meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        f"<title>{title}</title>",
        f'<link rel="stylesheet" href="{esc(quote(f"{ctx.name}.css"))}">',
        "<style>",
        f"html {{ background-color: {DEMO_BACKGROUND}; color: #d8dae4; font: 12px/16px ui-monospace, monospace; }}",
        "body { margin: 16px; padding: 0; }",
        "h1, h2 { margin: 0 0 8px; padding: 0; font-size: 12px; line-height: 16px; }",
        "h2 { margin-top: 24px; color: #9a9db0; font-weight: normal; }",
        f".m8-demo-grid {{ display: grid; gap: 16px {_DEMO_GAP}px; justify-items: start; align-items: start; }}",
        f".m8-demo-frames {{ grid-template-columns: repeat(auto-fill, {frame_col}px); }}",
        f".m8-demo-anims {{ grid-template-columns: repeat(auto-fill, {anim_col}px); }}",
        ".m8-demo-cell { display: flex; flex-direction: column; align-items: flex-start; gap: 4px;"
        " width: 100%; margin: 0; padding: 0; }",
        ".m8-demo-cell > div { flex: none; margin: 0; padding: 0; border: 0; background-color: transparent; }",
        ".m8-demo-cell > figcaption { max-width: 100%; }",
        ".m8-demo-cell > figcaption > span { display: block; overflow: hidden; text-overflow: ellipsis;"
        " white-space: nowrap; }",
        ".m8-demo-cell > figcaption > span + span { color: #9a9db0; }",
        f".m8-demo-zoom {{ zoom: {zoom}; }}",
        "/* One-shot animations replay here so they stay visible; the stylesheet plays them once. */",
        ".m8-demo-loop { animation-iteration-count: infinite; }",
        "</style>",
        "</head>",
        "<body>",
        f"<h1>{title}</h1>",
        f"<h2>Frames ({len(rects)}), 1:1</h2>",
        '<div class="m8-demo-grid m8-demo-frames">',
    ]
    for fname, cls in plan["frame_classes"].items():
        lines += [
            '<figure class="m8-demo-cell">',
            f'<div class="{prefix} {cls}" data-frame="{esc(fname)}"></div>',
            f'<figcaption title="{esc(fname)}"><span>{esc(fname)}</span></figcaption>',
            "</figure>",
        ]
    lines.append("</div>")
    if plan["animations"]:
        scales = "1:1" + (f" and {zoom}x" if zoom > 1 else "")
        lines += [f"<h2>Animations ({len(plan['animations'])}), {scales}</h2>",
                  '<div class="m8-demo-grid m8-demo-anims">']
        for aname, anim in plan["animations"].items():
            classes = f"{prefix} {plan['anim_classes'][aname]}" + ("" if anim["loop"] else " m8-demo-loop")
            detail = esc(f"{len(anim['frames'])}f @ {_fmt(anim['fps'])} fps, {'loop' if anim['loop'] else 'once'}")
            lines += ['<figure class="m8-demo-cell">',
                      f'<div class="{classes}" data-anim="{esc(aname)}"></div>']
            if zoom > 1:
                lines.append(f'<div class="{classes} m8-demo-zoom" data-zoom="{zoom}"></div>')
            lines += [f'<figcaption title="{esc(aname)}"><span>{esc(aname)}</span><span>{detail}</span></figcaption>',
                      "</figure>"]
        lines.append("</div>")
    lines += ["</body>", "</html>", ""]
    return "\n".join(lines)


def write(ctx: ExportContext) -> dict:
    """Write `<name>.css` and `<name>_demo.html` into `ctx.out_dir` and return their report."""
    plan = _plan(ctx)
    css_path = os.path.join(ctx.out_dir, f"{ctx.name}.css")
    html_path = os.path.join(ctx.out_dir, f"{ctx.name}_demo.html")
    for path, text in ((css_path, _render_css(plan)), (html_path, _render_demo(ctx, plan))):
        _fsio.write_text(path, text)
    return {
        "stylesheet": css_path,
        "demo_html": html_path,
        "files": [css_path, html_path],
        "class_prefix": plan["prefix"],
        "frame_classes": dict(plan["frame_classes"]),
        "animations": list(plan["animations"]),
        "animation_classes": dict(plan["anim_classes"]),
        "keyframes": dict(plan["keyframes"]),
    }


__all__ = ["DEMO_BACKGROUND", "css_slug", "render_css", "render_demo", "write"]
