"""mode8.starters: one-call genre starter projects built from Mode 8's deterministic CPU generators.

:func:`scaffold_project` turns an empty (or existing) directory into a ready-to-edit Mode 8 project
for one of :data:`TEMPLATES` -- no ComfyUI, no network, byte-identical PNGs on every run::

    from mode8.starters import scaffold_project
    report = scaffold_project("my_game", "platformer")
    # {"project_root", "template", "palette", "assets", "skipped", "next", ...}

Templates (palette -> assets; asset name = generator unless noted)
-----------------------------------------------------------------
* ``platformer`` / ``nes_master_gothic`` / UI style ``bevel``:
  ``hero`` (``knight_right`` draft + ``humanoid`` frames), ``slime`` (draft), tiles ``brick``,
  ``platform``, ``stairs``, ``torch`` (2-frame flicker), ``chest``, ``heart``, ``coin``.
* ``topdown`` / ``snes_16bit_overworld`` / ``rounded``:
  ``hero`` (``topdown_hero`` draft + ``topdown`` frames), tiles ``grass``, ``dirt``, ``water``
  (2-frame flow), ``cobble``, ``tree``, ``chest``, ``signpost``.
* ``isometric`` / ``isometric_terracotta`` / ``flat``:
  ``block`` (``isometric_block`` draft), ``tower`` (``isometric_tower`` draft), tile ``iso_tile``.
* ``scifi`` / ``cyberpunk_neon`` / ``scifi``:
  ``mech`` (``mech_right`` draft + ``mech`` frames), ``starfighter`` (draft + ``vehicle`` frames),
  tiles ``scifi_panel``, ``energy_cell``.

Every template also gets the UI kit and the bitmap font (see "Layout" below).

Substitutions: the roadmap's ``stairs`` is the ``stair_up`` tile kind (``mode8.tile`` has
``stair_up`` / ``stair_down``, no ``stairs``); every other named generator exists verbatim.

Layout inside the project
-------------------------
* ``palettes/<palette>.gpl`` -- the template palette is copied in (only when absent) so the project is
  self-contained; everything is generated from, and linted against, this file.
* ``assets/<name>/`` -- one journaled asset per sprite/tile (a ``create_asset`` history entry each):

  - Draft-based assets store the 1x pose draft as ``draft.png`` and a placeholder master
    (``add_outer_outline(draft)``, exactly what Studio / MCP ``create_asset`` with an archetype makes),
    so ``mode8 gen --draft assets/<name>/draft.png`` or hand-painting can take over. Sidecar
    provenance: ``archetype``, ``facing``, ``art_type``. Rigged archetypes also get derived
    ``frames/*.png`` from the matching built-in rig, recorded the way Studio's animate does
    (``frames.animations`` / ``facing`` / ``rig_sha256``).
  - Tile assets: master = ``generate_tile_image(kind)``; provenance ``tile_kind``. Animated kinds
    (``torch``, ``water``) also get two frames (``flicker_0/1`` / ``flow_0/1``, rig ``"tile"``).
  - UI pieces: one asset per UI kind, ``ui_<kind>`` (``ui_dialog_box``, ``ui_panel``, ``ui_button``,
    ``ui_slot_frame``, ``ui_health_bar``). The master is the kind's default state; multi-state kinds
    also carry every state as a frame (``normal/hover/pressed/disabled``, ``frame/fill``; rig
    ``"ui_states"``). Provenance: ``ui = {kind, style, state, margins, content, min_size}`` (the
    same shape Studio records) -- enough to re-export a hand-edited piece with ``generate_ui(source=, margins=)``.

  Every asset also records ``starter`` (the template name) in its sidecar.
* ``exports/ui/`` -- the full engine-ready kit from :func:`mode8.ui.generate_ui` (name ``ui``, all kinds,
  ``png`` + ``json`` + ``godot``): ``ui_<piece>.png``, ``ui_ui.json``, ``ui_<piece>_stylebox.tres`` and
  ``ui_theme.tres`` with Godot res paths under ``res://assets/ui`` (copy the folder there).
* ``exports/font/`` -- :func:`mode8.font.export_font` (name ``font``): ``font.png`` + ``font.fnt``
  (AngelCode BMFont text) + ``font_font.json``; ink = the palette UI ramp's ``highlight`` color with a 1px
  ``#000000`` outline, so the atlas itself lints clean against the template palette.

``exports/`` is the same tree Studio exports into (``exports/<asset>/``); ``ui`` and ``font`` are never
starter asset names, so the folders cannot collide with a starter asset's export folder.

Re-running and ``force``
------------------------
``mode8.toml`` is never overwritten (an existing config is kept). An existing asset (its
``master.png`` exists) is left untouched and reported under ``skipped``; likewise an existing UI kit
(``exports/ui/ui_ui.json``) or font (``exports/font/font.fnt``) is not rewritten. With ``force=True``
existing assets are regenerated in ONE undoable journal entry (op ``starter_reset``: new master,
draft and derived frames + frame record, layer stack / overrides / pins / parts / rig.json dropped;
one undo restores every one of them, old frames included) and listed under both ``assets`` and
``reset``; the UI kit and font are rewritten. A kept config whose ``default_palette`` differs from
the template palette is reported as a ``palette_mismatch`` entry in ``warnings``.
"""
from __future__ import annotations

