"""mode8.aseprite: Pure-Python Aseprite `.ase` / `.aseprite` reader & writer (no Aseprite install needed).

Implements the documented Aseprite binary file format:

  * 128-byte header (magic `0xA5E0`) and per-frame headers (magic `0xF1FA`) with durations,
  * layer chunks (`0x2004`), cel chunks (`0x2005`: raw, linked and zlib-compressed images),
  * palette chunks (`0x2019`, plus the legacy `0x0004` / `0x0011` chunks on read),
  * frame-tag chunks (`0x2018`) carrying animation names (`idle`, `walk`, ...),
  * color depths 32bpp RGBA and 8bpp Indexed (16bpp Grayscale is also understood on read).

The writer turns named frames (e.g. the output of `mode8 anim`) into an editable multi-layer
Aseprite document with one tag per animation; the reader composites every visible layer back
into RGBA frames so Aseprite-authored sources can flow into `mode8 lint` / `mode8 export`.
"""
from __future__ import annotations

import os
import re
import struct
import zlib

import numpy as np
from PIL import Image

from .errors import InputError
from .limits import MAX_FPS, check_int
from . import _fsio

HEADER_MAGIC = 0xA5E0
FRAME_MAGIC = 0xF1FA

CHUNK_OLD_PALETTE_256 = 0x0004
CHUNK_OLD_PALETTE_64 = 0x0011
CHUNK_LAYER = 0x2004
CHUNK_CEL = 0x2005
CHUNK_CEL_EXTRA = 0x2006
CHUNK_COLOR_PROFILE = 0x2007
CHUNK_TAGS = 0x2018
CHUNK_PALETTE = 0x2019
CHUNK_USER_DATA = 0x2020

CEL_RAW = 0
CEL_LINKED = 1
CEL_COMPRESSED = 2
CEL_TILEMAP = 3

LAYER_VISIBLE = 1
LAYER_EDITABLE = 2
LAYER_BACKGROUND = 8

LAYER_NORMAL = 0
LAYER_GROUP = 1
LAYER_TILEMAP = 2

TAG_DIRECTIONS = ("forward", "reverse", "pingpong", "pingpong_reverse")
COLOR_DEPTHS = (32, 16, 8)

# Frame name of the single untagged frame `write_aseprite_layers` writes: the importer's default
# untagged-frame name (`frame_00`), so a layered export re-imports under the same frame name.
LAYERED_FRAME_NAME = "frame_00"

# Tag colors cycled across animations (legacy RGB tag-color field).
_TAG_COLORS = ((0, 0, 0), (238, 82, 68), (68, 156, 238), (98, 196, 92), (240, 200, 60), (170, 110, 220))


# --------------------------------------------------------------------------------------------
# Low-level binary helpers
# --------------------------------------------------------------------------------------------


def _ase_string(text: str) -> bytes:
    raw = text.encode("utf-8")
    if len(raw) > 0xFFFF:
        raise InputError("Aseprite strings are limited to 65535 bytes", param="name")
    return struct.pack("<H", len(raw)) + raw


def _chunk(ctype: int, data: bytes) -> bytes:
    return struct.pack("<IH", len(data) + 6, ctype) + data


class _Reader:
    """Little-endian cursor over a bytes buffer."""

    def __init__(self, data: bytes, pos: int = 0) -> None:
        self.data = data
        self.pos = pos

    def take(self, n: int) -> bytes:
        if self.pos + n > len(self.data):
            raise InputError("unexpected end of Aseprite data (truncated or not an .aseprite file)", param="source")
        out = self.data[self.pos : self.pos + n]
        self.pos += n
        return out

    def unpack(self, fmt: str):
        size = struct.calcsize(fmt)
        vals = struct.unpack_from(fmt, self.take(size))
        return vals if len(vals) > 1 else vals[0]

    def string(self) -> str:
        n = self.unpack("<H")
        return self.take(n).decode("utf-8", errors="replace")


# --------------------------------------------------------------------------------------------
# Writer
# --------------------------------------------------------------------------------------------


def _as_rgba(im: Image.Image) -> Image.Image:
    return im if im.mode == "RGBA" else im.convert("RGBA")


def _frame_list(frames) -> list[tuple[str, Image.Image]]:
    if frames is None:
        return []
    items = list(frames.items()) if isinstance(frames, dict) else [tuple(f) for f in frames]
    out: list[tuple[str, Image.Image]] = []
    seen: set[str] = set()
    for item in items:
        if len(item) != 2:
            raise InputError("frames must be a dict {name: Image} or a list of (name, Image) pairs", param="frames")
        name, im = str(item[0]), item[1]
        if name in seen:
            raise InputError(f"duplicate frame name '{name}'", param="frames")
        if not isinstance(im, Image.Image):
            raise TypeError(f"frame '{name}' is not a PIL Image")
        seen.add(name)
        out.append((name, _as_rgba(im)))
    return out


