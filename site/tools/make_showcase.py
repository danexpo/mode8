#!/usr/bin/env python3
"""Regenerate every image and data file the Mode 8 website shows.

Everything on the site is Mode 8 output, and every file can be traced to the command that made it:

1. `site/tools/media_manifest.json` lists the art: the GPU-generated pieces (prompt, seed, size,
   palette, the run that made each file and which candidate is shown) and the CPU-made ones.
   Generated art is committed at 1x in `site/tools/media/` with every candidate of its run and the
   `mode8 gen` report, and the page shows all of them. The manifest's media rule: one try, at most
   4 candidates, default flags. Until a file exists the site shows a hatched TEMP placeholder of
   the same size (see `media.py`); the page tags every frame that shows a placeholder, or art whose
   run broke the rule, and the Pages workflow will not deploy either.
2. This script runs the real `mode8` CLI (offline, CPU-only commands) on that art in a scratch
   directory laid out like a small game repo, and copies the files it writes: animation atlases,
   palette swaps, terrain variants and autotiles, VFX frames, normal maps, UI kits, the bitmap font
   and engine exports. The terrain vignette is those terrain files laid out on a grid, the way a
   TileMap does it (`vignette.py` holds the map). The terminal
   blocks on the site show those same runs: the command line verbatim, the summary a person sees
   on a terminal (the same command with --human, unedited), and behind "Show JSON" the report a
   script reads, with keys dropped and long lists cut (every cut is marked `...`); no value is
   ever edited.
3. With `--hero` it rebuilds `site/tools/hero_scene/assets/` from those exports, measures the
   knight's stride for the scene's patrol, runs the scene's coherence check (`check.gd`, strict once
   nothing is a placeholder) and captures the hero still and loop with Godot.
4. It runs the copy-paste blocks of `site/index.html` that are marked `data-run`, so a block that
   stops working fails the build.

Nothing is drawn, retouched or invented here, and nothing is cut out of another image. Art that
fails its own `mode8 lint` stops the build. The only pixels this tool makes itself are the TEMP
placeholders, and those can never be mistaken for art.

Usage (run with the Python that has Mode 8 installed; Pillow and NumPy come with it):

    python site/tools/make_showcase.py                # write site/assets/showcase + showcase-data.js
    python site/tools/make_showcase.py --hero         # also rebuild and re-capture the Godot hero scene
    python site/tools/make_showcase.py --studio-shot  # also re-take the Studio screenshot (needs Chromium)
    python site/tools/make_showcase.py --gpu          # also run the copy block that needs ComfyUI (3 renders)
    python site/tools/make_showcase.py --gen-plan     # print the GPU jobs still to run, then exit
    python site/tools/make_showcase.py --keep         # keep the scratch directory and print its path

Without `--gpu` ComfyUI is never contacted (`mode8 doctor` is run once, only to show its real
report), and `check_site.py` then reports the GPU copy block as not run.
"""
from __future__ import annotations

import argparse
import base64
import html
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

try:
    from PIL import Image
except ImportError:  # pragma: no cover
    sys.exit("make_showcase.py needs Pillow (it is installed with Mode 8).")

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import vignette  # noqa: E402
from media import Media, gen_argv, read_gpl, rule_breaks, size_arg  # noqa: E402

ROOT = HERE.parents[1]
DEFAULT_OUT = ROOT / "site" / "assets" / "showcase"
DEFAULT_DATA = ROOT / "site" / "assets" / "js" / "showcase-data.js"
INDEX = ROOT / "site" / "index.html"
HERO_DIR = HERE / "hero_scene"

SPRITES = ("knight", "wolf", "slime")                     # the three with a blockout, candidates and animation
GALLERY = ("knight", "wolf", "slime", "ranger", "portrait", "scene", "cottage")
SWAP_PALETTES = [   # reviewed on the knight: every one keeps the value structure and the outline
    "nes_crimson_hero", "nes_ember_beast", "isometric_terracotta", "snes_16bit_overworld",
    "cutscene_painterly_48", "cyberpunk_neon", "cozy_pastel_rpg", "gameboy_dmg",
]
TERRAIN_PALETTE = "snes_16bit_overworld"
TERRAIN_SETS = ("grass", "dirt", "water", "cobble")       # the asset-pack view: variants and an edge set each
AUTOTILES = [  # (key, tile kind, palette, label): the painter's terrains; the first four are the sets above
    ("grass", "grass", TERRAIN_PALETTE, "Grass"),
    ("dirt", "dirt", TERRAIN_PALETTE, "Dirt"),
    ("water", "water", TERRAIN_PALETTE, "Water"),
    ("cobble", "cobble", TERRAIN_PALETTE, "Cobble"),
    ("brick", "brick", "nes_cobalt_brick", "Brick"),
    ("panel", "scifi_panel", "cyberpunk_neon", "Sci-fi panel"),
]
TERRAIN_KINDS = ("grass", "dirt", "water", "cobble", "brick", "scifi_panel",
                 "ground_top", "ground_fill", "wall_back", "ledge")   # counted when `mode8 tile` offers them
UI_STYLES = [  # (style, palette) - the pairings the starter templates use
    ("bevel", "nes_master_gothic"), ("rounded", "snes_16bit_overworld"),
    ("flat", "isometric_terracotta"), ("scifi", "cyberpunk_neon"),
]
SPRITE_FX = ["hitflash", "dissolve", "spawn", "shatter", "afterimage", "outline_pulse"]
HUMAN_WIDTH = 72                         # columns of the terminal the human transcripts are recorded at
STUDIO_SHOT = (1280, 800)                # the size the Studio is designed and tested at
HUD_ICONS = ("potion", "gem")            # the hero HUD's two slots
SOLO_FX = ["impact", "slash_arc"]     # explosion, smoke_puff and sparkle stay off the site until their redraw
ENGINES = {  # the engines the site names, and the export formats that serve them
    "Godot 4": ["godot", "godot_scene"], "PixiJS": ["pixi"], "Phaser 3": ["phaser"],
    "LÖVE": ["love2d"], "CSS": ["css"], "Unity": ["unity"],
}


# --------------------------------------------------------------------------- CLI plumbing

