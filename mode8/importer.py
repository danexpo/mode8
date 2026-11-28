"""mode8.importer: bring existing sprite art into a Mode 8 project.

Three source types are supported by :func:`import_to_project`:

* an Aseprite document (``.ase`` / ``.aseprite``): composited frames, tags -> animations and
  per-tag fps taken from the frame durations;
* a directory of frame PNGs: natural-sorted, the shared ``<prefix>_`` stripped from the file stems
  (``hero_walk_0.png`` -> ``walk_0``) and animations inferred from the frame names;
* a single PNG sprite sheet / strip, cut into cells by :func:`slice_spritesheet` (explicit cell
  size, a ``cols`` x ``rows`` grid, or auto-detected square strips).

The result is an ordinary project asset: ``assets/<name>/master.png`` plus, for multi-frame sources,
``frames/<frame>.png`` with the animation map recorded in the sidecar exactly like a rig run, so the
asset can be edited in Mode 8 Studio, overridden per frame, and exported (atlas / Godot / GIF / ...).
When no palette is named, a GIMP ``.gpl`` is extracted from the imported pixels into the project's
``palettes/`` directory (``#000000`` stays reserved for the 1px outer outline).
"""
from __future__ import annotations

import os
import re
import struct
from pathlib import Path

import numpy as np
from PIL import Image

MAX_FRAMES = 256
MAX_CELLS = 4096
MAX_SHEET_SIDE = 8192
MAX_PALETTE_COLORS = 256
ALPHA_THRESHOLD = 128
ASEPRITE_EXTS = (".ase", ".aseprite")
_PALETTE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")


# ---------------------------------------------------------------------------
# Sprite-sheet slicing
# ---------------------------------------------------------------------------

def _int_arg(value, what: str, minimum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, np.integer)):
        raise ValueError(f"{what} must be an integer, got {value!r}")
    value = int(value)
    if value < minimum:
        raise ValueError(f"{what} must be >= {minimum}, got {value}")
    return value


def _grid_cell(total: int, n: int, margin: int, spacing: int, axis: str) -> int:
    """Cell length along one axis for an `n`-cell grid (symmetric margin first, then leading-only)."""
    for avail in (total - 2 * margin, total - margin):
        inner = avail - (n - 1) * spacing
        if inner >= n and inner % n == 0:
            return inner // n
    raise ValueError(
        f"{n} {'columns' if axis == 'x' else 'rows'} do not divide the {total}px sheet "
        f"{'width' if axis == 'x' else 'height'} evenly (margin={margin}, spacing={spacing}); "
        "pass cell_size instead"
    )