def _normalize_anims(animations: dict | None, names: list[str], fps: int) -> dict[str, dict]:
    """Return `{name: {"frames", "fps", "loop"[, "durations"]}}` from an explicit map or inferred from frame
    names. ``durations`` (per-frame ticks of fps, T2) is kept, aligned with the frames that exist."""
    from .anim import infer_animations

    if not animations:
        return infer_animations(names, fps)
    known = set(names)
    out: dict[str, dict] = {}
    for aname, anim in animations.items():
        raw = anim.get("frames") if isinstance(anim, dict) else anim
        raw = [str(f) for f in (raw or [])]
        ticks = anim.get("durations") if isinstance(anim, dict) else None
        if not (isinstance(ticks, list) and len(ticks) == len(raw)
                and all(isinstance(t, int) and not isinstance(t, bool) and t >= 1 for t in ticks)):
            if ticks is not None:
                raise InputError(f"animation {aname!r} durations must be one positive integer (ticks) per frame",
                                 param="animations")
            ticks = [1] * len(raw)
        kept = [(f, t) for f, t in zip(raw, ticks) if f in known]
        if not kept:
            continue
        a_fps = anim.get("fps", fps) if isinstance(anim, dict) else fps
        loop = anim.get("loop", True) if isinstance(anim, dict) else True
        entry = {"frames": [f for f, _ in kept], "fps": max(1, int(a_fps)), "loop": bool(loop)}
        if any(t != 1 for _, t in kept):
            entry["durations"] = [t for _, t in kept]
        out[str(aname)] = entry
    if not out:
        raise InputError("none of the provided animations reference an available frame", param="animations")
    return out


def _plan_sequence(names: list[str], anims: dict[str, dict]) -> tuple[list[str], list[tuple[str, int, int, dict]]]:
    """Choose the Aseprite frame order and tag ranges.

    Aseprite tags are contiguous `[from, to]` frame ranges. When every animation is already a
    contiguous, ordered run of the input frames the input order is kept; otherwise frames are laid
    out animation by animation (duplicating shared frames), followed by any untagged frames.
    """
    pos = {n: i for i, n in enumerate(names)}
    tags: list[tuple[str, int, int, dict]] = []
    contiguous = True
    for aname, anim in anims.items():
        idx = [pos[f] for f in anim["frames"]]
        if idx != list(range(idx[0], idx[0] + len(idx))):
            contiguous = False
            break
        tags.append((aname, idx[0], idx[-1], anim))
    if contiguous:
        return list(names), tags

    seq: list[str] = []
    tags = []
    for aname, anim in anims.items():
        start = len(seq)
        seq.extend(anim["frames"])
        tags.append((aname, start, len(seq) - 1, anim))
    used = {f for a in anims.values() for f in a["frames"]}
    seq.extend(n for n in names if n not in used)
    return seq, tags


def _collect_palette(images: list[Image.Image], limit: int = 256) -> list[tuple[int, int, int]]:
    cols: dict[tuple[int, int, int], int] = {}
    for im in images:
        arr = np.asarray(im)
        rgb = arr[..., :3][arr[..., 3] > 0]
        if len(rgb) == 0:
            continue
        packed = (rgb[:, 0].astype(np.int64) << 16) | (rgb[:, 1].astype(np.int64) << 8) | rgb[:, 2]
        uniq, counts = np.unique(packed, return_counts=True)
        for c, n in zip(uniq.tolist(), counts.tolist()):
            key = ((c >> 16) & 255, (c >> 8) & 255, c & 255)
            cols[key] = cols.get(key, 0) + n
    ordered = sorted(cols, key=lambda c: (-cols[c], c))[:limit]
    return sorted(ordered, key=lambda c: (0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2], c)) or [(0, 0, 0)]


_OUTLINE_BLACK = (0, 0, 0)


def _uses_opaque_black(images: list[Image.Image]) -> bool:
    """True when any image has an opaque (alpha >= 128, as indexed cels are mapped) pure-black pixel."""
    for im in images:
        arr = np.asarray(im)
        px = arr[arr[..., 3] >= 128]
        if len(px) and bool(((px[:, 0] == 0) & (px[:, 1] == 0) & (px[:, 2] == 0)).any()):
            return True
    return False


def _bbox(arr: np.ndarray) -> tuple[int, int, int, int] | None:
    ys, xs = np.nonzero(arr[..., 3] > 0)
    if len(xs) == 0:
        return None
    return int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1


class _IndexMapper:
    """Exact (or nearest, counted) RGBA -> palette-index mapping for 8bpp Indexed documents."""

    def __init__(self, palette: list[tuple[int, int, int]], transparent_index: int) -> None:
        self.pal = np.array(palette, dtype=np.int64).reshape(-1, 3)
        self.transparent_index = transparent_index
        self.lookup = {tuple(int(v) for v in c): i for i, c in enumerate(palette) if i != transparent_index}
        self.snapped = 0

    def map(self, arr: np.ndarray) -> np.ndarray:
        h, w = arr.shape[:2]
        out = np.full((h, w), self.transparent_index, dtype=np.uint8)
        opaque = arr[..., 3] >= 128
        if not opaque.any():
            return out
        rgb = arr[..., :3][opaque].astype(np.int64)
        packed = (rgb[:, 0] << 16) | (rgb[:, 1] << 8) | rgb[:, 2]
        uniq, inv = np.unique(packed, return_inverse=True)
        idx = np.empty(len(uniq), dtype=np.uint8)
        for k, c in enumerate(uniq.tolist()):
            key = ((c >> 16) & 255, (c >> 8) & 255, c & 255)
            if key in self.lookup:
                idx[k] = self.lookup[key]
                continue
            d = ((self.pal - np.array(key)) ** 2).sum(axis=1)
            d[self.transparent_index] = np.iinfo(np.int64).max
            idx[k] = int(d.argmin())
            self.snapped += int((inv == k).sum())
        out[opaque] = idx[inv.reshape(-1)]
        return out


