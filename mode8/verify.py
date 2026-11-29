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
            raise NotFoundError(f"frames not found: {root}", path=str(root))
    else:
        paths = [Path(p) for p in frames_or_dir]
    for p in paths:
        if not p.is_file():
            raise NotFoundError(f"frame not found: {p}", path=str(p))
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
    }


def _is_reference_name(name: str) -> bool:
    low = name.lower()
    return low == "idle" or low.endswith("_idle") or low.endswith("-idle")


def check_animation_stability(
    frames_or_dir: str | os.PathLike | list[str] | dict[str, Image.Image],
    max_foot_drift: int = 2,
    max_bbox_jitter: int = 4,
) -> dict:
    """Deterministic foot-plant / center / bbox-jitter diagnostics for one animation frame set.

    `frames_or_dir` is a directory of PNG frames (natural-sorted by filename), a list of PNG paths
    (kept in order), or a `{name: Image}` dict (kept in insertion order). The reference frame is
    `idle` (or `*_idle`) when present, else the first non-empty frame. Each frame reports its opaque
    (`alpha >= 128`) bbox `[x0, y0, x1, y1]` (inclusive), `foot_y = y1`, `cx = (x0 + x1) / 2` and:

    * `foot_drift_y = y1 - ref_y1`, `center_drift_x = cx - ref_cx`, `bbox_size_delta = [dw, dh]`;
    * `suggested_offset = [dx, dy]`: the integer translation that re-plants the frame on the
      reference foot line and center (`dx = round(ref_cx - cx)`, `dy = ref_y1 - y1`).

    A frame is an issue when `|foot_drift_y| > max_foot_drift`, `|center_drift_x| > max_bbox_jitter`,
    `max(|dw|, |dh|) > max_bbox_jitter`, or it has no opaque pixels. `pass` is True with no issues.
    """
    items = _load_frames(frames_or_dir)
    if not items:
        raise InputError("no animation frames to check")
    max_foot_drift = int(max_foot_drift)
    max_bbox_jitter = int(max_bbox_jitter)
    metrics = [(name, file, _frame_metrics(im)) for name, file, im in items]
    non_empty = [m for m in metrics if m[2]["pixels"]]
    ref = next((m for m in non_empty if _is_reference_name(m[0])), None) or (non_empty[0] if non_empty else None)
    ref_idx = next((i for i, m in enumerate(metrics) if m is ref), None)

    frames: list[dict] = []
    issues: list[dict] = []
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
        if not m["pixels"]:
            empty.append(name)
            row.update({"foot_drift_y": None, "center_drift_x": None, "bbox_size_delta": None,
                        "suggested_offset": None})
            issues.append({"frame": name, "kind": "empty", "msg": "frame has no opaque pixels"})
            frames.append(row)
            continue
        r = ref[2]
        foot = m["foot_y"] - r["foot_y"]
        center = round(m["cx"] - r["cx"], 2)
        dw, dh = m["width"] - r["width"], m["height"] - r["height"]
        row.update({
            "foot_drift_y": foot,
            "center_drift_x": center,
            "bbox_size_delta": [dw, dh],
            "suggested_offset": [int(round(r["cx"] - m["cx"])), int(r["foot_y"] - m["foot_y"])],
        })
        max_foot = max(max_foot, abs(foot))
        max_center = max(max_center, abs(center))
        if abs(foot) > max_foot_drift:
            issues.append({"frame": name, "kind": "foot_drift", "value": foot,
                           "msg": f"foot line drifts {foot:+d}px (max {max_foot_drift}); "
                                  f"shift by {row['suggested_offset']}"})
        if abs(center) > max_bbox_jitter:
            issues.append({"frame": name, "kind": "center_drift", "value": center,
                           "msg": f"horizontal center drifts {center:+g}px (max {max_bbox_jitter}); "
                                  f"shift by {row['suggested_offset']}"})
        if max(abs(dw), abs(dh)) > max_bbox_jitter:
            issues.append({"frame": name, "kind": "bbox_jitter", "value": [dw, dh],
                           "msg": f"bbox size changes by [{dw:+d}, {dh:+d}]px (max {max_bbox_jitter})"})
        frames.append(row)

    report = {
        "frame_count": len(frames),
        "reference": ref[0] if ref else None,
        "max_foot_drift_allowed": max_foot_drift,
        "max_bbox_jitter_allowed": max_bbox_jitter,
        "max_abs_foot_drift": max_foot,
        "max_abs_center_drift": round(max_center, 2),
        "empty_frames": empty,
        "frames": frames,
        "issues": issues,
        "pass": not issues,
    }
    if warnings:
        report["warnings"] = warnings
    return report


def _is_excluded(png: Path, root: Path, patterns: list[str]) -> bool:
    rel = png.relative_to(root).as_posix()
    return bool(patterns) and any(fnmatch.fnmatch(png.name, pat) or fnmatch.fnmatch(rel, pat) for pat in patterns)