class Runner:
    def __init__(self, mode8: list[str], work: Path):
        self.mode8 = mode8
        self.work = work
        self.raw = work / "_raw"
        self.raw.mkdir(parents=True, exist_ok=True)
        self.count = 0

    def __call__(self, *args: str, expect: int | None = 0, cwd: Path | None = None):
        """Run ``mode8 <args>`` and return (exit code, parsed JSON report)."""
        argv = [*self.mode8, *map(str, args)]
        proc = subprocess.run(argv, cwd=cwd or self.work, capture_output=True, text=True)
        self.count += 1
        (self.raw / f"{self.count:03d}_{args[0]}.json").write_text(proc.stdout)
        try:
            report = json.loads(proc.stdout)
        except json.JSONDecodeError:
            sys.exit(f"mode8 {' '.join(map(str, args))}\n  did not print JSON:\n{proc.stdout}\n{proc.stderr}")
        if expect is not None and proc.returncode != expect:
            sys.exit(f"mode8 {' '.join(map(str, args))}\n  exited {proc.returncode}, expected {expect}:\n{proc.stdout}")
        return proc.returncode, report

    def human(self, *args: str) -> tuple[int, str]:
        """Run ``mode8 <args> --human``: (exit code, what a person sees on a terminal). stdout and
        stderr together, the way a terminal shows them; no color, a fixed width, trailing blanks cut."""
        env = {**os.environ, "NO_COLOR": "1", "MODE8_WIDTH": str(HUMAN_WIDTH)}
        env.pop("MODE8_FORMAT", None)
        proc = subprocess.run([*self.mode8, *map(str, args), "--human"], cwd=self.work, env=env, text=True,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        self.count += 1
        (self.raw / f"{self.count:03d}_{args[0]}.txt").write_text(proc.stdout)
        text = "\n".join(line.rstrip() for line in proc.stdout.splitlines()).strip("\n")
        if not text or text.lstrip().startswith("{"):
            sys.exit(f"mode8 {' '.join(map(str, args))} --human\n  did not print a summary:\n{proc.stdout}")
        return proc.returncode, text


def find_mode8(explicit: str | None) -> list[str]:
    if explicit:
        return [explicit]
    beside = Path(sys.executable).parent / "mode8"
    if beside.exists():
        return [str(beside)]
    found = shutil.which("mode8")
    if found:
        return [found]
    sys.exit("mode8 not found: install it (pip install -e .) or pass --mode8 /path/to/mode8")


# --------------------------------------------------------------------------- report trimming

class _Ell:
    """Marks a trimmed spot; printed as ``...``."""

ELL = _Ell()


def pick(report: dict, *keys, lists: int = 4) -> dict:
    """Keep only ``keys`` (in that order) from a report, shorten long lists, and mark the cut.

    A key may be ``"a.b"`` to keep one nested value, or ``("a", [subkeys])`` to prune a dict.
    """
    out: dict = {}
    for key in keys:
        if isinstance(key, tuple):
            name, sub = key
            if name in report:
                out[name] = pick(report[name], *sub, lists=lists)
            continue
        if key not in report:
            continue
        out[key] = _shorten(report[key], lists)
    if len(out) < len(report):
        out[ELL] = ELL
    return out


def _shorten(value, lists: int):
    if isinstance(value, list) and len(value) > lists:
        return [*value[:lists - 1], ELL]
    if isinstance(value, list):
        return [_shorten(v, lists) for v in value]
    return value


def render(value, indent: int = 0, width: int = 60) -> str:
    """Pretty-print trimmed JSON: one line where it fits, otherwise one entry per line."""
    flat = _flat(value)
    if len(flat) + indent <= width or not isinstance(value, (dict, list)) or not value:
        return flat
    pad = " " * (indent + 2)
    if isinstance(value, dict):
        rows = []
        for k, v in value.items():
            rows.append(pad + "..." if k is ELL else f"{pad}{json.dumps(k)}: {render(v, indent + 2, width)}")
        return "{\n" + ",\n".join(rows) + "\n" + " " * indent + "}"
    if all(v is ELL or not isinstance(v, (dict, list)) for v in value):
        rows, line = [], pad                      # short scalars: flow several per line
        for i, v in enumerate(value):
            cell = _flat(v) + ("," if i < len(value) - 1 else "")
            if len(line) + len(cell) > width and line.strip():
                rows.append(line.rstrip())
                line = pad
            line += cell + " "
        rows.append(line.rstrip())
        return "[\n" + "\n".join(rows) + "\n" + " " * indent + "]"
    rows = [pad + render(v, indent + 2, width) for v in value]
    return "[\n" + ",\n".join(rows) + "\n" + " " * indent + "]"


def _flat(value) -> str:
    if value is ELL:
        return "..."
    if isinstance(value, dict):
        return "{" + ", ".join("..." if k is ELL else f"{json.dumps(k)}: {_flat(v)}" for k, v in value.items()) + "}"
    if isinstance(value, list):
        return "[" + ", ".join(_flat(v) for v in value) + "]"
    return json.dumps(value, ensure_ascii=False)


# --------------------------------------------------------------------------- pixel helpers

def copy_png(src: Path, dst: Path) -> None:
    """Copy a PNG re-encoded with optimize=True (pixels identical, fewer bytes)."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    im = Image.open(src)
    im.save(dst, optimize=True)


def data_url(path: Path) -> str:
    """A PNG as a data: URL. The font and silhouette demos read pixels back from a canvas, which
    browsers only allow for same-origin images; a data: URL keeps that working from file://."""
    return "data:image/png;base64," + base64.b64encode(path.read_bytes()).decode("ascii")


def atlas_data(json_path: Path) -> dict:
    """The parts of a Mode 8 atlas JSON the site's canvas player needs."""
    doc = json.loads(json_path.read_text())
    frames = {name: [f["frame"]["x"], f["frame"]["y"], f["frame"]["w"], f["frame"]["h"]]
              for name, f in doc["frames"].items()}
    data = {"size": [doc["meta"]["size"]["w"], doc["meta"]["size"]["h"]], "frames": frames,
            "animations": doc.get("animations", {})}
    if "boxes" in doc:
        data["boxes"] = doc["boxes"]
    return data


# --------------------------------------------------------------------------- the showcase

def shell(args, width: int = 58) -> str:
    """The command line exactly as run, wrapped for display (a flag stays beside its value)."""
    groups: list[str] = ["mode8"]
    for arg in args:
        word = shlex.quote(str(arg))
        if str(arg).startswith("--") or groups[-1] == "mode8" and len(groups) > 1:
            groups.append(word)
        else:
            groups[-1] += " " + word
    lines, line = [], ""
    for group in groups:
        if line and len(line) + 1 + len(group) > width:
            lines.append(line + " \\")
            line = "    " + group
        else:
            line = f"{line} {group}" if line else group
    lines.append(line)
    return "\n".join(lines)


PENDING_CHECKS = ("Pose kept", "Clean edges", "No stray pixels", "Clean cut-out", "Fits the palette", "Colors")


def plain_checks(lint: dict | None, gen: dict | None) -> list[dict]:
    """The lint card in plain words: rows of {"label", "state": pass|fail|info|pending, "detail"}.

    Reads the reports of `mode8 lint --draft` and `mode8 gen`. A rule the reports do not carry is
    left out rather than guessed; with no report at all (placeholder art) every row is pending.
    """
    if not lint:
        return [{"label": label, "state": "pending", "detail": ""} for label in PENDING_CHECKS]
    rows = []
    metrics = lint.get("metrics", {})
    failed = {str(e.get("rule")) for e in lint.get("errors", [])}
    warned = {str(w.get("rule")) for w in lint.get("warnings", [])}
    rules = lint.get("rules", {})

    def rule(names, good, bad, detail=""):
        known = [n for n in names if n in rules or n in failed or n in warned or n in metrics]
        if not known and not rules:
            return                                    # this report predates the rule: say nothing
        ok = not any(n in failed or rules.get(n, {}).get("pass") is False for n in names)
        rows.append({"label": good if ok else bad, "state": "pass" if ok else "fail", "detail": detail})

    pose = metrics.get("pose_match", metrics.get("draft_iou"))
    if pose is not None:
        rows.append({"label": "Pose kept" if pose >= 0.5 else "Pose changed", "state": "pass" if pose >= 0.5 else "info",
                     "detail": f"{pose:.2f} overlap with the blockout"})
    rule(("double_outline", "jaggies"), "Clean edges", "Rough edges")
    rule(("orphan_ratio", "orphan_pixels"), "No stray pixels", "Stray pixels")
    rule(("key_residue", "ground_shadow", "frame_border"), "Clean cut-out", "Background left behind")
    rule(("grid",), "One pixel is one pixel", "Uneven pixels")
    rule(("fidelity",), "True to the render", "Drifted from the render")
    fit = metrics.get("palette_fit")
    if fit is None and gen and gen.get("kept", gen.get("chosen_index")) == gen.get("chosen_index"):
        fit = gen.get("palette_fit")              # the gen report measures the candidate it ranked first
    rule(("palette_fit", "palette"), "Fits the palette", "Fights the palette",
         f"mean color error {fit:.3f}" if isinstance(fit, (int, float)) else "")
    if "colors" in metrics:
        rows.append({"label": f"{metrics['colors']} colors", "state": "info", "detail": ""})
    return rows


def build(run: Runner, out: Path, data_path: Path, args) -> None:
    W = run.work
    data: dict = {}
    term: dict = {}

    def show(key: str, *argv: str, keep=None, expect: int | None = 0, restore: tuple[str, ...] = ()):
        """Run a command and keep its transcript for the site: the command line verbatim, what a
        person sees on a terminal (`human`, the same command run with --human, never edited) and the
        report a script reads (`out`, with only `keep(report)` applied: keys dropped, long lists cut;
        values never edited).

        The command runs twice, first for the summary and then for the report. `restore` names the
        directories a command changes for good (an import, a layer edit): they are put back between
        the two runs, so both start from the same project."""
        saved = W / "_restore"
        shutil.rmtree(saved, ignore_errors=True)
        for rel in restore:
            shutil.copytree(W / rel, saved / rel)
        human_code, human = run.human(*argv)
        for rel in restore:
            shutil.rmtree(W / rel)
            shutil.copytree(saved / rel, W / rel)
        code, report = run(*argv, expect=expect)
        if human_code != code:
            sys.exit(f"mode8 {' '.join(argv)}\n  exits {human_code} with --human and {code} with --json")
        term[key] = {"cmd": shell(argv), "exit": code, "human": human,
                     "out": render(keep(report) if keep else report)}
        return code, report

    # ---- the contract, straight from `mode8 schema` -------------------------------------
    code, schema = show("schema", "schema", keep=lambda r: {
        "ok": r["ok"], "schema_version": r["schema_version"], "mode8_version": r["mode8_version"],
        "cli": {"command_count": r["cli"]["command_count"], ELL: ELL},
        "mcp": {"tool_count": r["mcp"]["tool_count"], "transport": r["mcp"]["transport"], ELL: ELL},
        "http": {"route_count": r["http"]["route_count"], ELL: ELL},
        "exit_codes": {name: info["code"] for name, info in sorted(
            r["exit_codes"].items(), key=lambda kv: kv[1]["code"])},
        ELL: ELL,
    })
    commands = schema["cli"]["commands"]

    def choices(command: str, name: str) -> list[str]:
        for arg in commands[command]["arguments"]:
            if arg["name"] == name:
                return list(arg["choices"])
        sys.exit(f"mode8 schema: no argument {name!r} on `mode8 {command}`")

    tile_kinds = choices("tile", "kind")
    rigs = choices("anim", "--rig")
    art_types = choices("gen", "--art-type")
    formats = schema["formats"]["export"]
    for engine, needs in ENGINES.items():
        missing = [f for f in needs if f not in formats]
        if missing:
            sys.exit(f"the site names {engine}, but `mode8 export` no longer offers {', '.join(missing)}")
    package_dir = Path(subprocess.run(
        [sys.executable, "-c", "import mode8, os; print(os.path.dirname(mode8.__file__))"],
        capture_output=True, text=True, check=True).stdout.strip())
    palettes = {p.stem: read_gpl(p) for p in sorted((package_dir / "palettes").glob("*.gpl"))}
    data["version"] = schema["mode8_version"]
    data["stats"] = {   # what a buyer gets (the stat strip), then counts quoted in the copy
        "art_types": len(art_types),
        "rigs": len(rigs),
        "terrain_sets": len([k for k in TERRAIN_KINDS if k in tile_kinds]),
        "engines": len(ENGINES),
        "palettes": len(palettes),
        "mcp_tools": schema["mcp"]["tool_count"],
        "commands": schema["cli"]["command_count"],
    }
    data["art_types"] = art_types
    data["rigs"] = rigs
    data["palettes"] = [{"name": n, "colors": c} for n, c in palettes.items()]
    data["exit_codes"] = {name: info["code"] for name, info in schema["exit_codes"].items()}
    data["formats"] = formats

    # ---- the art: committed generated files, or placeholders of the same size --------------
    # The scratch directory is laid out like a small game repo, so every command the site shows
    # is the literal command that ran here:
    #   assets/<name>.png      approved master sprites        drafts/<name>.png   their pose blockouts
    #   assets/<name>/*.png    animation frames               art/                art "made elsewhere"
    media = Media(W / "_media", palettes)
    hero_palette = media.palette
    data["media"] = {}

    def publish(id_: str, src: Path | None = None, name: str | None = None) -> dict:
        """Copy one media file to the site, untouched, and describe it for the page."""
        src = src or media.path(id_)
        name = name or f"m_{id_}.png"
        copy_png(src, out / name)
        entry = media.entry(id_)
        with Image.open(src) as im:
            info = {"image": name, "size": list(im.size), **media.state(id_)}
        for key in ("art_type", "palette", "colors", "max_colors"):
            if key in entry:
                info[key] = entry[key]
        data["media"][id_] = info
        return info

    for id_ in GALLERY:
        publish(id_)
    data["icons"] = []
    for id_ in sorted((a for a in media.assets if a.startswith("icon_")), key=lambda a: media.assets[a]["seed"]):
        data["icons"].append({"id": id_, "name": id_[5:], **publish(id_)})
    for id_ in ("autotile", "fx", "ui", "font"):             # CPU art shown live from the CLI
        data["media"][id_] = media.state(id_)
    data["rule"] = {k: media.rule[k] for k in ("id", "says", "tries", "max_candidates")}

    def blockout(id_: str) -> Path:
        """drafts/<id>.png: the pose blockout `mode8 draft` makes (a placeholder until T2 lands)."""
        entry = media.derived[f"blockout_{id_}"]
        dst = W / "drafts" / f"{id_}.png"
        dst.parent.mkdir(parents=True, exist_ok=True)
        if entry["status"] == "ready":
            run("draft", media.assets[id_]["draft"]["archetype"], "--size", size_arg(entry["size"]),
                "--out", f"drafts/{id_}.png")
        else:
            shutil.copyfile(media.path(f"blockout_{id_}"), dst)
        publish(f"blockout_{id_}", dst, f"b_{id_}.png")
        return dst

    (W / "assets").mkdir(parents=True, exist_ok=True)
    for who in SPRITES:
        shutil.copyfile(media.path(who), W / "assets" / f"{who}.png")

    # ---- blockout to sprite: the pair, the candidates, and the lint card in plain words -----
    data["d2s"] = []
    for who in SPRITES:
        asset = media.assets[who]
        blockout(who)
        temp = media.is_placeholder(who) or media.is_placeholder(f"blockout_{who}")
        lint = None
        if not temp:
            code, lint = run("lint", f"assets/{who}.png", "--draft", f"drafts/{who}.png",
                             "--palette", asset["palette"], "--art-type", asset["art_type"], expect=None)
            if not lint.get("pass"):
                sys.exit(f"{who} fails its own lint ({[e['rule'] for e in lint.get('errors', [])]}): "
                         "the site does not show art that fails the gate")
        data["d2s"].append({
            "name": who, "archetype": asset["draft"]["archetype"], "size": asset["size"],
            "palette": asset["palette"], "preset": asset["preset"], "seed": asset["seed"], "prompt": asset["prompt"],
            "sprite": f"m_{who}.png", "blockout": f"b_{who}.png",
            "blockout_data": data_url(out / f"b_{who}.png"),     # the silhouette overlay reads its pixels
            "checks": plain_checks(lint, media.report(who)), "placeholder": temp,
        })
    # ---- the whole run behind every generated image: its command, and every candidate ------
    data["runs"] = {}
    for id_, asset in media.assets.items():
        if asset["status"] == "conditional":
            continue
        if "draft" in asset and id_ not in SPRITES:
            blockout(id_)
        cands, chosen = media.candidates(id_)
        names = []
        for i, cand in enumerate(cands):
            names.append(f"c_{id_}_{i + 1}.png")
            copy_png(cand, out / names[-1])
        report = media.report(id_) or {}
        shown = dict(asset)
        shown.pop("next", None)
        data["runs"][id_] = {
            "art_type": asset["art_type"], "size": asset["size"], "seed": asset["seed"], "prompt": asset["prompt"],
            "palette": asset["palette"],
            # the default command, plus whatever else the recorded run was given
            "command": shell([*gen_argv(shown)[1:], *" ".join((asset.get("run") or {}).get("flags", [])).split()], 76),
            "blockout": f"b_{id_}.png" if "draft" in asset else None,
            "candidates": names, "kept": asset.get("kept", chosen), "ranked_first": report.get("chosen_index"),
            "tries": (asset.get("run") or {}).get("tries"), "rule_breaks": rule_breaks(asset, media.rule),
            **media.state(id_),
        }

    # ---- animation: `mode8 anim` moves the master's parts, `mode8 export` packs the frames ----
    for who in SPRITES:
        asset = media.assets[who]
        if "rig_file" in asset:                        # a custom rig: copied in, so the command is short
            shutil.copyfile(HERE / asset["rig_file"], W / Path(asset["rig_file"]).name)
            rig = ["--rig-file", Path(asset["rig_file"]).name]
        else:
            rig = ["--rig", asset["rig"]]
        if "frames" in asset:                          # only the animations that clear the bar
            rig += ["--frames", asset["frames"]]
        run("anim", f"assets/{who}.png", *rig, "--out-dir", f"assets/{who}", "--prefix", who,
            "--facing", asset["facing"])
    exports = W / "exports"
    all_formats = "atlas,godot,gif,godot_scene,normal,emission,pixi,phaser,love2d,css,indexed,unity"
    code, exp = show("export", "export", "assets/knight", "--out-dir", "exports", "--name", "knight",
                     "--formats", all_formats, "--palette", hero_palette,
                     "--master", "assets/knight.png", "--facing", "right",
                     keep=lambda r: pick({**r, "animations": {name: {ELL: ELL} for name in r["animations"]}},
                                         "ok", "name", "formats", "frame_count", "animations", "files", lists=99))
    copy_png(exports / "knight_atlas.png", out / "knight_atlas.png")
    shutil.copyfile(exports / "knight.css", out / "knight.css")          # the real CSS export, used live
    data["knight"] = atlas_data(exports / "knight_atlas.json")
    data["export_files"] = [{"name": Path(f).name, "bytes": (W / f).stat().st_size} for f in sorted(exp["files"])]

    (W / "walkcycle" / "knight").mkdir(parents=True, exist_ok=True)
    for name in ("idle", "walk_0", "walk_1", "walk_2", "walk_3", "walk_4", "walk_5"):
        src_f = W / "assets" / "knight" / f"knight_{name}.png"
        if src_f.is_file():
            shutil.copyfile(src_f, W / "walkcycle" / "knight" / f"{name}.png")
    code, ver = show("verify", "verify", "--assets-dir", "walkcycle", "--palette", hero_palette, "--check-anim",
                     expect=None, keep=lambda r: {
                         "ok": r["ok"],
                         "animations": {"knight": {**pick(r["animations"]["knight"], "frame_count", "reference",
                                                          "max_abs_foot_drift", "max_abs_center_drift", "issues", "pass")}},
                         "animation_pass": r["animation_pass"], "pass": r["pass"], ELL: ELL})
    if not ver["pass"] and not media.is_placeholder("knight"):
        sys.exit("the knight's walk fails `mode8 verify --check-anim`: fix the animation before the site shows it")
    data["verify"] = {"foot_drift": ver["animations"]["knight"]["max_abs_foot_drift"],
                      "frames": ver["animations"]["knight"]["frame_count"]}

    for who in ("wolf", "slime"):
        run("export", f"assets/{who}", "--out-dir", f"exports/{who}", "--name", who, "--formats", "atlas",
            "--master", f"assets/{who}.png")
        copy_png(exports / who / f"{who}_atlas.png", out / f"{who}_atlas.png")
        data[who] = atlas_data(exports / who / f"{who}_atlas.json")

    # ---- palette swaps: `mode8 recolor`, then the same export (same atlas layout) ----------
    data["swaps"] = [{"palette": hero_palette, "atlas": "knight_atlas.png", "original": True}]
    for palette in SWAP_PALETTES:
        short = palette.removeprefix("nes_").split("_")[0]
        # no --source-palette: the sprite's own colors are mapped by lightness, so values keep their order
        argv = ("recolor", "assets/knight", "--out-dir", f"exports/knight_{short}", "--target-palette", palette)
        if palette == SWAP_PALETTES[0]:
            code, rec = show("recolor", *argv, keep=lambda r: pick(
                {**r, "mapping": {**dict(list(r["mapping"].items())[:6]), ELL: ELL}},
                "ok", "out_dir", "count", "mode", "mapping", "unmapped_colors", "off_palette_pixels"))
        else:
            code, rec = run(*argv)
        # the frames keep their timing sidecar, so the atlas packs in the same order
        shutil.copyfile(W / "assets" / "knight" / "knight.anim.json", exports / f"knight_{short}" / "knight.anim.json")
        run("export", f"exports/knight_{short}", "--out-dir", f"exports/swap_{palette}", "--name", "knight",
            "--formats", "atlas")
        swapped = atlas_data(exports / f"swap_{palette}" / "knight_atlas.json")
        assert swapped["frames"] == data["knight"]["frames"], "recolored atlas layout differs"
        copy_png(exports / f"swap_{palette}" / "knight_atlas.png", out / f"knight_atlas__{palette}.png")
        data["swaps"].append({"palette": palette, "atlas": f"knight_atlas__{palette}.png",
                              "off_palette_pixels": rec["off_palette_pixels"]})

    # ---- terrain: the asset-pack view (vignette, variants, edge sets) and the 47-blob painter ----
    data["autotiles"] = []
    sheets: dict[str, Path] = {}
    for key, kind, palette, label in AUTOTILES:
        argv = ("autotile", kind, "--palette", palette, "--layout", "blob47",
                "--out-dir", f"exports/terrain_{key}", "--name", key)
        if key == "grass":
            code, rep = show("autotile", *argv, keep=lambda r: pick(
                {**r, "seam_lint": {"pass": r["seam_lint"]["pass"], ELL: ELL}},
                "ok", "layout", "tile_size", "tile_count", "interior_variants", "seam_lint", "pass", "files", lists=99))
        else:
            code, rep = run(*argv, expect=None)
        if not rep.get("pass"):      # the site never shows a terrain that fails its own seam lint
            if key in TERRAIN_SETS:
                sys.exit(f"`mode8 autotile {kind}` reports pass=false; the terrain section needs it")
            print(f"skipped autotile {key}: `mode8 autotile {kind}` reports pass=false "
                  f"({'; '.join(e['rule'] for e in rep.get('seam_lint', {}).get('errors', []))})", file=sys.stderr)
            continue
        adir = exports / f"terrain_{key}"
        sheets[key] = adir
        doc = json.loads((adir / f"{key}_autotile.json").read_text())
        copy_png(adir / f"{key}_autotile.png", out / f"autotile_{key}.png")
        data["autotiles"].append({
            "key": key, "label": label, "kind": kind, "palette": palette, "image": f"autotile_{key}.png",
            "tile_size": doc["tile_size"], "columns": doc["columns"], "rows": doc["rows"],
            "bits": doc["bits"], "mask_to_tile": doc["mask_to_tile"],
        })

    # each terrain as an asset pack shows it: interchangeable variants, and the edge set
    data["terrain"] = {"sets": []}
    for kind in TERRAIN_SETS:
        entry = media.derived[f"terrain_{kind}"]
        code, rep = run("tile", kind, "--palette", TERRAIN_PALETTE, "--variants", str(entry["variants"]),
                        "--out", f"terrain/{kind}.png")
        stills = [f for f in rep["files"] if not re.search(r"_\d+\.png$", f)]    # an animated kind: frame 1
        if len(stills) != entry["variants"]:
            sys.exit(f"`mode8 tile {kind} --variants {entry['variants']}` wrote {rep['files']}")
        variants = []
        for i, rel in enumerate(stills):
            variants.append(f"t_{kind}_v{i + 1}.png")
            copy_png(W / rel, out / variants[-1])
        with Image.open(out / f"autotile_{kind}.png") as im:
            edges_size = list(im.size)
        data["terrain"]["sets"].append({"name": kind, "size": rep["size"], "variants": variants,
                                        "edges": f"autotile_{kind}.png", "edges_size": edges_size,
                                        "palette": TERRAIN_PALETTE, **media.state(f"terrain_{kind}")})
        data["media"][f"terrain_{kind}"] = media.state(f"terrain_{kind}")

    # how each edge set looks in use: a small patch laid out from its 47 tiles over another terrain
    def variants_of(kind: str) -> list[Path]:
        return [W / "terrain" / f"{kind}.png", *sorted((W / "terrain").glob(f"{kind}_v[0-9].png"))]

    for entry in data["terrain"]["sets"]:
        kind = entry["name"]
        sample = vignette.paint_sample(sheets[kind], kind, variants_of(vignette.SAMPLE_UNDER.get(kind, vignette.BASE)))
        if list(sample.size) != media.derived[f"terrain_{kind}"]["sample"]:
            sys.exit(f"the {kind} sample is {sample.size}, the manifest says {media.derived[f'terrain_{kind}']['sample']}")
        sample.save(W / "terrain" / f"{kind}_sample.png")
        copy_png(W / "terrain" / f"{kind}_sample.png", out / f"t_{kind}_sample.png")
        entry.update(sample=f"t_{kind}_sample.png", sample_size=list(sample.size))

    # the vignette: those same files laid out on a grid (vignette.py holds the map)
    for prop in vignette.prop_kinds():
        run("tile", prop, "--palette", TERRAIN_PALETTE, "--out", f"terrain/props/{prop}.png")
    picture = vignette.paint(variants_of(vignette.BASE), {k: sheets[k] for k in vignette.LEGEND.values()},
                             {k: W / "terrain" / "props" / f"{k}.png" for k in vignette.prop_kinds()})
    if list(picture.size) != media.derived["terrain_vignette"]["size"]:
        sys.exit(f"the terrain vignette is {picture.size}, the manifest says {media.derived['terrain_vignette']['size']}")
    picture.save(W / "terrain" / "vignette.png")
    data["terrain"]["vignette"] = publish("terrain_vignette", W / "terrain" / "vignette.png", "t_vignette.png")
    data["terrain"]["vignette"]["palette"] = TERRAIN_PALETTE
    data["terrain"]["vignette"]["tiles"] = [len(vignette.MAP[0]), len(vignette.MAP)]

    # ---- VFX: sprite-derived and standalone, packed by `mode8 export` ----------------------
    def fx_animations(kinds: list[str], frames: int) -> dict:
        return {k: {"frames": [f"{k}_{i:02d}" for i in range(frames)], "fps": 10, "loop": True} for k in kinds}

    run("fx", "--kinds", ",".join(SPRITE_FX), "--source", "assets/knight.png", "--palette", hero_palette,
        "--out-dir", "fx/knight")
    (W / "fx_knight.json").write_text(json.dumps(fx_animations(SPRITE_FX, 6)))
    run("export", "fx/knight", "--out-dir", "exports/fx_knight", "--name", "fx_knight", "--formats", "atlas",
        "--animations", "fx_knight.json")
    copy_png(exports / "fx_knight" / "fx_knight_atlas.png", out / "fx_knight_atlas.png")
    run("fx", "--kinds", ",".join(SOLO_FX), "--palette", "nes_flame_prop", "--size", "32x32",
        "--frame-count", "6", "--seed", "7", "--out-dir", "fx/solo")
    (W / "fx_solo.json").write_text(json.dumps(fx_animations(SOLO_FX, 6)))
    run("export", "fx/solo", "--out-dir", "exports/fx_solo", "--name", "fx_solo", "--formats", "atlas",
        "--animations", "fx_solo.json")
    copy_png(exports / "fx_solo" / "fx_solo_atlas.png", out / "fx_solo_atlas.png")
    data["fx"] = {
        "knight": {**atlas_data(exports / "fx_knight" / "fx_knight_atlas.json"), "image": "fx_knight_atlas.png",
                   "kinds": SPRITE_FX, "media": "knight"},
        "solo": {**atlas_data(exports / "fx_solo" / "fx_solo_atlas.json"), "image": "fx_solo_atlas.png",
                 "kinds": SOLO_FX, "media": "fx"},
    }

    # ---- 9-slice UI kits and the bitmap font ----------------------------------------------
    data["ui"] = []
    for style, palette in UI_STYLES:
        code, ui = run("ui", "--kinds", "all", "--palette", palette, "--style", style,
                       "--out-dir", f"exports/ui_{style}", "--name", "ui")
        pieces = {}
        for piece, meta in ui["piece_meta"].items():
            copy_png(exports / f"ui_{style}" / meta["image"], out / f"ui_{style}_{piece}.png")
            pieces[piece] = {"image": f"ui_{style}_{piece}.png", "size": meta["size"],
                             "margins": [meta["margins"][k] for k in ("top", "right", "bottom", "left")],
                             "content": [meta["content"][k] for k in ("top", "right", "bottom", "left")],
                             "min_size": meta["min_size"]}
        data["ui"].append({"style": style, "palette": palette, "pieces": pieces})
    code, font = show("font", "font", "--out-dir", "exports/font", "--name", "pixel", "--color", "#f8f8f8",
                      keep=lambda r: pick(r, "ok", "name", "files", "glyph_count", "atlas_size", "scale", "line_height"))
    copy_png(exports / "font" / "pixel.png", out / "font_pixel.png")
    glyphs, line_height = {}, 9
    for line in (exports / "font" / "pixel.fnt").read_text().splitlines():
        fields = dict(re.findall(r"(\w+)=(-?\d+)", line))
        if line.startswith("common"):
            line_height = int(fields["lineHeight"])
        elif line.startswith("char "):
            glyphs[fields["id"]] = [int(fields[k]) for k in ("x", "y", "width", "height", "xoffset", "yoffset", "xadvance")]
    data["font"] = {"image": "font_pixel.png", "data_url": data_url(out / "font_pixel.png"),
                    "line_height": line_height, "glyphs": glyphs,
                    "glyph_count": font["glyph_count"], "atlas_size": font["atlas_size"]}

    # ---- lighting: the normal map `mode8 maps` writes, shown under a light the visitor moves ----
    if media.derived["lighting_demo"]["status"] == "ready":
        code, lit = show("maps", "maps", "assets/knight.png", "--out-dir", "exports/maps", keep=lambda r: pick(
            r, "ok", "normal_files", "emission_files", "bevel", "relief", "levels", "emissive_pixels", lists=99))
        copy_png(exports / "maps" / "knight_n.png", out / "n_knight.png")
        data["lighting"] = {"sprite": "m_knight.png", "normal": "n_knight.png", "size": media.assets["knight"]["size"],
                            "sprite_data": data_url(out / "m_knight.png"),      # the page reads both images' pixels
                            "normal_data": data_url(out / "n_knight.png")}
        data["media"]["lighting_demo"] = media.state("lighting_demo")

    # ---- a project: starter template, import, Aseprite round trip, layers, the journal -----
    run("init", "my-game", "--template", "platformer")
    shutil.copytree(W / "assets" / "knight", W / "art" / "knight_frames")      # art "made elsewhere"
    run("import", "art/knight_frames", "--project-root", "my-game", "--name", "knight")
    code, ase = run("aseprite", "export", "assets/knight", "--out", "exports/knight.aseprite",
                    "--palette", hero_palette)
    code, back = run("import", "exports/knight.aseprite", "--project-root", "my-game",
                     "--name", "knight_ase", "--layers", "keep")
    data["aseprite_roundtrip"] = {"frames": back["frame_count"], "animations": sorted(back["animations"]),
                                  "bytes": ase["bytes"]}
    code, layer = run("layers", "add", "--project-root", "my-game", "--asset", "knight",
                      "--name", "Glow", "--actor", "agent")
    # the same journal takes edits from people too; --actor records who made each one
    run("layers", "set", "--project-root", "my-game", "--asset", "knight", "--layer-id", layer["layer_id"],
        "--opacity", "200", "--actor", "human")
    code, stack = run("layers", "list", "--project-root", "my-game", "--asset", "knight")
    journal = [json.loads(line) for line in (W / "my-game" / ".mode8" / "history.jsonl").read_text().splitlines()]
    data["journal"] = [{"actor": e["actor"], "op": e["op"], "asset": e["asset"]} for e in journal[-5:]]
    data["journal_total"] = len(journal)
    data["layer_stack"] = {"can_undo": stack["can_undo"], "layer_count": stack["layer_count"]}

    # ---- the contract in action: one error envelope, stable exit codes --------------------
    show("error_input", "font", "--out-dir", "exports/font", "--scale", "99", expect=2)
    # a failed check is not a crash: the knight is not a Game Boy sprite, and lint says so with exit 1
    run("lint", "assets/knight.png", "--palette", "gameboy_dmg", expect=1)
    code, doc = run("doctor", expect=None)       # only to know whether a GPU backend was up for this build
    data["comfy_reachable"] = bool(doc.get("reachable"))

    # ---- the hero: a real Godot scene built from these exports ------------------------------
    if args.hero:
        build_hero(run, media, palettes, out)
    hero = {"size": [320, 180], **media.state("hero")}
    for key, name in (("still", "hero.png"), ("loop", "hero_loop.webp")):
        if (out / name).is_file():
            hero[key] = name
    if "still" not in hero:
        sys.exit("site/assets/showcase/hero.png is missing: run with --hero (needs godot and xvfb-run)")
    manifest = HERO_DIR / "assets" / "manifest.json"
    if manifest.is_file():   # the capture shows whatever the scene's assets were when it was taken
        hero["placeholder"] = hero["placeholder"] or bool(json.loads(manifest.read_text())["placeholders"])
    known = json.loads((HERO_DIR / "scene.json").read_text()).get("known", [])
    if known and not hero["pending"]:        # the scene check still has failures the layout lists as known
        hero["pending"] = "its scene check has %d known failure%s left" % (len(known), "" if len(known) == 1 else "s")
    data["media"]["hero"] = hero

    data["media"]["studio_shot"] = {"image": "studio.png", "size": list(STUDIO_SHOT), **media.state("studio_shot")}

    # ---- every copy block marked data-run must run when pasted ------------------------------
    data["blocks_run"] = run_blocks(run, args)

    # ---- write ---------------------------------------------------------------------------
    data["terminal"] = term
    text = "{\n" + ",\n".join(   # one top-level key per line: compact, but still diffable
        f" {json.dumps(key)}: {json.dumps(data[key], sort_keys=True, ensure_ascii=False, separators=(',', ':'))}"
        for key in sorted(data)) + "\n}"
    for private in (str(W), str(package_dir), str(ROOT), str(Path.home())):
        if private in text:
            where = [key for key, value in data.items() if private in json.dumps(value)]
            where += [f"terminal.{key}" for key, value in term.items() if private in json.dumps(value)]
            sys.exit(f"refusing to write a local path into showcase-data.js: {private} (in {', '.join(where)})")
    data_path.parent.mkdir(parents=True, exist_ok=True)
    data_path.write_text(
        "/* Generated by site/tools/make_showcase.py from real `mode8` runs. Do not edit by hand. */\n"
        f"window.M8_SHOWCASE = {text};\n")


# --------------------------------------------------------------------------- copy-paste blocks

def page_blocks() -> list[dict]:
    """The `<div class="code" data-run="...">` blocks of the home page: where to run each, and its text."""
    page = INDEX.read_text(encoding="utf-8")
    blocks = []
    for m in re.finditer(r'<div class="code"[^>]*\bdata-run="([^"]+)"[^>]*>.*?<pre><code>(.*?)</code></pre>', page, re.S):
        text = html.unescape(re.sub(r"<[^>]+>", "", m.group(2)))
        blocks.append({"where": m.group(1), "text": text})
    return blocks


def run_blocks(run: Runner, args) -> list[dict]:
    """Paste every runnable block into a shell, as a visitor would. `project` blocks run in the
    showcase scratch project, `fresh` blocks in an empty directory; `gpu` blocks need ComfyUI and
    run only with --gpu. `mode8` resolves to the CLI this script uses."""
    bin_dir = run.work / "_bin"
    bin_dir.mkdir(exist_ok=True)
    (bin_dir / "mode8").write_text("#!/bin/sh\nexec " + " ".join(shlex.quote(a) for a in run.mode8) + ' "$@"\n')
    (bin_dir / "mode8").chmod(0o755)
    env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}"}
    done = []
    fresh = run.work / "_fresh"
    fresh.mkdir(exist_ok=True)
    for block in page_blocks():
        where = block["where"]
        if where == "gpu" and not args.gpu:
            done.append({"where": where, "ran": False})
            continue
        cwd = run.work if where == "project" else fresh
        proc = subprocess.run(["bash", "-euo", "pipefail", "-c", block["text"]], cwd=cwd, env=env,
                              capture_output=True, text=True, timeout=600)
        if proc.returncode != 0:
            sys.exit(f"a copy block on the home page does not run when pasted (data-run=\"{where}\", "
                     f"exit {proc.returncode}):\n{block['text']}\n--- output ---\n{proc.stdout[-1500:]}\n{proc.stderr[-1500:]}")
        done.append({"where": where, "ran": True})
    return done