def _cel_chunk(layer_index: int, im: Image.Image, color_depth: int, mapper: _IndexMapper | None, compress: bool) -> bytes | None:
    arr = np.asarray(im)
    box = _bbox(arr)
    if box is None:
        return None
    x0, y0, x1, y1 = box
    crop = arr[y0:y1, x0:x1].copy()
    if color_depth == 32:
        crop[crop[..., 3] == 0] = 0
        raw = crop.astype(np.uint8).tobytes()
    else:
        raw = mapper.map(crop).tobytes()
    cel_type = CEL_COMPRESSED if compress else CEL_RAW
    head = struct.pack("<HhhBHh5x", layer_index, x0, y0, 255, cel_type, 0)
    body = struct.pack("<HH", x1 - x0, y1 - y0) + (zlib.compress(raw, 9) if compress else raw)
    return _chunk(CHUNK_CEL, head + body)


def _layer_chunk(name: str, visible: bool = True, opacity: int = 255, blend_mode: int = 0) -> bytes:
    flags = (LAYER_VISIBLE if visible else 0) | LAYER_EDITABLE
    data = struct.pack(
        "<HHHHHHB3x", flags, LAYER_NORMAL, 0, 0, 0, max(0, min(0xFFFF, int(blend_mode))), max(0, min(255, int(opacity)))
    )
    return _chunk(CHUNK_LAYER, data + _ase_string(name))


def _check_opacity(value, what: str) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, np.integer)):
        raise InputError(f"{what} opacity must be an integer 0..255, got {value!r}", param="opacity")
    value = int(value)
    if not 0 <= value <= 255:
        raise InputError(f"{what} opacity must be 0..255, got {value}", param="opacity")
    return value


def _layer_spec(item, default_name: str = "layer") -> dict:
    """Normalize a layer given as `(name, frames)` or `{"name", "frames", "visible", "opacity"}`."""
    if isinstance(item, dict):
        unknown = set(item) - {"name", "frames", "visible", "opacity", "blend_mode"}
        if unknown:
            raise InputError(f"unknown layer key(s): {', '.join(sorted(unknown))}", param="layers")
        name = str(item.get("name", default_name))
        frames = item.get("frames") or {}
        visible = bool(item.get("visible", True))
        opacity = _check_opacity(item.get("opacity", 255), f"layer '{name}'")
        blend = int(item.get("blend_mode", 0) or 0)
    else:
        try:
            name, frames = item
        except (TypeError, ValueError):
            raise InputError("layers must be (name, frames) pairs or {'name', 'frames', ...} dicts", param="layers") from None
        name, visible, opacity, blend = str(name), True, 255, 0
    return {
        "name": name,
        "frames": {n: _as_rgba(im) for n, im in dict(_frame_list(frames)).items()},
        "visible": visible,
        "opacity": opacity,
        "blend_mode": blend,
    }


def _palette_chunk(entries: list[tuple[int, int, int, int]]) -> bytes:
    n = len(entries)
    data = struct.pack("<III8x", n, 0, n - 1)
    for r, g, b, a in entries:
        data += struct.pack("<HBBBB", 0, r, g, b, a)
    return _chunk(CHUNK_PALETTE, data)


def _tags_chunk(tags: list[tuple[str, int, int, dict]]) -> bytes:
    data = struct.pack("<H8x", len(tags))
    for i, (name, start, end, anim) in enumerate(tags):
        r, g, b = _TAG_COLORS[i % len(_TAG_COLORS)]
        repeat = 0 if anim.get("loop", True) else 1
        data += struct.pack("<HHBH6xBBBx", start, end, 0, repeat, r, g, b) + _ase_string(name)
    return _chunk(CHUNK_TAGS, data)


def _color_profile_chunk() -> bytes:
    # type 1 = sRGB, no flags, fixed gamma 1.0 (16.16), reserved.
    return _chunk(CHUNK_COLOR_PROFILE, struct.pack("<HHI8x", 1, 0, 1 << 16))