def _fit_count(total: int, cell: int, margin: int, spacing: int) -> int:
    return max(0, (total - margin + spacing) // (cell + spacing))


def _default_frame_names(n: int) -> list[str]:
    width = max(2, len(str(max(0, n - 1))))
    return [f"frame_{i:0{width}d}" for i in range(n)]


def _check_frame_names(names, count: int) -> list[str]:
    from .project import _validate_name

    if not isinstance(names, (list, tuple)) or not all(isinstance(n, str) for n in names):
        raise ValueError("names must be a list of strings")
    names = [n.strip() for n in names]
    if len(names) != count:
        raise ValueError(f"got {len(names)} frame name(s) for {count} frame(s)")
    for n in names:
        _validate_name(n, "frame name")
    dupes = sorted({n for n in names if names.count(n) > 1})
    if dupes:
        raise ValueError(f"duplicate frame name(s): {', '.join(dupes)}")
    return names


def _check_side(size, what: str = "source image") -> None:
    """Reject oversized images from their header size, *before* any pixels are decoded."""
    w, h = size
    if max(w, h) > MAX_SHEET_SIDE:
        raise ValueError(f"{what} {w}x{h} exceeds the {MAX_SHEET_SIDE}px side limit")


def _load_sheet(src) -> Image.Image:
    if isinstance(src, Image.Image):
        _check_side(src.size)
        im = src.convert("RGBA")
    else:
        with Image.open(os.fspath(src)) as raw:
            _check_side(raw.size)
            im = raw.convert("RGBA")
    if im.width < 1 or im.height < 1:
        raise ValueError("source image is empty")
    return im


def slice_spritesheet(
    src_path: str,
    cell_size: tuple[int, int] | None = None,
    cols: int | None = None,
    rows: int | None = None,
    margin: int = 0,
    spacing: int = 0,
    skip_empty: bool = True,
    names: list[str] | None = None,
) -> tuple[dict[str, Image.Image], dict]:
    """Cut a sprite sheet / strip PNG into named RGBA frames (row-major order).

    Layout, in order of precedence: an explicit ``cell_size=(w, h)`` (as many full cells as fit
    after the leading ``margin``, separated by ``spacing``); a ``cols`` and/or ``rows`` grid (cells
    must divide the sheet evenly; with only one of them the cells are square when that fits, else a
    single row / column); otherwise auto-detection: a horizontal strip of square ``h x h`` cells
    when ``w % h == 0``, a vertical strip of ``w x w`` cells when ``h % w == 0``, else one frame.

    Cells without a single pixel of alpha >= 128 are dropped when ``skip_empty``. Frames are named
    from ``names`` (one per kept frame) or ``frame_00``, ``frame_01``, ... Returns
    ``(frames, {"cell_size", "cols", "rows", "total_cells", "kept_frames", ...})``.
    """
    margin = _int_arg(margin, "margin", 0)
    spacing = _int_arg(spacing, "spacing", 0)
    if cols is not None:
        cols = _int_arg(cols, "cols", 1)
    if rows is not None:
        rows = _int_arg(rows, "rows", 1)
    im = _load_sheet(src_path)
    w, h = im.size

    if cell_size is not None:
        if not isinstance(cell_size, (list, tuple)) or len(cell_size) != 2:
            raise ValueError(f"cell_size must be (width, height), got {cell_size!r}")
        cw = _int_arg(cell_size[0], "cell width", 1)
        ch = _int_arg(cell_size[1], "cell height", 1)
        fit_c, fit_r = _fit_count(w, cw, margin, spacing), _fit_count(h, ch, margin, spacing)
        if cols is not None and cols > fit_c or rows is not None and rows > fit_r:
            raise ValueError(f"a {cols or fit_c}x{rows or fit_r} grid of {cw}x{ch} cells does not fit the {w}x{h} sheet")
        n_cols, n_rows = cols or fit_c, rows or fit_r
        layout = "cell_size"
    elif cols is not None or rows is not None:
        if cols is not None and rows is not None:
            cw = _grid_cell(w, cols, margin, spacing, "x")
            ch = _grid_cell(h, rows, margin, spacing, "y")
            n_cols, n_rows = cols, rows
        elif cols is not None:
            cw = _grid_cell(w, cols, margin, spacing, "x")
            n_cols = cols
            square_rows = _fit_count(h, cw, margin, spacing)
            if square_rows >= 1 and (h - 2 * margin + spacing) % (cw + spacing) == 0:
                ch, n_rows = cw, square_rows
            else:
                ch, n_rows = _grid_cell(h, 1, margin, spacing, "y"), 1
        else:
            ch = _grid_cell(h, rows, margin, spacing, "y")
            n_rows = rows
            square_cols = _fit_count(w, ch, margin, spacing)
            if square_cols >= 1 and (w - 2 * margin + spacing) % (ch + spacing) == 0:
                cw, n_cols = ch, square_cols
            else:
                cw, n_cols = _grid_cell(w, 1, margin, spacing, "x"), 1
        layout = "grid"
    else:
        if margin or spacing:
            raise ValueError("margin/spacing need an explicit layout: pass cell_size, cols or rows")
        if w > h and w % h == 0:
            cw = ch = h
            layout = "horizontal_strip"
        elif h > w and h % w == 0:
            cw = ch = w
            layout = "vertical_strip"
        else:
            cw, ch = w, h
            layout = "single"
        n_cols, n_rows = w // cw, h // ch

    if n_cols < 1 or n_rows < 1:
        raise ValueError(f"{cw}x{ch} cells do not fit the {w}x{h} sheet (margin={margin})")
    total = n_cols * n_rows
    if total > MAX_CELLS:
        raise ValueError(f"sheet has {total} cells; at most {MAX_CELLS} are supported")

    alpha = np.asarray(im)[..., 3]
    kept: list[Image.Image] = []
    empty: list[int] = []
    for r in range(n_rows):
        for c in range(n_cols):
            x0, y0 = margin + c * (cw + spacing), margin + r * (ch + spacing)
            if skip_empty and not (alpha[y0 : y0 + ch, x0 : x0 + cw] >= ALPHA_THRESHOLD).any():
                empty.append(r * n_cols + c)
                continue
            kept.append(im.crop((x0, y0, x0 + cw, y0 + ch)))
    if not kept:
        raise ValueError(f"all {total} cell(s) are empty (no pixel with alpha >= {ALPHA_THRESHOLD})")
    if len(kept) > MAX_FRAMES:
        raise ValueError(f"{len(kept)} non-empty frames; at most {MAX_FRAMES} can be imported")
    frame_names = _check_frame_names(names, len(kept)) if names is not None else _default_frame_names(len(kept))
    frames = dict(zip(frame_names, kept))
    meta = {
        "layout": layout,
        "source_size": [w, h],
        "cell_size": [cw, ch],
        "cols": n_cols,
        "rows": n_rows,
        "margin": margin,
        "spacing": spacing,
        "total_cells": total,
        "kept_frames": len(kept),
        "empty_cells": empty,
    }
    return frames, meta


# ---------------------------------------------------------------------------
# Source readers
# ---------------------------------------------------------------------------

def _safe_frame_stem(text: str) -> str:
    stem = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(text))
    stem = re.sub(r"\.{2,}", ".", stem).strip("_.-")  # never leave a '..' in a frame name
    return stem[:100].rstrip("_.-") or "tag"


