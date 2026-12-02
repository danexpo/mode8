"""mode8.export: Engine-ready sprite export (texture atlas + JSON, Godot 4 SpriteFrames, preview GIF).

Turns a set of named frames (for example the output of `mode8 anim`) into:

  * a compact RGBA texture atlas PNG + TexturePacker/Aseprite-compatible JSON
    (`frames`, `meta`, plus an `animations` map with per-animation fps/loop),
  * a drop-in Godot 4 `SpriteFrames` `.tres` built from `AtlasTexture` regions,
  * a crisp nearest-neighbor upscaled looping preview GIF,
  * optionally a ready-to-instance Godot 4 `.tscn` scene (`AnimatedSprite2D` + pivot + per-frame
    hit/hurt boxes, via `mode8.boxes`) and 2D lighting maps aligned with the atlas (normal map
    `CanvasTexture` and emission atlas + shader, via `mode8.maps`),
  * opt-in engine exports (`pixi`, `phaser`, `love2d`, `css`, `indexed`, `unity`) dispatched through
    the `mode8.engines` seam, which all share the one packed atlas.
"""
from __future__ import annotations

import dataclasses
import glob
import math
import os
import re

import numpy as np
from PIL import Image

from .errors import InputError, NotFoundError, require_file, validate_output_name
from .limits import MAX_ATLAS_SIDE, MAX_FPS, MAX_FRAMES, MAX_GIF_SIDE, MAX_PADDING, MAX_SCALE, check_int
from .limits import MAX_EXTRUDE as _MAX_EXTRUDE
from . import __version__
from . import _fsio
from .anim import infer_animations
from .engines import ENGINE_FORMATS
from .recolor import export_palette_shader  # noqa: F401  (re-exported: Godot palette-swap shader export)
from .godot_paths import check_ref, godot_ref, normalize_prefix

EXPORT_FORMATS = ("atlas", "godot", "gif", "godot_scene", "normal", "emission") + ENGINE_FORMATS
# What `export_sprites(formats=None)` writes; the scene / lighting-map formats are opt-in.
DEFAULT_EXPORT_FORMATS = ("atlas", "godot", "gif")
# Formats that emit Godot resources referencing `godot_res_prefix`.
GODOT_FORMATS = ("godot", "godot_scene", "normal", "emission")


def _godot_res_prefix(prefix) -> str | None:
    """Validate `godot_res_prefix` (:func:`mode8.godot_paths.normalize_prefix`): ``None`` (the default)
    means paths relative to each resource; a ``res://`` folder is returned without a trailing slash
    (``res://`` stays ``res:/`` so ``f"{prefix}/{file}"`` yields ``res://file``)."""
    return normalize_prefix(prefix)


def _natural_key(name: str) -> list:
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", name)]


def _check_fps(value, label: str, *, integer: bool = False, param: str | None = None) -> int | float:
    """A positive, finite number (bools and strings are rejected); ``integer`` also requires an int >= 1.
    `param` (default: `label`) is reported as ``error.param``."""
    kind = "a positive integer" if integer else "a positive number"
    param = param or label
    if isinstance(value, bool) or not isinstance(value, (int, float)) or (integer and not isinstance(value, int)):
        raise InputError(f"{label} must be {kind}, got {value!r}", param=param)
    if not math.isfinite(value) or value <= 0 or (integer and value < 1):
        raise InputError(f"{label} must be {kind}, got {value!r}", param=param)
    return value


def _check_gif_side(width: int, height: int, scale: int) -> None:
    """The upscaled GIF preview frame (`width` x `height` times `scale`) must fit :data:`MAX_GIF_SIDE`."""
    if max(width, height) * scale > MAX_GIF_SIDE:
        raise InputError(f"gif_scale {scale} makes {width}x{height} frames {width * scale}x{height * scale}; the "
                         f"GIF preview side limit is {MAX_GIF_SIDE} (lower gif_scale)", param="gif_scale")


def _check_animations_arg(animations) -> None:
    """Shape-check an ``animations`` map ({name: {"frames": [...], "fps": n, "loop": bool}} or
    {name: [frames]}) without knowing the frames yet, so a bad value fails before any I/O."""
    if animations is None:
        return
    if not isinstance(animations, dict):
        raise InputError(f"animations must be a dict of name -> {{frames, fps, loop}}, got {type(animations).__name__}",
                         param="animations")
    for aname, anim in animations.items():
        where = f"animations[{aname!r}]"
        if not isinstance(aname, str) or not aname:
            raise InputError(f"animation names must be non-empty strings, got {aname!r}", param="animations")
        if isinstance(anim, dict):
            seq = anim.get("frames")
            if "fps" in anim:
                _check_fps(anim["fps"], f"{where}.fps", param="animations")
            if "loop" in anim and not isinstance(anim["loop"], bool):
                raise InputError(f"{where}.loop must be true or false, got {anim['loop']!r}", param="animations")
        else:
            seq = anim
        if not isinstance(seq, (list, tuple)) or not all(isinstance(f, str) for f in seq):
            raise InputError(f"{where} frames must be a list of frame names", param="animations")
        dur = anim.get("durations") if isinstance(anim, dict) else None
        if dur is not None and (not isinstance(dur, (list, tuple)) or len(dur) != len(seq) or not all(
                isinstance(t, int) and not isinstance(t, bool) and 1 <= t <= MAX_TICKS for t in dur)):
            raise InputError(f"{where}.durations must be a list of {len(seq)} whole numbers of ticks "
                             f"(1..{MAX_TICKS}), one per frame", param="animations")
        stride = anim.get("stride_px") if isinstance(anim, dict) else None
        if stride is not None and (isinstance(stride, bool) or not isinstance(stride, (int, float))
                                   or not math.isfinite(stride) or stride <= 0):
            raise InputError(f"{where}.stride_px must be a positive number", param="animations")


#: Largest per-frame hold, in ticks of the animation's fps (``animations[*].durations``).
MAX_TICKS = 1000


def frame_ticks(anim: dict) -> list[int]:
    """Each frame's length in ticks of the animation's fps: ``anim["durations"]``, else 1 per frame."""
    dur = anim.get("durations")
    return [int(t) for t in dur] if dur else [1] * len(anim.get("frames") or [])


def frame_durations_ms(anim: dict) -> list[float]:
    """Each frame's display time in milliseconds (``1000 * ticks / fps``)."""
    return [1000.0 * t / float(anim["fps"]) for t in frame_ticks(anim)]


def load_animations_file(path: str | os.PathLike) -> dict | None:
    """Read an ``animations`` map for :func:`export_sprites` from a JSON file.

    Accepts either a plain ``{anim: {"frames": [...], "fps": n, "loop": bool}}`` object or a Mode 8
    asset sidecar (``assets/<name>/master.m8.json``, recognised by its ``"schema": "mode8.asset/..."``
    key or the ``.m8.json`` suffix), whose ``frames.animations`` -- the timing Studio exports with -- is
    returned. A sidecar without recorded animations returns ``None`` (infer from frame names, as
    Studio does). A ``mode8 anim`` timing sidecar (``<prefix>.anim.json``, ``"schema": "mode8.anim/..."``)
    returns its ``animations``. The map is shape-checked (``ValueError``) before it is returned.
    """
    import json

    path = os.fspath(path)
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except FileNotFoundError:
        raise NotFoundError(f"animations file not found: {path}", path=path, param="animations") from None
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise InputError(f"cannot read animations file {path}: {exc}", param="animations", path=path) from None
    if not isinstance(data, dict):
        raise InputError(f"animations file {path} must hold a JSON object", param="animations", path=path)
    schema = data.get("schema")
    if isinstance(schema, str) and schema.startswith("mode8.anim/"):  # a `mode8 anim` timing sidecar
        data = data.get("animations") or {}
        if not data:
            return None
    elif path.endswith(".m8.json") or (isinstance(schema, str) and schema.startswith("mode8.asset/")):
        frames = data.get("frames")
        anims = frames.get("animations") if isinstance(frames, dict) else None
        if not anims:
            return None
        data = anims
    _check_animations_arg(data)
    return data


