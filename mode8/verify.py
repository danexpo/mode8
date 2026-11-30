"""mode8.verify: Asset lint gate + optional live Godot 4 headless render-sync probe.

Two verification gates for agent-driven 2D pixel-art games:
  1. Static sprite lint (`mode8.lint`) over every PNG in an assets directory (binary alpha,
     optional palette membership, stray pixels, optional interior-black check).
  2. Live Godot 4 headless/Xvfb run of a probe scene that prints `SYNC_CHECK ... dx=<float>` lines,
     asserting the rendered art sprite stays locked to its gameplay actor within `max_dx` pixels.

Plus a deterministic animation stability diagnostic (`check_animation_stability`): per-frame opaque
bounding boxes, foot-plant (bottom row) drift, horizontal center drift and bbox size jitter against a
reference frame, with an exact integer `suggested_offset` that re-plants each drifting frame.
"""
from __future__ import annotations

import fnmatch
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import numpy as np
from PIL import Image

from .errors import InputError, NotFoundError
from .lint import lint_sprite
from .pixelize import load_palette_set, resolve_palette

SYNC_RE = re.compile(r"SYNC_CHECK\s+.*dx=([0-9.]+)")
ALPHA_THRESHOLD = 128
_NATURAL_RE = re.compile(r"(\d+)")


def _natural_key(name: str) -> list:
    """Sort key so `walk_2` < `walk_10` (canonical frame order)."""
    return [int(t) if t.isdigit() else t.lower() for t in _NATURAL_RE.split(name)]


def _load_frames(frames_or_dir) -> list[tuple[str, str | None, Image.Image]]:
    """Normalize a frames dir / list of PNG paths / {name: Image} dict to [(name, file, RGBA image)]."""
    items: list[tuple[str, str | None, Image.Image]] = []
    if isinstance(frames_or_dir, dict):
        for name, im in frames_or_dir.items():
            if isinstance(im, Image.Image):
                items.append((str(name), None, im.convert("RGBA")))
            else:
                with Image.open(im) as src:
                    items.append((str(name), os.fspath(im), src.convert("RGBA")))
        return items
    if isinstance(frames_or_dir, (str, os.PathLike)):
        root = Path(frames_or_dir)
        if root.is_dir():
            paths = sorted(root.glob("*.png"), key=lambda p: _natural_key(p.name))
        elif root.is_file():
            paths = [root]
        else:
            raise NotFoundError(f"frames not found: {root}", path=str(root), param="frames")
    else:
        paths = [Path(p) for p in frames_or_dir]
    for p in paths:
        if not p.is_file():
            raise NotFoundError(f"frame not found: {p}", path=str(p), param="frames")
        with Image.open(p) as src:
            src.seek(0)
            items.append((p.stem, str(p), src.convert("RGBA")))
    return items


def _frame_metrics(im: Image.Image) -> dict:
    opaque = np.asarray(im)[..., 3] >= ALPHA_THRESHOLD
    pixels = int(opaque.sum())
    if not pixels:
        return {"size": [im.width, im.height], "pixels": 0, "bbox": None, "width": 0, "height": 0,
                "foot_y": None, "cx": None}
    ys, xs = np.nonzero(opaque)
    x0, y0, x1, y1 = int(xs.min()), int(ys.min()), int(xs.max()), int(ys.max())
    return {
        "size": [im.width, im.height],
        "pixels": pixels,
        "bbox": [x0, y0, x1, y1],
        "width": x1 - x0 + 1,
        "height": y1 - y0 + 1,
        "foot_y": y1,
        "cx": round((x0 + x1) / 2, 2),
        # Pixel-mass center: where the body is. A swinging sword or cape moves the bbox center by
        # several px while the body stays put, so drift is measured on this.
        "mass_cx": round(float(xs.mean()), 2),
    }


def _is_reference_name(name: str) -> bool:
    low = name.lower()
    return low == "idle" or low.endswith("_idle") or low.endswith("-idle")


def _is_airborne_animation(name: str) -> bool:
    """An animation (name, optionally ``<prefix>_``-qualified) whose poses leave the ground on purpose."""
    from .anim import AIRBORNE_ANIMATIONS

    low = name.lower()
    return any(low == a or low.endswith("_" + a) or low.endswith("-" + a) for a in AIRBORNE_ANIMATIONS)


#: Animations whose silhouette changes on purpose (a weapon thrust out, a recoil): their bbox WIDTH
#: is not compared with the reference (the body center and the foot line still are).
POSE_ANIMATIONS = frozenset({"attack", "strike", "slash", "swing", "stab", "shoot", "fire", "cast", "throw",
                             "hurt", "hit", "knockback", "death", "die", "jump", "fall"})