import shlex
import shutil
from pathlib import Path
from typing import Any

from PIL import Image

from .errors import InputError
from .anim import animate_image
from .drafts import make_draft_image
from .font import export_font
from .inpaint import _default_facing, _default_rig
from .lint import add_outer_outline, lint_image
from .pixelize import resolve_palette
from .project import Mode8Project, _Txn, _now, _validate_actor, _validate_name, init_project
from .tile import generate_tile_image
from .ui import KIND_STATES, UI_KINDS, generate_ui, generate_ui_image, ui_ramp

TEMPLATES = ("platformer", "topdown", "isometric", "scifi")

UI_DIR = "exports/ui"
FONT_DIR = "exports/font"
UI_KIT_NAME = "ui"
FONT_NAME = "font"
UI_RES_PREFIX = "res://assets/ui"

# Second-frame animation names for the animated tile kinds: kind -> (animation, fps).
_TILE_ANIMS = {"torch": ("flicker", 6), "sconce": ("flicker", 6), "water": ("flow", 4)}

# Asset specs: (asset name, generator, source, art_type). generator is "draft" (source = archetype)
# or "tile" (source = tile kind). UI-kit assets are appended for every template.
_TEMPLATE_SPECS: dict[str, dict[str, Any]] = {
    "platformer": {
        "palette": "nes_master_gothic",
        "ui_style": "bevel",
        "description": "Side-scrolling platformer: knight hero with humanoid frames, slime, gothic tiles and pickups.",
        "hero_prompt": "armored knight hero with plumed great helm, kite shield and sword, side view facing right",
        "assets": (
            ("hero", "draft", "knight_right", "sprite"),
            ("slime", "draft", "slime", "sprite"),
            ("brick", "tile", "brick", "tile"),
            ("platform", "tile", "platform", None),
            ("stairs", "tile", "stair_up", None),
            ("torch", "tile", "torch", None),
            ("chest", "tile", "chest", None),
            ("heart", "tile", "heart", None),
            ("coin", "tile", "coin", None),
        ),
    },
    "topdown": {
        "palette": "snes_16bit_overworld",
        "ui_style": "rounded",
        "description": "3/4 top-down RPG: hero with walk frames, overworld terrain tiles and props.",
        "hero_prompt": "young adventurer hero in a green tunic, 3/4 top-down RPG sprite facing down",
        "assets": (
            ("hero", "draft", "topdown_hero", "topdown"),
            ("grass", "tile", "grass", "tile"),
            ("dirt", "tile", "dirt", "tile"),
            ("water", "tile", "water", "tile"),
            ("cobble", "tile", "cobble", "tile"),
            ("tree", "tile", "tree", None),
            ("chest", "tile", "chest", None),
            ("signpost", "tile", "signpost", None),
        ),
    },
    "isometric": {
        "palette": "isometric_terracotta",
        "ui_style": "flat",
        "description": "2:1 dimetric isometric: terracotta block and tower buildings plus a floor tile.",
        "hero_prompt": "isometric terracotta cottage block with a tiled roof, 2:1 dimetric",
        "assets": (
            ("block", "draft", "isometric_block", "isometric"),
            ("tower", "draft", "isometric_tower", "isometric"),
            ("iso_tile", "tile", "iso_tile", "isometric"),
        ),
    },
    "scifi": {
        "palette": "cyberpunk_neon",
        "ui_style": "scifi",
        "description": "Sci-fi: walking mech and starfighter with frames, hull panel tile and energy cell pickup.",
        "hero_prompt": "bipedal combat mech with cockpit visor and arm cannon, side view facing right",
        "assets": (
            ("mech", "draft", "mech_right", "sprite"),
            ("starfighter", "draft", "starfighter", "topdown"),
            ("scifi_panel", "tile", "scifi_panel", "tile"),
            ("energy_cell", "tile", "energy_cell", None),
        ),
    },
}


