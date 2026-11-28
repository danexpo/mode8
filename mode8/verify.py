"""mode8.verify: Asset lint gate + optional live Godot 4 headless render-sync probe.

Two verification gates for agent-driven 2D pixel-art games:
  1. Static sprite lint (`mode8.lint`) over every PNG in an assets directory (binary alpha,
     optional palette membership, stray pixels, optional interior-black check).
  2. Live Godot 4 headless/Xvfb run of a probe scene that prints `SYNC_CHECK ... dx=<float>` lines,
     asserting the rendered art sprite stays locked to its gameplay actor within `max_dx` pixels.
"""
from __future__ import annotations

import fnmatch
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from .lint import lint_sprite
from .pixelize import load_palette_set, resolve_palette

SYNC_RE = re.compile(r"SYNC_CHECK\s+.*dx=([0-9.]+)")


def verify_assets(
    assets_dir: str | os.PathLike,
    palette: str | None = None,
    check_interior_black: bool = False,
    recursive: bool = False,
    exclude: list[str] | None = None,
) -> dict:
    """Lint every PNG in `assets_dir` and return a structured report."""
    root = Path(assets_dir)
    if not root.is_dir():
        raise FileNotFoundError(f"assets dir not found: {root}")
    pal = load_palette_set(resolve_palette(palette)) if palette else None
    pngs = sorted(root.rglob("*.png") if recursive else root.glob("*.png"))
    patterns = [p for p in (exclude or []) if p]
    results: list[dict] = []
    excluded: list[str] = []
    for png in pngs:
        rel = str(png.relative_to(root))
        if patterns and any(fnmatch.fnmatch(png.name, pat) or fnmatch.fnmatch(rel, pat) for pat in patterns):
            excluded.append(rel)
            continue
        res = lint_sprite(str(png), palette=pal, check_interior_black=check_interior_black)
        results.append({
            "file": rel,
            "pass": bool(res["pass"]),
            "size": res["size"],
            "colors": res["metrics"].get("colors", 0),
            "errors": res["errors"],
            "warnings": res["warnings"],
        })
    failed = [r for r in results if not r["pass"]]
    out = {
        "assets_dir": str(root),
        "assets_checked": len(results),
        "assets_pass": not failed,
        "failed_assets": failed,
        "results": results,
    }
    if excluded:
        out["excluded"] = excluded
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
                "error": f"Godot binary not found: {godot_bin!r} (set GODOT_BIN or pass godot_bin)"}
    cmd = [godot_bin, "--path", str(project_dir), "--quit-after", str(quit_after), probe_scene]
    if sys.platform.startswith("linux") and not os.environ.get("DISPLAY") and shutil.which("xvfb-run"):
        cmd = ["xvfb-run", "-a", "-s", "-screen 0 1280x720x24"] + cmd
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_s)
    except FileNotFoundError as exc:
        return {"cmd": cmd, "pass": False, "sync_ok": False, "error": f"Godot binary not found: {exc}"}
    except subprocess.TimeoutExpired:
        return {"cmd": cmd, "pass": False, "sync_ok": False, "error": f"Godot probe timed out after {timeout_s}s"}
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
    project_dir: str | os.PathLike | None = None,
    probe_scene: str | None = None,
    max_dx: float = 2.5,
    godot_bin: str | None = None,
    check_interior_black: bool = False,
    exclude: list[str] | None = None,
) -> dict:
    """Run every requested gate and return a combined report with an overall `pass`."""
    report: dict = {}
    ok = True
    if assets_dir is not None:
        assets = verify_assets(assets_dir, palette=palette, check_interior_black=check_interior_black, exclude=exclude)
        report.update({k: assets[k] for k in ("assets_checked", "assets_pass", "failed_assets")})
        if "excluded" in assets:
            report["excluded"] = assets["excluded"]
        ok = ok and assets["assets_pass"]
    if project_dir and probe_scene:
        probe = verify_godot_probe(
            project_dir, probe_scene, max_dx=max_dx, godot_bin=godot_bin or os.environ.get("GODOT_BIN", "godot")
        )
        report["godot_probe"] = probe
        ok = ok and probe["pass"]
    elif project_dir or probe_scene:
        report["warnings"] = ["both project_dir and probe_scene are required for the Godot probe; skipped"]
    if assets_dir is None and not (project_dir and probe_scene):
        raise ValueError("nothing to verify: pass assets_dir and/or project_dir + probe_scene")
    report["pass"] = ok
    return report