def _check_aseprite_header(src: str) -> None:
    """Validate the 128-byte Aseprite header's frame count and canvas size before a full parse."""
    with open(src, "rb") as fh:
        head = fh.read(12)
    if len(head) < 12:
        raise ValueError("file too small to be an Aseprite document")
    magic, n_frames, width, height = struct.unpack_from("<4H", head, 4)
    if magic != 0xA5E0:
        raise ValueError("not an Aseprite document (bad header magic)")
    if n_frames > MAX_FRAMES:
        raise ValueError(f"Aseprite document has {n_frames} frames; at most {MAX_FRAMES} can be imported")
    _check_side((width, height), "Aseprite canvas")


def _validate_frame_names(names) -> None:
    """Every imported frame name must be a valid project frame name (checked before anything is written)."""
    from .project import _validate_name

    for n in names:
        try:
            _validate_name(n, "frame name")
        except ValueError as exc:
            raise ValueError(f"{exc}; rename the source file(s) or pass explicit frame names") from None


def _read_aseprite_frames(src: str) -> tuple[dict[str, Image.Image], dict[str, dict], int, dict]:
    """Aseprite document -> (frames, animations, document fps, info). Mirrors `mode8 aseprite import`."""
    from .aseprite import read_aseprite

    _check_aseprite_header(src)
    doc = read_aseprite(src)
    doc_frames = doc["frames"]
    if not doc_frames:
        raise ValueError("Aseprite document has no frames")
    durations = [max(1, int(f["duration_ms"] or 0)) for f in doc_frames]
    doc_fps = max(1, min(60, round(1000 / (sum(durations) / len(durations)))))
    frames: dict[str, Image.Image] = {}
    anims: dict[str, dict] = {}
    tagged: set[int] = set()
    for tag in doc["tags"]:
        lo, hi = max(0, int(tag["from"])), min(len(doc_frames) - 1, int(tag["to"]))
        if hi < lo:
            continue
        idxs = list(range(lo, hi + 1))
        if tag.get("direction") in ("reverse", "pingpong_reverse"):
            idxs.reverse()
        base = _safe_frame_stem(tag["name"])
        tname, k = base, 2
        while tname in anims or any(n == tname or n.startswith(tname + "_") for n in frames):
            tname, k = f"{base}_{k}", k + 1
        names = []
        for i, fi in enumerate(idxs):
            stem = tname if len(idxs) == 1 else f"{tname}_{i}"
            frames[stem] = doc_frames[fi]["image"].convert("RGBA")
            names.append(stem)
            tagged.add(fi)
        mean_ms = sum(durations[fi] for fi in idxs) / len(idxs)
        anims[tname] = {
            "frames": names,
            "fps": max(1, min(60, round(1000 / mean_ms))),
            "loop": bool(tag.get("loop", True)),
        }
    untagged = [f for f in doc_frames if f["index"] not in tagged]
    width = max(2, len(str(max(0, len(doc_frames) - 1))))
    loose: list[str] = []
    for f in untagged:
        stem = f"frame_{int(f['index']):0{width}d}"
        while stem in frames:
            stem += "_x"
        frames[stem] = f["image"].convert("RGBA")
        loose.append(stem)
    if loose:
        from .anim import infer_animations

        for aname, anim in infer_animations(loose, doc_fps).items():
            key, k = aname, 2
            while key in anims:
                key, k = f"{aname}_{k}", k + 1
            anims[key] = {**anim, "fps": doc_fps}
    info = {
        "size": list(doc["size"]),
        "color_depth": doc["color_depth"],
        "layers": [layer.get("name") for layer in doc.get("layers") or []],
        "tags": [t.get("name") for t in doc["tags"]],
        "durations_ms": durations,
        "warnings": list(doc.get("warnings") or []),
    }
    return frames, anims, doc_fps, info