# --------------------------------------------------------------------------- the Godot hero

def build_hero(run: Runner, media: Media, palettes: dict, out: Path) -> None:
    """Rebuild hero_scene/assets from Mode 8 exports, prove the scene coherent, and capture it."""
    for tool in ("godot", "xvfb-run"):
        if not shutil.which(tool):
            sys.exit(f"--hero needs `{tool}` on PATH (Godot 4.3+, Xvfb and Mesa software GL; no GPU is used)")
    W = run.work
    palette = media.palette
    files: dict[str, dict] = {}
    temp: list[str] = []
    stage = W / "hero"

    def note(rel_dir: str, command: str, id_: str) -> None:
        """Record every file a step wrote under hero/<rel_dir> with the command that made it."""
        if media.is_placeholder(id_) and id_ not in temp:
            temp.append(id_)
        for path in sorted((stage / rel_dir).rglob("*")):
            rel = path.relative_to(stage).as_posix()
            if path.is_file() and rel not in files:
                files[rel] = {"command": command, "placeholder": media.is_placeholder(id_)}

    tiles: dict[str, dict] = {}                        # kind -> its variant files and how often each appears
    mounts: dict[str, list[int]] = {}                  # fixture image -> the plate that holds it on the wall
    skipped: list[str] = []
    offered = set(run("list", "tiles")[1].get("tile_kinds", []))
    for id_, entry in media.derived.items():           # terrain tiles, props and wall fixtures
        if "tile" not in entry:
            continue
        kind = entry["tile"]
        if entry.get("optional") and kind not in offered:
            skipped.append(kind)                       # a piece `mode8 tile` cannot make yet: the scene does without
            continue
        folder = entry.get("folder", "tiles")
        dst = stage / folder / f"{kind}.png"
        dst.parent.mkdir(parents=True, exist_ok=True)
        argv = ["tile", kind, "--palette", palette, "--out", f"hero/{folder}/{kind}.png"]
        if "size" in entry:
            argv[2:2] = ["--size", size_arg(entry["size"])]
        if entry.get("variants", 1) > 1:
            argv[-2:-2] = ["--variants", str(entry["variants"])]
        written = [f"hero/{folder}/{kind}.png"]
        report: dict = {}
        if entry["status"] == "ready":
            report = run(*argv)[1]
            written = report["files"]                  # an animated prop writes one file per frame, a terrain one per variant
            want = entry.get("frames", 1) * entry.get("variants", 1)
            if len(written) != want:
                sys.exit(f"`mode8 tile {kind}` wrote {len(written)} files, the manifest says {want}")
        else:
            shutil.copyfile(media.tile(id_), dst)
            temp.append(id_)
        rels = [Path(rel).relative_to("hero").as_posix() for rel in written]
        for rel in rels:
            files[rel] = {"command": shell(argv, 999), "placeholder": entry["status"] != "ready"}
        if folder == "tiles":
            weights = report.get("weights")
            tiles[kind] = {"files": rels, **({"weights": weights} if weights and len(weights) == len(rels) else {})}
        if entry.get("fixture") and entry["status"] == "ready":
            mount = report.get("mount")                # the plate that sits on the wall, when the kind has one
            if mount:
                mounts[rels[0]] = [int(v) for v in mount]
    for who in SPRITES:                                # actors: SpriteFrames, feet pivot from the idle frame
        argv = ("export", f"assets/{who}", "--out-dir", f"hero/{who}", "--name", who,
                "--formats", "atlas,godot,godot_scene", "--godot-res-prefix", f"res://assets/{who}")
        run(*argv)
        note(who, shell(argv, 999), who)
    # how far one walk cycle carries the knight, measured on the frames: the scene's patrol speed has to match it
    motion = {"knight": {"walk": walk_cycle(W / "assets" / "knight", "knight")}}
    for kind in HUD_ICONS:                             # HUD icons: props at their own size, one pixel density
        argv = ("tile", kind, "--palette", palette, "--out", f"hero/icons/{kind}.png")
        run(*argv)
        files[f"icons/{kind}.png"] = {"command": shell(argv, 999), "placeholder": False}
    argv = ("ui", "--kinds", "health_bar,slot_frame", "--palette", palette, "--style", "bevel", "--font", "none",
            "--out-dir", "hero/ui", "--name", "ui", "--godot-res-prefix", "res://assets/ui")
    run(*argv)
    note("ui", shell(argv, 999), "ui")

    (stage / "manifest.json").write_text(json.dumps({
        "about": "Written by site/tools/make_showcase.py --hero. Every file of the hero scene and the command that made it.",
        "palette": palette, "palette_colors": palettes[palette], "motion": motion,
        "tiles": tiles, "mounts": mounts, "skipped": sorted(skipped),
        "placeholders": sorted(temp), "files": dict(sorted(files.items()))}, indent=1) + "\n")
    assets = HERO_DIR / "assets"
    shutil.rmtree(assets, ignore_errors=True)
    shutil.copytree(stage, assets)

    env = {**os.environ}
    known = json.loads((HERO_DIR / "scene.json").read_text()).get("known", [])
    if not temp and not known and not skipped:
        env["STRICT"] = "1"                            # final art: placeholders and known failures are errors
    proc = subprocess.run([str(HERO_DIR / "capture.sh")], capture_output=True, text=True, env=env, timeout=900)
    print(proc.stdout, file=sys.stderr, end="")
    if proc.returncode != 0:
        sys.exit(f"hero scene: capture.sh failed (exit {proc.returncode})\n{proc.stderr[-2000:]}")
    captures = HERO_DIR / "captures"
    copy_png(captures / "hero.png", out / "hero.png")
    frames = sorted((captures / "movie").glob("f*.png"))[:120]
    loop = [Image.open(f).convert("RGB") for f in frames[1::2]]        # 30 fps capture, 15 fps loop
    loop[0].save(out / "hero_loop.webp", save_all=True, append_images=loop[1:], duration=round(1000 / 15),
                 loop=0, lossless=True, method=6)