def _normalize_animations(animations: dict | None, frame_names: list[str], fps: int) -> dict[str, dict]:
    """Validate an animations map against the available frames, or infer one from frame names.

    Each animation's ``fps`` must be a positive number (default: `fps`) and ``loop`` a bool (default
    true); ``durations`` (optional, one whole number of ticks of the fps per frame: 2 holds a frame twice
    as long) is kept when some frame is not 1. Frames that are not available are dropped (with their
    durations), and an animation left with none is skipped.
    """
    if not animations:
        return infer_animations(frame_names, fps)
    _check_animations_arg(animations)
    known = set(frame_names)
    out: dict[str, dict] = {}
    for name, anim in animations.items():
        raw = list((anim.get("frames") if isinstance(anim, dict) else anim) or [])
        dur = anim.get("durations") if isinstance(anim, dict) else None
        ticks = list(dur) if dur else [1] * len(raw)
        keep = [i for i, f in enumerate(raw) if f in known]
        seq = [raw[i] for i in keep]
        if not seq:
            continue
        a_fps = anim.get("fps", fps) if isinstance(anim, dict) else fps
        loop = anim.get("loop", True) if isinstance(anim, dict) else True
        out[str(name)] = {"frames": seq, "fps": a_fps, "loop": bool(loop)}
        if any(ticks[i] != 1 for i in keep):  # only stored when some frame is held longer
            out[str(name)]["durations"] = [int(ticks[i]) for i in keep]
        stride = anim.get("stride_px") if isinstance(anim, dict) else None
        if stride is not None and len(keep) == len(raw):
            out[str(name)]["stride_px"] = round(float(stride), 3)
    if not out:
        raise InputError("none of the provided animations reference an available frame", param="animations")
    return out


def _contiguous_order(names: list[str], anims: dict[str, dict]) -> list[str]:
    """`names` reordered so each animation's frames are adjacent, in animation order (a frame shared by
    two animations stays with the first); frames in no animation keep their relative order at the end."""
    order: list[str] = []
    seen: set[str] = set()
    known = set(names)
    for anim in anims.values():
        for n in anim["frames"]:
            if n in known and n not in seen:
                seen.add(n)
                order.append(n)
    return order + [n for n in names if n not in seen]


def _read_timing_sidecar(path: str) -> dict | None:
    import json

    try:
        with open(path, "r", encoding="utf-8") as fh:
            doc = json.load(fh)
    except (OSError, UnicodeDecodeError, ValueError, RecursionError):
        return None
    if not isinstance(doc, dict) or not str(doc.get("schema", "")).startswith("mode8.anim/"):
        return None
    files, anims = doc.get("frames"), doc.get("animations")
    if not isinstance(files, dict) or not isinstance(anims, dict) or not anims:
        return None
    try:
        _check_animations_arg(anims)
    except InputError:
        return None
    return doc


def timing_sidecar_animations(frame_paths: dict[str, str]) -> tuple[dict | None, str | None]:
    """The animation timing recorded by `mode8 anim` for these frame PNGs, renamed to their frame names.

    `frame_paths` maps each frame name to its PNG path. Every ``*.anim.json`` timing sidecar
    (:func:`mode8.anim.write_timing_sidecar`) in the PNGs' folders is read; the one that lists the most
    of these files wins, and its animations are returned with each frame renamed from the sidecar's
    canonical name to the caller's name for the same file (so a different export / asset name still
    matches; animation names then carry the same ``<prefix>_`` the frame names kept). Returns
    ``(animations, sidecar_path)``, or ``(None, None)`` when no sidecar lists any of
    the files. Animations left with no frame are dropped. Used by :func:`export_sprites` and
    ``mode8 import`` of a PNG folder.
    """
    from .anim import TIMING_SIDECAR_SUFFIX

    by_dir: dict[str, tuple[str, dict[str, str]]] = {}
    for fname, path in frame_paths.items():
        if not isinstance(path, (str, os.PathLike)):
            continue
        path = os.fspath(path)
        folder = os.path.dirname(path) or os.curdir
        entry = by_dir.setdefault(os.path.abspath(folder), (folder, {}))
        entry[1][os.path.basename(path)] = fname
    best: tuple[int, str, dict, dict[str, str]] | None = None
    for _key, (folder, basenames) in sorted(by_dir.items()):
        for sc_path in sorted(glob.glob(os.path.join(glob.escape(folder), "*" + TIMING_SIDECAR_SUFFIX))):
            doc = _read_timing_sidecar(sc_path)
            if doc is None:
                continue
            rename = {canon: basenames[f] for canon, f in doc["frames"].items()
                      if isinstance(f, str) and f in basenames}
            if rename and (best is None or len(rename) > best[0]):
                best = (len(rename), sc_path, doc, rename)
    if best is None:
        return None, None
    _, sc_path, doc, rename = best
    # Frames that kept the anim prefix (`hero_walk_0` exported under another name) keep it on the
    # animation name too (`hero_walk`), exactly as name-based inference would have named it.
    prefix = doc.get("prefix")
    tag = f"{prefix}_" if isinstance(prefix, str) and prefix and any(
        new == f"{prefix}_{canon}" for canon, new in rename.items()) else ""
    out: dict[str, dict] = {}
    for aname, anim in doc["animations"].items():
        spec = anim if isinstance(anim, dict) else {"frames": anim}
        seq = [rename[f] for f in spec.get("frames") or [] if f in rename]
        if seq:
            entry = {"frames": seq, **{k: spec[k] for k in ("fps", "loop") if k in spec}}
            dur = spec.get("durations")
            if isinstance(dur, list) and len(dur) == len(spec.get("frames") or []):
                kept = [t for f, t in zip(spec["frames"], dur) if f in rename]
                if any(t != 1 for t in kept):
                    entry["durations"] = kept
            stride = spec.get("stride_px")
            if isinstance(stride, (int, float)) and not isinstance(stride, bool) and stride > 0 \
                    and len(seq) == len(spec.get("frames") or []):
                entry["stride_px"] = round(float(stride), 3)
            out[f"{tag}{aname}"] = entry
    return (out or None), (sc_path if out else None)


def _layout(sizes: list[tuple[int, int]], padding: int) -> tuple[list[tuple[int, int]], tuple[int, int]]:
    """Row-pack frames in order, choosing the column count that gives the most compact, squarest atlas."""
    best = None
    for cols in range(1, len(sizes) + 1):
        positions: list[tuple[int, int]] = []
        y = padding
        width = 0
        for start in range(0, len(sizes), cols):
            row = sizes[start : start + cols]
            x = padding
            for w, _ in row:
                positions.append((x, y))
                x += w + padding
            width = max(width, x)
            y += max(h for _, h in row) + padding
        score = (max(width, y), width * y)
        if best is None or score < best[0]:
            best = (score, positions, (width, y))
    return best[1], best[2]