def _is_pose_animation(name: str) -> bool:
    low = name.lower()
    return any(low == a or low.endswith("_" + a) or low.endswith("-" + a) for a in POSE_ANIMATIONS)


def _animation_of(names: list[str]) -> dict[str, str]:
    """{frame: animation} grouped like `export` groups them."""
    from .anim import infer_animations

    out: dict[str, str] = {}
    for aname, anim in infer_animations(names).items():
        for f in anim["frames"]:
            out.setdefault(f, aname)
    return out


def _airborne_frames(names: list[str]) -> dict[str, str]:
    """{frame: animation} for the frames of airborne animations, grouped like `export` groups them."""
    from .anim import infer_animations

    out: dict[str, str] = {}
    for aname, anim in infer_animations(names).items():
        if _is_airborne_animation(aname):
            for f in anim["frames"]:
                out.setdefault(f, aname)
    return out


#: Animation limits at the 1.0 reference height (32x36 sprites): 2 px foot drift, 4 px bbox jitter.
#: With no explicit limit, both scale with the frame height (:func:`anim_limits`).
ANIM_LIMIT_BASE = {"max_foot_drift": 2, "max_bbox_jitter": 4}


def anim_limits(height: int, max_foot_drift: int | None = None, max_bbox_jitter: int | None = None) -> dict:
    """Resolve the ``--check-anim`` limits for frames `height` px tall.

    An explicit limit is kept as given. A missing one scales with the frame height so a 64x72
    sprite is held to the same proportions as a 32x36 one: foot drift ``max(2, round(h / 18))``,
    bbox jitter ``max(4, round(h / 9))`` (36 px -> 2 / 4, 72 px -> 4 / 8, 144 px -> 8 / 16).
    Returns ``{"max_foot_drift", "max_bbox_jitter", "scaled": {name: bool}}``.
    """
    h = max(1, int(height))
    auto = {"max_foot_drift": max(ANIM_LIMIT_BASE["max_foot_drift"], int(round(h / 18))),
            "max_bbox_jitter": max(ANIM_LIMIT_BASE["max_bbox_jitter"], int(round(h / 9)))}
    out: dict = {"scaled": {}}
    for key, given in (("max_foot_drift", max_foot_drift), ("max_bbox_jitter", max_bbox_jitter)):
        if given is None:
            out[key] = auto[key]
            out["scaled"][key] = True
        else:
            if isinstance(given, bool) or int(given) < 0:
                raise InputError(f"{key} must be an integer >= 0, got {given!r}", param=key)
            out[key] = int(given)
            out["scaled"][key] = False
    return out


