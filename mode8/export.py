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
import json
import os
import re

from PIL import Image

from . import __version__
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
        raise ValueError(f"godot_res_prefix must be a string starting with 'res://', got {prefix!r}")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in prefix):
        raise ValueError("godot_res_prefix must not contain newlines or control characters")
    if '"' in prefix or "'" in prefix or "\\" in prefix:
        raise ValueError("godot_res_prefix must not contain quotes or backslashes")
    out = prefix.rstrip("/")
    if out == "res:":
        out = "res:/"
    return out


def _natural_key(name: str) -> list:
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", name)]


def _normalize_animations(animations: dict | None, frame_names: list[str], fps: int) -> dict[str, dict]:
    """Validate an animations map against the available frames, or infer one from frame names."""
    if not animations:
        return infer_animations(frame_names, fps)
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
        raise ValueError("none of the provided animations reference an available frame")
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
        raise ValueError("pack_atlas needs at least one frame")
    if padding < 0:
        raise ValueError("padding must be >= 0")
    names = list(frames)
    images = [frames[n].convert("RGBA") for n in names]
    positions, (aw, ah) = _layout([im.size for im in images], padding)
    if power_of_two:
        aw = 1 << (aw - 1).bit_length()
        ah = 1 << (ah - 1).bit_length()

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
        raise ValueError("atlas_meta has no frames")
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
        raise ValueError("save_preview_gif needs at least one frame")
    if fps < 1 or scale < 1:
        raise ValueError("fps and scale must be >= 1")
    images = [im.convert("RGBA") for im in frames.values()]
    cw = max(im.width for im in images)
    ch = max(im.height for im in images)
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

    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    out_frames[0].save(
        out_path,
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
    ``#rrggbb`` strings) to a de-duplicated ``list[tuple[int, int, int]]``; None stays None."""
    if palette is None:
        return None
    if isinstance(palette, (str, os.PathLike)):
        from .pixelize import load_palette, resolve_palette

        try:
            path = resolve_palette(os.fspath(palette))
        except FileNotFoundError as exc:
            raise ValueError(str(exc)) from None
        rows = load_palette(path).tolist()
    else:
        try:
            rows = list(palette)
        except TypeError:
            raise ValueError(f"palette must be a path or a list of RGB colors, got {type(palette).__name__}") from None
    out: list[tuple[int, int, int]] = []
    for row in rows:
        if isinstance(row, str):
            hx = row.strip().lstrip("#")
            if not re.fullmatch(r"[0-9a-fA-F]{6}", hx):
                raise ValueError(f"invalid palette color {row!r}; expected #rrggbb")
            rgb = (int(hx[0:2], 16), int(hx[2:4], 16), int(hx[4:6], 16))
        else:
            try:
                vals = [int(v) for v in list(row)[:3]]
            except (TypeError, ValueError):
                raise ValueError(f"invalid palette color {row!r}; expected an (r, g, b) triple") from None
            if len(vals) != 3 or any(v < 0 or v > 255 for v in vals):
                raise ValueError(f"invalid palette color {row!r}; expected an (r, g, b) triple in 0..255")
            rgb = (vals[0], vals[1], vals[2])
        out.append(rgb)
    if not out:
        raise ValueError("palette has no colors")
    return list(dict.fromkeys(out))


def _collect_inputs(source, name: str) -> list[str]:
    """Resolve a directory, glob pattern, file prefix, single file, or explicit list to PNG paths."""
    if isinstance(source, (list, tuple)):
        paths = [os.fspath(p) for p in source]
        missing = [p for p in paths if not os.path.isfile(p)]
        if missing:
            raise ValueError(f"input file(s) not found: {', '.join(missing)}")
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
    # Never re-ingest our own atlas / lighting atlases from a previous export into the same folder.
    own = {f"{name}_atlas.png", f"{name}_atlas_n.png", f"{name}_atlas_e.png"}
    found = [p for p in found if os.path.isfile(p) and os.path.basename(p) not in own]
    return sorted(found, key=lambda p: _natural_key(os.path.basename(p)))


def _infer_frame_names(paths: list[str]) -> tuple[dict[str, str], list[str]]:
    """Map frame name -> path by stripping the shared `<prefix>_` from file stems.

    `hero_idle.png, hero_walk_0.png` -> `idle, walk_0`. A file whose stem IS the shared prefix
    (the un-animated master next to its frames) is skipped. The prefix is left in place when
    stripping it would produce empty or purely numeric names (`walk_0, walk_1` stay as they are).
    """
    stems = [os.path.splitext(os.path.basename(p))[0] for p in paths]
    prefix = ""
    if len(stems) > 1:
        common = os.path.commonprefix(stems)
        bare = common if common in stems else None
        cut = common.rfind("_")
        if bare is not None and all(s == bare or s.startswith(bare + "_") for s in stems):
            prefix = bare + "_"
        elif cut >= 0:
            prefix = common[: cut + 1]
        # Back off one `_` segment at a time while stripping would leave empty/numeric names.
        while prefix and any(
            (not s[len(prefix) :]) or s[len(prefix) :].isdigit() for s in stems if s + "_" != prefix
        ):
            prefix = prefix[: prefix[:-1].rfind("_") + 1]
    names: dict[str, str] = {}
    skipped: list[str] = []
    for stem, path in zip(stems, paths):
        if prefix and stem + "_" == prefix:
            skipped.append(path)
            continue
        fname = stem[len(prefix) :] if prefix else stem
        if fname in names:
            raise ValueError(f"duplicate frame name '{fname}' from {names[fname]} and {path}")
        names[fname] = path
    return names, skipped


_EXPORT_NAME_BAD_RE = re.compile(r'[\x00-\x1f\x7f/\\<>:"|?*]')


def _validate_export_name(name) -> str:
    """`name` must be a plain, portable file stem: every output is `<out_dir>/<name>...`."""
    if not isinstance(name, str) or not name.strip():
        raise ValueError("export name must be a non-empty string")
    if len(name) > 128:
        raise ValueError("export name must be at most 128 characters")
    if _EXPORT_NAME_BAD_RE.search(name) or ".." in name or name.startswith("."):
        raise ValueError(
            f"invalid export name {name!r}: use a plain file stem (no path separators, control "
            "characters, '<>:\"|?*', '..' or leading '.')"
        )
    return name


def export_sprites(
    input_paths_or_dir: str | list[str],
    out_dir: str,
    name: str = "sprite",
    formats: list[str] | None = None,
    fps: int = 8,
    gif_scale: int = 4,
    godot_res_prefix: str = "res://assets",
    animations: dict | None = None,
    padding: int = 1,
    parts_path: str | None = None,
    parts_legend: dict | None = None,
    facing: str | None = None,
    bevel: float = 2.5,
    levels: int = 8,
    emissive: str | list[str] = "auto",
    strength: float = 2.0,
    master=None,
    min_chroma: float = 0.13,
    min_lightness: float = 0.58,
    exclude: str | list | None = None,
    palette: str | list | None = None,
    engine_options: dict | None = None,
) -> dict:
    """Load frame PNGs and emit engine-ready exports; returns a JSON-friendly report.

    `input_paths_or_dir` is a directory (all `*.png`), a glob pattern, a file prefix
    (`out/hero_` or `out/hero`), a single PNG, or an explicit list of PNGs. Frame names are the
    file stems minus their shared prefix. `formats` is any of `atlas` (`<name>_atlas.png` +
    `<name>_atlas.json`), `godot` (`<name>.tres`, plus the atlas PNG it references at
    `<godot_res_prefix>/<name>_atlas.png`) and `gif` (`<name>.gif`) -- the default is those three --
    plus the opt-in `godot_scene` (`<name>.tscn`: AnimatedSprite2D with pivot and per-frame
    hit/hurt boxes; also writes the atlas + `.tres` it instances, and embeds the boxes in the atlas
    JSON when `atlas` is requested), `normal` (normal-map atlas + `CanvasTexture`) and `emission`
    (emission atlas + shader/material). `parts_path` / `parts_legend` / `facing` / `master` (a PNG
    path or image of the master the parts map was painted on) refine the boxes and maps;
    `bevel` / `strength` / `levels` / `emissive` tune the lighting maps, and `min_chroma` /
    `min_lightness` / `exclude` (``#rrggbb`` colors never treated as emissive) tune the emission gate.

    The engine formats (`pixi`, `phaser`, `love2d`, `css`, `indexed`, `unity`; `unity` is
    experimental) always write the atlas PNG + JSON and are dispatched through
    `mode8.engines.write` with one shared `ExportContext`: its pivot is the same feet pivot the
    Godot scene uses (`boxes.pivot_from_master` of `master`, else the `idle` frame, else the first
    frame), `palette` (a palette file / bundled name or a list of RGB colors) is only resolved and
    used for `indexed`, and `engine_options` (e.g. ``{"pixels_per_unit": 16,
    "guid_namespace": "my_game"}``) is passed through. Each engine's report is stored under
    `result[<format>]`.

    `name` must be a plain file stem for every format (non-empty, at most 128 chars, no path
    separators, control characters, ``<>:"|?*``, ``..`` or leading ``.``; `normal` / `emission` are
    stricter). Names, options, the palette and every engine's own
    checks (e.g. `indexed` palette / alpha, Unity `pixels_per_unit`) are validated before anything
    is written, so a `ValueError` leaves `out_dir` untouched (not even created).
    """
    formats = list(dict.fromkeys(formats)) if formats else list(DEFAULT_EXPORT_FORMATS)
    unknown = [f for f in formats if f not in EXPORT_FORMATS]
    if unknown:
        raise ValueError(f"unknown export format(s) {', '.join(unknown)}; choose from {', '.join(EXPORT_FORMATS)}")
    if fps < 1:
        raise ValueError("fps must be >= 1")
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
            raise ValueError(f"engine_options must be a dict, got {type(engine_options).__name__}")
        engine_opts = dict(engine_options or {})
        if "indexed" in engine_fmts:  # the only engine that reads the palette
            engine_palette = _resolve_palette(palette)

    paths = _collect_inputs(input_paths_or_dir, name)
    if not paths:
        raise ValueError(f"no PNG frames found for {input_paths_or_dir!r}")
    name_to_path, skipped = _infer_frame_names(paths)
    frames: dict[str, Image.Image] = {}
    for fname, path in name_to_path.items():
        with Image.open(path) as im:
            frames[fname] = im.convert("RGBA")
    anims = _normalize_animations(animations, list(frames), fps)
    if parts_path is not None and not os.path.isfile(os.fspath(parts_path)):
        raise ValueError(f"parts map not found: {parts_path}")
    master_im = None
    if master is not None:
        if isinstance(master, Image.Image):
            master_im = master.convert("RGBA")
        else:
            with Image.open(os.fspath(master)) as im:
                master_im = im.convert("RGBA")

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
        "sources": list(name_to_path.values()),
        "skipped": skipped,
        "animations": anims,
        "files": [],
    }

    if packed is not None:
        atlas, meta = packed
        atlas_png = os.path.join(out_dir, atlas_name)
        atlas.save(atlas_png)
        result["files"].append(atlas_png)
        result["atlas"] = {"image": atlas_png, "json": None, "size": [atlas.width, atlas.height], "frames": len(frames)}
        if "godot" in formats or scene:
            res_path = f"{prefix}/{atlas_name}"
            tres = os.path.join(out_dir, f"{name}.tres")
            with open(tres, "w", encoding="utf-8") as fh:
                fh.write(build_godot_spriteframes(res_path, meta, anims))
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
                parts_path=os.fspath(parts_path) if parts_path is not None else None,
                parts_legend=parts_legend, facing=facing, fps=fps,
            )
            result["godot_scene"] = sc
            if sc.get("tscn"):
                result["files"].append(sc["tscn"])
            if sc.get("boxes") is not None:
                meta["boxes"] = sc["boxes"]
        if "atlas" in formats or engine_fmts:
            atlas_json = os.path.join(out_dir, f"{name}_atlas.json")
            with open(atlas_json, "w", encoding="utf-8") as fh:
                json.dump(meta, fh, indent=2)
                fh.write("\n")
            result["files"].append(atlas_json)
            result["atlas"]["json"] = atlas_json
        if lighting:
            from .maps import export_lighting_maps_for_atlas

            mp = export_lighting_maps_for_atlas(
                frames, meta, out_dir, name=name, godot_res_prefix=f"{prefix}/",
                parts_path=os.fspath(parts_path) if parts_path is not None else None,
                bevel=bevel, strength=strength, levels=levels, emissive=emissive,
                min_chroma=min_chroma, min_lightness=min_lightness, exclude=exclude,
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