#: Largest `extrude` (pixels of edge repeated around every frame).
MAX_EXTRUDE = _MAX_EXTRUDE  # mode8.limits


def check_extrude(extrude) -> int:
    """Validate `extrude` (an int in 0..:data:`MAX_EXTRUDE`)."""
    return check_int(extrude, "extrude", 0, MAX_EXTRUDE)


def extrude_frame(im: Image.Image, extrude: int) -> Image.Image:
    """`im` grown by `extrude` px on every side, each new pixel a copy of the nearest edge pixel
    (corners take the corner pixel), so filtering or subpixel camera positions sample the frame's
    own edge instead of its neighbour's or the transparent gap."""
    if extrude <= 0:
        return im
    a = np.asarray(im.convert("RGBA"))
    return Image.fromarray(np.pad(a, ((extrude, extrude), (extrude, extrude), (0, 0)), mode="edge"), "RGBA")


def pack_atlas(
    frames: dict[str, Image.Image],
    padding: int = 1,
    animations: dict | None = None,
    fps: int = 8,
    image_name: str = "atlas.png",
    power_of_two: bool = False,
    extrude: int = 0,
) -> tuple[Image.Image, dict]:
    """Pack named frames onto one RGBA atlas and return `(atlas_image, metadata)`.

    Frames keep their insertion order and are separated (and bordered) by `padding` transparent
    pixels so neighbours never bleed. `metadata` follows the TexturePacker JSON-hash layout
    (`frames[name].frame = {x, y, w, h}`) with Aseprite-style `duration` (ms) and
    `meta.frameTags`, plus an `animations` map (`{name: {"frames", "fps", "loop"}}`) that is
    inferred from frame-name prefixes unless given. `power_of_two=True` rounds the atlas up to
    power-of-two dimensions (``meta.power_of_two: true``). `extrude` (0..16) repeats each frame's edge
    pixels that many times around it (:func:`extrude_frame`), outside its ``frame`` rect, so linear
    filtering, mipmaps or a camera at a fractional position never bleed the gap into the sprite
    (``meta.extrude``, written when set; padding still separates the extruded borders).
    """
    if not frames:
        raise InputError("pack_atlas needs at least one frame", param="frames")
    padding = check_int(padding, "padding", 0, MAX_PADDING)
    extrude = check_extrude(extrude)
    if not isinstance(power_of_two, bool):
        raise InputError(f"power_of_two must be true or false, got {power_of_two!r}", param="power_of_two")
    if len(frames) > MAX_FRAMES:
        raise InputError(f"{len(frames)} frames; at most {MAX_FRAMES} can be packed into one atlas", param="frames")
    names = list(frames)
    images = [frames[n].convert("RGBA") for n in names]
    cells, (aw, ah) = _layout([(im.width + 2 * extrude, im.height + 2 * extrude) for im in images], padding)
    positions = [(x + extrude, y + extrude) for x, y in cells]
    if power_of_two:
        aw = 1 << (aw - 1).bit_length()
        ah = 1 << (ah - 1).bit_length()
    if max(aw, ah) > MAX_ATLAS_SIDE:
        raise InputError(f"the packed atlas would be {aw}x{ah}; each side must be at most {MAX_ATLAS_SIDE} "
                         "(export fewer or smaller frames, or less padding)", param="atlas_size")

    atlas = Image.new("RGBA", (aw, ah), (0, 0, 0, 0))
    for im, cell in zip(images, cells):
        atlas.paste(extrude_frame(im, extrude), cell)

    anims = _normalize_animations(animations, names, fps)
    durations = {n: int(round(1000 / max(1, fps))) for n in names}
    timed: set[str] = set()
    for anim in anims.values():  # a frame shown by several animations keeps its first timing
        for n, ms in zip(anim["frames"], frame_durations_ms(anim)):
            if n not in timed:
                durations[n] = int(round(ms))
                timed.add(n)

    frames_meta: dict[str, dict] = {}
    for n, im, (x, y) in zip(names, images, positions):
        frames_meta[n] = {
            "frame": {"x": x, "y": y, "w": im.width, "h": im.height},
            "rotated": False,
            "trimmed": False,
            "spriteSourceSize": {"x": 0, "y": 0, "w": im.width, "h": im.height},
            "sourceSize": {"w": im.width, "h": im.height},
            "duration": durations[n],
        }

    # Aseprite-style tags index into the frame order; only contiguous runs can be expressed.
    index = {n: i for i, n in enumerate(names)}
    tags = []
    for aname, anim in anims.items():
        idx = [index[n] for n in anim["frames"]]
        if idx == list(range(idx[0], idx[0] + len(idx))):
            tags.append({"name": aname, "from": idx[0], "to": idx[-1], "direction": "forward"})

    meta = {
        "frames": frames_meta,
        "meta": {
            "app": "mode8",
            "version": __version__,
            "image": image_name,
            "format": "RGBA8888",
            "size": {"w": aw, "h": ah},
            "scale": "1",
            "padding": padding,
            "frameTags": tags,
        },
        "animations": anims,
    }
    if extrude:
        meta["meta"]["extrude"] = extrude
    if power_of_two:
        meta["meta"]["power_of_two"] = True
    return atlas, meta


def _gd_id(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9_]", "_", name)


def _gd_str(text: str) -> str:
    return text.replace("\\", "\\\\").replace('"', '\\"')


def _gd_float(value) -> str:
    return repr(round(float(value), 4))


