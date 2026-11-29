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

from PIL import Image

from .errors import InputError, NotFoundError, require_file, validate_output_name
from .limits import MAX_ATLAS_SIDE, MAX_FPS, MAX_FRAMES, MAX_GIF_SIDE, MAX_PADDING, MAX_SCALE, check_int
from . import __version__
from . import _fsio
from .anim import infer_animations
from .engines import ENGINE_FORMATS
from .recolor import export_palette_shader  # noqa: F401  (re-exported: Godot palette-swap shader export)

EXPORT_FORMATS = ("atlas", "godot", "gif", "godot_scene", "normal", "emission") + ENGINE_FORMATS
# What `export_sprites(formats=None)` writes; the scene / lighting-map formats are opt-in.
DEFAULT_EXPORT_FORMATS = ("atlas", "godot", "gif")
# Formats that emit Godot resources referencing `godot_res_prefix`.
GODOT_FORMATS = ("godot", "godot_scene", "normal", "emission")


def _godot_res_prefix(prefix) -> str:
    """Validate a ``res://`` prefix and normalize it (no trailing slash; ``res://`` stays ``res:/``
    so ``f"{prefix}/{file}"`` yields ``res://file``)."""
    if not isinstance(prefix, str) or not prefix.startswith("res://"):
        raise InputError(f"godot_res_prefix must be a string starting with 'res://', got {prefix!r}")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in prefix):
        raise InputError("godot_res_prefix must not contain newlines or control characters")
    if '"' in prefix or "'" in prefix or "\\" in prefix:
        raise InputError("godot_res_prefix must not contain quotes or backslashes")
    out = prefix.rstrip("/")
    if out == "res:":
        out = "res:/"
    return out


def _natural_key(name: str) -> list:
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", name)]


def _check_fps(value, label: str, *, integer: bool = False) -> int | float:
    """A positive, finite number (bools and strings are rejected); ``integer`` also requires an int >= 1."""
    kind = "a positive integer" if integer else "a positive number"
    if isinstance(value, bool) or not isinstance(value, (int, float)) or (integer and not isinstance(value, int)):
        raise InputError(f"{label} must be {kind}, got {value!r}")
    if not math.isfinite(value) or value <= 0 or (integer and value < 1):
        raise InputError(f"{label} must be {kind}, got {value!r}")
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
        raise InputError(f"animations must be a dict of name -> {{frames, fps, loop}}, got {type(animations).__name__}")
    for aname, anim in animations.items():
        where = f"animations[{aname!r}]"
        if not isinstance(aname, str) or not aname:
            raise InputError(f"animation names must be non-empty strings, got {aname!r}")
        if isinstance(anim, dict):
            seq = anim.get("frames")
            if "fps" in anim:
                _check_fps(anim["fps"], f"{where}.fps")
            if "loop" in anim and not isinstance(anim["loop"], bool):
                raise InputError(f"{where}.loop must be true or false, got {anim['loop']!r}")
        else:
            seq = anim
        if not isinstance(seq, (list, tuple)) or not all(isinstance(f, str) for f in seq):
            raise InputError(f"{where} frames must be a list of frame names")