def _write_aseprite(
    out_path: str,
    frames: dict[str, Image.Image] | list[tuple[str, Image.Image]],
    fps: int = 8,
    animations: dict | None = None,
    palette: list[tuple[int, int, int]] | None = None,
    layers: list[tuple[str, dict[str, Image.Image]] | dict] | None = None,
    color_depth: int = 32,
    base_layer_name: str = "sprite",
    compress: bool = True,
    base_layer: dict | None = None,
    tags: bool = True,
) -> dict:
    """Write named frames to a valid `.aseprite` file and return a JSON-friendly report.

    `frames` is the base layer (`{name: Image}` or `[(name, Image), ...]`). `layers` adds extra
    layers stacked ABOVE it, bottom to top, each `(layer_name, {frame_name: Image})`; frames a
    layer omits get no cel. When `frames` is empty the frame list is the union of the layers'.
    Frames are tagged by `animations` (`{"walk": {"frames": [...], "fps": 8, "loop": True}}` or
    `{"walk": [...]}`), else by animations inferred from frame names (`walk_0..3` -> `walk`).
    Each frame lasts `round(1000 * ticks / fps)` ms using its animation's fps and per-frame ``durations``
    ticks (1 when absent; untagged frames use `fps`).

    Each `layers` entry may instead be a dict `{"name", "frames", "visible": True, "opacity": 255}`;
    `base_layer` (`{"name", "visible", "opacity"}`) sets the base layer's properties (its name
    overrides `base_layer_name`). Visibility and opacity are stored as real Aseprite layer flags.

    `palette` is written as the document palette chunk; without one the frames' own colors are
    used. `color_depth=8` writes an 8bpp Indexed document whose index 0 is the transparent entry
    followed by `palette` (off-palette pixels are snapped to the nearest entry and counted). Opaque
    pure black (the standard outline colour) is appended to a `palette` that lacks it when the
    frames use it, as the `indexed` engine format does, so outlines stay black.
    """
    if color_depth not in (32, 8):
        raise InputError("color_depth must be 32 (RGBA) or 8 (Indexed)", param="color_depth")
    fps = check_int(fps, "fps", 1, MAX_FPS)

    base = _frame_list(frames)
    extra_layers = [_layer_spec(item, f"layer_{i + 1}") for i, item in enumerate(layers or [])]
    if base_layer is not None and not isinstance(base_layer, dict):
        raise InputError("base_layer must be a dict {'name', 'visible', 'opacity'}", param="base_layer")
    base_props = dict(base_layer or {})
    unknown = set(base_props) - {"name", "visible", "opacity", "blend_mode"}
    if unknown:
        raise InputError(f"unknown base_layer key(s): {', '.join(sorted(unknown))}", param="base_layer")
    base_name = str(base_props.get("name", base_layer_name))

    names = [n for n, _ in base]
    for layer in extra_layers:
        names.extend(n for n in layer["frames"] if n not in names)
    if not names:
        raise InputError("no frames to write", param="frames")

    layer_stack: list[dict] = []
    if base:
        layer_stack.append({
            "name": base_name,
            "frames": dict(base),
            "visible": bool(base_props.get("visible", True)),
            "opacity": _check_opacity(base_props.get("opacity", 255), f"layer '{base_name}'"),
            "blend_mode": int(base_props.get("blend_mode", 0) or 0),
        })
    layer_stack.extend(extra_layers)

    all_images = [im for layer in layer_stack for im in layer["frames"].values()]
    sizes = {im.size for im in all_images}
    width = max(w for w, _ in sizes)
    height = max(h for _, h in sizes)
    if width > 0xFFFF or height > 0xFFFF:
        raise InputError("Aseprite canvas is limited to 65535x65535", param="frames")

    if tags:
        anims = _normalize_anims(animations, names, fps)
        sequence, tags = _plan_sequence(names, anims)
    else:
        sequence, tags = list(names), []
    if len(sequence) > 0xFFFF:
        raise InputError("too many frames for an Aseprite file", param="frames")
    seq_ms = [1000.0 / fps] * len(sequence)
    for _, start, end, anim in tags:
        ticks = anim.get("durations") or [1] * (end - start + 1)
        for k, i in enumerate(range(start, end + 1)):
            seq_ms[i] = 1000.0 * (ticks[k] if k < len(ticks) else 1) / anim["fps"]
    durations = [max(1, min(0xFFFF, round(ms))) for ms in seq_ms]

    # Palette entries actually stored in the file.
    user_pal = [tuple(int(v) for v in c[:3]) for c in palette] if palette is not None else None
    if (user_pal and _OUTLINE_BLACK not in user_pal and (color_depth == 32 or len(user_pal) < 255)
            and _uses_opaque_black(all_images)):
        # Opaque pure black is Mode 8's standard outline colour; like the `indexed` engine format,
        # keep it as one extra entry instead of snapping the outline to the palette's darkest colour.
        user_pal.append(_OUTLINE_BLACK)
    mapper: _IndexMapper | None = None
    transparent_index = 0
    if color_depth == 32:
        rgb_pal = user_pal if user_pal else _collect_palette(all_images)
        entries = [(r, g, b, 255) for r, g, b in rgb_pal]
    else:
        rgb_pal = user_pal if user_pal else _collect_palette(all_images, limit=255)
        if len(rgb_pal) > 255:
            raise InputError("8bpp Indexed documents hold at most 255 colors plus the transparent entry", param="palette")
        entries = [(0, 0, 0, 0)] + [(r, g, b, 255) for r, g, b in rgb_pal]
        mapper = _IndexMapper([(0, 0, 0)] + list(rgb_pal), transparent_index)

    frame_blobs: list[bytes] = []
    cel_count = 0
    for fi, fname in enumerate(sequence):
        chunks: list[bytes] = []
        if fi == 0:
            chunks.append(_color_profile_chunk())
            chunks.append(_palette_chunk(entries))
            chunks.extend(
                _layer_chunk(layer["name"], visible=layer["visible"], opacity=layer["opacity"], blend_mode=layer["blend_mode"])
                for layer in layer_stack
            )
            if tags:
                chunks.append(_tags_chunk(tags))
        for li, layer in enumerate(layer_stack):
            im = layer["frames"].get(fname)
            if im is None:
                continue
            if im.size != (width, height):
                canvas = Image.new("RGBA", (width, height), (0, 0, 0, 0))
                canvas.paste(im, (0, 0))
                im = canvas
            cel = _cel_chunk(li, im, color_depth, mapper, compress)
            if cel is not None:
                chunks.append(cel)
                cel_count += 1
        body = b"".join(chunks)
        n = len(chunks)
        header = struct.pack("<IHHH2xI", 16 + len(body), FRAME_MAGIC, min(n, 0xFFFF), durations[fi], n)
        frame_blobs.append(header + body)

    n_colors = len(entries)
    frames_blob = b"".join(frame_blobs)
    header = struct.pack(
        "<IHHHHHIHIIB3xHBBhhHH84x",
        128 + len(frames_blob),
        HEADER_MAGIC,
        len(sequence),
        width,
        height,
        color_depth,
        1,  # flags: layer opacity has a valid value
        durations[0],
        0,
        0,
        transparent_index,
        0 if n_colors >= 256 else n_colors,
        1,
        1,
        0,
        0,
        16,
        16,
    )
    assert len(header) == 128

    _fsio.write_bytes(out_path, header + frames_blob)  # atomic; never writes through a symlink

    return {
        "out": out_path,
        "size": [width, height],
        "color_depth": color_depth,
        "frame_count": len(sequence),
        "frames": sequence,
        "durations_ms": durations,
        "layers": [layer["name"] for layer in layer_stack],
        "layer_props": [
            {"name": layer["name"], "visible": layer["visible"], "opacity": layer["opacity"], "blend_mode": layer["blend_mode"]}
            for layer in layer_stack
        ],
        "cels": cel_count,
        "palette_size": len(entries),
        "transparent_index": transparent_index if color_depth == 8 else None,
        "palette_snapped_pixels": mapper.snapped if mapper else 0,
        "tags": [
            {"name": n, "from": s, "to": e, "fps": a["fps"], "loop": bool(a.get("loop", True))} for n, s, e, a in tags
        ],
        "bytes": 128 + len(frames_blob),
    }