def build_godot_spriteframes(
    atlas_res_path: str,
    atlas_meta: dict,
    animations: dict | None = None,
    *,
    normal_res_path: str | None = None,
    nearest: bool = True,
) -> str:
    """Return the text of a Godot 4 `SpriteFrames` `.tres` resource for a packed atlas.

    Every frame becomes an `AtlasTexture` sub-resource cropping the atlas at `atlas_res_path` (a path
    relative to the `.tres`, or a `res://` path; :func:`mode8.godot_paths.check_ref`); frames are
    grouped into animations (`idle`, `walk`, `run`, `jump`, `attack`, ...) taken from `animations`,
    else `atlas_meta["animations"]`, else inferred from frame-name prefixes. Assign the resource to
    an `AnimatedSprite2D.sprite_frames`.

    With `nearest` (the default) the atlas is wrapped in an embedded `CanvasTexture` whose
    `texture_filter` is nearest, so the frames render crisp in any project, including a new one
    whose default filter is linear. `normal_res_path` adds that normal map to the `CanvasTexture`,
    which makes the frames react to `Light2D` nodes (the `<name>_lit_frames.tres` export).
    """
    check_ref(atlas_res_path, param="atlas_res_path")
    if normal_res_path is not None:
        check_ref(normal_res_path, param="normal_res_path")
    frames_meta = atlas_meta.get("frames") or {}
    if not frames_meta:
        raise InputError("atlas_meta has no frames", param="atlas_meta")
    names = list(frames_meta)
    anims = _normalize_animations(animations or atlas_meta.get("animations"), names, 8)

    ids: dict[str, str] = {}
    used: set[str] = set()
    for n in names:
        base = f"AtlasTexture_{_gd_id(n)}"
        sid, k = base, 2
        while sid in used:
            sid, k = f"{base}_{k}", k + 1
        used.add(sid)
        ids[n] = sid

    wrap = nearest or normal_res_path is not None
    n_ext = 1 + (normal_res_path is not None)
    lines = [
        f'[gd_resource type="SpriteFrames" load_steps={len(names) + n_ext + int(wrap) + 1} format=3]',
        "",
        f'[ext_resource type="Texture2D" path="{_gd_str(atlas_res_path)}" id="1_atlas"]',
    ]
    if normal_res_path is not None:
        lines.append(f'[ext_resource type="Texture2D" path="{_gd_str(normal_res_path)}" id="2_normal"]')
    lines.append("")
    atlas_ref = 'ExtResource("1_atlas")'
    if wrap:
        lines += ['[sub_resource type="CanvasTexture" id="CanvasTexture_atlas"]', 'diffuse_texture = ExtResource("1_atlas")']
        if normal_res_path is not None:
            lines.append('normal_texture = ExtResource("2_normal")')
        if nearest:
            lines.append("texture_filter = 1")
        lines.append("")
        atlas_ref = 'SubResource("CanvasTexture_atlas")'
    for n in names:
        r = frames_meta[n]["frame"]
        lines += [
            f'[sub_resource type="AtlasTexture" id="{ids[n]}"]',
            f"atlas = {atlas_ref}",
            f"region = Rect2({int(r['x'])}, {int(r['y'])}, {int(r['w'])}, {int(r['h'])})",
            "",
        ]

    blocks = []
    for aname, anim in anims.items():
        frame_items = ", ".join(
            '{\n"duration": %s,\n"texture": SubResource("%s")\n}' % (_gd_float(t), ids[n])
            for n, t in zip(anim["frames"], frame_ticks(anim))
        )
        blocks.append(
            "{\n"
            f'"frames": [{frame_items}],\n'
            f'"loop": {"true" if anim["loop"] else "false"},\n'
            f'"name": &"{_gd_str(aname)}",\n'
            f'"speed": {_gd_float(anim["fps"])}\n'
            "}"
        )
    lines += ["[resource]", "animations = [" + ", ".join(blocks) + "]", ""]
    return "\n".join(lines)


def gif_durations(count: int, fps: float, ticks: list[int] | None = None) -> list[int]:
    """Per-frame GIF durations (ms, multiples of 10: GIF stores centiseconds) for `count` frames at
    `fps`, spread so the loop's total time is exact to the centisecond (8 fps -> 120, 130, 120, 130).
    `ticks` (one whole number per frame) holds a frame that many steps of `fps`."""
    step = 100.0 / float(fps)  # centiseconds per tick
    ticks = list(ticks) if ticks else [1] * count
    out, prev, t = [], 0, 0
    for i in range(count):
        t += ticks[i]
        cur = int(round(t * step))
        out.append(max(2, cur - prev) * 10)
        prev = cur
    return out