def _frames_rig(frames_or_dir) -> str | None:
    """The rig that drew these frames, read from the sidecar beside them: a ``mode8 anim`` timing sidecar
    (``*.anim.json``) in the frames folder, else a project asset's ``master.m8.json`` one folder up
    (``assets/<name>/frames``). None when there is none (a dict of images, or no sidecar)."""
    import json

    if isinstance(frames_or_dir, dict):
        return None
    if isinstance(frames_or_dir, (str, os.PathLike)):
        folder = Path(frames_or_dir)
        folder = folder if folder.is_dir() else folder.parent
    else:
        paths = [Path(p) for p in frames_or_dir]
        if not paths:
            return None
        folder = paths[0].parent
    candidates = sorted(folder.glob("*.anim.json")) + [folder.parent / "master.m8.json"]
    for sc in candidates:
        try:
            doc = json.loads(sc.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(doc, dict):
            continue
        # a timing sidecar has `rig` at the top; an asset sidecar records it in its frames record
        rig = doc.get("rig") if sc.name.endswith(".anim.json") else (doc.get("frames") or {}).get("rig")
        if isinstance(rig, str) and rig:
            return rig
    return None


#: Frame-set "rigs" that are not animations: a starter UI piece keeps its states (normal, hover, pressed ...)
#: in ``frames/``; they differ in size and pose by design, so ``--check-anim`` leaves them out.
NON_ANIMATION_RIGS = frozenset({"ui_states"})


def check_animation_stability(
    frames_or_dir: str | os.PathLike | list[str] | dict[str, Image.Image],
    max_foot_drift: int | None = None,
    max_bbox_jitter: int | None = None,
    deforming: bool | None = None,
) -> dict:
    """Deterministic foot-plant / center / bbox-jitter diagnostics for one animation frame set.

    `frames_or_dir` is a directory of PNG frames (natural-sorted by filename), a list of PNG paths
    (kept in order), or a `{name: Image}` dict (kept in insertion order). The reference frame is
    `idle` (or `*_idle`) when present, else the first non-empty frame. Each frame reports its opaque
    (`alpha >= 128`) bbox `[x0, y0, x1, y1]` (inclusive), `foot_y = y1`, `cx = (x0 + x1) / 2`, the
    pixel-mass center `mass_cx` (mean x of the opaque pixels: where the body is, unmoved by a swinging
    sword or cape) and:

    * `foot_drift_y = y1 - ref_y1`, `center_drift_x = mass_cx - ref_mass_cx`, `bbox_size_delta = [dw, dh]`;
    * `suggested_offset = [dx, dy]`: the integer translation that re-plants the frame on the
      reference foot line and body center (`dx = round(ref_mass_cx - mass_cx)`, `dy = ref_y1 - y1`).

    A frame is an issue when `|foot_drift_y| > max_foot_drift`, `|center_drift_x| > max_bbox_jitter`,
    `max(|dw|, |dh|) > max_bbox_jitter`, or it has no opaque pixels. `pass` is True with no issues.
    A limit left as ``None`` (the default) scales with the tallest frame canvas (:func:`anim_limits`:
    2 / 4 px at 36 px, 4 / 8 px at 72 px); the report's ``limits_scaled`` says which ones were.

    Each animation is held to its own anchor rule (frames are grouped into animations by name, like
    `mode8 export` groups them). Grounded animations (every one by default) keep their feet on the
    reference foot line. Airborne animations (:data:`mode8.anim.AIRBORNE_ANIMATIONS`: ``jump``,
    ``fall``, ``hurt``, ``hit``, ``knockback``, also ``<prefix>_jump`` ...) leave the ground on purpose,
    so only their horizontal drift (center and bbox width) is checked: each frame row says
    ``anchor: "grounded" | "airborne"`` and every check left out is listed in ``skipped_checks``
    (``{frame, animation, checks, reason}``) with its value still reported on the frame row.
    Pose animations (:data:`POSE_ANIMATIONS`: ``attack``, ``fire``, ``hurt``, ``jump`` ...) change the
    silhouette on purpose, so their bbox width is not compared (``checks: ["bbox_width"]``).
    Frames of a deforming rig (:data:`mode8.anim.DEFORMING_RIGS`: ``blob`` squashes and stretches) are not
    compared by bbox size at all (``checks: ["bbox_width", "bbox_height"]``); their feet and center still are.
    `deforming` None (the default) reads the rig from the sidecar beside the frames (``*.anim.json`` or the
    asset's ``master.m8.json``); the report says ``deforming`` and ``rig``.
    """
    from .anim import DEFORMING_RIGS

    rig = _frames_rig(frames_or_dir)
    if deforming is None:
        deforming = rig in DEFORMING_RIGS
    items = _load_frames(frames_or_dir)
    if not items:
        raise InputError("no animation frames to check", param="frames")
    limits = anim_limits(max(im.height for _, _, im in items), max_foot_drift, max_bbox_jitter)
    max_foot_drift = limits["max_foot_drift"]
    max_bbox_jitter = limits["max_bbox_jitter"]
    metrics = [(name, file, _frame_metrics(im)) for name, file, im in items]
    non_empty = [m for m in metrics if m[2]["pixels"]]
    ref = next((m for m in non_empty if _is_reference_name(m[0])), None) or (non_empty[0] if non_empty else None)
    ref_idx = next((i for i, m in enumerate(metrics) if m is ref), None)

    airborne = _airborne_frames([name for name, _, _ in metrics])
    anim_of = _animation_of([name for name, _, _ in metrics])
    if ref is not None and ref[0] in airborne:  # an airborne pose is never the foot-line reference
        ref = next((m for m in non_empty if m[0] not in airborne), ref)
        ref_idx = next((i for i, m in enumerate(metrics) if m is ref), None)
    frames: list[dict] = []
    issues: list[dict] = []
    skipped_checks: list[dict] = []
    empty: list[str] = []
    warnings: list[str] = []
    max_foot = 0
    max_center = 0.0
    sizes = {tuple(m[2]["size"]) for m in metrics}
    if len(sizes) > 1:
        warnings.append(f"frames have {len(sizes)} different canvas sizes: "
                        + ", ".join(f"{w}x{h}" for w, h in sorted(sizes)))
    for idx, (name, file, m) in enumerate(metrics):
        row: dict = {"name": name}
        if file is not None:
            row["file"] = file
        row.update(m)
        row["is_reference"] = idx == ref_idx
        row["anchor"] = "airborne" if name in airborne and idx != ref_idx else "grounded"
        if not m["pixels"]:
            empty.append(name)
            row.update({"foot_drift_y": None, "center_drift_x": None, "bbox_size_delta": None,
                        "suggested_offset": None})
            issues.append({"frame": name, "kind": "empty", "msg": "frame has no opaque pixels"})
            frames.append(row)
            continue
        r = ref[2]
        foot = m["foot_y"] - r["foot_y"]
        center = round(m["mass_cx"] - r["mass_cx"], 2)
        dw, dh = m["width"] - r["width"], m["height"] - r["height"]
        row.update({
            "foot_drift_y": foot,
            "center_drift_x": center,
            "bbox_size_delta": [dw, dh],
            "suggested_offset": [int(round(r["mass_cx"] - m["mass_cx"])), int(r["foot_y"] - m["foot_y"])],
        })
        grounded = row["anchor"] == "grounded"
        aname = anim_of.get(name, name)
        pose = idx != ref_idx and _is_pose_animation(aname)
        max_center = max(max_center, abs(center))
        if grounded:
            max_foot = max(max_foot, abs(foot))
        else:
            skipped_checks.append({
                "frame": name, "animation": airborne[name], "checks": ["foot_drift", "bbox_height"],
                "reason": f"'{airborne[name]}' leaves the ground on purpose; only horizontal drift is checked",
            })
        if deforming and idx != ref_idx:
            skipped_checks.append({
                "frame": name, "animation": aname, "checks": ["bbox_width", "bbox_height"],
                "reason": f"rig '{rig or 'deforming'}' squashes and stretches on purpose; the bbox size is not "
                          "compared",
            })
        elif pose:
            skipped_checks.append({
                "frame": name, "animation": aname, "checks": ["bbox_width"],
                "reason": f"'{aname}' changes the silhouette on purpose; its width is not compared",
            })
        if grounded and abs(foot) > max_foot_drift:
            issues.append({"frame": name, "kind": "foot_drift", "value": foot,
                           "msg": f"foot line drifts {foot:+d}px (max {max_foot_drift}); "
                                  f"shift by {row['suggested_offset']}"})
        if abs(center) > max_bbox_jitter:
            issues.append({"frame": name, "kind": "center_drift", "value": center,
                           "msg": f"horizontal center drifts {center:+g}px (max {max_bbox_jitter}); "
                                  f"shift by {row['suggested_offset']}"})
        if not deforming and max(0 if pose else abs(dw), abs(dh) if grounded else 0) > max_bbox_jitter:
            issues.append({"frame": name, "kind": "bbox_jitter", "value": [dw, dh],
                           "msg": f"bbox size changes by [{dw:+d}, {dh:+d}]px (max {max_bbox_jitter})"})
        frames.append(row)

    report = {
        "frame_count": len(frames),
        "reference": ref[0] if ref else None,
        "max_foot_drift_allowed": max_foot_drift,
        "max_bbox_jitter_allowed": max_bbox_jitter,
        "limits_scaled": limits["scaled"],
        "max_abs_foot_drift": max_foot,
        "max_abs_center_drift": round(max_center, 2),
        "empty_frames": empty,
        "frames": frames,
        "issues": issues,
        "skipped_checks": skipped_checks,
        "rig": rig,
        "deforming": bool(deforming),
        "pass": not issues,
    }
    if warnings:
        report["warnings"] = warnings
    return report


def _is_excluded(png: Path, root: Path, patterns: list[str]) -> bool:
    rel = png.relative_to(root).as_posix()
    return bool(patterns) and any(fnmatch.fnmatch(png.name, pat) or fnmatch.fnmatch(rel, pat) for pat in patterns)


ASSET_SIDECAR_NAME = "master.m8.json"

_FNT_PAGE_RE = re.compile(r"""^\s*<?\s*page\b[^\n]*?\bfile\s*=\s*"([^"]+)\"""", re.MULTILINE)


def _font_pages(folder: Path, cache: dict[Path, set[str]] | None = None) -> set[str]:
    """File names of the PNG pages the BMFont ``.fnt`` files in `folder` name (``page id=0 file="x.png"``,
    text or XML form): glyph atlases, not sprites."""
    if cache is not None and folder in cache:
        return cache[folder]
    pages: set[str] = set()
    for fnt in folder.glob("*.fnt"):
        try:
            text = fnt.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        pages |= {os.path.basename(m) for m in _FNT_PAGE_RE.findall(text)}
    if cache is not None:
        cache[folder] = pages
    return pages


def _single_color(png: Path) -> bool:
    """Every opaque pixel of `png` has the same RGB (a tint mask)."""
    with Image.open(png) as im:
        arr = np.asarray(im.convert("RGBA"))
    rgb = arr[..., :3][arr[..., 3] >= ALPHA_THRESHOLD]
    return len(rgb) > 0 and bool((rgb == rgb[0]).all())


def _animation_groups(root: Path, pngs: list[Path], include_root: bool = False) -> dict[str, list[Path]]:
    """Group frames by directory (relative to the assets root); only sets of 2+ frames.

    Loose PNGs directly in the root (`rel == "."`) are usually unrelated sprites (`tree.png`,
    `castle.png`), so the root is skipped unless `include_root=True`. A Mode 8 project asset folder
    (``assets/<name>/`` with its ``master.m8.json``) holds ``master.png`` / ``draft.png`` /
    ``parts.png``, not frames, so it is never an animation itself (its ``frames/`` folder is).
    """
    groups: dict[str, list[Path]] = {}
    for p in pngs:
        rel = p.parent.relative_to(root).as_posix()
        if rel == "." and not include_root:
            continue
        if (p.parent / ASSET_SIDECAR_NAME).is_file() and not (rel == "." and include_root):
            continue
        groups.setdefault(rel, []).append(p)
    return {k: sorted(v, key=lambda p: _natural_key(p.name)) for k, v in sorted(groups.items()) if len(v) >= 2}


def verify_assets(
    assets_dir: str | os.PathLike,
    palette: str | None = None,
    check_interior_black: bool = False,
    recursive: bool = False,
    exclude: list[str] | None = None,
    check_anim: bool = False,
    max_foot_drift: int | None = None,
    max_bbox_jitter: int | None = None,
    include_root: bool = False,
    quality: bool = False,
    quality_rules: list[str] | None = None,
    quality_strict: bool = False,
) -> dict:
    """Lint every PNG in `assets_dir` (with `recursive=True` also in its subfolders) and return a
    structured report.

    Checking nothing is an error, not a pass: when no PNG is linted (none found, or all excluded)
    and no animation is compared, or `check_anim=True` finds no animation folder, an
    :class:`~mode8.errors.InputError` (``param`` ``assets_dir`` / ``include_root``) says how to point at
    the right folder. Frames left out by `exclude` are listed in ``excluded`` (lint and animation gate).

    With `check_anim=True`, every frame subdirectory (found recursively, regardless of `recursive`)
    holding 2+ non-excluded PNG frames is also run through `check_animation_stability`; results land
    in `animations` (keyed by directory relative to `assets_dir`) and `animation_pass`. Loose PNGs
    directly in `assets_dir` are treated as unrelated sprites and skipped unless `include_root=True`
    (then keyed `.`); to check one flat frame folder, call `check_animation_stability(folder)` or
    pass `include_root=True`. `assets_pass` stays the lint-only verdict.

    With `quality=True` (implied by `quality_strict` / `quality_rules`), every sprite is also run
    through the advisory :func:`mode8.quality.check_quality` (optionally limited to `quality_rules`);
    each result gains a ``quality`` dict and the report a ``quality_summary``
    (``{sprites_checked, sprites_with_warnings, total_warnings}``) plus ``quality_pass``. Quality
    findings are advisory: they only count as failures for callers that pass `quality_strict=True`
    (see :func:`run_verify`).

    A BMFont page (a PNG that a ``.fnt`` in the same folder names as ``page ... file="x.png"``) is a glyph
    atlas, not a sprite: its rows say ``font_page: true`` and ``skipped_rules``; the ``stray`` rule is not
    applied (glyph dots are isolated on purpose), and a one-color page is a tint mask the engine colors at
    draw time (e.g. ``mode8 ui``'s white ``<name>_font.png``), so the palette rule is not applied either.
    Such pages are listed in ``tint_masks``; font pages are never animation frames.
    """
    root = Path(assets_dir)
    if not root.is_dir():
        raise NotFoundError(f"assets dir not found: {root}", path=str(root), param="assets_dir")
    pal_path = resolve_palette(palette) if palette else None
    pal = load_palette_set(pal_path) if pal_path else None
    quality = bool(quality or quality_strict or quality_rules)
    if quality:
        from .quality import QUALITY_RULES, check_quality

        if quality_rules is not None:
            quality_rules = [quality_rules] if isinstance(quality_rules, str) else list(quality_rules)
            bad = [r for r in quality_rules if r not in QUALITY_RULES]
            if bad:
                raise InputError(f"unknown quality rule(s) {bad}; choose from {', '.join(QUALITY_RULES)}",
                                 param="quality_rules")
    pngs = sorted(root.rglob("*.png") if recursive else root.glob("*.png"))
    patterns = [p for p in (exclude or []) if p]
    results: list[dict] = []
    excluded: list[str] = []
    tint_masks: list[str] = []
    page_cache: dict[Path, set[str]] = {}
    for png in pngs:
        rel = str(png.relative_to(root))
        if _is_excluded(png, root, patterns):
            excluded.append(rel)
            continue
        # A BMFont page (named by a sibling .fnt) is a glyph atlas: its glyph dots are isolated on purpose
        # (no `stray` rule), and a one-color page is a tint mask the engine colors at draw time (e.g. the
        # white `<name>_font.png` of `mode8 ui`): no palette rule either. Every other rule still applies.
        font_page = png.name in _font_pages(png.parent, page_cache)
        tint = font_page and _single_color(png)
        res = lint_sprite(str(png), palette=None if tint else pal, check_interior_black=check_interior_black)
        skipped = (["palette"] if tint and pal is not None else []) + (["stray"] if font_page else [])
        errors = [e for e in res["errors"] if e.get("rule") not in skipped]
        row = {
            "file": rel,
            "pass": bool(res["pass"]) if not font_page else not errors,
            "size": res["size"],
            "colors": res["metrics"].get("colors", 0),
            "errors": errors,
            "warnings": res["warnings"],
        }
        if font_page:
            row["font_page"] = True
            row["skipped_rules"] = skipped
        if tint:
            tint_masks.append(rel)
        if quality:
            with Image.open(png) as qim:
                qim.load()
                row["quality"] = check_quality(qim, palette=pal_path, rules=quality_rules)
        results.append(row)
    failed = [r for r in results if not r["pass"]]
    out = {
        "assets_dir": str(root),
        "assets_checked": len(results),
        "assets_pass": not failed,
        "failed_assets": failed,
        "results": results,
    }
    if tint_masks:
        out["tint_masks"] = tint_masks
    if quality:
        flagged = [r for r in results if r["quality"]["issues"]]
        out["quality_summary"] = {
            "sprites_checked": len(results),
            "sprites_with_warnings": len(flagged),
            "total_warnings": sum(len(r["quality"]["issues"]) for r in results),
            "rules": list(quality_rules) if quality_rules is not None else list(QUALITY_RULES),
            "strict": bool(quality_strict),
        }
        out["quality_pass"] = not flagged
    animations: dict[str, dict] = {}
    if check_anim:
        frames = []
        for p in sorted(root.rglob("*.png")):
            if _is_excluded(p, root, patterns):
                rel = str(p.relative_to(root))
                if rel not in excluded:
                    excluded.append(rel)
            elif p.name not in _font_pages(p.parent, page_cache):  # a glyph atlas is never a frame
                frames.append(p)
        animations = {
            rel: check_animation_stability(group, max_foot_drift=max_foot_drift, max_bbox_jitter=max_bbox_jitter)
            for rel, group in _animation_groups(root, frames, include_root=include_root).items()
            if _frames_rig(group) not in NON_ANIMATION_RIGS
        }
    if excluded:
        out["excluded"] = excluded
    if not results and not animations:
        if pngs or (check_anim and excluded):
            why = f"every PNG under {root} matches exclude {patterns}"
        elif not recursive and any(root.rglob("*.png")):
            why = (f"{root} has no PNG directly inside it (its PNGs are in subfolders; "
                   "check recursively or point assets_dir at the folder holding them)")
        else:
            why = f"no PNG found under {root}"
        raise InputError(f"nothing to verify: {why}; point assets_dir at the folder holding the exported "
                         "sprites (e.g. <project>/assets)", param="assets_dir", path=str(root))
    if check_anim:
        if not animations:
            loose = sum(1 for p in frames if p.parent == root)
            use_root = loose >= 2 and not include_root
            fix = (f"pass include_root (--include-root) to check its {loose} loose PNGs as one animation, or "
                   if use_root else "")
            raise InputError(
                f"check_anim found no animation to compare under {root} (an animation is a folder of 2+ PNG "
                f"frames, e.g. assets/<name>/frames): {fix}point assets_dir at the folder that holds the frame "
                "folders", param="include_root" if use_root else "assets_dir", path=str(root))
        out["animations"] = animations
        out["animation_pass"] = all(a["pass"] for a in animations.values())
    return out


def verify_godot_probe(
    project_dir: str | os.PathLike,
    probe_scene: str,
    max_dx: float = 2.5,
    godot_bin: str = "godot",
    quit_after: int = 180,
    timeout_s: float = 60,
) -> dict:
    """Run a Godot 4 probe scene (under xvfb-run when headless on Linux) and check SYNC_CHECK drift."""
    if shutil.which(godot_bin) is None:
        return {"cmd": [godot_bin], "pass": False, "sync_ok": False,
                "failure": {"type": "GodotNotFound",
                            "msg": f"Godot binary not found: {godot_bin!r} (set GODOT_BIN or pass godot_bin)"}}
    cmd = [godot_bin, "--path", str(project_dir), "--audio-driver", "Dummy", "--quit-after", str(quit_after),
           probe_scene]
    if sys.platform.startswith("linux") and not os.environ.get("DISPLAY") and shutil.which("xvfb-run"):
        cmd = ["xvfb-run", "-a", "-s", "-screen 0 1280x720x24"] + cmd
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_s)
    except FileNotFoundError as exc:
        return {"cmd": cmd, "pass": False, "sync_ok": False,
                "failure": {"type": "GodotNotFound", "msg": f"Godot binary not found: {exc}"}}
    except subprocess.TimeoutExpired:
        return {"cmd": cmd, "pass": False, "sync_ok": False,
                "failure": {"type": "TimeoutExpired", "msg": f"Godot probe timed out after {timeout_s}s"}}
    combined = (proc.stdout or "") + "\n" + (proc.stderr or "")
    matches = [float(m.group(1)) for m in SYNC_RE.finditer(combined)]
    sync_ok = bool(matches) and max(matches) <= max_dx
    return {
        "cmd": cmd,
        "returncode": proc.returncode,
        "sync_samples": len(matches),
        "max_dx": max(matches) if matches else None,
        "max_dx_allowed": max_dx,
        "sync_ok": sync_ok,
        "pass": proc.returncode == 0 and sync_ok,
        "tail": combined.splitlines()[-15:],
    }