def _ui_specs() -> tuple[tuple[str, str, str, None], ...]:
    return tuple((f"ui_{kind}", "ui", kind, None) for kind in UI_KINDS)


def _specs(template: str) -> tuple[tuple[str, str, str, str | None], ...]:
    return tuple(_TEMPLATE_SPECS[template]["assets"]) + _ui_specs()


def _check_template(template: Any) -> str:
    if not isinstance(template, str) or template not in TEMPLATES:
        raise InputError(f"unknown template {template!r}; choose from {', '.join(TEMPLATES)}")
    return template


def describe_templates() -> list[dict]:
    """JSON-friendly catalog of :data:`TEMPLATES` (for ``mode8 init --list-templates`` and agents)."""
    out = []
    for t in TEMPLATES:
        spec = _TEMPLATE_SPECS[t]
        out.append({
            "template": t,
            "palette": spec["palette"],
            "ui_style": spec["ui_style"],
            "description": spec["description"],
            "assets": [name for name, *_ in _specs(t)],
            "outputs": {"ui_kit": UI_DIR, "font": FONT_DIR},
        })
    return out


# ---------------------------------------------------------------------------
# Generation (pure, in memory)
# ---------------------------------------------------------------------------

def _build(gen: str, source: str, art_type: str | None, pal_path: str, style: str) -> dict:
    """Return ``{"master", "draft", "frames", "animations", "rig", "facing", "provenance"}`` for one asset."""
    prov: dict = {"art_type": art_type} if art_type else {}
    out: dict = {"draft": None, "frames": None, "animations": None, "rig": None, "facing": None}
    if gen == "draft":
        draft = make_draft_image(source, pal_path)
        master = add_outer_outline(draft)
        prov["archetype"] = source
        facing = _default_facing(source)
        if facing:
            prov["facing"] = facing
        out.update(master=master, draft=draft)
        rig = _default_rig(source)
        if rig:
            frames, meta = animate_image(master, rig, facing=facing)
            out.update(frames=frames, animations=meta["animations"], rig=rig, facing=meta["facing"])
    elif gen == "tile":
        master, extras, _meta = generate_tile_image(source, pal_path)
        prov["tile_kind"] = source
        out["master"] = master
        if extras and source in _TILE_ANIMS:
            anim, fps = _TILE_ANIMS[source]
            seq = [master] + [im for _, im in extras]
            names = [f"{anim}_{i}" for i in range(len(seq))]
            out.update(frames=dict(zip(names, seq)), rig="tile",
                       animations={anim: {"frames": names, "fps": fps, "loop": True}})
    elif gen == "ui":
        master, meta = generate_ui_image(source, pal_path, None, style, None)
        # Same provenance shape as Studio's ``POST /api/assets {ui_kind}``.
        prov["ui"] = {k: meta[k] for k in ("kind", "style", "state", "margins", "content", "min_size")
                      if k in meta}
        out["master"] = master
        states = KIND_STATES.get(source)
        if states:
            frames = {st: generate_ui_image(source, pal_path, None, style, st)[0] for st in states}
            out.update(frames=frames, rig="ui_states",
                       animations={st: {"frames": [st], "fps": 1, "loop": False} for st in states})
    else:  # pragma: no cover - internal table error
        raise InputError(f"unknown starter generator {gen!r}")
    out["provenance"] = prov
    return out