def save_preview_gif(
    frames: dict[str, Image.Image],
    out_path: str,
    fps: float = 8,
    scale: int = 4,
    bg=(8, 8, 24),
    *,
    transparent: bool = False,
    ticks: list[int] | None = None,
) -> str:
    """Save a looping, nearest-neighbor upscaled GIF cycling through `frames` in order at `fps`
    (`ticks`: each frame held that many steps of `fps`, :func:`gif_durations`).

    Frames are composited over the opaque `bg` color (bottom-center anchored when sizes differ), or
    with `transparent` keep a transparent background (alpha is made binary at 128). All frames share
    one exact global palette, so no dithering or color drift is introduced. Frame durations follow
    :func:`gif_durations`, so the loop length is exact.
    """
    if not frames:
        raise InputError("save_preview_gif needs at least one frame", param="frames")
    fps = _check_fps(fps, "fps")
    if scale < 1:
        raise InputError("scale must be >= 1", param="scale")
    images = [im.convert("RGBA") for im in frames.values()]
    cw = max(im.width for im in images)
    ch = max(im.height for im in images)
    _check_gif_side(cw, ch, scale)
    bg_rgb = tuple(int(v) for v in bg[:3])

    rgba_frames: list[Image.Image] = []
    colors: dict[tuple[int, int, int], None] = {} if transparent else {bg_rgb: None}
    for im in images:
        px = im.load()
        for y in range(im.height):
            for x in range(im.width):
                r, g, b, a = px[x, y]
                px[x, y] = (r, g, b, 255 if a >= 128 else 0)
                if a >= 128:
                    colors[(r, g, b)] = None
        canvas = Image.new("RGBA", (cw, ch), (0, 0, 0, 0) if transparent else (*bg_rgb, 255))
        canvas.alpha_composite(im, ((cw - im.width) // 2, ch - im.height))
        rgba_frames.append(canvas.resize((cw * scale, ch * scale), Image.NEAREST))

    durations = gif_durations(len(rgba_frames), fps, ticks)
    common = dict(format="GIF", save_all=True, loop=0, optimize=False, duration=durations)
    limit = 255 if transparent else 256
    if len(colors) <= limit:
        order = list(colors)
        flat = ([0, 0, 0] if transparent else []) + [v for c in order for v in c]
        flat += [0, 0, 0] * (256 - len(flat) // 3)
        keys = np.array([(r << 16) | (g << 8) | b for r, g, b in order], dtype=np.int64)
        sorter = np.argsort(keys)
        base = 1 if transparent else 0
        out_frames = []
        for f in rgba_frames:
            arr = np.asarray(f, dtype=np.int64)
            packed = (arr[..., 0] << 16) | (arr[..., 1] << 8) | arr[..., 2]
            pos = sorter[np.searchsorted(keys, packed, sorter=sorter).clip(0, len(keys) - 1)]
            idx = (pos + base).astype(np.uint8)
            if transparent:
                idx[arr[..., 3] == 0] = 0
            p = Image.fromarray(idx, "P")
            p.putpalette(flat)
            out_frames.append(p)
    else:
        out_frames = [f.convert("RGB").quantize(colors=limit, dither=Image.Dither.NONE) for f in rgba_frames]
        if transparent:  # shift the palette up one slot and make index 0 the transparent color
            shifted = []
            for f, src in zip(out_frames, rgba_frames):
                pal = f.getpalette()[: 3 * limit]
                idx = np.asarray(f, dtype=np.uint8).astype(np.uint16) + 1
                idx[np.asarray(src)[..., 3] == 0] = 0
                p = Image.fromarray(idx.astype(np.uint8), "P")
                p.putpalette([0, 0, 0] + pal)
                shifted.append(p)
            out_frames = shifted
    if transparent:
        common.update(transparency=0, disposal=2)
    else:
        common.update(disposal=1)
    _fsio.save_image(out_path, out_frames[0], append_images=out_frames[1:], **common)
    return out_path


def _resolve_palette(palette) -> list[tuple[int, int, int]] | None:
    """Normalize `palette` (a palette file / bundled palette name, or a sequence of RGB triples or
    ``#rrggbb`` strings) to a de-duplicated ``list[tuple[int, int, int]]``; None stays None
    (:func:`mode8.pixelize.palette_colors`, the one shared resolver)."""
    from .pixelize import palette_colors

    arr = palette_colors(palette)
    return None if arr is None else [tuple(int(v) for v in row) for row in arr]


def own_output_pngs(name: str) -> set[str]:
    """Basenames of every PNG `export_sprites(name=name)` can write (any format).

    They are never re-ingested as frames when the input directory / glob / prefix is also the output
    folder of a previous export.
    """
    return {f"{name}_atlas.png", f"{name}_atlas_n.png", f"{name}_atlas_e.png", f"{name}_indexed.png"}


def _collect_inputs(source, name: str) -> list[str]:
    """Resolve a directory, glob pattern, file prefix, single file, or explicit list to PNG paths."""
    if isinstance(source, (list, tuple)):
        paths = [os.fspath(p) for p in source]
        missing = [p for p in paths if not os.path.isfile(p)]
        if missing:
            raise NotFoundError(f"input file(s) not found: {', '.join(missing)}", path=missing[0], param="inputs")
        return paths
    src = os.fspath(source)
    if os.path.isdir(src):
        found = glob.glob(os.path.join(glob.escape(src), "*.png"))
    elif os.path.isfile(src):
        return [src]
    elif glob.has_magic(src):
        found = glob.glob(src)
    else:
        found = glob.glob(glob.escape(src) + "*.png")
        if not found:  # neither a file, a folder, a glob nor a prefix of any PNG: a missing input
            raise NotFoundError(f"input not found: {src} (no such file or folder, and no {src}*.png)",
                                path=src, param="inputs")
    # Never re-ingest our own atlases / indexed PNG from a previous export into the same folder.
    own = own_output_pngs(name)
    found = [p for p in found if os.path.isfile(p) and os.path.basename(p) not in own]
    return sorted(found, key=lambda p: _natural_key(os.path.basename(p)))


def frame_name_for_path(path: str, name: str) -> str:
    """The frame name of one input PNG: its file stem with a single leading ``<name>_`` removed.

    ``hero_walk_0.png`` -> ``walk_0`` for ``name="hero"``; ``walk_0.png`` -> ``walk_0``; ``1.png`` -> ``1``.
    The rule only looks at the one file and the export name, so adding or removing other frames
    never renames a frame. A stem that is exactly ``<name>_`` keeps its full stem.
    """
    stem = os.path.splitext(os.path.basename(os.fspath(path)))[0]
    prefix = f"{name}_"
    return stem[len(prefix):] if stem.startswith(prefix) and len(stem) > len(prefix) else stem


def frame_names_for_paths(paths: list[str], name: str) -> tuple[dict[str, str], list[str]]:
    """Map frame name -> path for `paths` with :func:`frame_name_for_path`; returns ``(names, skipped)``.

    A file whose stem is exactly `name` (the un-animated master next to its ``<name>_<frame>.png``
    frames) is skipped when there are other inputs; on its own it is the single frame `name`. Two
    inputs mapping to one frame name raise ``ValueError``.
    """
    names: dict[str, str] = {}
    skipped: list[str] = []
    for path in paths:
        stem = os.path.splitext(os.path.basename(path))[0]
        if stem == name and len(paths) > 1:
            skipped.append(path)
            continue
        fname = frame_name_for_path(path, name)
        if fname in names:
            raise InputError(f"duplicate frame name '{fname}' from {names[fname]} and {path}", param="inputs")
        names[fname] = path
    return names, skipped


def _frames_from_mapping(mapping: dict) -> dict[str, "str | Image.Image"]:
    """Validate an explicit ``{frame_name: path_or_Image}`` input (names are used verbatim)."""
    if not mapping:
        return {}
    out: dict = {}
    for fname, src in mapping.items():
        if not isinstance(fname, str) or not fname.strip() or any(ord(c) < 32 or ord(c) == 127 for c in fname):
            raise InputError(f"frame names must be non-empty strings without control characters, got {fname!r}",
                             param="inputs")
        if isinstance(src, Image.Image):
            out[fname] = src
        elif isinstance(src, (str, os.PathLike)):
            if not os.path.isfile(os.fspath(src)):
                raise NotFoundError(f"input file(s) not found: {os.fspath(src)}", path=os.fspath(src), param="inputs")
            out[fname] = os.fspath(src)
        else:
            raise InputError(f"frame {fname!r} must be a PNG path or a PIL image, got {type(src).__name__}",
                             param="inputs")
    return out




def _validate_export_name(name) -> str:
    """`name` must be a plain, portable file stem: every output is `<out_dir>/<name>...`
    (:func:`mode8.errors.validate_output_name`, the one output-name rule)."""
    return validate_output_name(name, "export name")


def _gif_stem(anim: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]", "_", anim).strip(".") or "anim"


def preview_animation(anims: dict[str, dict]) -> str | None:
    """The animation `<name>.gif` shows: `idle` (or one ending in ``_idle``), else the first looping
    animation, else the first."""
    for a in anims:
        if a == "idle" or a.endswith("_idle"):
            return a
    for a, spec in anims.items():
        if spec.get("loop", True):
            return a
    return next(iter(anims), None)


def _write_gifs(frames: dict, anims: dict, out_dir: str, name: str, fps, scale: int, transparent: bool) -> dict:
    """One GIF per animation (`<name>_<anim>.gif` at the animation's fps) plus `<name>.gif` (see
    :func:`preview_animation`); frames in no animation only appear in `<name>.gif` when there is no
    animation at all."""
    per: dict[str, dict] = {}
    used: set[str] = set()
    for aname, spec in anims.items():
        stem = f"{name}_{_gif_stem(aname)}"
        k, base = 2, stem
        while stem in used:
            stem, k = f"{base}_{k}", k + 1
        used.add(stem)
        pairs = [(n, t) for n, t in zip(spec["frames"], frame_ticks(spec)) if n in frames]
        seq = [n for n, _ in pairs]
        if not seq:
            continue
        path = save_preview_gif({f"{i}:{n}": frames[n] for i, n in enumerate(seq)},
                                os.path.join(out_dir, f"{stem}.gif"), fps=spec["fps"], scale=scale,
                                transparent=transparent, ticks=[t for _, t in pairs])
        per[aname] = {"path": path, "fps": spec["fps"], "frames": len(seq), "loop": bool(spec.get("loop", True))}
    main = preview_animation({a: anims[a] for a in per})
    if main is not None:
        pairs = [(n, t) for n, t in zip(anims[main]["frames"], frame_ticks(anims[main])) if n in frames]
        seq, main_ticks = [n for n, _ in pairs], [t for _, t in pairs]
        main_fps = anims[main]["fps"]
    else:
        seq, main_fps, main_ticks = list(frames), fps, None
    gif = save_preview_gif({f"{i}:{n}": frames[n] for i, n in enumerate(seq)}, os.path.join(out_dir, f"{name}.gif"),
                           fps=main_fps, scale=scale, transparent=transparent, ticks=main_ticks)
    return {"path": gif, "fps": main_fps, "scale": scale, "frames": len(seq), "animation": main,
            "transparent": transparent, "animations": per}


def export_sprites(
    inputs: "str | os.PathLike | list[str] | dict[str, str | os.PathLike | Image.Image]",
    out_dir: str,
    name: str = "sprite",
    formats: list[str] | None = None,
    fps: int = 8,
    gif_scale: int = 4,
    godot_res_prefix: str | None = None,
    animations: dict | None = None,
    padding: int = 1,
    parts: str | None = None,
    parts_legend: dict | None = None,
    facing: str | None = None,
    bevel: float | str = "auto",
    levels: int = 8,
    emissive: str | list[str] = "auto",
    strength: float = 2.0,
    master=None,
    emissive_min_chroma: float = 0.13,
    emissive_min_lightness: float = 0.58,
    emissive_exclude: str | list | None = None,
    palette: str | list | None = None,
    engine_options: dict | None = None,
    *,
    gif_transparent: bool = False,
    scene_kind: str = "auto",
    actor_script: bool = True,
    relief: float = 2.0,
    extrude: int = 0,
    power_of_two: bool = False,
    box_overrides: dict | str | os.PathLike | None = None,
) -> dict:
    """Load frame PNGs and emit engine-ready exports; returns a JSON-friendly report.

    `inputs` is a directory (all `*.png`), a glob pattern, a file prefix
    (`out/hero_` or `out/hero`), a single PNG, an explicit list of PNGs, or an explicit
    ``{frame_name: png_path_or_PIL_image}`` mapping (names used verbatim, in mapping order).

    Frame naming for path inputs is deterministic and per file: the frame name is the file stem with
    ONE leading ``<name>_`` removed (`name` is the export name), nothing else -- ``hero_walk_0.png``
    -> ``walk_0`` and ``walk_0.png`` -> ``walk_0`` for ``name="hero"``, ``run_a.png`` stays ``run_a``,
    ``1.png`` stays ``1``. Adding or removing a frame never renames the others. A file whose stem is
    exactly `name` (an un-animated master next to its frames) is skipped (listed under ``skipped``)
    unless it is the only input. Directory / glob / prefix inputs are sorted naturally and never
    include this export's own PNG outputs (``<name>_atlas.png``, ``<name>_atlas_n.png``,
    ``<name>_atlas_e.png``, ``<name>_indexed.png``).

    `animations` (``{anim: {"frames": [...], "fps": n, "loop": bool, "durations"?: [ticks]}}``;
    per-animation ``fps`` a positive number, ``loop`` a bool, ``durations`` each frame's length in
    ticks of that fps, honored by every format) is, when omitted, read from the ``<prefix>.anim.json`` timing
    sidecar `mode8 anim` wrote next to the input PNGs (:func:`timing_sidecar_animations`; reported as
    ``timing_sidecar``, else ``None``), else inferred from the frame names. Frames are packed (and
    listed in ``frames``) animation by animation, so each animation is one contiguous run with its
    own ``meta.frameTags`` entry; frames in no animation follow in input order.

    `formats` is any of `atlas` (`<name>_atlas.png` + `<name>_atlas.json`), `godot` (`<name>.tres`, a
    `SpriteFrames` over the atlas PNG) and `gif` (one looping GIF per animation, `<name>_<anim>.gif` at
    that animation's fps, plus `<name>.gif`: the `idle` loop, else the first looping animation, else
    the first; `gif_transparent` keeps a transparent background) -- the default is those three --
    plus the opt-in `godot_scene` (`<name>.tscn`, see :func:`mode8.boxes.build_godot_scene`: a
    `CharacterBody2D` actor whose body shape is fitted to the feet, that autoplays `idle`, with
    per-frame hit/hurt boxes and, with `actor_script`, `mode8_actor.gd` for facing and one-shot
    animations; `scene_kind` ``"auto"`` / ``"character"`` / ``"static"`` / ``"sprite"`` picks the root,
    ``auto`` = character when the frames have actor animations (idle, walk, attack, ...), else a plain
    sprite; it also writes the `.tres` it instances and embeds the boxes in the atlas JSON when `atlas`
    is requested), `normal` (normal-map atlas, `<name>_lit.tres` `CanvasTexture` and
    `<name>_lit_frames.tres`, the `SpriteFrames` lit by `Light2D`; the scene uses it) and `emission`
    (emission atlas + shader/material; the scene gets an additive `Emission` overlay). `parts` /
    `parts_legend` / `facing` / `master` (a PNG path or image of the master the parts map was painted
    on) refine the boxes and maps; `bevel` / `strength` / `levels` / `relief` / `emissive` tune the lighting maps,
    and `emissive_min_chroma` / `emissive_min_lightness` / `emissive_exclude` (``#rrggbb`` colors never
    treated as emissive) tune the emission gate.

    Godot resources refer to each other by paths relative to themselves (``path="knight_atlas.png"``),
    so the export folder loads at any ``res://`` depth; a `godot_res_prefix` (``"res://assets"``)
    writes absolute ``<prefix>/<file>`` paths instead (:mod:`mode8.godot_paths`). The SpriteFrames
    wrap the atlas in a nearest-filter `CanvasTexture`, so they render crisp in a default project.

    The engine formats (`pixi`, `phaser`, `love2d`, `css`, `indexed`, `unity`; `unity` is
    experimental) always write the atlas PNG + JSON and are dispatched through
    `mode8.engines.write` with one shared `ExportContext`: its pivot is the same feet pivot the
    Godot scene uses (measured on :func:`mode8.boxes.pivot_reference`: the `idle` frame, else
    `master`, else the first frame), `palette` (a palette file / bundled name or a list of RGB colors) is only resolved and
    used for `indexed`, and `engine_options` (e.g. ``{"pixels_per_unit": 16,
    "guid_namespace": "my_game"}``) is passed through. Each engine's report is stored under
    `result[<format>]`.

    `name` must be a plain file stem (1-128 of ``[A-Za-z0-9_.-]``, starting alphanumeric, no ``..``;
    :func:`mode8.errors.validate_output_name`). An explicitly empty `formats` list is an error. Names, options, the palette and every engine's own
    checks (e.g. `indexed` palette / alpha, Unity `pixels_per_unit`) are validated before anything
    is written, so a `ValueError` leaves `out_dir` untouched (not even created). That includes
    `fps` / `gif_scale` (integers >= 1), every `animations` entry, `emissive` / `emissive_exclude` /
    `emissive_min_chroma` / `emissive_min_lightness` and `bevel` / `strength` / `levels` (checked even when no lighting
    map is requested).

    `box_overrides` (a ``boxes.json`` document or its path, :func:`mode8.boxes.apply_box_overrides`)
    replaces computed body / hurtbox / hitbox boxes in the scene and the atlas JSON ``boxes``.

    `extrude` (0..16 px) repeats every frame's edge pixels around it in the atlas and `power_of_two`
    rounds the atlas up to power-of-two sides (:func:`pack_atlas`); frame rects, pivots and every
    engine's metadata are unchanged by either, and the normal / emission atlases are extruded too.

    Every file is written atomically (temp file + ``os.replace``): an existing symlink at a
    destination is replaced, never written through.
    """
    if formats is not None and not list(formats):
        raise InputError(f"no export formats given; omit formats for the default or choose from "
                         f"{', '.join(EXPORT_FORMATS)}", param="formats")
    formats = list(dict.fromkeys(formats)) if formats else list(DEFAULT_EXPORT_FORMATS)
    unknown = [f for f in formats if f not in EXPORT_FORMATS]
    if unknown:
        raise InputError(f"unknown export format(s) {', '.join(unknown)}; choose from {', '.join(EXPORT_FORMATS)}",
                         param="formats")
    fps = _check_fps(fps, "fps", integer=True)
    gif_scale = _check_fps(gif_scale, "gif_scale", integer=True)
    fps = check_int(fps, "fps", 1, MAX_FPS)
    gif_scale = check_int(gif_scale, "gif_scale", 1, MAX_SCALE)
    padding = check_int(padding, "padding", 0, MAX_PADDING)
    extrude = check_extrude(extrude)
    if not isinstance(power_of_two, bool):
        raise InputError(f"power_of_two must be true or false, got {power_of_two!r}", param="power_of_two")
    _check_animations_arg(animations)
    from .maps import _check_gate, _check_params, _parse_exclude, parse_emissive

    _check_params(bevel, strength, levels)
    if isinstance(relief, bool) or not isinstance(relief, (int, float)) or not 0 <= relief <= 8:
        raise InputError(f"relief must be a number in [0, 8], got {relief!r}", param="relief")
    parse_emissive(emissive)
    _check_gate(emissive_min_chroma, emissive_min_lightness)
    _parse_exclude(emissive_exclude)
    # Validate names / res paths up front so a bad value never leaves a half-written out_dir.
    name = _validate_export_name(name)
    scene = "godot_scene" in formats
    lighting = "normal" in formats or "emission" in formats
    if scene:
        from .boxes import _validate_name as _validate_scene_name

        _validate_scene_name(name)
    if lighting:
        from .maps import _validate_name as _validate_map_name

        _validate_map_name(name)
    prefix = _godot_res_prefix(godot_res_prefix) if any(f in formats for f in GODOT_FORMATS) else None
    if scene:
        from .boxes import SCENE_KINDS

        if scene_kind not in SCENE_KINDS:
            raise InputError(f"scene_kind must be one of {', '.join(SCENE_KINDS)}, got {scene_kind!r}",
                             param="scene_kind")
    if not isinstance(actor_script, bool):
        raise InputError(f"actor_script must be true or false, got {actor_script!r}", param="actor_script")
    if not isinstance(gif_transparent, bool):
        raise InputError(f"gif_transparent must be true or false, got {gif_transparent!r}", param="gif_transparent")
    if box_overrides is not None and not isinstance(box_overrides, dict):
        from .boxes import load_box_overrides

        box_overrides = load_box_overrides(require_file(box_overrides, "box overrides"))
    engine_fmts = [f for f in formats if f in ENGINE_FORMATS]
    engine_palette = None
    engine_opts: dict = {}
    if engine_fmts:
        if engine_options is not None and not isinstance(engine_options, dict):
            raise InputError(f"engine_options must be a dict, got {type(engine_options).__name__}",
                             param="engine_options")
        engine_opts = dict(engine_options or {})
        if "indexed" in engine_fmts:  # the only engine that reads the palette
            engine_palette = _resolve_palette(palette)

    if isinstance(inputs, dict):
        name_to_src = _frames_from_mapping(inputs)
        skipped: list[str] = []
    else:
        name_to_src, skipped = frame_names_for_paths(_collect_inputs(inputs, name), name)
    if not name_to_src:
        raise InputError(f"no PNG frames found for {inputs!r}", param="inputs")
    if len(name_to_src) > MAX_FRAMES:
        raise InputError(f"{len(name_to_src)} frames; at most {MAX_FRAMES} can be exported at once", param="inputs")
    timing_sidecar = None
    if animations is None:  # `mode8 anim` recorded the timing next to its frames: keep it
        animations, timing_sidecar = timing_sidecar_animations(name_to_src)
        if animations:
            covered = {f for a in animations.values() for f in a["frames"]}
            loose = [f for f in name_to_src if f not in covered]
            for aname, anim in (infer_animations(loose, fps) if loose else {}).items():
                animations.setdefault(aname, anim)
    anims = _normalize_animations(animations, list(name_to_src), fps)
    # Pack each animation's frames next to each other, so every animation gets an Aseprite frameTag.
    name_to_src = {n: name_to_src[n] for n in _contiguous_order(list(name_to_src), anims)}
    frames: dict[str, Image.Image] = {}
    for fname, src in name_to_src.items():
        if isinstance(src, Image.Image):
            frames[fname] = src.convert("RGBA")
        else:
            with Image.open(src) as im:
                frames[fname] = im.convert("RGBA")
    if parts is not None:
        require_file(parts, "part map")
    master_im = None
    if master is not None:
        if isinstance(master, Image.Image):
            master_im = master.convert("RGBA")
        else:
            with Image.open(require_file(master, "master sprite")) as im:
                master_im = im.convert("RGBA")

    if "gif" in formats:  # before anything is written
        _check_gif_side(max(im.width for im in frames.values()), max(im.height for im in frames.values()), gif_scale)
    packed = None
    ctx = None
    if "atlas" in formats or "godot" in formats or scene or lighting or engine_fmts:
        atlas_name = f"{name}_atlas.png"
        packed = pack_atlas(frames, padding=padding, animations=anims, fps=fps, image_name=atlas_name,
                            power_of_two=power_of_two, extrude=extrude)
    if engine_fmts:
        from . import engines
        from .boxes import pivot_from_master, pivot_reference

        # Same feet reference as the Godot scene: the `idle` frame, else master, else the first frame.
        ref = pivot_reference(frames, master_im)
        atlas, meta = packed
        ctx = engines.ExportContext(
            name=name, out_dir=out_dir, frames=frames, atlas=atlas,
            atlas_png=os.path.join(out_dir, f"{name}_atlas.png"), meta=meta, animations=anims, fps=fps,
            palette=engine_palette, pivot=pivot_from_master(ref), options=engine_opts,
        )
        for fmt in engine_fmts:  # every engine check runs before the first file is written
            engines.validate(fmt, ctx)

    os.makedirs(out_dir, exist_ok=True)
    result: dict = {
        "name": name,
        "out_dir": out_dir,
        "formats": formats,
        "frame_count": len(frames),
        "frames": list(frames),
        "sources": [None if isinstance(v, Image.Image) else v for v in name_to_src.values()],
        "skipped": skipped,
        "animations": anims,
        "timing_sidecar": timing_sidecar,
        "files": [],
    }

    if packed is not None:
        atlas, meta = packed
        atlas_png = os.path.join(out_dir, atlas_name)
        _fsio.save_image(atlas_png, atlas)
        result["files"].append(atlas_png)
        result["atlas"] = {"image": atlas_png, "json": None, "size": [atlas.width, atlas.height], "frames": len(frames),
                           "extrude": extrude, "power_of_two": power_of_two}
        tres = os.path.join(out_dir, f"{name}.tres")
        if "godot" in formats or scene:
            res_path = godot_ref(atlas_png, referrer=tres, prefix=prefix, root=out_dir)
            _fsio.write_text(tres, build_godot_spriteframes(res_path, meta, anims))
            result["files"].append(tres)
            result["godot"] = {
                "tres": tres,
                "atlas_res_path": res_path,
                "animations": list(anims),
                "frames": len(frames),
            }
        mp = None
        if lighting:
            from .maps import export_lighting_maps_for_atlas

            mp = export_lighting_maps_for_atlas(
                frames, meta, out_dir, name=name, godot_res_prefix=prefix,
                parts_path=os.fspath(parts) if parts is not None else None,
                bevel=bevel, strength=strength, levels=levels, emissive=emissive, relief=relief,
                min_chroma=emissive_min_chroma, min_lightness=emissive_min_lightness, exclude=emissive_exclude,
                emit_normal="normal" in formats, emit_emission="emission" in formats,
            )
            if mp.get("normal_atlas"):  # SpriteFrames over the lit CanvasTexture: drop-in, reacts to Light2D
                lit_tres = os.path.join(out_dir, f"{name}_lit_frames.tres")
                text = build_godot_spriteframes(
                    godot_ref(atlas_png, referrer=lit_tres, prefix=prefix, root=out_dir), meta, anims,
                    normal_res_path=godot_ref(mp["normal_atlas"], referrer=lit_tres, prefix=prefix, root=out_dir))
                _fsio.write_text(lit_tres, text)
                mp["files"].append(lit_tres)
                mp["lit_frames"] = lit_tres
            result["maps"] = mp
        if scene:
            from .boxes import export_godot_scene

            tscn = os.path.join(out_dir, f"{name}.tscn")
            frames_file = (mp or {}).get("lit_frames") or tres
            emission_mat = ((mp or {}).get("emission") or {}).get("material")
            sc = export_godot_scene(
                frames, out_dir, name, godot_ref(frames_file, referrer=tscn, prefix=prefix, root=out_dir), anims,
                master=master_im, parts_path=os.fspath(parts) if parts is not None else None,
                parts_legend=parts_legend, facing=facing, fps=fps, kind=scene_kind,
                actor_script=actor_script, godot_res_prefix=prefix,
                emission_material_res_path=(godot_ref(emission_mat, referrer=tscn, prefix=prefix, root=out_dir)
                                            if emission_mat else None),
                box_overrides=box_overrides,
            )
            result["godot_scene"] = sc
            for f in sc.get("files") or [sc.get("tscn")]:
                if f and f not in result["files"]:
                    result["files"].append(f)
            if sc.get("boxes") is not None:
                meta["boxes"] = sc["boxes"]
        if "atlas" in formats or engine_fmts:
            atlas_json = os.path.join(out_dir, f"{name}_atlas.json")
            _fsio.write_json(atlas_json, meta)
            result["files"].append(atlas_json)
            result["atlas"]["json"] = atlas_json
        if mp is not None:
            for f in mp.get("files") or []:
                if f not in result["files"]:
                    result["files"].append(f)
        if ctx is not None:
            if scene and sc.get("pivot") is not None and list(sc["pivot"]) != list(ctx.pivot):
                # Same reference image, so this cannot differ; keep the scene authoritative anyway.
                ctx = dataclasses.replace(ctx, pivot=[int(v) for v in sc["pivot"]])
            for fmt in engine_fmts:
                report = engines.write(fmt, ctx)
                result[fmt] = report
                for f in report.get("files") or []:
                    if f not in result["files"]:
                        result["files"].append(f)

    if "gif" in formats:
        result["gif"] = _write_gifs(frames, anims, out_dir, name, fps, gif_scale, gif_transparent)
        result["files"] += [g["path"] for g in result["gif"]["animations"].values()]
        result["files"].append(result["gif"]["path"])

    return result


# ---------------------------------------------------------------------------
# `mode8 export <asset>` inside a project (T5-5)
# ---------------------------------------------------------------------------

#: Formats a project export writes when the project has a Godot folder (the starter layout).
PROJECT_GODOT_FORMATS = ("godot", "godot_scene")


def resolve_project_export(project_root: str | os.PathLike, asset: str) -> dict:
    """The :func:`export_sprites` arguments that export project asset `asset`, read from the project.

    * ``inputs``: ``assets/<asset>/frames/`` when it holds PNG frames, else ``assets/<asset>/master.png``;
    * ``animations``: the timing recorded in ``assets/<asset>/master.m8.json`` (ticks included), else
      None (inferred from frame names);
    * ``master``: ``assets/<asset>/master.png`` when it exists (boxes and pivot reference);
    * ``box_overrides``: ``assets/<asset>/boxes.json`` (hand-edited boxes) when it exists;
    * ``out_dir`` / ``formats``: ``godot/art/<asset>`` with ``godot,godot_scene`` when the project has a
      ``godot/project.godot`` (the starter layout), else ``exports/<asset>`` with the default formats;
    * ``name``: `asset`.

    Paths are absolute. An unknown asset is a :class:`NotFoundError` (``param="asset"``) that lists the
    project's assets.
    """
    root = os.path.abspath(os.fspath(project_root))
    validate_output_name(asset, "asset")
    adir = os.path.join(root, "assets", asset)
    master = os.path.join(adir, "master.png")
    frames_dir = os.path.join(adir, "frames")
    has_frames = os.path.isdir(frames_dir) and any(f.lower().endswith(".png") for f in os.listdir(frames_dir))
    if not (has_frames or os.path.isfile(master)):
        assets_dir = os.path.join(root, "assets")
        known = sorted(d for d in os.listdir(assets_dir) if os.path.isdir(os.path.join(assets_dir, d))) \
            if os.path.isdir(assets_dir) else []
        raise NotFoundError(f"no asset {asset!r} in {root}" + (f"; assets: {', '.join(known)}" if known else ""),
                            path=adir, param="asset")
    sidecar = os.path.join(adir, "master.m8.json")
    animations = load_animations_file(sidecar) if os.path.isfile(sidecar) else None
    boxes = os.path.join(adir, "boxes.json")
    godot = os.path.isfile(os.path.join(root, "godot", "project.godot"))
    return {
        "inputs": frames_dir if has_frames else master,
        "out_dir": os.path.join(root, "godot", "art", asset) if godot else os.path.join(root, "exports", asset),
        "name": asset,
        "formats": list(PROJECT_GODOT_FORMATS) if godot else list(DEFAULT_EXPORT_FORMATS),
        "animations": animations,
        "master": master if os.path.isfile(master) else None,
        "box_overrides": boxes if os.path.isfile(boxes) else None,
    }


def export_project_asset(project_root: str | os.PathLike, asset: str, **overrides) -> dict:
    """Export project asset `asset` (:func:`resolve_project_export`), any argument overridable by
    keyword (``formats=[...]``, ``out_dir=...``, ``fps=...``); the report gains ``project_export``
    (the resolved arguments)."""
    args = resolve_project_export(project_root, asset)
    for k, v in overrides.items():
        if v is not None:
            args[k] = v
    warnings: list[str] = []
    boxes = args.get("box_overrides")
    inputs = args.get("inputs")
    if isinstance(boxes, (str, os.PathLike)) and isinstance(inputs, (str, os.PathLike)) and os.path.isdir(inputs):
        # Edited boxes of frames the asset no longer has (a re-rig renamed `breath` to `idle_1`) are kept in
        # boxes.json by Studio; the export leaves them out with a warning instead of failing.
        from .boxes import load_box_overrides

        doc = load_box_overrides(boxes)
        names = {os.path.splitext(f)[0] for f in os.listdir(inputs) if f.lower().endswith(".png")}
        frames = (doc or {}).get("frames")
        if isinstance(frames, dict):
            orphaned = sorted(f for f in frames if f not in names)
            if orphaned:
                doc = {**doc, "frames": {f: v for f, v in frames.items() if f in names}}
                warnings.append(f"edited boxes of {len(orphaned)} frame(s) the asset no longer has were left out: "
                                + ", ".join(orphaned))
            args["box_overrides"] = doc
    result = export_sprites(**args)
    if warnings:
        result["warnings"] = [*(result.get("warnings") or []), *warnings]
    result["project_export"] = {k: (os.fspath(v) if isinstance(v, os.PathLike) else v)
                                for k, v in args.items() if k != "box_overrides"}
    result["project_export"]["box_overrides"] = os.fspath(boxes) if isinstance(boxes, (str, os.PathLike)) else None
    return result