def write_aseprite(
    out_path: str,
    frames: dict[str, Image.Image] | list[tuple[str, Image.Image]],
    fps: int = 8,
    animations: dict | None = None,
    palette: list[tuple[int, int, int]] | None = None,
    layers: list[tuple[str, dict[str, Image.Image]] | dict] | None = None,
    color_depth: int = 32,
    base_layer_name: str = "sprite",
    compress: bool = True,
    base_layer: dict | None = None,
) -> dict:
    return _write_aseprite(out_path, frames, fps=fps, animations=animations, palette=palette, layers=layers,
                           color_depth=color_depth, base_layer_name=base_layer_name, compress=compress,
                           base_layer=base_layer)


write_aseprite.__doc__ = _write_aseprite.__doc__


def write_aseprite_layers(
    out_path: str,
    stack: list[dict],
    images: dict[str, Image.Image],
    palette: list[tuple[int, int, int]] | None = None,
    color_depth: int = 32,
) -> dict:
    """Write a single-frame `.aseprite` document with one real Aseprite layer per `stack` entry.

    `stack` is a Mode 8 layer stack (`[{"id", "name", "visible", "opacity", "file"?}, ...]`,
    bottom to top, as stored in `layers/layers.json`); each entry's image is `images[id]` (or
    `images[<file stem>]`). Names, order, visibility flags and opacity are preserved exactly, so
    `read_aseprite` hands the same stack back. Returns the `write_aseprite` report.

    The single (untagged) frame is reported as :data:`LAYERED_FRAME_NAME` (``frame_00``), the name
    ``mode8 import`` gives an untagged frame, so an export -> import round trip keeps the name.
    """
    if not isinstance(stack, (list, tuple)) or not stack:
        raise InputError("layer stack is empty", param="stack")
    specs: list[dict] = []
    size = None
    for i, entry in enumerate(stack):
        if not isinstance(entry, dict):
            raise InputError("each layer stack entry must be a dict", param="stack")
        lid = entry.get("id")
        stem = os.path.splitext(os.path.basename(str(entry["file"])))[0] if entry.get("file") else None
        im = None
        for key in (lid, stem):
            if key is not None and key in images:
                im = images[key]
                break
        if im is None:
            raise InputError(f"no image supplied for layer {lid if lid is not None else stem!r}", param="images")
        if not isinstance(im, Image.Image):
            raise TypeError(f"layer {lid!r} image is not a PIL Image")
        if size is None:
            size = im.size
        elif im.size != size:
            raise InputError(f"layer {lid!r} is {im.size}, expected {size}", param="images")
        name = str(entry.get("name", lid if lid is not None else f"layer_{i + 1}"))
        specs.append({
            "name": name,
            "frames": {LAYERED_FRAME_NAME: im},
            "visible": bool(entry.get("visible", True)),
            "opacity": _check_opacity(entry.get("opacity", 255), f"layer '{name}'"),
        })
    rep = _write_aseprite(out_path, {}, palette=palette, layers=specs, color_depth=color_depth, tags=False)
    rep["layer_ids"] = [entry.get("id") for entry in stack]
    return rep


# --------------------------------------------------------------------------------------------
# Reader
# --------------------------------------------------------------------------------------------