def image_diff(a: Image.Image | str | os.PathLike, b: Image.Image | str | os.PathLike, tolerance: int = 0) -> dict:
    """Compare two images pixel by pixel (RGBA): ``{"size_match", "diff_pixels", "max_channel_diff",
    "total_pixels"}``; a pixel differs when any channel differs by more than `tolerance`."""
    def _load(x):
        if isinstance(x, Image.Image):
            return x.convert("RGBA")
        with Image.open(x) as im:
            return im.convert("RGBA")

    ia, ib = _load(a), _load(b)
    total = ia.width * ia.height
    if ia.size != ib.size:
        return {"size_match": False, "diff_pixels": total, "max_channel_diff": 255, "total_pixels": total}
    da = np.abs(np.asarray(ia, dtype=np.int16) - np.asarray(ib, dtype=np.int16))
    return {"size_match": True, "diff_pixels": int((da.max(axis=-1) > int(tolerance)).sum()),
            "max_channel_diff": int(da.max()) if da.size else 0, "total_pixels": total}


def verify_godot_render(
    project_dir: str | os.PathLike,
    scene: str,
    frame: int = 30,
    golden: str | os.PathLike | None = None,
    out_dir: str | os.PathLike | None = None,
    max_diff_pixels: int = 0,
    tolerance: int = 0,
    scale: int = 1,
    godot_bin: str | None = None,
    timeout_s: float = 180,
) -> dict:
    """Render `scene` (a ``res://`` path) of a Godot 4 project for real and check the frame.

    The scene runs with the OpenGL 3 renderer under ``xvfb-run`` with software GL (no GPU, no display;
    :func:`mode8.godot_project.capture`), and frame `frame` (t = frame / 60 s) is saved to
    `out_dir` (default ``<project>/.mode8_render``) as ``render.png``. It passes when Godot printed no
    ``ERROR`` line while importing and running, and, with a `golden` PNG, when at most
    `max_diff_pixels` pixels differ by more than `tolerance` in any channel. A missing Godot or Xvfb is
    a failure with ``failure.type`` ``RenderUnavailable`` (never a pass).
    """
    from .godot_project import capture, render_support

    if isinstance(frame, bool) or not isinstance(frame, int) or frame < 1:
        raise InputError(f"frame must be an integer >= 1, got {frame!r}", param="frame")
    if golden is not None and not os.path.isfile(os.fspath(golden)):
        raise NotFoundError(f"golden image not found: {golden}", path=os.fspath(golden), param="golden")
    ok, reason = render_support(godot_bin)
    if not ok:
        return {"pass": False, "scene": scene, "image": None, "errors": [],
                "failure": {"type": "RenderUnavailable", "msg": reason}}
    out = os.fspath(out_dir) if out_dir is not None else os.path.join(os.fspath(project_dir), ".mode8_render")
    res = capture(project_dir, scene, {"render": frame}, out, scale=scale, godot_bin=godot_bin, timeout=timeout_s)
    image = res["files"].get("render")
    report: dict = {"scene": scene, "frame": frame, "image": image, "errors": res["errors"],
                    "returncode": res["returncode"], "scene_report": res["report"]}
    passed = bool(res["ok"] and image)
    if not image:
        report["failure"] = {"type": "RenderFailed", "msg": "Godot did not save the frame; see errors / tail"}
        report["tail"] = res["log"][-15:]
    if golden is not None:
        report["golden"] = os.fspath(golden)
        if image:
            diff = image_diff(image, golden, tolerance=tolerance)
            report.update(diff)
            report["max_diff_pixels"] = int(max_diff_pixels)
            passed = passed and diff["size_match"] and diff["diff_pixels"] <= int(max_diff_pixels)
    report["pass"] = passed
    return report