def _read_png_dir(src: Path) -> tuple[dict[str, Image.Image], dict]:
    from .export import _infer_frame_names, _natural_key

    paths = sorted(
        (str(p) for p in src.glob("*.png") if p.is_file() and not p.name.startswith(".")),
        key=lambda p: _natural_key(os.path.basename(p)),
    )
    if not paths:
        raise ValueError(f"no PNG frames found in directory {src.name!r}")
    if len(paths) > MAX_FRAMES:
        raise ValueError(f"{len(paths)} PNG files; at most {MAX_FRAMES} frames can be imported")
    name_to_path, skipped = _infer_frame_names(paths)
    frames: dict[str, Image.Image] = {}
    for fname, path in name_to_path.items():
        with Image.open(path) as im:
            _check_side(im.size, f"frame {os.path.basename(path)!r}")
            frames[fname] = im.convert("RGBA")
    info = {"files": [os.path.basename(p) for p in name_to_path.values()],
            "skipped": [os.path.basename(p) for p in skipped]}
    return frames, info


# ---------------------------------------------------------------------------
# Palette extraction
# ---------------------------------------------------------------------------

def extract_palette_colors(frames, limit: int = MAX_PALETTE_COLORS) -> list[tuple[int, int, int]]:
    """Unique opaque (alpha >= 128), non-black colors across `frames`, sorted dark -> light."""
    seen: set[tuple[int, int, int]] = set()
    for im in frames:
        arr = np.asarray(im.convert("RGBA"))
        rgb = arr[..., :3][arr[..., 3] >= ALPHA_THRESHOLD]
        if rgb.size:
            for c in np.unique(rgb.reshape(-1, 3), axis=0):
                seen.add((int(c[0]), int(c[1]), int(c[2])))
        if len(seen) > limit + 1:
            break
    seen.discard((0, 0, 0))
    if len(seen) > limit:
        raise ValueError(
            f"the imported art has more than {limit} distinct opaque colors; pass an existing palette "
            "(--palette) or reduce the colors first (mode8 pixelize --colors N)"
        )
    return sorted(seen, key=lambda c: (0.299 * c[0] + 0.587 * c[1] + 0.114 * c[2], c))


def gpl_bytes(colors, title: str, comment: str | None = None) -> bytes:
    """A GIMP ``.gpl`` palette for `colors` (one ``R G B<TAB>#rrggbb`` line per color)."""
    safe = "".join(ch if ch.isprintable() else " " for ch in str(title)).strip()[:64] or "palette"
    lines = ["GIMP Palette", f"Name: {safe}", "Columns: 0"]
    lines.append(f"# {comment}" if comment else "#")
    lines += [f"{r:3d} {g:3d} {b:3d}\t#{r:02x}{g:02x}{b:02x}" for r, g, b in colors]
    return ("\n".join(lines) + "\n").encode("utf-8")


def _palette_stem(text: str) -> str:
    stem = re.sub(r"[^A-Za-z0-9_-]+", "_", text).strip("_-")[:64]
    return stem if stem and _PALETTE_NAME_RE.match(stem) else "imported"


# ---------------------------------------------------------------------------
# Project import
# ---------------------------------------------------------------------------

def project_palette_path(project, palette: str | None) -> str | None:
    """Project ``palettes/<name>.gpl`` first, then a bundled palette (same rules as Mode 8 Studio)."""
    from .pixelize import resolve_palette

    if not palette:
        return None
    stem = os.path.basename(str(palette))
    stem = stem[:-4] if stem.lower().endswith(".gpl") else stem
    local = project.root / "palettes" / f"{stem}.gpl"
    try:
        if local.is_file() and project.resolve_path(f"palettes/{stem}.gpl") == local.resolve():
            return str(local)
    except ValueError:
        pass
    try:
        return resolve_palette(stem)
    except FileNotFoundError as exc:
        raise ValueError(str(exc)) from None