def _decode_pixels(raw: bytes, w: int, h: int, depth: int, palette: list[tuple[int, int, int, int]], transparent_index: int, background: bool) -> np.ndarray:
    bpp = depth // 8
    need = w * h * bpp
    if len(raw) < need:
        raise InputError(f"cel pixel data too short ({len(raw)} < {need} bytes)", param="source")
    buf = np.frombuffer(raw[:need], dtype=np.uint8)
    if depth == 32:
        return buf.reshape(h, w, 4).copy()
    if depth == 16:
        ga = buf.reshape(h, w, 2)
        out = np.empty((h, w, 4), dtype=np.uint8)
        out[..., 0] = out[..., 1] = out[..., 2] = ga[..., 0]
        out[..., 3] = ga[..., 1]
        return out
    lut = np.zeros((256, 4), dtype=np.uint8)
    for i, c in enumerate(palette[:256]):
        lut[i] = c
    if not background and 0 <= transparent_index < 256:
        lut[transparent_index] = 0
    return lut[buf.reshape(h, w)]


def _div255(a: np.ndarray) -> np.ndarray:
    return ((a >> 8) + a) >> 8


def _over(dst: np.ndarray, src: np.ndarray, opacity: int) -> None:
    """Composite `src` over `dst` in place (normal blend).

    Uses the same integer arithmetic as Pillow's `Image.alpha_composite`, so a composite read back
    from an Aseprite file is bit-identical to `mode8.project.flatten_layers` of the same stack
    (and exact for opaque / empty pixels).
    """
    sa = src[..., 3].astype(np.int64)
    if opacity < 255:
        sa = (sa * opacity + 127) // 255
    mask = sa > 0
    if not mask.any():
        return
    s_a = sa[mask]
    d_a = dst[..., 3][mask].astype(np.int64)
    outa255 = s_a * 255 + d_a * (255 - s_a)
    coef1 = (s_a * (255 * 255 * 128)) // outa255
    coef2 = 255 * 128 - coef1
    tmp = src[mask, :3].astype(np.int64) * coef1[:, None] + dst[mask, :3].astype(np.int64) * coef2[:, None]
    dst[mask, :3] = np.clip(_div255(tmp + (0x80 << 7)) >> 7, 0, 255).astype(np.uint8)
    dst[mask, 3] = np.clip(_div255(outa255 + 0x80), 0, 255).astype(np.uint8)


def _parse_palette_new(r: _Reader, palette: list) -> list:
    size, first, last = r.unpack("<III")
    r.take(8)
    if size > len(palette):
        palette = palette + [(0, 0, 0, 255)] * (size - len(palette))
    for i in range(first, last + 1):
        flags, cr, cg, cb, ca = r.unpack("<HBBBB")
        if flags & 1:
            r.string()
        if i >= len(palette):
            palette = palette + [(0, 0, 0, 255)] * (i + 1 - len(palette))
        palette[i] = (cr, cg, cb, ca)
    return palette[:size] if size else palette


def _parse_palette_old(r: _Reader, palette: list, six_bit: bool) -> list:
    packets = r.unpack("<H")
    idx = 0
    pal = list(palette)
    for _ in range(packets):
        skip, n = r.unpack("<BB")
        idx += skip
        n = n or 256
        for _ in range(n):
            cr, cg, cb = r.unpack("<BBB")
            if six_bit:
                cr, cg, cb = (cr << 2) | (cr >> 4), (cg << 2) | (cg >> 4), (cb << 2) | (cb >> 4)
            if idx >= len(pal):
                pal += [(0, 0, 0, 255)] * (idx + 1 - len(pal))
            pal[idx] = (cr, cg, cb, 255)
            idx += 1
    return pal