def run_verify(
    assets_dir: str | os.PathLike | None = None,
    palette: str | None = None,
    godot_project: str | os.PathLike | None = None,
    probe_scene: str | None = None,
    max_dx: float = 2.5,
    godot_bin: str | None = None,
    check_interior_black: bool = False,
    exclude: list[str] | None = None,
    check_anim: bool = False,
    max_foot_drift: int | None = None,
    max_bbox_jitter: int | None = None,
    include_root: bool = False,
    quality: bool = False,
    quality_rules: list[str] | None = None,
    quality_strict: bool = False,
    render_scene: str | None = None,
    render_golden: str | os.PathLike | None = None,
    render_frame: int = 30,
    render_max_diff_pixels: int = 0,
) -> dict:
    """Run every requested gate and return a combined report with an overall `pass`.

    The lint gate checks every PNG under `assets_dir`, subfolders included (so a project's
    ``assets/`` folder checks every asset); exclude a subtree with e.g. ``exclude=["frames/*"]``.
    Checking nothing (no PNG found / all excluded / no animation folder for `check_anim`) is an
    :class:`~mode8.errors.InputError`, never a pass.
    `check_anim=True` adds the animation stability gate over every frame subdirectory of
    `assets_dir` (root-level PNGs only with `include_root=True`; see `verify_assets`).
    `quality=True` adds the advisory pixel-art quality report (``quality_summary``, ``quality_pass``
    and per-sprite ``quality_results`` for sprites with warnings); it only affects `pass` with
    `quality_strict=True`.
    `render_scene` (a ``res://`` scene of `godot_project`) adds the real render gate
    (:func:`verify_godot_render`, report key ``godot_render``), compared to `render_golden` when given.
    """
    report: dict = {}
    ok = True
    if assets_dir is not None:
        assets = verify_assets(assets_dir, palette=palette, check_interior_black=check_interior_black, exclude=exclude,
                               recursive=True,
                               check_anim=check_anim, max_foot_drift=max_foot_drift, max_bbox_jitter=max_bbox_jitter,
                               include_root=include_root, quality=quality, quality_rules=quality_rules,
                               quality_strict=quality_strict)
        report.update({k: assets[k] for k in ("assets_checked", "assets_pass", "failed_assets")})
        if assets.get("tint_masks"):
            report["tint_masks"] = assets["tint_masks"]
        if "excluded" in assets:
            report["excluded"] = assets["excluded"]
        ok = ok and assets["assets_pass"]
        if check_anim:
            report["animations"] = assets["animations"]
            report["animation_pass"] = assets["animation_pass"]
            ok = ok and assets["animation_pass"]
        if "quality_summary" in assets:
            report["quality_summary"] = assets["quality_summary"]
            report["quality_pass"] = assets["quality_pass"]
            report["quality_results"] = [
                {"file": r["file"], "score": r["quality"]["score"], "issues": r["quality"]["issues"]}
                for r in assets["results"] if r["quality"]["issues"]
            ]
            if quality_strict:
                ok = ok and assets["quality_pass"]
        if assets.get("warnings"):
            report.setdefault("warnings", []).extend(assets["warnings"])
    if godot_project and probe_scene:
        probe = verify_godot_probe(
            godot_project, probe_scene, max_dx=max_dx, godot_bin=godot_bin or os.environ.get("GODOT_BIN", "godot")
        )
        report["godot_probe"] = probe
        ok = ok and probe["pass"]
    elif probe_scene:
        report.setdefault("warnings", []).append("both godot_project and probe_scene are required for the Godot probe; skipped")
    if render_scene:
        if not godot_project:
            raise InputError("render_scene needs godot_project", param="godot_project")
        render = verify_godot_render(godot_project, render_scene, frame=render_frame, golden=render_golden,
                                     max_diff_pixels=render_max_diff_pixels,
                                     godot_bin=godot_bin or os.environ.get("GODOT_BIN"))
        report["godot_render"] = render
        ok = ok and render["pass"]
    elif godot_project and not probe_scene:
        report.setdefault("warnings", []).append(
            "both godot_project and probe_scene are required for the Godot probe; skipped")
    if assets_dir is None and not (godot_project and (probe_scene or render_scene)):
        raise InputError("nothing to verify: pass assets_dir and/or godot_project + probe_scene / render_scene",
                         param="assets_dir")
    report["pass"] = ok
    return report