# ---------------------------------------------------------------------------
# Project writes
# ---------------------------------------------------------------------------

def _local_palette(project: Mode8Project, palette: str) -> str:
    """Copy the bundled palette to ``palettes/<palette>.gpl`` when absent; return the local path."""
    rel = f"palettes/{palette}.gpl"
    local = project.resolve_path(rel)  # refuses a symlink escaping the project
    if not local.is_file():
        local.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(resolve_palette(palette), local)
    return str(local)


def _record_frames(project: Mode8Project, name: str, built: dict, actor: str) -> None:
    """Write derived frames and the sidecar frame record exactly like Studio's animate operation."""
    frames = built["frames"]
    with project._locked():
        project.record_frames_generated(name, frames, rig_name=built["rig"], actor=actor)
        sc = project._read_sidecar(name)
        fr = sc.setdefault("frames", {})
        fr["animations"] = built["animations"] or {}
        fr["facing"] = built["facing"]
        fr["parts_rig"] = False
        fr["rig_sha256"] = {f: project._snapshot_image(im) for f, im in frames.items()}
        project._write_sidecar(name, sc)


def _stage_frames(project: Mode8Project, txn: _Txn, name: str, built: dict) -> None:
    """Stage the starter's derived frames (and drop stale ones) into ``txn``.

    Writes exactly what :func:`_record_frames` would (``frames/*.png`` + the sidecar ``frames``
    record), but journaled, so undoing a ``starter_reset`` also restores the previous frames instead of
    leaving the starter's frames next to the restored master (with a frame record claiming they are
    fresh).
    """
    base = f"assets/{name}"
    d = project.asset_dir(name)
    fdir = project.resolve_path(f"{base}/frames")
    if fdir.parent != d or fdir.name != "frames" or (d / "frames").is_symlink():
        raise ValueError(f"frames directory escapes asset {name!r}: {fdir}")
    frames = built["frames"] or {}
    if fdir.is_dir():
        for p in sorted(fdir.glob("*.png")):
            if p.stem not in frames and not p.is_symlink():
                txn.delete(f"{base}/frames/{p.name}")
    if not frames:
        return
    hashes = {}
    for fname, im in frames.items():
        _validate_name(fname, "frame name")
        hashes[fname] = txn.write_image(f"{base}/frames/{fname}.png", im)
    txn.set("frames", {
        "rig": built["rig"],
        "generated_at": _now(),
        "generated_by": txn.actor,
        "input_hashes": project._input_hashes(name),
        "files": hashes,
        "animations": built["animations"] or {},
        "facing": built["facing"],
        "parts_rig": False,
        "rig_sha256": {f: project._snapshot_image(im) for f, im in frames.items()},
    })


def _reset_asset(project: Mode8Project, name: str, built: dict, provenance: dict, actor: str) -> dict:
    """``force=True`` on an existing asset: regenerate it in one undoable ``starter_reset`` entry."""
    base = f"assets/{name}"
    with project._locked():
        d = project._require_asset(name)
        stack = project._read_stack(name)[0]
        txn = _Txn(project, name, actor, "starter_reset")
        try:
            if stack is not None:
                project._drop_stack(txn, name)
            odir = d / "overrides"
            if odir.is_dir() and not odir.is_symlink():
                for p in sorted(odir.glob("*.png")):
                    if not p.is_symlink():
                        txn.delete(f"{base}/overrides/{p.name}")
            for fname in ("pins.png", "parts.png", "rig.json"):
                p = d / fname
                if p.is_file() and not p.is_symlink():
                    txn.delete(f"{base}/{fname}")
            txn.write_image(f"{base}/master.png", built["master"])
            if built["draft"] is not None:
                txn.write_image(f"{base}/draft.png", built["draft"])
            elif (d / "draft.png").is_file() and not (d / "draft.png").is_symlink():
                txn.delete(f"{base}/draft.png")
            txn.set("size", list(built["master"].size))
            txn.set("draft", "draft.png" if built["draft"] is not None else None)
            for k, v in provenance.items():
                txn.set(k, v)
            for k in ("frames", "overrides", "parts_legend"):
                if k in txn.sidecar:
                    txn.unset(k)
            _stage_frames(project, txn, name, built)
            entry = txn.commit(meta={"starter": provenance.get("starter")}, primary=f"{base}/master.png")
        finally:
            txn.rollback()
        if stack is not None:
            project._prune_layers_dir(name)
    return entry