def load_animations_file(path: str | os.PathLike) -> dict | None:
    """Read an ``animations`` map for :func:`export_sprites` from a JSON file.

    Accepts either a plain ``{anim: {"frames": [...], "fps": n, "loop": bool}}`` object or a Mode 8
    asset sidecar (``assets/<name>/master.m8.json``, recognised by its ``"schema": "mode8.asset/..."``
    key or the ``.m8.json`` suffix), whose ``frames.animations`` -- the timing Studio exports with -- is
    returned. A sidecar without recorded animations returns ``None`` (infer from frame names, as
    Studio does). The map is shape-checked (``ValueError``) before it is returned.
    """
    import json

    path = os.fspath(path)
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except FileNotFoundError:
        raise NotFoundError(f"animations file not found: {path}", path=path) from None
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise InputError(f"cannot read animations file {path}: {exc}") from None
    if not isinstance(data, dict):
        raise InputError(f"animations file {path} must hold a JSON object")
    schema = data.get("schema")
    if path.endswith(".m8.json") or (isinstance(schema, str) and schema.startswith("mode8.asset/")):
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
    true); frames that are not available are dropped, and an animation left with none is skipped.
    """
    if not animations:
        return infer_animations(frame_names, fps)
    _check_animations_arg(animations)
    known = set(frame_names)
    out: dict[str, dict] = {}
    for name, anim in animations.items():
        seq = anim.get("frames") if isinstance(anim, dict) else anim
        seq = [f for f in (seq or []) if f in known]
        if not seq:
            continue
        a_fps = anim.get("fps", fps) if isinstance(anim, dict) else fps
        loop = anim.get("loop", True) if isinstance(anim, dict) else True
        out[str(name)] = {"frames": seq, "fps": a_fps, "loop": bool(loop)}
    if not out:
        raise InputError("none of the provided animations reference an available frame")
    return out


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


def pack_atlas(
    frames: dict[str, Image.Image],
    padding: int = 1,
    animations: dict | None = None,
    fps: int = 8,
    image_name: str = "atlas.png",
    power_of_two: bool = False,
) -> tuple[Image.Image, dict]:
    """Pack named frames onto one RGBA atlas and return `(atlas_image, metadata)`.

    Frames keep their insertion order and are separated (and bordered) by `padding` transparent
    pixels so neighbours never bleed. `metadata` follows the TexturePacker JSON-hash layout
    (`frames[name].frame = {x, y, w, h}`) with Aseprite-style `duration` (ms) and
    `meta.frameTags`, plus an `animations` map (`{name: {"frames", "fps", "loop"}}`) that is
    inferred from frame-name prefixes unless given. `power_of_two=True` rounds the atlas up to
    power-of-two dimensions.
    """
    if not frames:
        raise InputError("pack_atlas needs at least one frame")
    padding = check_int(padding, "padding", 0, MAX_PADDING)
    if len(frames) > MAX_FRAMES:
        raise InputError(f"{len(frames)} frames; at most {MAX_FRAMES} can be packed into one atlas", param="frames")
    names = list(frames)
    images = [frames[n].convert("RGBA") for n in names]
    positions, (aw, ah) = _layout([im.size for im in images], padding)
    if power_of_two:
        aw = 1 << (aw - 1).bit_length()
        ah = 1 << (ah - 1).bit_length()
    if max(aw, ah) > MAX_ATLAS_SIDE:
        raise InputError(f"the packed atlas would be {aw}x{ah}; each side must be at most {MAX_ATLAS_SIDE} "
                         "(export fewer or smaller frames, or less padding)", param="atlas_size")

    atlas = Image.new("RGBA", (aw, ah), (0, 0, 0, 0))
    for im, pos in zip(images, positions):
        atlas.paste(im, pos)

    anims = _normalize_animations(animations, names, fps)
    durations = {n: int(round(1000 / max(1, fps))) for n in names}
    for anim in anims.values():
        for n in anim["frames"]:
            durations[n] = int(round(1000 / anim["fps"]))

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
    return atlas, meta


def _gd_id(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9_]", "_", name)


def _gd_str(text: str) -> str:
    return text.replace("\\", "\\\\").replace('"', '\\"')


def _gd_float(value) -> str:
    return repr(round(float(value), 4))


def build_godot_spriteframes(atlas_res_path: str, atlas_meta: dict, animations: dict | None = None) -> str:
    """Return the text of a Godot 4 `SpriteFrames` `.tres` resource for a packed atlas.

    Every frame becomes an `AtlasTexture` sub-resource cropping `atlas_res_path` (a `res://` path
    to the atlas PNG); frames are grouped into animations (`idle`, `walk`, `run`, `jump`,
    `attack`, ...) taken from `animations`, else `atlas_meta["animations"]`, else inferred from
    frame-name prefixes. Assign the resource to an `AnimatedSprite2D.sprite_frames`.
    """
    frames_meta = atlas_meta.get("frames") or {}
    if not frames_meta:
        raise InputError("atlas_meta has no frames")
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

    lines = [
        f'[gd_resource type="SpriteFrames" load_steps={len(names) + 2} format=3]',
        "",
        f'[ext_resource type="Texture2D" path="{_gd_str(atlas_res_path)}" id="1_atlas"]',
        "",
    ]
    for n in names:
        r = frames_meta[n]["frame"]
        lines += [
            f'[sub_resource type="AtlasTexture" id="{ids[n]}"]',
            'atlas = ExtResource("1_atlas")',
            f"region = Rect2({int(r['x'])}, {int(r['y'])}, {int(r['w'])}, {int(r['h'])})",
            "",
        ]

    blocks = []
    for aname, anim in anims.items():
        frame_items = ", ".join(
            '{\n"duration": 1.0,\n"texture": SubResource("%s")\n}' % ids[n] for n in anim["frames"]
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


def save_preview_gif(
    frames: dict[str, Image.Image],
    out_path: str,
    fps: int = 8,
    scale: int = 4,
    bg=(8, 8, 24),
) -> str:
    """Save a looping, nearest-neighbor upscaled GIF cycling through `frames` in order.

    Frames are composited over the opaque `bg` color (bottom-center anchored when sizes differ)
    and share one exact global palette, so no dithering or color drift is introduced.
    """
    if not frames:
        raise InputError("save_preview_gif needs at least one frame")
    if fps < 1 or scale < 1:
        raise InputError("fps and scale must be >= 1")
    images = [im.convert("RGBA") for im in frames.values()]
    cw = max(im.width for im in images)
    ch = max(im.height for im in images)
    _check_gif_side(cw, ch, scale)
    bg_rgb = tuple(int(v) for v in bg[:3])

    rgb_frames: list[Image.Image] = []
    colors: dict[tuple[int, int, int], None] = {bg_rgb: None}
    for im in images:
        px = im.load()
        for y in range(im.height):
            for x in range(im.width):
                r, g, b, a = px[x, y]
                px[x, y] = (r, g, b, 255 if a >= 128 else 0)
                if a >= 128:
                    colors[(r, g, b)] = None
        canvas = Image.new("RGBA", (cw, ch), (*bg_rgb, 255))
        canvas.alpha_composite(im, ((cw - im.width) // 2, ch - im.height))
        rgb_frames.append(canvas.convert("RGB").resize((cw * scale, ch * scale), Image.NEAREST))

    if len(colors) <= 256:
        flat = [v for c in colors for v in c]
        flat += list(bg_rgb) * (256 - len(colors))
        pal = Image.new("P", (1, 1))
        pal.putpalette(flat)
        out_frames = [f.quantize(palette=pal, dither=Image.Dither.NONE) for f in rgb_frames]
    else:
        out_frames = [f.quantize(colors=256, dither=Image.Dither.NONE) for f in rgb_frames]

    _fsio.save_image(
        out_path,
        out_frames[0],
        format="GIF",
        save_all=True,
        append_images=out_frames[1:],
        duration=max(20, int(round(1000 / fps / 10.0)) * 10),
        loop=0,
        disposal=1,
        optimize=False,
    )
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
            raise InputError(f"input file(s) not found: {', '.join(missing)}")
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
            raise InputError(f"duplicate frame name '{fname}' from {names[fname]} and {path}")
        names[fname] = path
    return names, skipped


def _frames_from_mapping(mapping: dict) -> dict[str, "str | Image.Image"]:
    """Validate an explicit ``{frame_name: path_or_Image}`` input (names are used verbatim)."""
    if not mapping:
        return {}
    out: dict = {}
    for fname, src in mapping.items():
        if not isinstance(fname, str) or not fname.strip() or any(ord(c) < 32 or ord(c) == 127 for c in fname):
            raise InputError(f"frame names must be non-empty strings without control characters, got {fname!r}")
        if isinstance(src, Image.Image):
            out[fname] = src
        elif isinstance(src, (str, os.PathLike)):
            if not os.path.isfile(os.fspath(src)):
                raise InputError(f"input file(s) not found: {os.fspath(src)}")
            out[fname] = os.fspath(src)
        else:
            raise InputError(f"frame {fname!r} must be a PNG path or a PIL image, got {type(src).__name__}")
    return out




def _validate_export_name(name) -> str:
    """`name` must be a plain, portable file stem: every output is `<out_dir>/<name>...`
    (:func:`mode8.errors.validate_output_name`, the one output-name rule)."""
    return validate_output_name(name, "export name")


def export_sprites(
    inputs: "str | os.PathLike | list[str] | dict[str, str | os.PathLike | Image.Image]",
    out_dir: str,
    name: str = "sprite",
    formats: list[str] | None = None,
    fps: int = 8,
    gif_scale: int = 4,
    godot_res_prefix: str = "res://assets",
    animations: dict | None = None,
    padding: int = 1,
    parts: str | None = None,
    parts_legend: dict | None = None,
    facing: str | None = None,
    bevel: float = 2.5,
    levels: int = 8,
    emissive: str | list[str] = "auto",
    strength: float = 2.0,
    master=None,
    emissive_min_chroma: float = 0.13,
    emissive_min_lightness: float = 0.58,
    emissive_exclude: str | list | None = None,
    palette: str | list | None = None,
    engine_options: dict | None = None,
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

    `animations` (``{anim: {"frames": [...], "fps": n, "loop": bool}}``; per-animation ``fps`` a
    positive number, ``loop`` a bool) is inferred from the frame names when omitted.

    `formats` is any of `atlas` (`<name>_atlas.png` + `<name>_atlas.json`), `godot` (`<name>.tres`, plus the atlas PNG it references at
    `<godot_res_prefix>/<name>_atlas.png`) and `gif` (`<name>.gif`) -- the default is those three --
    plus the opt-in `godot_scene` (`<name>.tscn`: AnimatedSprite2D with pivot and per-frame
    hit/hurt boxes; also writes the atlas + `.tres` it instances, and embeds the boxes in the atlas
    JSON when `atlas` is requested), `normal` (normal-map atlas + `CanvasTexture`) and `emission`
    (emission atlas + shader/material). `parts` / `parts_legend` / `facing` / `master` (a PNG
    path or image of the master the parts map was painted on) refine the boxes and maps;
    `bevel` / `strength` / `levels` / `emissive` tune the lighting maps, and `emissive_min_chroma` /
    `emissive_min_lightness` / `emissive_exclude` (``#rrggbb`` colors never treated as emissive) tune the emission gate.

    The engine formats (`pixi`, `phaser`, `love2d`, `css`, `indexed`, `unity`; `unity` is
    experimental) always write the atlas PNG + JSON and are dispatched through
    `mode8.engines.write` with one shared `ExportContext`: its pivot is the same feet pivot the
    Godot scene uses (`boxes.pivot_from_master` of `master`, else the `idle` frame, else the first
    frame), `palette` (a palette file / bundled name or a list of RGB colors) is only resolved and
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

    Every file is written atomically (temp file + ``os.replace``): an existing symlink at a
    destination is replaced, never written through.
    """
    if formats is not None and not list(formats):
        raise InputError(f"no export formats given; omit formats for the default or choose from "
                         f"{', '.join(EXPORT_FORMATS)}")
    formats = list(dict.fromkeys(formats)) if formats else list(DEFAULT_EXPORT_FORMATS)
    unknown = [f for f in formats if f not in EXPORT_FORMATS]
    if unknown:
        raise InputError(f"unknown export format(s) {', '.join(unknown)}; choose from {', '.join(EXPORT_FORMATS)}")
    fps = _check_fps(fps, "fps", integer=True)
    gif_scale = _check_fps(gif_scale, "gif_scale", integer=True)
    fps = check_int(fps, "fps", 1, MAX_FPS)
    gif_scale = check_int(gif_scale, "gif_scale", 1, MAX_SCALE)
    padding = check_int(padding, "padding", 0, MAX_PADDING)
    _check_animations_arg(animations)
    from .maps import _check_gate, _check_params, _parse_exclude, parse_emissive

    _check_params(bevel, strength, levels)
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
    engine_fmts = [f for f in formats if f in ENGINE_FORMATS]
    engine_palette = None
    engine_opts: dict = {}
    if engine_fmts:
        if engine_options is not None and not isinstance(engine_options, dict):
            raise InputError(f"engine_options must be a dict, got {type(engine_options).__name__}")
        engine_opts = dict(engine_options or {})
        if "indexed" in engine_fmts:  # the only engine that reads the palette
            engine_palette = _resolve_palette(palette)

    if isinstance(inputs, dict):
        name_to_src = _frames_from_mapping(inputs)
        skipped: list[str] = []
    else:
        name_to_src, skipped = frame_names_for_paths(_collect_inputs(inputs, name), name)
    if not name_to_src:
        raise InputError(f"no PNG frames found for {inputs!r}")
    if len(name_to_src) > MAX_FRAMES:
        raise InputError(f"{len(name_to_src)} frames; at most {MAX_FRAMES} can be exported at once", param="inputs")
    frames: dict[str, Image.Image] = {}
    for fname, src in name_to_src.items():
        if isinstance(src, Image.Image):
            frames[fname] = src.convert("RGBA")
        else:
            with Image.open(src) as im:
                frames[fname] = im.convert("RGBA")
    anims = _normalize_animations(animations, list(frames), fps)
    if parts is not None:
        require_file(parts, "parts map")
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
        packed = pack_atlas(frames, padding=padding, animations=anims, fps=fps, image_name=atlas_name)
    if engine_fmts:
        from . import engines
        from .boxes import pivot_from_master

        # The Godot scene's reference: master, else the `idle` frame, else the first frame.
        ref = master_im
        if ref is None:
            ref = frames["idle"] if frames.get("idle") is not None else next(iter(frames.values()))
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
        "files": [],
    }

    if packed is not None:
        atlas, meta = packed
        atlas_png = os.path.join(out_dir, atlas_name)
        _fsio.save_image(atlas_png, atlas)
        result["files"].append(atlas_png)
        result["atlas"] = {"image": atlas_png, "json": None, "size": [atlas.width, atlas.height], "frames": len(frames)}
        if "godot" in formats or scene:
            res_path = f"{prefix}/{atlas_name}"
            tres = os.path.join(out_dir, f"{name}.tres")
            _fsio.write_text(tres, build_godot_spriteframes(res_path, meta, anims))
            result["files"].append(tres)
            result["godot"] = {
                "tres": tres,
                "atlas_res_path": res_path,
                "animations": list(anims),
                "frames": len(frames),
            }
        if scene:
            from .boxes import export_godot_scene

            sc = export_godot_scene(
                frames, out_dir, name, f"{prefix}/{name}.tres", anims, master=master_im,
                parts_path=os.fspath(parts) if parts is not None else None,
                parts_legend=parts_legend, facing=facing, fps=fps,
            )
            result["godot_scene"] = sc
            if sc.get("tscn"):
                result["files"].append(sc["tscn"])
            if sc.get("boxes") is not None:
                meta["boxes"] = sc["boxes"]
        if "atlas" in formats or engine_fmts:
            atlas_json = os.path.join(out_dir, f"{name}_atlas.json")
            _fsio.write_json(atlas_json, meta)
            result["files"].append(atlas_json)
            result["atlas"]["json"] = atlas_json
        if lighting:
            from .maps import export_lighting_maps_for_atlas

            mp = export_lighting_maps_for_atlas(
                frames, meta, out_dir, name=name, godot_res_prefix=f"{prefix}/",
                parts_path=os.fspath(parts) if parts is not None else None,
                bevel=bevel, strength=strength, levels=levels, emissive=emissive,
                min_chroma=emissive_min_chroma, min_lightness=emissive_min_lightness, exclude=emissive_exclude,
                emit_normal="normal" in formats, emit_emission="emission" in formats,
            )
            result["maps"] = mp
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
        ordered = [n for a in anims.values() for n in a["frames"]]
        ordered += [n for n in frames if n not in ordered]
        gif = save_preview_gif({n: frames[n] for n in dict.fromkeys(ordered)}, os.path.join(out_dir, f"{name}.gif"), fps=fps, scale=gif_scale)
        result["files"].append(gif)
        result["gif"] = {"path": gif, "fps": fps, "scale": gif_scale, "frames": len(dict.fromkeys(ordered))}

    return result