def _pick_master(frames: dict[str, Image.Image], master_frame: str | None) -> str:
    if master_frame:
        if master_frame not in frames:
            raise ValueError(f"master_frame {master_frame!r} is not one of the imported frames: {', '.join(frames)}")
        return master_frame
    for cand in ("idle", "idle_0", "idle_00"):
        if cand in frames:
            return cand
    return next(iter(frames))


def import_to_project(
    src: str,
    project_root: str,
    asset_name: str,
    cell_size: tuple[int, int] | None = None,
    cols: int | None = None,
    rows: int | None = None,
    margin: int = 0,
    spacing: int = 0,
    skip_empty: bool = True,
    frame_names: list[str] | None = None,
    palette_name: str | None = None,
    master_frame: str | None = None,
    fps: int = 8,
    art_type: str | None = None,
    actor: str = "cli",
) -> dict:
    """Import an Aseprite file, a directory of PNG frames, or a PNG sprite sheet as a project asset.

    ``mode8.toml`` is created in `project_root` when missing. With a resolvable `palette_name`
    (project ``palettes/<name>.gpl`` or a bundled palette) that palette is assigned; otherwise the
    imported colors are written to ``palettes/<palette_name or asset_name>.gpl``. The master is
    `master_frame`, else ``idle``, else the first frame; multi-frame sources are recorded as the
    asset's ``frames/`` with their animation map, like a rig run. For Aseprite sources the fps comes
    from the document's frame durations (`fps` applies to PNG sources). Returns a JSON report.
    """
    from .project import (
        CONFIG_FILE,
        Mode8Project,
        _validate_actor,
        _validate_name,
        atomic_write_bytes,
        init_project,
    )
    _validate_name(asset_name, "asset name")
    _validate_actor(actor)
    fps = _int_arg(fps, "fps", 1)
    if fps > 60:
        raise ValueError("fps must be 1..60")
    if art_type is not None:
        from .gen import ART_TYPE_ORDER, ART_TYPES

        if art_type not in ART_TYPES:
            raise ValueError(f"unknown art_type {art_type!r}; choose from {', '.join(ART_TYPE_ORDER)}")
    if palette_name is not None and not isinstance(palette_name, str):
        raise ValueError("palette_name must be a string")
    palette_name = (palette_name or "").strip() or None

    src_path = Path(os.fspath(src))
    if not src_path.exists():
        raise FileNotFoundError(f"import source not found: {src_path.name}")

    info: dict = {}
    if src_path.is_dir():
        source_type = "png_dir"
        frames, info = _read_png_dir(src_path)
        if frame_names is not None:
            frames = dict(zip(_check_frame_names(frame_names, len(frames)), frames.values()))
        from .anim import infer_animations

        anims = infer_animations(list(frames), fps)
        used_fps = fps
    elif src_path.suffix.lower() in ASEPRITE_EXTS:
        source_type = "aseprite"
        frames, anims, used_fps, info = _read_aseprite_frames(str(src_path))
        if len(frames) > MAX_FRAMES:
            raise ValueError(f"{len(frames)} frames; at most {MAX_FRAMES} can be imported")
        if frame_names is not None:
            renamed = _check_frame_names(frame_names, len(frames))
            mapping = dict(zip(frames, renamed))
            frames = {mapping[k]: v for k, v in frames.items()}
            anims = {a: {**v, "frames": [mapping[f] for f in v["frames"]]} for a, v in anims.items()}
    elif src_path.suffix.lower() == ".png" or src_path.is_file():
        source_type = "spritesheet"
        frames, info = slice_spritesheet(str(src_path), cell_size=cell_size, cols=cols, rows=rows, margin=margin,
                                         spacing=spacing, skip_empty=skip_empty, names=frame_names)
        from .anim import infer_animations

        anims = infer_animations(list(frames), fps)
        used_fps = fps
    else:  # pragma: no cover - exists() but neither file nor dir
        raise ValueError(f"unsupported import source: {src_path.name}")

    sizes = {im.size for im in frames.values()}
    if len(sizes) != 1:
        raise ValueError(f"all frames must share one size, got {sorted(sizes)}")
    _validate_frame_names(frames)
    if master_frame:
        _pick_master(frames, master_frame)

    root = Path(os.fspath(project_root))
    project_initialized = not (root / CONFIG_FILE).is_file()
    if project_initialized:
        init_project(root)
    project = Mode8Project(root)
    if project.resolve_path(f"assets/{asset_name}/master.png").exists():
        raise FileExistsError(f"asset already exists: {asset_name}")

    # -- palette ---------------------------------------------------------------------
    palette_created = False
    pal_path: str | None = None
    pal_name: str | None = None
    if palette_name:
        try:
            pal_path = project_palette_path(project, palette_name)
        except ValueError:
            pal_path = None
        if pal_path is not None:
            stem = os.path.basename(palette_name)
            pal_name = stem[:-4] if stem.lower().endswith(".gpl") else stem
    if pal_path is None:
        target = palette_name or _palette_stem(asset_name)
        if not _PALETTE_NAME_RE.match(target) or ".." in target:
            raise ValueError(f"invalid palette name {target!r}: use 1-64 letters, digits, '_' or '-'")
        colors = extract_palette_colors(frames.values())
        if colors:
            data = gpl_bytes(colors, target, f"Extracted by mode8 import from {source_type} "
                                             "(#000000 reserved for the outline).")
            pdir = project.resolve_path("palettes")
            if pdir != project.root / "palettes":
                raise ValueError("the project palettes/ directory must not be a symlink")
            stem, k = target, 2
            while True:
                dest = project.root / "palettes" / f"{stem}.gpl"
                if dest.is_symlink():
                    raise ValueError(f"refusing to write through a symlinked palette: palettes/{stem}.gpl")
                if not dest.exists() or palette_name or dest.read_bytes() == data:
                    break  # an explicitly named (unresolvable) palette, a new file, or identical content
                stem, k = f"{target}_{k}", k + 1
            dest = project.resolve_path(f"palettes/{stem}.gpl")
            atomic_write_bytes(dest, data)
            pal_path, pal_name, palette_created = str(dest), stem, True
        else:  # only black / transparent pixels: fall back to the project default palette
            pal_name = project.load_config().get("default_palette")
            try:
                pal_path = project_palette_path(project, pal_name) if pal_name else None
            except ValueError:
                pal_path = None

    # -- asset --------------------------------------------------------------------------
    master_key = _pick_master(frames, master_frame)
    master_im = frames[master_key]
    prov: dict = {
        "source": "import",
        "import": {
            "source_type": source_type,
            "source_file": src_path.name,
            "frame_count": len(frames),
            "master_frame": master_key,
            "fps": used_fps,
        },
    }
    if source_type == "spritesheet":
        prov["import"].update({k: info[k] for k in ("layout", "cell_size", "cols", "rows", "margin", "spacing")})
    if art_type:
        prov["art_type"] = art_type
    project.create_asset(asset_name, master=master_im, palette=pal_name, provenance=prov, actor=actor)

    if len(frames) > 1:
        with project._locked():
            project.record_frames_generated(asset_name, frames, rig_name="imported", actor=actor)
            sc = project._read_sidecar(asset_name)
            fr = sc.setdefault("frames", {})
            fr["animations"] = anims
            fr["facing"] = None
            fr["parts_rig"] = False
            fr["rig_sha256"] = {f: project._snapshot_image(im) for f, im in frames.items()}
            project._write_sidecar(asset_name, sc)

    report = {
        "ok": True,
        "asset": asset_name,
        "project_root": str(project.root),
        "project_initialized": project_initialized,
        "source_type": source_type,
        "source": src_path.name,
        "palette": pal_name,
        "palette_path": (project.rel(Path(pal_path)) if pal_path and Path(pal_path).resolve().is_relative_to(project.root)
                         else pal_path),
        "palette_created": palette_created,
        "size": list(master_im.size),
        "frame_count": len(frames),
        "frames": list(frames),
        "frames_recorded": len(frames) > 1,
        "animations": anims if len(frames) > 1 else {},
        "master_frame": master_key,
        "fps": used_fps,
        "master": f"assets/{asset_name}/master.png",
    }
    if source_type == "spritesheet":
        report["sheet"] = info
    elif info:
        report["source_info"] = info
    return report


__all__ = ["slice_spritesheet", "import_to_project", "extract_palette_colors", "gpl_bytes"]