def _next_commands(project: Mode8Project, template: str, pal_path: str) -> list[str]:
    spec = _TEMPLATE_SPECS[template]
    root = project.root
    lead_name, _gen, _src, art_type = spec["assets"][0]
    lead = root / "assets" / lead_name
    cmds = [["mode8", "studio", str(root)],
            ["mode8", "lint", str(lead / "master.png"), "--palette", pal_path]]
    frames = lead / "frames"
    has_frames = frames.is_dir() and any(frames.glob("*.png"))
    export = ["mode8", "export", str(frames if has_frames else lead / "master.png"),
              "--out-dir", str(root / "exports" / lead_name), "--name", lead_name, "--formats", "atlas,godot,gif"]
    if has_frames:
        # The sidecar's recorded animations: the same per-animation fps / loop Studio exports with.
        export += ["--animations", str(lead / "master.m8.json")]
    cmds.append(export)
    if (lead / "draft.png").is_file():
        with Image.open(lead / "draft.png") as im:
            w, h = im.size
        gen = ["mode8", "gen", spec["hero_prompt"], "--draft", str(lead / "draft.png"), "--palette", pal_path,
               "--size", f"{w}x{h}"]
        if art_type:
            gen += ["--art-type", art_type]
        gen += ["--out", str(root / "exports" / "gen" / f"{lead_name}.png"),
                "--sheet", str(root / "exports" / "gen" / f"{lead_name}_sheet.png")]
        cmds.append(gen)
    return [shlex.join(c) for c in cmds]