def walk_cycle(frames_dir: Path, prefix: str) -> dict:
    """Measure a walk on its frames: {"frames": n, "cycle_px": how far one cycle carries the body}.

    Uses ``animations.walk.stride_px`` from the ``*.anim.json`` timing sidecar when ``mode8 anim``
    recorded it; otherwise measures the distance between feet on frames with two feet on the ground.
    A scene that moves the walker at ``cycle_px * fps / frames`` px per second keeps the planted foot
    where it is.
    """
    frames = sorted(frames_dir.glob(f"{prefix}_walk_*.png"))
    for sc in sorted(frames_dir.glob("*.anim.json")):
        try:
            doc = json.loads(sc.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        walk = (doc.get("animations") or {}).get("walk") if isinstance(doc, dict) else None
        stride = walk.get("stride_px") if isinstance(walk, dict) else None
        if isinstance(stride, (int, float)) and not isinstance(stride, bool) and stride > 0 and frames:
            return {"frames": len(frames), "cycle_px": round(float(stride), 1)}
    total = 0.0
    for path in frames:
        im = Image.open(path).convert("RGBA")
        box = im.getbbox()
        row = [x for x in range(im.width) if im.getpixel((x, box[3] - 1))[3] >= 128]     # the ground row
        runs = [[row[0], row[0]]]
        for x in row[1:]:
            if x - runs[-1][1] > 2:
                runs.append([x, x])
            else:
                runs[-1][1] = x
        if len(runs) >= 2:                                 # two feet down: the stride
            total += (runs[-1][0] + runs[-1][1]) / 2 - (runs[0][0] + runs[0][1]) / 2
    if not frames or total <= 0:
        sys.exit(f"cannot measure the walk in {frames_dir}: no frame has two feet on the ground")
    return {"frames": len(frames), "cycle_px": round(total, 1)}


def studio_shot(run: Runner, out: Path, chromium: str) -> None:
    """Start the real Studio on the showcase project and screenshot it: the knight open, its Checks
    tab in front (the Generate tab's content depends on whether a GPU backend happens to be up)."""
    import socket
    sys.path.insert(0, str(ROOT / "tests"))
    from browser_harness import BrowserSession        # the repo's own headless-Chromium driver
    os.environ.setdefault("CHROMIUM_BIN", chromium)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = subprocess.Popen([*run.mode8, "studio", "my-game", "--port", str(port), "--no-browser"],
                              cwd=run.work, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    try:
        hello = json.loads(server.stdout.readline() or "{}")   # {"ok": true, "url": ".../?token=...", ...}
        if not hello.get("ok"):
            sys.exit(f"mode8 studio did not start (is mode8[studio] installed?): {hello}")
        for _ in range(60):
            try:
                socket.create_connection(("127.0.0.1", port), timeout=0.25).close()
                break
            except OSError:
                time.sleep(0.25)
        shot = run.work / "studio.png"
        with BrowserSession(viewport=STUDIO_SHOT) as browser:
            browser.goto(hello["url"] + "&asset=knight")
            browser.wait_for("document.querySelector('[role=tab][data-tab=lint]') && "
                             "(document.querySelector('#timeline') || {dataset: {}}).dataset.frames > 0", timeout=20)
            browser.click_element("[role=tab][data-tab=lint]")
            time.sleep(1.5)                                    # the checks run on the open asset
            browser.screenshot(shot)
        Image.open(shot).convert("RGB").quantize(colors=192, dither=Image.Dither.NONE).save(
            out / "studio.png", optimize=True)
    finally:
        server.terminate()
        server.wait(timeout=10)


def gen_plan() -> None:
    """Print the GPU jobs the manifest still needs, in queue order: every placeholder and every
    image that waits for a redraw, each as ONE run of the default command (the media rule)."""
    palettes: dict = {}
    media = Media(Path(tempfile.mkdtemp(prefix="mode8-plan-")), palettes)
    rule = media.rule
    jobs, runs = [], 0
    for a in media.gen_plan():
        if a["candidates"] > rule["max_candidates"]:
            sys.exit(f"media_manifest.json: {a['id']} asks for {a['candidates']} candidates; "
                     f"the media rule allows {rule['max_candidates']}")
        jobs.append({"id": a["id"], "family": a["family"], "runs": a["candidates"],
                     "why": media.pending(a["id"]) or "no art yet",
                     "draft": (f"mode8 draft {a['draft']['archetype']} --size {size_arg(a['draft']['size'])} "
                               f"--out drafts/{a['id']}.png") if "draft" in a else None,
                     "command": " ".join(shlex.quote(x) for x in gen_argv(a))})
        runs += a["candidates"]
    print(json.dumps({"ok": True, "rule": rule["says"], "jobs": jobs, "job_count": len(jobs), "runs": runs,
                      "budget_runs": media.doc["gpu"]["budget_runs"], "order": media.doc["gpu"]["order"],
                      "between_families": media.doc["gpu"]["between_families"]}, indent=1))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT, help="directory for the images")
    ap.add_argument("--data", type=Path, default=DEFAULT_DATA, help="path of the generated showcase-data.js")
    ap.add_argument("--mode8", help="mode8 executable (default: next to this Python, else on PATH)")
    ap.add_argument("--hero", action="store_true", help="also rebuild hero_scene/assets, check the scene and capture it (godot, xvfb-run)")
    ap.add_argument("--studio-shot", action="store_true", help="also take the Studio screenshot (headless Chromium)")
    ap.add_argument("--chromium", default=os.environ.get("CHROMIUM_BIN") or shutil.which("chromium") or "chromium")
    ap.add_argument("--gpu", action="store_true", help="also run the copy blocks that need ComfyUI (data-run=\"gpu\")")
    ap.add_argument("--gen-plan", action="store_true", help="print the GPU jobs the manifest still needs, then exit")
    ap.add_argument("--keep", action="store_true", help="keep the scratch directory")
    args = ap.parse_args()
    if args.gen_plan:
        gen_plan()
        return

    work = Path(tempfile.mkdtemp(prefix="mode8-showcase-"))
    run = Runner(find_mode8(args.mode8), work)
    # Everything is built in a scratch folder and moved over the published one only when the whole
    # build succeeded: a command that fails half way never leaves the site with missing images.
    final = args.out
    final.mkdir(parents=True, exist_ok=True)
    staged = Path(tempfile.mkdtemp(prefix="mode8-showcase-out-"))
    keep = set() if args.hero else {"hero.png", "hero_loop.webp"}    # the capture only --hero re-takes
    if not args.studio_shot:
        keep.add("studio.png")                                       # and the screenshot only --studio-shot does
    for name in keep:
        if (final / name).is_file():
            shutil.copyfile(final / name, staged / name)
    try:
        build(run, staged, args.data, args)
        if args.studio_shot:
            studio_shot(run, staged, args.chromium)
        if not (staged / "studio.png").is_file():
            sys.exit("site/assets/showcase/studio.png is missing: run with --studio-shot (needs Chromium)")
        for old in final.glob("*"):
            if old.is_file():
                old.unlink()
        for new in staged.iterdir():
            shutil.copyfile(new, final / new.name)
    finally:
        shutil.rmtree(staged, ignore_errors=True)
        if args.keep:
            print(f"scratch directory kept: {work}", file=sys.stderr)
        else:
            shutil.rmtree(work, ignore_errors=True)
    files = sorted(p for p in args.out.iterdir() if p.is_file())
    total = sum(p.stat().st_size for p in files)
    print(json.dumps({"ok": True, "out": str(args.out), "files": len(files), "bytes": total,
                      "data": str(args.data), "mode8_runs": run.count}))


if __name__ == "__main__":
    main()