def _animation_groups(root: Path, pngs: list[Path], include_root: bool = False) -> dict[str, list[Path]]:
    """Group frames by directory (relative to the assets root); only sets of 2+ frames.

    Loose PNGs directly in the root (`rel == "."`) are usually unrelated sprites (`tree.png`,
    `castle.png`), so the root is skipped unless `include_root=True`.
    """
    groups: dict[str, list[Path]] = {}
    for p in pngs:
        rel = p.parent.relative_to(root).as_posix()
        if rel == "." and not include_root:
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
    max_foot_drift: int = 2,
    max_bbox_jitter: int = 4,
    include_root: bool = False,
    quality: bool = False,
    quality_rules: list[str] | None = None,
    quality_strict: bool = False,
) -> dict:
    """Lint every PNG in `assets_dir` and return a structured report.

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
    """
    root = Path(assets_dir)
    if not root.is_dir():
        raise NotFoundError(f"assets dir not found: {root}", path=str(root))
    pal_path = resolve_palette(palette) if palette else None
    pal = load_palette_set(pal_path) if pal_path else None
    quality = bool(quality or quality_strict or quality_rules)
    if quality:
        from .quality import QUALITY_RULES, check_quality

        if quality_rules is not None:
            quality_rules = [quality_rules] if isinstance(quality_rules, str) else list(quality_rules)
            bad = [r for r in quality_rules if r not in QUALITY_RULES]
            if bad:
                raise InputError(f"unknown quality rule(s) {bad}; choose from {', '.join(QUALITY_RULES)}")
    pngs = sorted(root.rglob("*.png") if recursive else root.glob("*.png"))
    patterns = [p for p in (exclude or []) if p]
    results: list[dict] = []
    excluded: list[str] = []
    for png in pngs:
        rel = str(png.relative_to(root))
        if _is_excluded(png, root, patterns):
            excluded.append(rel)
            continue
        res = lint_sprite(str(png), palette=pal, check_interior_black=check_interior_black)
        row = {
            "file": rel,
            "pass": bool(res["pass"]),
            "size": res["size"],
            "colors": res["metrics"].get("colors", 0),
            "errors": res["errors"],
            "warnings": res["warnings"],
        }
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
    if excluded:
        out["excluded"] = excluded
    if check_anim:
        frames = [p for p in sorted(root.rglob("*.png")) if not _is_excluded(p, root, patterns)]
        animations = {
            rel: check_animation_stability(group, max_foot_drift=max_foot_drift, max_bbox_jitter=max_bbox_jitter)
            for rel, group in _animation_groups(root, frames, include_root=include_root).items()
        }
        out["animations"] = animations
        out["animation_pass"] = all(a["pass"] for a in animations.values())
        if not animations:
            hint = ("no frame subdirectories with 2+ PNGs found under assets_dir"
                    if not include_root else "no directory with 2+ PNG frames found under assets_dir")
            out.setdefault("warnings", []).append(
                f"check_anim: {hint}; loose root PNGs are only grouped as one animation with include_root=True")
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
    cmd = [godot_bin, "--path", str(project_dir), "--quit-after", str(quit_after), probe_scene]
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
    max_foot_drift: int = 2,
    max_bbox_jitter: int = 4,
    include_root: bool = False,
    quality: bool = False,
    quality_rules: list[str] | None = None,
    quality_strict: bool = False,
) -> dict:
    """Run every requested gate and return a combined report with an overall `pass`.

    `check_anim=True` adds the animation stability gate over every frame subdirectory of
    `assets_dir` (root-level PNGs only with `include_root=True`; see `verify_assets`).
    `quality=True` adds the advisory pixel-art quality report (``quality_summary``, ``quality_pass``
    and per-sprite ``quality_results`` for sprites with warnings); it only affects `pass` with
    `quality_strict=True`.
    """
    report: dict = {}
    ok = True
    if assets_dir is not None:
        assets = verify_assets(assets_dir, palette=palette, check_interior_black=check_interior_black, exclude=exclude,
                               check_anim=check_anim, max_foot_drift=max_foot_drift, max_bbox_jitter=max_bbox_jitter,
                               include_root=include_root, quality=quality, quality_rules=quality_rules,
                               quality_strict=quality_strict)
        report.update({k: assets[k] for k in ("assets_checked", "assets_pass", "failed_assets")})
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
    elif godot_project or probe_scene:
        report.setdefault("warnings", []).append("both godot_project and probe_scene are required for the Godot probe; skipped")
    if assets_dir is None and not (godot_project and probe_scene):
        raise InputError("nothing to verify: pass assets_dir and/or godot_project + probe_scene")
    report["pass"] = ok
    return report
