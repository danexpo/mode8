#!/usr/bin/env python3
"""Mode 8 - Portable Godot 4 Asset Lint & Headless Render Verification Template.

Runs two verification gates for agent-driven 2D pixel-art games:
  1. Static sprite lint (`mode8.lint`) over every PNG in `--assets-dir` (binary alpha,
     optional palette check, zero stray pixels).
  2. Live Godot 4 headless/Xvfb render check (optional `--project-dir` + `--probe-scene`)
     asserting that the rendered art sprite stays locked to the gameplay actor within
     `SYNC_TOLERANCE_PX` (default 2.5px) across frames without manual sync hacks.

Example:
  python3 verify_render.py --assets-dir ./assets --palette ./palettes/master.gpl
  python3 verify_render.py --assets-dir ./assets --project-dir . --probe-scene res://tests/probe.tscn
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from mode8.lint import lint_sprite

SYNC_RE = re.compile(r"SYNC_CHECK\s+.*dx=([0-9.]+)")


def verify_assets(assets_dir: Path, palette: str | None) -> tuple[bool, list[dict]]:
    results: list[dict] = []
    all_ok = True
    for png in sorted(assets_dir.glob("*.png")):
        res = lint_sprite(str(png), palette=palette)
        ok = bool(res["pass"])
        if not ok:
            all_ok = False
        results.append({
            "file": png.name,
            "pass": ok,
            "size": res["size"],
            "colors": res["metrics"].get("colors", 0),
            "errors": res["errors"],
        })
    return all_ok, results


def verify_godot_probe(project_dir: Path, probe_scene: str, max_dx: float, godot_bin: str) -> dict:
    cmd = [godot_bin, "--path", str(project_dir), "--quit-after", "180", probe_scene]
    if sys.platform.startswith("linux") and not os.environ.get("DISPLAY") and shutil.which("xvfb-run"):
        cmd = ["xvfb-run", "-a", "-s", "-screen 0 1280x720x24"] + cmd

    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    combined = proc.stdout + "\n" + proc.stderr
    matches = [float(m.group(1)) for m in SYNC_RE.finditer(combined)]
    sync_ok = bool(matches) and max(matches) <= max_dx
    return {
        "returncode": proc.returncode,
        "sync_samples": len(matches),
        "max_dx": max(matches) if matches else None,
        "sync_ok": sync_ok,
        "pass": proc.returncode == 0 and sync_ok,
        "tail": combined.splitlines()[-15:],
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Mode 8 Godot 4 asset + live render verifier")
    ap.add_argument("--assets-dir", required=True, help="Directory of exported pixel-art PNGs")
    ap.add_argument("--palette", default=None, help="Optional master .gpl palette for strict membership")
    ap.add_argument("--project-dir", default=None, help="Optional Godot 4 project directory for live probe")
    ap.add_argument("--probe-scene", default=None, help="Optional probe scene (must emit 'SYNC_CHECK dx=<float>')")
    ap.add_argument("--max-dx", type=float, default=2.5, help="Max allowed sprite-to-actor drift in pixels")
    ap.add_argument("--godot-bin", default=os.environ.get("GODOT_BIN", "godot"), help="Godot 4 binary")
    args = ap.parse_args()

    assets_ok, asset_results = verify_assets(Path(args.assets_dir), args.palette)
    report: dict = {
        "assets_checked": len(asset_results),
        "assets_pass": assets_ok,
        "failed_assets": [r for r in asset_results if not r["pass"]],
    }

    probe_ok = True
    if args.project_dir and args.probe_scene:
        probe = verify_godot_probe(Path(args.project_dir), args.probe_scene, args.max_dx, args.godot_bin)
        report["godot_probe"] = probe
        probe_ok = probe["pass"]

    report["pass"] = assets_ok and probe_ok
    print(json.dumps(report, indent=2))
    return 0 if report["pass"] else 1


if __name__ == "__main__":
    sys.exit(main())