def scaffold_project(project_root, template, name=None, force=False, *, actor: str = "cli") -> dict:
    """Create (or complete) a Mode 8 project at ``project_root`` from a genre starter ``template``.

    ``template`` is one of :data:`TEMPLATES` (anything else raises ``ValueError`` before touching
    the filesystem). ``name`` is the project name written to a NEW ``mode8.toml`` (default: the
    directory name; an existing config is never overwritten). Existing assets are skipped unless
    ``force`` (see the module docstring). ``actor`` ("cli" / "agent" / "human") is recorded in the
    journal.

    Returns::

        {
          "project_root": "/abs/root", "template": "platformer", "palette": "nes_master_gothic",
          "palette_path": "/abs/root/palettes/nes_master_gothic.gpl",
          "project_palette": "nes_master_gothic",   # mode8.toml default_palette (kept when it exists)
          "warnings": [{"code": "palette_mismatch", ...}],   # empty unless the two palettes differ
          "assets": [names created or (force) reset, in template order],
          "skipped": [existing asset names left untouched],
          "reset": [subset of assets that existed and were regenerated (force only)],
          "outputs": {"ui_kit": {"dir": "exports/ui", "written": bool, "files": [...]},
                      "font": {"dir": "exports/font", "written": bool, "files": [...]}},
          "pass": bool,   # every asset master linted clean (same as lint.pass; the CLI exits 1 otherwise)
          "lint": {"pass": bool, "checked": n, "failed": [asset names]},
          "next": ["mode8 studio /abs/root", "mode8 lint ...", "mode8 export ...", "mode8 gen ..."],
        }

    ``palette`` / ``palette_path`` are what every asset, the UI kit and the font written by this call
    were generated and linted from -- always the template palette. ``project_palette`` is the
    project's own ``default_palette``; when an existing ``mode8.toml`` names a different one, a
    ``palette_mismatch`` warning (with the affected ``assets``) is reported instead of silently
    implying the project now uses the template palette.

    ``outputs.*.files`` are project-relative paths; ``next`` holds shell-quoted, absolute-path
    ``mode8`` commands (all offline except ``mode8 gen``, which needs a local ComfyUI).
    """
    template = _check_template(template)
    actor = _validate_actor(actor)
    spec = _TEMPLATE_SPECS[template]
    palette, style = spec["palette"], spec["ui_style"]

    lead_gen, lead_src = spec["assets"][0][1], spec["assets"][0][2]
    default_size = make_draft_image(lead_src).size if lead_gen == "draft" else (32, 32)
    init_project(project_root, name=name, default_palette=palette, default_size=default_size)
    project = Mode8Project(project_root)
    project_palette = str(project.load_config().get("default_palette") or palette)
    pal_path = _local_palette(project, palette)

    created: list[str] = []
    skipped: list[str] = []
    reset: list[str] = []
    failed: list[str] = []
    checked = 0
    for asset, gen, source, art_type in _specs(template):
        exists = (project.asset_dir(asset) / "master.png").exists()
        if exists and not force:
            skipped.append(asset)
            continue
        built = _build(gen, source, art_type, pal_path, style)
        provenance = dict(built["provenance"], starter=template)
        if exists:
            # The reset entry also carries the regenerated frames, so one undo restores the old ones.
            _reset_asset(project, asset, built, dict(provenance, palette=palette), actor)
            reset.append(asset)
        else:
            project.create_asset(asset, master=built["master"], palette=palette, draft=built["draft"],
                                 provenance=provenance, actor=actor)
            if built["frames"]:
                _record_frames(project, asset, built, actor)
        created.append(asset)
        checked += 1
        if not lint_image(built["master"], palette=pal_path, file_label=f"{asset}/master.png")["pass"]:
            failed.append(asset)

    outputs = {
        "ui_kit": {"dir": UI_DIR, "written": False, "files": []},
        "font": {"dir": FONT_DIR, "written": False, "files": []},
    }
    ui_dir = project.resolve_path(UI_DIR)
    if force or not (ui_dir / f"{UI_KIT_NAME}_ui.json").exists():
        rep = generate_ui("all", str(ui_dir), palette=pal_path, style=style, name=UI_KIT_NAME,
                          formats=("png", "json", "godot"), godot_res_prefix=UI_RES_PREFIX)
        outputs["ui_kit"].update(written=True, files=[project.rel(Path(f)) for f in rep["files"]])
    font_dir = project.resolve_path(FONT_DIR)
    if force or not (font_dir / f"{FONT_NAME}.fnt").exists():
        rep = export_font(str(font_dir), name=FONT_NAME, color=ui_ramp(pal_path)["highlight"], outline=(0, 0, 0))
        outputs["font"].update(written=True, files=[project.rel(Path(f)) for f in rep["files"]])

    warnings: list[dict] = []
    if project_palette != palette:
        warnings.append({
            "code": "palette_mismatch",
            "message": (f"mode8.toml default_palette is {project_palette!r} but the {template!r} starter "
                        f"generates its assets, UI kit and font from {palette!r}; the project config was "
                        f"kept, so new Studio / CLI work defaults to {project_palette!r}"),
            "project_palette": project_palette,
            "template_palette": palette,
            "assets": list(created),
        })

    return {
        "project_root": str(project.root),
        "template": template,
        "palette": palette,
        "palette_path": pal_path,
        "project_palette": project_palette,
        "warnings": warnings,
        "assets": created,
        "skipped": skipped,
        "reset": reset,
        "outputs": outputs,
        "pass": not failed,
        "lint": {"pass": not failed, "checked": checked, "failed": failed},
        "next": _next_commands(project, template, pal_path),
    }


__all__ = ["FONT_DIR", "TEMPLATES", "UI_DIR", "describe_templates", "scaffold_project"]