def read_aseprite(path: str) -> dict:
    """Read an `.ase` / `.aseprite` file into composited RGBA frames plus document metadata.

    Returns `{"file", "size", "color_depth", "layers", "palette", "palette_rgba",
    "transparent_index", "tags", "frames": [{"index", "duration_ms", "image", "layer_images",
    "cel_opacity"}], "warnings"}`. Each frame's `image` composites every visible normal layer bottom
    to top (honoring layer and cel opacity, hidden ancestor groups); `layer_images` holds each
    layer's own full-canvas cel pixels and `cel_opacity` the per-cel opacity (0..255) of every layer
    that has a cel in that frame, both keyed by the layer's `image_key`.

    Each `layers` entry carries `name`, `index`, `visible`, `background`, `type` ("normal" /
    "group" / "tilemap"), `layer_type` (0 / 1 / 2), `child_level`, `blend_mode` (0 = normal),
    `opacity` and `image_key` (unique key into `layer_images`; None for groups).
    """
    with open(path, "rb") as fh:
        data = fh.read()
    if len(data) < 128:
        raise InputError(f"{path}: file too small to be an Aseprite document", param="source")
    r = _Reader(data)
    (
        _fsize,
        magic,
        n_frames,
        width,
        height,
        depth,
        hflags,
        _speed,
        _z1,
        _z2,
        transparent_index,
        _n_colors,
        _pw,
        _ph,
        _gx,
        _gy,
        _gw,
        _gh,
    ) = r.unpack("<IHHHHHIHIIB3xHBBhhHH84x")
    if magic != HEADER_MAGIC:
        raise InputError(f"{path}: bad Aseprite header magic 0x{magic:04X} (expected 0x{HEADER_MAGIC:04X})", param="source")
    if depth not in COLOR_DEPTHS:
        raise InputError(f"{path}: unsupported color depth {depth}", param="source")
    opacity_valid = bool(hflags & 1)

    layers: list[dict] = []
    palette: list[tuple[int, int, int, int]] = []
    tags: list[dict] = []
    warnings: list[str] = []
    frames_out: list[dict] = []
    has_new_palette = False
    cels_by_frame: list[dict[int, tuple[np.ndarray, int, int, int]]] = []

    for fi in range(n_frames):
        start = r.pos
        fbytes, fmagic, old_chunks, duration, new_chunks = r.unpack("<IHHH2xI")
        if fmagic != FRAME_MAGIC:
            raise InputError(f"{path}: bad frame magic 0x{fmagic:04X} in frame {fi}", param="source")
        n_chunks = new_chunks if new_chunks else old_chunks
        cels: dict[int, tuple[np.ndarray, int, int, int]] = {}
        frame_end = start + fbytes
        for _ in range(n_chunks):
            if r.pos >= frame_end:
                break
            cstart = r.pos
            csize, ctype = r.unpack("<IH")
            if csize < 6:
                raise InputError(f"{path}: corrupt chunk size {csize} in frame {fi}", param="source")
            cr = _Reader(data[cstart + 6 : cstart + csize])
            r.pos = cstart + csize
            if ctype == CHUNK_LAYER:
                lflags, ltype, child, _dw, _dh, blend, lop = cr.unpack("<HHHHHHB")
                cr.take(3)
                lname = cr.string()
                layers.append({
                    "name": lname,
                    "index": len(layers),
                    "visible": bool(lflags & LAYER_VISIBLE),
                    "background": bool(lflags & LAYER_BACKGROUND),
                    "type": {LAYER_NORMAL: "normal", LAYER_GROUP: "group", LAYER_TILEMAP: "tilemap"}.get(ltype, str(ltype)),
                    "layer_type": ltype,
                    "child_level": child,
                    "blend_mode": blend,
                    "opacity": lop if opacity_valid else 255,
                })
                if blend != 0:
                    warnings.append(f"layer '{lname}' uses blend mode {blend}; composited as normal")
            elif ctype == CHUNK_PALETTE:
                palette = _parse_palette_new(cr, palette)
                has_new_palette = True
            elif ctype in (CHUNK_OLD_PALETTE_256, CHUNK_OLD_PALETTE_64):
                # The legacy chunks only matter when no new-style palette chunk is present.
                if not has_new_palette:
                    palette = _parse_palette_old(cr, palette, ctype == CHUNK_OLD_PALETTE_64)
            elif ctype == CHUNK_TAGS:
                n_tags = cr.unpack("<H")
                cr.take(8)
                for _ in range(n_tags):
                    t_from, t_to, direction, repeat = cr.unpack("<HHBH")
                    cr.take(6)
                    tr, tg, tb = cr.unpack("<BBB")
                    cr.take(1)
                    tname = cr.string()
                    tags.append({
                        "name": tname,
                        "from": t_from,
                        "to": t_to,
                        "direction": TAG_DIRECTIONS[direction] if direction < len(TAG_DIRECTIONS) else str(direction),
                        "repeat": repeat,
                        "loop": repeat != 1,
                        "color": "#%02x%02x%02x" % (tr, tg, tb),
                    })
            elif ctype == CHUNK_CEL:
                li, cx, cy, cop, ctype_cel, _z = cr.unpack("<HhhBHh")
                cr.take(5)
                if ctype_cel == CEL_LINKED:
                    link = cr.unpack("<H")
                    if link < len(cels_by_frame) and li in cels_by_frame[link]:
                        cels[li] = cels_by_frame[link][li]
                    else:
                        warnings.append(f"frame {fi}: linked cel to missing frame {link}")
                    continue
                if ctype_cel == CEL_TILEMAP:
                    warnings.append(f"frame {fi}: tilemap cel on layer {li} skipped")
                    continue
                if ctype_cel not in (CEL_RAW, CEL_COMPRESSED):
                    warnings.append(f"frame {fi}: unknown cel type {ctype_cel} skipped")
                    continue
                cw, ch = cr.unpack("<HH")
                raw = cr.data[cr.pos :]
                if ctype_cel == CEL_COMPRESSED:
                    raw = zlib.decompress(raw)
                bg = li < len(layers) and layers[li]["background"]
                pix = _decode_pixels(raw, cw, ch, depth, palette, transparent_index, bg)
                cels[li] = (pix, cx, cy, cop)
            # CEL_EXTRA, COLOR_PROFILE, USER_DATA, slices, tilesets, ...: not needed for pixels.
        r.pos = frame_end
        cels_by_frame.append(cels)

        # Effective visibility: a layer is hidden if it or any ancestor group is hidden.
        hidden_levels: list[int] = []
        effective: list[bool] = []
        for layer in layers:
            lvl = layer["child_level"]
            hidden_levels = [h for h in hidden_levels if h < lvl]
            vis = layer["visible"] and not hidden_levels
            effective.append(vis)
            if layer["type"] == "group" and not layer["visible"]:
                hidden_levels.append(lvl)

        comp = np.zeros((height, width, 4), dtype=np.uint8)
        layer_images: dict[str, Image.Image] = {}
        cel_opacities: dict[str, int] = {}
        for li, layer in enumerate(layers):
            if layer["type"] == "group":
                layer["image_key"] = None
                continue
            canvas = np.zeros((height, width, 4), dtype=np.uint8)
            cel = cels.get(li)
            cel_opacity = 255
            if cel is not None:
                pix, cx, cy, cel_opacity = cel
                ph, pw = pix.shape[:2]
                x0, y0 = max(0, cx), max(0, cy)
                x1, y1 = min(width, cx + pw), min(height, cy + ph)
                if x1 > x0 and y1 > y0:
                    canvas[y0:y1, x0:x1] = pix[y0 - cy : y1 - cy, x0 - cx : x1 - cx]
            key, k = layer["name"], 2
            while key in layer_images:
                key, k = f"{layer['name']}_{k}", k + 1
            layer_images[key] = Image.fromarray(canvas)
            layer["image_key"] = key
            if cel is not None:
                cel_opacities[key] = int(cel_opacity)
            if cel is not None and effective[li]:
                _over(comp, canvas, (cel_opacity * layer["opacity"] + 127) // 255)
        frames_out.append({
            "index": fi,
            "duration_ms": duration,
            "image": Image.fromarray(comp),
            "layer_images": layer_images,
            "cel_opacity": cel_opacities,
        })

    return {
        "file": path,
        "size": [width, height],
        "color_depth": depth,
        "frame_count": n_frames,
        "layers": layers,
        "palette": [tuple(c[:3]) for c in palette],
        "palette_rgba": [tuple(c) for c in palette],
        "transparent_index": transparent_index if depth == 8 else None,
        "tags": tags,
        "frames": frames_out,
        "warnings": warnings,
    }


# --------------------------------------------------------------------------------------------
# PNG extraction
# --------------------------------------------------------------------------------------------


def _safe_name(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", text).strip("_") or "tag"


def timing_from_ms(durations_ms: list[float]) -> tuple[int, list[int] | None]:
    """``(fps, ticks)`` of an animation from its frames' display times: when every time is a whole multiple of
    the shortest (within 15%), fps = 1000 / shortest and ticks = the multiples (``None`` when all are 1, i.e.
    an even rate); otherwise the mean rate and ``None``. The inverse of how Mode 8 writes per-frame durations
    (``1000 * ticks / fps`` ms), so an exported attack held 2, 1, 2 ticks at 8 fps comes back as exactly that."""
    ms = [float(d) for d in durations_ms if d and float(d) > 0]
    if not ms:
        return 8, None
    base = min(ms)
    ratios = [d / base for d in ms]
    if all(abs(r - round(r)) <= 0.15 for r in ratios):
        fps = max(1, min(MAX_FPS, round(1000.0 / base)))
        ticks = [max(1, int(round(r))) for r in ratios]
        return fps, (ticks if any(t != 1 for t in ticks) else None)
    return max(1, min(MAX_FPS, round(1000.0 / (sum(ms) / len(ms))))), None


def export_aseprite_to_pngs(ase_path: str, out_dir: str, prefix: str | None = None) -> dict:
    """Extract composited frames of an Aseprite file to named PNGs and return a JSON report.

    Tagged frames are written as `<prefix>_<tag>_<i>.png` (`<prefix>_<tag>.png` for single-frame
    tags); untagged frames as `<prefix>_frame_<index>.png`. Without `prefix` the names are
    `<tag>_<i>.png` / `frame_<index>.png`, matching `mode8 anim` output so `mode8 export` can
    regroup them. The report includes an `animations` map (fps and per-frame ``durations`` ticks from the
    frame durations, :func:`timing_from_ms`; loop flag).
    """
    doc = read_aseprite(ase_path)
    os.makedirs(out_dir, exist_ok=True)
    pre = f"{_safe_name(prefix)}_" if prefix else ""
    frames = doc["frames"]
    files: list[str] = []
    animations: dict[str, dict] = {}
    tagged: set[int] = set()

    for tag in doc["tags"]:
        lo, hi = max(0, tag["from"]), min(len(frames) - 1, tag["to"])
        if hi < lo:
            continue
        idxs = list(range(lo, hi + 1))
        if tag["direction"] in ("reverse", "pingpong_reverse"):
            idxs.reverse()
        tname = _safe_name(tag["name"])
        names: list[str] = []
        for i, fi in enumerate(idxs):
            stem = f"{tname}" if len(idxs) == 1 else f"{tname}_{i}"
            p = os.path.join(out_dir, f"{pre}{stem}.png")
            frames[fi]["image"].save(p)
            files.append(p)
            names.append(stem)
            tagged.add(fi)
        fps, ticks = timing_from_ms([frames[fi]["duration_ms"] for fi in idxs])
        animations[tname] = {
            "frames": names,
            "fps": fps,
            "loop": tag["loop"],
            "direction": tag["direction"],
            **({"durations": ticks} if ticks else {}),
        }

    untagged: list[str] = []
    for fr in frames:
        if fr["index"] in tagged:
            continue
        stem = f"frame_{fr['index']}"
        p = os.path.join(out_dir, f"{pre}{stem}.png")
        fr["image"].save(p)
        files.append(p)
        untagged.append(stem)

    return {
        "source": ase_path,
        "out_dir": out_dir,
        "size": doc["size"],
        "color_depth": doc["color_depth"],
        "frame_count": len(frames),
        "durations_ms": [f["duration_ms"] for f in frames],
        "layers": [layer["name"] for layer in doc["layers"]],
        "palette_size": len(doc["palette"]),
        "tags": doc["tags"],
        "animations": animations,
        "untagged_frames": untagged,
        "files": files,
        "warnings": doc["warnings"],
    }


__all__ = ["write_aseprite", "write_aseprite_layers", "read_aseprite", "export_aseprite_to_pngs", "timing_from_ms"]
