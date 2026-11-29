"""mode8.starters: one-call genre starter projects, each with a playable Godot 4 demo scene.

:func:`scaffold_project` turns an empty (or existing) directory into a ready-to-edit Mode 8 project
for one of :data:`TEMPLATES`, built from Mode 8's deterministic CPU generators -- no ComfyUI, no
network, byte-identical files on every run::

    from mode8.starters import scaffold_project
    report = scaffold_project("my_game", "platformer")
    # {"project_root", "template", "palette", "assets", "godot", "preview", "readme", "next", ...}

Templates (one palette each; every scene is lit from the top left and drawn 1:1 on a 32 px grid)
-----------------------------------------------------------------------------------------------
* ``platformer`` / ``nes_master_gothic``: a knight in a castle courtyard. Grass-topped ground
  (side-view autotile), a staircase up to a raised floor, a one-way stone ledge with coins, wall
  torches, a door, pillars, a slime, a chest and a crate.
* ``topdown`` / ``snes_16bit_overworld``: a 3/4 top-down hero on a dirt path through a meadow, a
  pond (solid), trees, a signpost, a chest and a slime.
* ``isometric`` / ``isometric_terracotta``: a 2:1 village square on 40x20 iso tiles: a house and a
  tower whose footprints sit on the grid, trees, a chest, the hero.
* ``scifi`` / ``cyberpunk_neon``: a mech on hull-panel decks in a station corridor, a blob, energy
  cells on a metal ledge, a bulkhead door.

Layout inside the project
-------------------------
* ``mode8.toml`` (``default_palette`` = the template palette) and ``palettes/<palette>.gpl``. A
  template that dims or re-materials part of the scene also writes ``palettes/<palette>_<variant>.gpl``:
  the SAME colors with other ``#ramp`` assignments, so the frame stays one palette.
* ``assets/<name>/`` -- one journaled asset per sprite, tile and prop (a ``create_asset`` history
  entry each). Character assets keep their pose blockout as ``draft.png`` (``mode8 gen --draft`` can
  repaint it) and, when rigged, derived ``frames/*.png``. Tile and prop assets record ``tile_kind``
  (and ``tile_size``); UI pieces record ``ui``. Every sidecar records ``starter``.
* ``godot/`` -- a runnable Godot 4 project (``godot -e --path godot`` opens it and imports the art; then
  ``godot --path godot`` plays it): ``project.godot`` (pixel-correct:
  nearest filter, integer scaling, pixel snap), ``main.tscn`` (TileMapLayers you can paint, the hero
  with ``player.gd``, props, a HUD), and ``art/`` holding what ``mode8 export`` / ``mode8 ui`` /
  ``mode8 font`` write: ``art/<actor>/`` SpriteFrames + scene, ``art/tiles/tiles.tres`` (TileSet with
  collision and the terrain set), ``art/props/*.png``, ``art/ui/`` (Theme) and ``art/font/``.
* ``README.md`` (what is where, controls, next steps) and ``preview.png`` (the scene at 2x, drawn by
  Mode 8 itself; ``tests/test_starters_v11.py`` proves it equals Godot's own render).

Re-running and ``force``
------------------------
``mode8.toml`` is never overwritten. An existing asset is left untouched and reported under
``skipped``; ``godot/``, ``README.md`` and ``preview.png`` are only written when absent. With
``force=True`` assets are regenerated in ONE undoable journal entry each (op ``starter_reset``) and
every generated file is rewritten. A kept config whose ``default_palette`` differs from the template
palette is reported as a ``palette_mismatch`` warning.
"""
from __future__ import annotations

import os
import re
import shlex
import shutil
import zlib
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

from . import _fsio
from . import godot_project as gp
from .anim import animate_image
from .autotile import BLOB47_BITS, canonical_blob47, generate_autotile
from .boxes import pivot_from_master
from .drafts import make_draft_image
from .errors import InputError
from .export import export_sprites
from .font import export_font
from .inpaint import _default_facing, _default_rig
from .lint import add_outer_outline, close_interior_black, lint_image
from .pixelize import palette_colors, resolve_palette, srgb_to_oklab
from .project import Mode8Project, _Txn, _now, _validate_actor, _validate_name, init_project
from .tile import VARIANT_KINDS, generate_tile_image
from .ui import KIND_STATES, UI_KINDS, generate_ui, generate_ui_image

TEMPLATES = ("platformer", "topdown", "isometric", "scifi")

GODOT_DIR = "godot"
ART_DIR = "godot/art"
UI_DIR = "godot/art/ui"
FONT_DIR = "godot/art/font"
UI_KIT_NAME = "ui"
FONT_NAME = "font"
README_NAME = "README.md"
PREVIEW_NAME = "preview.png"
PREVIEW_SCALE = 2
#: Process frame at which the golden capture is taken (60 fps): every animation still shows frame 0.
CAPTURE_FRAME = 3

# Second-frame animation names for the animated tile kinds: kind -> (animation, fps).
_TILE_ANIMS = {"torch": ("flicker", 6), "sconce": ("flicker", 6), "water": ("flow", 4)}

_TEMPLATES_DIR = Path(__file__).resolve().parent / "templates" / "godot4"

# ---------------------------------------------------------------------------
# Template specs
# ---------------------------------------------------------------------------
# Asset spec: {"name", "gen": "draft"|"tile"|"ui", "source", "art_type"?, "size"?, "palette"?: variant}.
# Scene spec: layers of ASCII rows (one char per cell) + things placed by their feet point + a HUD.


def _A(name, gen, source, art_type=None, size=None, palette=None) -> dict:
    return {"name": name, "gen": gen, "source": source, "art_type": art_type, "size": size, "palette": palette}


_TEMPLATE_SPECS: dict[str, dict[str, Any]] = {
    "platformer": {
        "palette": "nes_master_gothic",
        "ui_style": "bevel",
        "title": "Gothic Platformer",
        "description": "Side-scrolling platformer: a knight in a castle courtyard with stairs, a one-way ledge, "
                       "torches, a slime, a chest and coins.",
        "hero_prompt": "armored knight hero with plumed great helm, kite shield and sword, side view facing right",
        "assets": (
            _A("hero", "draft", "knight_right", "sprite"),
            _A("slime", "draft", "slime", "sprite"),
            _A("ground", "tile", "ground_fill", "tile", (32, 32)),
            _A("wall", "tile", "wall_back", "tile", (32, 32)),
            _A("window", "tile", "window_arch", None, (32, 32)),
            _A("pillar", "tile", "pillar", None, (32, 32)),
            _A("ledge", "tile", "ledge", None, (32, 32)),
            _A("stairs", "tile", "stair_step", None, (32, 32)),
            _A("door", "tile", "door", None, (32, 64)),
            _A("torch", "tile", "torch", None, (16, 32)),
            _A("chest", "tile", "chest", None, (32, 24)),
            _A("crate", "tile", "crate", None, (32, 32)),
            _A("coin", "tile", "coin", None, (16, 16)),
            _A("potion", "tile", "potion", None, (16, 20)),
        ),
        "scene": {
            "view": "side",
            "tile": 32,
            "viewport": (480, 270),
            "clear": ("shadow", 0),
            "layers": [
                {"name": "Back", "collision": False, "rows": [
                    "WWWWWWWWWWWWWWW",
                    "WWWAWWWWWWWAWWW",
                    "WWWWWWWWWWWWWWW",
                    "WWWWWWWWWWWWWWW",
                    "WWWWWWWWWWWWWWW",
                    "WWDWWWWWWWWWWWW",
                    "WWdWWWWWWWWWWWW",
                    "WWWWWWWWWWWWWWW",
                    "WWWWWWWWWWWWWWW",
                ]},
                {"name": "Pillars", "collision": False, "rows": [
                    "......P.......P",
                    "......P.......P",
                    "......P.......P",
                    "......P.......P",
                    "......P.......P",
                    "......P........",
                    "......P........",
                    "...............",
                    "...............",
                ]},
                {"name": "Terrain", "collision": True, "rows": [
                    "...............",
                    "...............",
                    "...............",
                    "...............",
                    "..LLL..........",
                    ".........S#####",
                    "........S######",
                    "###############",
                    "###############",
                ]},
            ],
            "legend": {
                "W": ("tile", "wall", 3), "A": ("tile", "window"), "D": ("tile", "door", "top"),
                "d": ("tile", "door", "bottom"), "P": ("tile", "pillar"), "L": ("tile", "ledge"),
                "S": ("tile", "stairs"), "#": ("terrain", "ground"),
            },
            "things": [
                {"name": "TorchLeft", "asset": "torch", "kind": "fixture", "at": (48, 200)},
                {"name": "TorchDoor", "asset": "torch", "kind": "fixture", "at": (112, 200)},
                {"name": "TorchRight", "asset": "torch", "kind": "fixture", "at": (400, 86)},
                {"name": "Crate", "asset": "crate", "kind": "prop", "x": 206, "on": 7, "solid": True},
                {"name": "Chest", "asset": "chest", "kind": "prop", "x": 432, "on": 5},
                {"name": "Coin1", "asset": "coin", "kind": "pickup", "x": 82, "on": 4},
                {"name": "Coin2", "asset": "coin", "kind": "pickup", "x": 106, "on": 4},
                {"name": "Coin3", "asset": "coin", "kind": "pickup", "x": 130, "on": 4},
                {"name": "Slime", "asset": "slime", "kind": "actor", "x": 360, "on": 5, "facing": -1},
                {"name": "Hero", "asset": "hero", "kind": "actor", "x": 150, "on": 7, "player": True},
            ],
            "hud": {"health": (8, 8, 96, 12, 70), "counter": ("coin", 8, 24, "x 03"),
                    "slots": [("potion", 412, 8), ("coin", 444, 8)]},
        },
    },
    "topdown": {
        "palette": "snes_16bit_overworld",
        "ui_style": "rounded",
        "title": "Top-down Adventure",
        "description": "3/4 top-down adventure: a hero on a dirt path through a meadow with a pond, trees, "
                       "a signpost, a chest and a slime.",
        "hero_prompt": "young adventurer hero in a green tunic, 3/4 top-down RPG sprite facing down",
        "assets": (
            _A("hero", "draft", "topdown_hero", "topdown"),
            _A("slime", "draft", "slime", "sprite"),
            _A("grass", "tile", "grass", "tile", (32, 32)),
            _A("dirt", "tile", "dirt", "tile", (32, 32)),
            _A("water", "tile", "water", "tile", (32, 32)),
            _A("tree", "tile", "tree", None, (48, 64)),
            _A("signpost", "tile", "signpost", None, (32, 48)),
            _A("chest", "tile", "chest", None, (32, 24)),
            _A("heart", "tile", "heart", None, (16, 16)),
            _A("coin", "tile", "coin", None, (16, 16)),
            _A("gem", "tile", "gem", None, (16, 16)),
        ),
        "scene": {
            "view": "top",
            "tile": 32,
            "viewport": (480, 270),
            "clear": ("foliage", 0),
            "layers": [
                {"name": "Ground", "collision": False, "rows": ["G" * 15] * 9},
                {"name": "Path", "collision": False, "rows": [
                    "......dd.......",
                    "......dd.......",
                    "......ddd......",
                    ".......dd......",
                    ".......dddddddd",
                    ".......dddddddd",
                    "......ddd......",
                    "......dd.......",
                    "......dd.......",
                ]},
                {"name": "Water", "collision": True, "rows": [
                    "~~~............",
                    "~~~~...........",
                    "~~~~~..........",
                    "~~~~~..........",
                    "~~~~...........",
                    ".~~............",
                    "...............",
                    "...............",
                    "...............",
                ]},
            ],
            "legend": {"G": ("tile", "grass", 3), "d": ("terrain", "dirt"), "~": ("terrain", "water")},
            "things": [
                {"name": "Tree1", "asset": "tree", "kind": "prop", "at": (306, 104), "solid": "base"},
                {"name": "Tree2", "asset": "tree", "kind": "prop", "at": (444, 92), "solid": "base"},
                {"name": "Tree3", "asset": "tree", "kind": "prop", "at": (420, 264), "solid": "base"},
                {"name": "Tree4", "asset": "tree", "kind": "prop", "at": (60, 262), "solid": "base"},
                {"name": "Tree5", "asset": "tree", "kind": "prop", "at": (170, 58), "solid": "base"},
                {"name": "Signpost", "asset": "signpost", "kind": "prop", "at": (282, 224), "solid": "base"},
                {"name": "Chest", "asset": "chest", "kind": "prop", "at": (448, 196), "solid": True},
                {"name": "Coin", "asset": "coin", "kind": "pickup", "at": (176, 128)},
                {"name": "Gem", "asset": "gem", "kind": "pickup", "at": (132, 222)},
                {"name": "Slime", "asset": "slime", "kind": "actor", "at": (352, 236), "facing": -1},
                {"name": "Hero", "asset": "hero", "kind": "actor", "at": (232, 186), "player": True},
            ],
            "hud": {"hearts": ("heart", 8, 8, 3), "counter": ("coin", 8, 28, "x 12"),
                    "slots": [("gem", 444, 8)]},
        },
    },
    "isometric": {
        "palette": "isometric_terracotta",
        "ui_style": "flat",
        "title": "Isometric Village",
        "description": "2:1 isometric village square on 40x20 tiles: a house and a tower on the grid, trees, "
                       "a chest and the hero.",
        "hero_prompt": "young adventurer hero in a teal tunic, 3/4 top-down RPG sprite facing down",
        "palette_variants": {
            # Same 26 colors: calm, mid-value paving (the floor recedes behind the sprites) and lawn tiles.
            "paving": {"earth": [2, 3, 4, 5]},
            "lawn": {"earth": [19, 20, 21, 22]},
        },
        "assets": (
            _A("hero", "draft", "topdown_hero", "topdown"),
            _A("house", "draft", "isometric_block", "isometric"),
            _A("tower", "draft", "isometric_tower", "isometric", (80, 100)),
            _A("floor", "tile", "iso_tile", "isometric", (40, 20), "paving"),
            _A("lawn", "tile", "iso_tile", "isometric", (40, 20), "lawn"),
            _A("tree", "tile", "tree", None, (40, 56)),
            _A("chest", "tile", "chest", None, (24, 18)),
            _A("coin", "tile", "coin", None, (16, 16)),
            _A("potion", "tile", "potion", None, (16, 20)),
        ),
        "scene": {
            "view": "iso",
            "tile": (40, 20),
            "viewport": (480, 270),
            "origin": (240, -155),
            "clear": ("shadow", 0),
            "layers": [
                # A paved square (cells 12-18 x 11-18) and a road towards the house, on a lawn.
                {"name": "Floor", "collision": False, "rows": [
                    "".join("F" if (12 <= x <= 18 and 11 <= y <= 18) or (x < 12 and 14 <= y <= 15) else "G"
                            for x in range(28)) for y in range(28)]},
            ],
            "legend": {"F": ("tile", "floor"), "G": ("tile", "lawn")},
            "things": [
                {"name": "House", "asset": "house", "kind": "prop", "cell": (9, 16), "footprint": (2, 2),
                 "solid": "footprint"},
                {"name": "Tower", "asset": "tower", "kind": "prop", "cell": (18, 10), "footprint": (1, 1),
                 "solid": "footprint"},
                {"name": "Tree1", "asset": "tree", "kind": "prop", "cell": (10, 10), "solid": "base"},
                {"name": "Tree2", "asset": "tree", "kind": "prop", "cell": (20, 17), "solid": "base"},
                {"name": "Tree3", "asset": "tree", "kind": "prop", "cell": (12, 8), "solid": "base"},
                {"name": "Tree4", "asset": "tree", "kind": "prop", "cell": (13, 23), "solid": "base"},
                {"name": "Chest", "asset": "chest", "kind": "prop", "cell": (19, 13), "solid": True},
                {"name": "Coin", "asset": "coin", "kind": "pickup", "cell": (14, 12)},
                {"name": "Hero", "asset": "hero", "kind": "actor", "cell": (15, 16), "player": True},
            ],
            "hud": {"health": (8, 8, 96, 12, 80), "counter": ("coin", 8, 24, "x 05"),
                    "slots": [("potion", 448, 8)]},
        },
    },
    "scifi": {
        "palette": "cyberpunk_neon",
        "ui_style": "scifi",
        "title": "Sci-fi Station",
        "description": "Side-view sci-fi: a mech on hull-panel decks in a station corridor, a blob, energy cells "
                       "on a metal ledge and a bulkhead door.",
        "hero_prompt": "bipedal combat mech with cockpit visor and arm cannon, side view facing right",
        "palette_variants": {
            # Same 24 colors; the back wall uses darker tech/energy ramps, the level pieces read as metal.
            "dim": {"tech": [1, 1, 19, 19, 15], "energy": [1, 19, 15]},
            "hull": {"stone": [1, 19, 15, 16, 17], "wood": [15, 16, 17, 18], "metal": [15, 16, 17, 18]},
        },
        "assets": (
            _A("mech", "draft", "mech_right", "sprite", (64, 64)),
            _A("blob", "draft", "slime", "sprite"),
            _A("starfighter", "draft", "starfighter", "topdown"),
            _A("hull", "tile", "scifi_panel", "tile", (32, 32)),
            _A("wall", "tile", "scifi_panel", "tile", (32, 32), "dim"),
            _A("ledge", "tile", "ledge", None, (32, 32), "hull"),
            _A("stairs", "tile", "stair_step", None, (32, 32), "hull"),
            _A("pillar", "tile", "pillar", None, (32, 32), "hull"),
            _A("door", "tile", "door", None, (32, 64), "hull"),
            _A("crate", "tile", "crate", None, (32, 32), "hull"),
            _A("energy_cell", "tile", "energy_cell", None, (16, 24)),
        ),
        "scene": {
            "view": "side",
            "tile": 32,
            "viewport": (480, 270),
            "clear": ("shadow", 0),
            "layers": [
                {"name": "Back", "collision": False, "rows": ["W" * 15] * 5 + ["WDWWWWWWWWWWWWW", "WdWWWWWWWWWWWWW"]
                 + ["W" * 15] * 2},
                {"name": "Pillars", "collision": False, "rows": [
                    "....P.......P..",
                    "....P.......P..",
                    "....P.......P..",
                    "....P.......P..",
                    "....P..........",
                    "....P..........",
                    "....P..........",
                    "...............",
                    "...............",
                ]},
                {"name": "Terrain", "collision": True, "rows": [
                    "...............",
                    "...............",
                    "...............",
                    "...............",
                    "......LLL......",
                    ".........S#####",
                    "........S######",
                    "###############",
                    "###############",
                ]},
            ],
            "legend": {
                "W": ("tile", "wall", 3), "D": ("tile", "door", "top"), "d": ("tile", "door", "bottom"),
                "P": ("tile", "pillar"), "L": ("tile", "ledge"), "S": ("tile", "stairs"), "#": ("terrain", "hull"),
            },
            "things": [
                {"name": "Crate", "asset": "crate", "kind": "prop", "x": 196, "on": 7, "solid": True},
                {"name": "Cell1", "asset": "energy_cell", "kind": "pickup", "x": 212, "on": 4},
                {"name": "Cell2", "asset": "energy_cell", "kind": "pickup", "x": 240, "on": 4},
                {"name": "Cell3", "asset": "energy_cell", "kind": "pickup", "x": 268, "on": 4},
                {"name": "Blob", "asset": "blob", "kind": "actor", "x": 376, "on": 5, "facing": -1},
                {"name": "Mech", "asset": "mech", "kind": "actor", "x": 100, "on": 7, "player": True},
            ],
            "hud": {"health": (8, 8, 96, 12, 60), "counter": ("energy_cell", 8, 24, "x 03"),
                    "slots": [("energy_cell", 444, 8)]},
        },
    },
}


def _ui_specs() -> tuple[dict, ...]:
    return tuple(_A(f"ui_{kind}", "ui", kind) for kind in UI_KINDS)


def _specs(template: str) -> tuple[dict, ...]:
    return tuple(_TEMPLATE_SPECS[template]["assets"]) + _ui_specs()


def _check_template(template: Any) -> str:
    if not isinstance(template, str) or template not in TEMPLATES:
        raise InputError(f"unknown template {template!r}; choose from {', '.join(TEMPLATES)}", param="template")
    return template


def _lead(template: str) -> str:
    return _TEMPLATE_SPECS[template]["assets"][0]["name"]


def describe_templates() -> list[dict]:
    """JSON-friendly catalog of :data:`TEMPLATES` (for ``mode8 init --list-templates`` and agents)."""
    out = []
    for t in TEMPLATES:
        spec = _TEMPLATE_SPECS[t]
        scene = spec["scene"]
        out.append({
            "template": t,
            "title": spec["title"],
            "palette": spec["palette"],
            "ui_style": spec["ui_style"],
            "description": spec["description"],
            "view": scene["view"],
            "tile_size": list(scene["tile"]) if isinstance(scene["tile"], tuple) else [scene["tile"]] * 2,
            "viewport": list(scene["viewport"]),
            "assets": [a["name"] for a in _specs(t)],
            "outputs": {"godot": GODOT_DIR, "ui_kit": UI_DIR, "font": FONT_DIR, "readme": README_NAME,
                        "preview": PREVIEW_NAME},
        })
    return out


# ---------------------------------------------------------------------------
# Palettes
# ---------------------------------------------------------------------------

def _darkest_color(pal_path: str) -> tuple[int, int, int]:
    """The palette's darkest non-black color (OKLab L), the fallback fill for a fully black notch."""
    cols = [c for c in (tuple(int(v) for v in row) for row in palette_colors(pal_path)) if c != (0, 0, 0)]
    if not cols:
        return (24, 24, 48)
    L = srgb_to_oklab(np.array(cols, dtype=float))[:, 0]
    return cols[int(np.lexsort((np.arange(len(cols)), L))[0])]


def _variant_text(base_text: str, remap: dict[str, list[int]], variant: str) -> str:
    """The base ``.gpl`` with ``#ramp`` lines of `remap` replaced (same colors, other material ramps)."""
    out, seen = [], set()
    for line in base_text.splitlines():
        m = re.match(r"#ramp\s+([a-z0-9_]+)\s*:", line)
        if m and m.group(1) in remap:
            seen.add(m.group(1))
            line = f"#ramp {m.group(1)}: " + " ".join(str(i) for i in remap[m.group(1)])
        elif line.startswith("Name:"):
            line = f"{line} ({variant})"
        out.append(line)
    out += [f"#ramp {k}: " + " ".join(str(i) for i in v) for k, v in remap.items() if k not in seen]
    return "\n".join(out) + "\n"


def _local_palettes(project: Mode8Project, template: str, force: bool = False) -> dict[str | None, str]:
    """Copy the template palette (and its ramp variants) into ``palettes/``; ``{variant: path}``.

    The base palette is written only when absent (a user's own edits are kept); variants are always
    derived from the bundled base so their colors match it exactly.
    """
    spec = _TEMPLATE_SPECS[template]
    palette = spec["palette"]
    local = project.resolve_path(f"palettes/{palette}.gpl")  # refuses a symlink escaping the project
    if not local.is_file():
        local.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(resolve_palette(palette), local)
    out: dict[str | None, str] = {None: str(local)}
    base_text = Path(resolve_palette(palette)).read_text(encoding="utf-8")
    for variant, remap in (spec.get("palette_variants") or {}).items():
        path = project.resolve_path(f"palettes/{palette}_{variant}.gpl")
        text = _variant_text(base_text, remap, variant)
        if force or not path.is_file() or path.read_text(encoding="utf-8") != text:
            _fsio.write_text(path, text)
        out[variant] = str(path)
    return out


def _palette_name(template: str, variant: str | None) -> str:
    base = _TEMPLATE_SPECS[template]["palette"]
    return base if variant is None else f"{base}_{variant}"


# ---------------------------------------------------------------------------
# Generation (pure, in memory)
# ---------------------------------------------------------------------------

def _clean(im: Image.Image, pal_path: str) -> Image.Image:
    """Close outline-filled silhouette notches so starter art passes ``lint --check-interior-black``.

    ``add_outer_outline`` paints #000000 into narrow notches (the gap between two legs, a 1px dent);
    the notch's innermost black pixels then have no transparent neighbour and read as interior black.
    They are repainted with the adjacent body color (see :func:`mode8.lint.close_interior_black`).
    """
    return close_interior_black(im, fallback=_darkest_color(pal_path))[0]


def _build(spec: dict, pals: dict[str | None, str], style: str) -> dict:
    """Return ``{"master", "draft", "frames", "animations", "rig", "facing", "provenance", "variants"}``.

    Every master and frame is passed through :func:`_clean`, so starter art lints clean with
    ``--check-interior-black`` as well as with the default rules. ``variants`` holds the extra
    interchangeable variants of a variant-capable tile kind (``mode8 tile --variants``), used by the
    Godot TileSet so large areas show no lattice.
    """
    gen, source, art_type, size = spec["gen"], spec["source"], spec["art_type"], spec["size"]
    pal_path = pals[spec.get("palette")]
    prov: dict = {"art_type": art_type} if art_type else {}
    out: dict = {"draft": None, "frames": None, "animations": None, "rig": None, "facing": None, "variants": []}
    if gen == "draft":
        draft = make_draft_image(source, pal_path, size=tuple(size) if size else None)
        master = _clean(add_outer_outline(draft), pal_path)
        prov["archetype"] = source
        facing = _default_facing(source)
        if facing:
            prov["facing"] = facing
        out.update(master=master, draft=draft)
        rig = _default_rig(source)
        if rig:
            frames, meta = animate_image(master, rig, facing=facing)
            frames = {fname: _clean(im, pal_path) for fname, im in frames.items()}
            out.update(frames=frames, animations=meta["animations"], rig=rig, facing=meta["facing"])
    elif gen == "tile":
        master, extras, meta = generate_tile_image(source, pal_path, size=tuple(size) if size else None)
        master = _clean(master, pal_path)
        extras = [(n, _clean(im, pal_path)) for n, im in extras or []]
        if source == "iso_tile":  # used as terrain: contour from its own ramp, never #000000 (T3's terrain rule)
            master = _recolor_black(master, _ramp_color(pal_path, "earth", 0))
        prov["tile_kind"] = source
        if size:
            prov["tile_size"] = list(size)
        out["master"] = master
        if extras and source in _TILE_ANIMS:
            anim, fps = _TILE_ANIMS[source]
            seq = [master] + [im for _, im in extras]
            names = [f"{anim}_{i}" for i in range(len(seq))]
            out.update(frames=dict(zip(names, seq)), rig="tile",
                       animations={anim: {"frames": names, "fps": fps, "loop": True}})
        if source in VARIANT_KINDS and meta.get("seamless"):  # interchangeable variants for the TileSet
            out["variants"] = [_clean(generate_tile_image(source, pal_path, size=tuple(size) if size else None,
                                                          variant=v)[0], pal_path) for v in (1, 2)]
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


def _recolor_black(im: Image.Image, rgb) -> Image.Image:
    """`im` with every opaque #000000 pixel painted `rgb` (a terrain tile's contour from its own ramp)."""
    a = np.array(_rgba(im))
    black = (a[..., 3] >= 128) & (a[..., :3] == 0).all(-1)
    a[black, :3] = rgb
    return Image.fromarray(a, "RGBA")


# ---------------------------------------------------------------------------
# Scene plan: cells, sheets and placed sprites (shared by the preview and main.tscn)
# ---------------------------------------------------------------------------

_DIRS8 = {"n": (0, -1), "ne": (1, -1), "e": (1, 0), "se": (1, 1), "s": (0, 1), "sw": (-1, 1), "w": (-1, 0),
          "nw": (-1, -1)}


def _hash(*parts) -> int:
    return zlib.crc32(repr(parts).encode("utf-8"))


def _rgba(im: Image.Image) -> Image.Image:
    return im if im.mode == "RGBA" else im.convert("RGBA")


class _Sheet:
    """One TileSet atlas source: a PNG of cells plus per-cell tile data."""

    def __init__(self, sid: int, name: str, tile: tuple[int, int]):
        self.id, self.name, self.tile = sid, name, tile
        self.cells: list[Image.Image] = []   # atlas row 0, left to right (strips) unless `image` is set
        self.tiles: list[dict] = []          # build_tileset tile dicts (atlas, collision, ...)
        self.image: Image.Image | None = None

    def add(self, im: Image.Image, **data) -> tuple[int, int]:
        cell = (len(self.cells), 0)
        self.cells.append(_rgba(im))
        self.tiles.append(dict(data, atlas=cell))
        return cell

    def atlas(self) -> Image.Image:
        if self.image is not None:
            return self.image
        tw, th = self.tile
        out = Image.new("RGBA", (tw * max(1, len(self.cells)), th), (0, 0, 0, 0))
        for i, im in enumerate(self.cells):
            out.alpha_composite(im, (i * tw, 0))
        return out

    def cell_image(self, cell: tuple[int, int]) -> Image.Image:
        tw, th = self.tile
        c, r = cell
        if self.image is not None:
            return self.image.crop((c * tw, r * th, c * tw + tw, r * th + th))
        return self.cells[c]


def _side_collision(kind: str, tw: int, th: int) -> tuple[list | None, bool]:
    """Collision polygon (tile pixels) and one-way flag of a side-view level piece."""
    if kind == "ledge":
        return [[0, 0], [tw, 0], [tw, th * 3 // 8], [0, th * 3 // 8]], True
    if kind == "stair_step":
        hx, hy = tw // 2, th // 2
        return [[0, hy], [hx, hy], [hx, 0], [tw, 0], [tw, th], [0, th]], False
    return None, False


def _opaque_rows(im: Image.Image) -> np.ndarray:
    return (np.asarray(_rgba(im))[..., 3] >= 128).any(axis=1)


def _iso_to_px(cell, tile, origin) -> tuple[int, int]:
    """Center of iso cell (x, y) in viewport pixels (Godot diamond-down layout: map_to_local)."""
    tw, th = tile
    x, y = cell
    return int(origin[0] + (x - y) * tw // 2), int(origin[1] + (x + y) * th // 2 + th // 2)


def plan_scene(template: str, built: dict[str, dict], pals: dict[str | None, str]) -> dict:
    """Lay out the template's demo scene from its built assets.

    Returns ``{"view", "tile", "viewport", "origin", "clear", "sheets": [_Sheet], "layers": [{"name",
    "collision", "cells": {(x, y): (sheet_id, (ax, ay), alt)}}], "things": [...], "hud": {...},
    "surfaces": ...}``. Every coordinate is a viewport pixel; a thing's ``x, y`` is its feet point (the
    node position in ``main.tscn``) and ``pivot`` the pixel of its image drawn there.
    """
    spec = _TEMPLATE_SPECS[template]
    sc = spec["scene"]
    view = sc["view"]
    tile = sc["tile"] if isinstance(sc["tile"], tuple) else (sc["tile"], sc["tile"])
    tw, th = tile
    pal_path = pals[None]
    clear = _ramp_color(pal_path, *sc["clear"])
    legend = sc["legend"]

    pieces = _Sheet(0, "pieces", tile)
    terrains: dict[str, _Sheet] = {}
    piece_cells: dict[tuple, tuple[int, int]] = {}

    def piece(name: str, part=None, variant: int = 0) -> tuple[int, int]:
        key = (name, part, variant)
        if key in piece_cells:
            return piece_cells[key]
        b = built[name]
        im = b["master"] if variant == 0 else b["variants"][variant - 1]
        kind = _asset_spec(template, name)["source"]
        if part == "top":
            im = im.crop((0, 0, tw, th))
        elif part == "bottom":
            im = im.crop((0, th, tw, 2 * th))
        data: dict = {"kind": kind}
        if view == "side":
            poly, one_way = _side_collision(kind, tw, th)
            if poly:
                data.update(collision=poly, one_way=one_way)
        piece_cells[key] = pieces.add(im, **data)
        return piece_cells[key]

    def terrain_sheet(name: str) -> _Sheet:
        if name not in terrains:
            b = built[name]
            kind = _asset_spec(template, name)["source"]
            side = view == "side"
            sheet, meta = generate_autotile(
                b["master"], palette_path=pals[_asset_spec(template, name).get("palette")], layout="blob47",
                view="side" if side and kind == "ground_fill" else "top", kind=kind,
                style="plain" if kind == "scifi_panel" else "auto", extra_bases=b["variants"] or None)
            sh = _Sheet(1 + len(terrains), name, tile)
            sh.image = _rgba(sheet)
            sh.meta = meta  # type: ignore[attr-defined]
            solid = side or kind == "water"
            for t in list(meta["tiles"]) + list(meta.get("variants", [])):
                sh.tiles.append({"atlas": tuple(t["atlas"]), "terrain": len(terrains),
                                 "peering": list(t.get("godot_peering", [])),
                                 "probability": float(t.get("probability", 1.0)),
                                 "collision": (t.get("collision") if solid else None)})
            terrains[name] = sh
        return terrains[name]

    layers: list[dict] = []
    surfaces: dict[tuple[int, int], int] = {}  # side view: cell -> walkable surface y offset in the cell
    stairs: list[tuple[int, int]] = []
    for layer in sc["layers"]:
        rows = layer["rows"]
        cells: dict = {}

        def code_at(x, y, rows=rows):
            y = min(max(y, 0), len(rows) - 1)  # the level continues past the screen edges
            x = min(max(x, 0), len(rows[0]) - 1)
            return rows[y][x]

        for y, row in enumerate(rows):
            for x, ch in enumerate(row):
                if ch == ".":
                    continue
                entry = legend[ch]
                if entry[0] == "terrain":
                    name = entry[1]
                    sh = terrain_sheet(name)
                    same = {c for c, e in legend.items() if e[:2] == ("terrain", name)}
                    solidish = same | ({c for c, e in legend.items() if e[0] == "tile"
                                        and _asset_spec(template, e[1])["source"] == "stair_step"}
                                       if view == "side" else set())
                    m = 0
                    for d, (dx, dy) in _DIRS8.items():
                        if code_at(x + dx, y + dy) in solidish:
                            m |= BLOB47_BITS[d]
                    m = canonical_blob47(m)
                    ax, ay = sh.meta["mask_to_tile"][str(m)]  # type: ignore[attr-defined]
                    variants = sh.meta.get("variants") or []  # type: ignore[attr-defined]
                    if m == 255 and variants:
                        pick = _hash(name, x, y) % (len(variants) + 1)
                        if pick:
                            ax, ay = variants[pick - 1]["atlas"]
                    cells[(x, y)] = (sh.id, (int(ax), int(ay)), 0)
                    if view == "side" and not (m & BLOB47_BITS["n"]):
                        rows_op = _opaque_rows(sh.cell_image((ax, ay)))
                        col = [t for t in sh.tiles if tuple(t["atlas"]) == (ax, ay)][0].get("collision")
                        surfaces[(x, y)] = int(min(p[1] for p in col)) if col else int(np.argmax(rows_op))
                else:
                    _, name, *rest = entry
                    variants = rest[0] if rest and isinstance(rest[0], int) else 1
                    part = rest[0] if rest and isinstance(rest[0], str) else None
                    v = _hash(name, x, y) % variants if variants > 1 else 0
                    cell = piece(name, part, v)
                    cells[(x, y)] = (0, cell, 0)
                    kind = _asset_spec(template, name)["source"]
                    if view == "side" and layer["collision"]:
                        if kind == "ledge":
                            surfaces[(x, y)] = 0
                        elif kind == "stair_step":
                            stairs.append((x, y))
        layers.append({"name": layer["name"], "collision": bool(layer["collision"]), "cells": cells})

    origin = tuple(sc.get("origin", (0, 0)))
    things = []
    for t in sc["things"]:
        b = built[t["asset"]]
        im = _shown_frame(b)
        if t.get("facing", 1) < 0:
            im = im.transpose(Image.FLIP_LEFT_RIGHT)
        px, py = pivot_from_master(im)
        if "cell" in t:
            fx, fy = _iso_to_px(t["cell"], tile, origin)
            fp = t.get("footprint")
            if fp:  # the bottom vertex of the footprint diamond
                fx, fy = _iso_to_px((t["cell"][0] + fp[0] - 1, t["cell"][1] + fp[1] - 1), tile, origin)
                fy += th // 2
        elif "on" in t:  # side view: stands on the walkable surface of grid row `on`
            fx = t["x"]
            fy = _floor_below(surfaces, tile, fx, im, px, t["on"])
        else:
            fx, fy = t["at"]
        things.append({
            "name": t["name"], "asset": t["asset"], "kind": t["kind"], "x": int(fx), "y": int(fy),
            "image": im, "pivot": (int(px), int(py)), "facing": int(t.get("facing", 1)),
            "player": bool(t.get("player")), "solid": t.get("solid", False), "cell": t.get("cell"),
            "footprint": t.get("footprint"), "rigged": bool(b.get("frames")) and b.get("rig") not in ("tile",),
            "animated": bool(b.get("frames")),
        })
    if view == "iso":
        things.sort(key=lambda t: (t["y"], t["x"]))
    return {
        "template": template, "view": view, "tile": tile, "viewport": tuple(sc["viewport"]), "origin": origin,
        "clear": clear, "sheets": [pieces] + list(terrains.values()), "layers": layers, "things": things,
        "hud": sc["hud"], "stairs": sorted(stairs), "surfaces": surfaces,
    }


def _asset_spec(template: str, name: str) -> dict:
    for a in _TEMPLATE_SPECS[template]["assets"]:
        if a["name"] == name:
            return a
    raise KeyError(name)  # pragma: no cover - internal table error


def _ramp_color(pal_path: str, material: str, index: int) -> tuple[int, int, int]:
    from .ramps import ramp

    cols = ramp(pal_path, material)
    return tuple(int(v) for v in cols[max(0, min(index, len(cols) - 1))])


def _shown_frame(b: dict) -> Image.Image:
    """The frame a scene shows first: the first frame of ``idle`` (or of the first animation), else the master."""
    frames, anims = b.get("frames"), b.get("animations") or {}
    if frames and b.get("rig") != "ui_states":
        if "idle" in anims:
            return frames[anims["idle"]["frames"][0]]
        first = next(iter(anims.values()), None)
        if first:
            return frames[first["frames"][0]]
    return b["master"]


def _floor_below(surfaces: dict, tile, fx: int, im: Image.Image, px: int, row: int) -> int:
    """Feet y of a thing standing at x = `fx` on grid row `row`: that row's walkable surface under its feet."""
    tw, th = tile
    a = np.asarray(_rgba(im))[..., 3] >= 128
    ys = np.flatnonzero(a.any(axis=1))
    feet = np.flatnonzero(a[ys[-1]]) if len(ys) else np.array([px])
    xs = [fx - px + int(feet.min()), fx - px + int(feet.max())]
    best = None
    for (cx, cy), off in surfaces.items():
        if cy == row and any(cx * tw <= x < cx * tw + tw for x in xs):
            y = cy * th + off
            best = y if best is None else min(best, y)
    if best is None:
        raise InputError(f"nothing to stand on at x={fx}, row {row}")  # pragma: no cover - layout table error
    return int(best)


# ---------------------------------------------------------------------------
# Preview: the scene drawn the way Godot draws it
# ---------------------------------------------------------------------------

def _nine_slice(tex: Image.Image, margins: dict, size: tuple[int, int]) -> Image.Image:
    """Godot ``StyleBoxTexture`` (axis STRETCH, nearest) drawn at `size`: corners 1:1, the rest scaled."""
    tex = _rgba(tex)
    W, H = size
    l, t, r, b = (int(margins[k]) for k in ("left", "top", "right", "bottom"))
    sw, sh = tex.size
    src_x = _axis_map(sw, l, r, W)
    src_y = _axis_map(sh, t, b, H)
    arr = np.asarray(tex)
    return Image.fromarray(arr[np.ix_(src_y, src_x)], "RGBA")


def _axis_map(src: int, a: int, b: int, dst: int) -> np.ndarray:
    """Source index for each destination pixel of one 9-slice axis (nearest sampling at pixel centres)."""
    out = np.empty(dst, dtype=int)
    mid_src, mid_dst = src - a - b, dst - a - b
    for i in range(dst):
        if i < a:
            out[i] = i
        elif i >= dst - b:
            out[i] = src - (dst - i)
        else:
            j = i - a
            out[i] = a + min(mid_src - 1, int((j + 0.5) * mid_src / max(1, mid_dst)))
    return out


def _parse_fnt(path: str) -> dict:
    chars, common = {}, {}
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        kv = dict(re.findall(r"(\w+)=(-?\d+)", line))
        if line.startswith("char "):
            chars[int(kv["id"])] = {k: int(v) for k, v in kv.items()}
        elif line.startswith("common "):
            common = {k: int(v) for k, v in kv.items()}
    return {"chars": chars, "common": common}


def _draw_label(canvas: Image.Image, font_png: Image.Image, fnt: dict, xy, text: str) -> None:
    """Blit `text` the way a Godot ``Label`` draws a BMFont: glyph quad at (pen + xoffset, top + yoffset)."""
    x, y = xy
    for ch in text:
        g = fnt["chars"].get(ord(ch))
        if g is None:
            continue
        if g["width"] and g["height"]:
            glyph = font_png.crop((g["x"], g["y"], g["x"] + g["width"], g["y"] + g["height"]))
            canvas.alpha_composite(glyph, (x + g["xoffset"], y + g["yoffset"]))
        x += g["xadvance"]


def _hud_layout(plan: dict, built: dict, ui: dict) -> list[dict]:
    """HUD controls (Control rects in viewport pixels) shared by the preview and ``main.tscn``."""
    hud = plan["hud"]
    out = []
    if "health" in hud:
        x, y, w, h, value = hud["health"]
        out.append({"type": "health", "name": "Health", "rect": (x, y, w, h), "value": value})
    if "hearts" in hud:
        asset, x, y, n = hud["hearts"]
        iw, ih = built[asset]["master"].size
        for i in range(n):
            out.append({"type": "icon", "name": f"Heart{i + 1}", "asset": asset, "rect": (x + i * (iw + 2), y, iw, ih)})
    if "counter" in hud:
        asset, x, y, text = hud["counter"]
        iw, ih = built[asset]["master"].size
        out.append({"type": "icon", "name": "CounterIcon", "asset": asset, "rect": (x, y, iw, ih)})
        lh = ui["font_line"]
        out.append({"type": "label", "name": "Counter", "text": text,
                    "rect": (x + iw + 3, y + (ih - lh) // 2 + 1, 40, lh)})
    for i, (asset, x, y) in enumerate(hud.get("slots", [])):
        size = 28
        iw, ih = built[asset]["master"].size
        out.append({"type": "slot", "name": f"Slot{i + 1}", "rect": (x, y, size, size)})
        out.append({"type": "icon", "name": f"Slot{i + 1}Icon", "asset": asset,
                    "rect": (x + (size - iw) // 2, y + (size - ih) // 2, iw, ih)})
    return out


def render_scene(plan: dict, built: dict, ui: dict) -> Image.Image:
    """Draw the planned scene at 1x exactly as ``main.tscn`` renders it (layers, sprites, HUD)."""
    vw, vh = plan["viewport"]
    img = Image.new("RGBA", (vw, vh), (*plan["clear"], 255))
    sheets = {s.id: s for s in plan["sheets"]}
    tw, th = plan["tile"]
    ox, oy = plan["origin"]
    things = plan["things"]
    fixtures = [t for t in things if t["kind"] == "fixture"]
    others = [t for t in things if t["kind"] != "fixture"]
    for i, layer in enumerate(plan["layers"]):
        for (x, y), (sid, cell, _alt) in sorted(layer["cells"].items(), key=lambda kv: (kv[0][1], kv[0][0])):
            im = sheets[sid].cell_image(cell)
            if plan["view"] == "iso":
                cx, cy = _iso_to_px((x, y), plan["tile"], plan["origin"])
                img.alpha_composite(im, (cx - tw // 2, cy - th // 2))
            else:
                img.alpha_composite(im, (ox + x * tw, oy + y * th))
        if plan["view"] == "side" and layer["name"] == "Back":
            for t in fixtures:
                img.alpha_composite(t["image"], (t["x"] - t["pivot"][0], t["y"] - t["pivot"][1]))
    order = sorted(others, key=lambda t: (t["y"], t["x"])) if plan["view"] != "side" else (
        [t for t in others if t["kind"] != "actor"] + [t for t in others if t["kind"] == "actor"])
    for t in order:
        img.alpha_composite(t["image"], (t["x"] - t["pivot"][0], t["y"] - t["pivot"][1]))
    for c in _hud_layout(plan, built, ui):
        x, y, w, h = c["rect"]
        if c["type"] == "health":
            fr, fi = ui["health_frame"], ui["health_fill"]
            img.alpha_composite(_nine_slice(fr["image"], fr["margins"], (w, h)), (x, y))
            # Godot's ProgressBar: p = round(ratio * (w - min_w)), min_w = the fill stylebox's content margins.
            mp = fi["content"]["left"] + fi["content"]["right"]
            p = int(np.floor(c["value"] / 100.0 * (w - mp) + 0.5))
            if p > 0:
                img.alpha_composite(_nine_slice(fi["image"], fi["margins"], (p + mp, h)), (x, y))
        elif c["type"] == "slot":
            sl = ui["slot"]
            img.alpha_composite(_nine_slice(sl["image"], sl["margins"], (w, h)), (x, y))
        elif c["type"] == "icon":
            img.alpha_composite(built[c["asset"]]["master"], (x, y))
        elif c["type"] == "label":
            _draw_label(img, ui["font_png"], ui["fnt"], (x, y), c["text"])
    return img


# ---------------------------------------------------------------------------
# Godot project
# ---------------------------------------------------------------------------

def _num(v) -> str:
    v = round(float(v), 4)
    return str(int(v)) if v == int(v) else repr(v)


def _vec(x, y) -> str:
    return f"Vector2({_num(x)}, {_num(y)})"


def _write_png(path: Path, im: Image.Image, files: list) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    _fsio.save_image(path, _rgba(im))
    files.append(path)


def _player_script(view: str, actor_dir: str) -> str:
    name = "starter_player_side.gd" if view == "side" else "starter_player_top.gd"
    text = (_TEMPLATES_DIR / name).read_text(encoding="utf-8")
    return text.replace("res://art/hero/mode8_actor.gd", f"res://{actor_dir}/mode8_actor.gd")


def _export_art(godot: Path, template: str, plan: dict, built: dict, pals: dict, style: str) -> tuple[dict, list]:
    """Write ``godot/art/**`` (sprites, tiles, props, UI kit, font); returns ``(ui_info, files)``."""
    files: list[Path] = []
    art = godot / "art"
    tw, th = plan["tile"]
    pal_path = pals[None]
    # Actors: SpriteFrames + a CharacterBody2D scene each (mode8 export --formats godot,godot_scene).
    done = set()
    for t in plan["things"]:
        name = t["asset"]
        if name in done:
            continue
        done.add(name)
        b = built[name]
        if t["kind"] == "actor":
            frames = b["frames"] or {"idle": b["master"]}
            anims = b["animations"] or {"idle": {"frames": ["idle"], "fps": 1, "loop": True}}
            rep = export_sprites(frames, str(art / name), name=name, formats=["godot", "godot_scene"],
                                 animations=anims, scene_kind="character")
            files += [Path(f) for f in rep["files"]]
        elif t["kind"] == "fixture" and b.get("frames"):
            rep = export_sprites(b["frames"], str(art / name), name=name, formats=["godot", "godot_scene"],
                                 animations=b["animations"], scene_kind="sprite")
            files += [Path(f) for f in rep["files"]]
        else:
            _write_png(art / "props" / f"{name}.png", b["master"], files)
    for c in plan["hud"].get("slots", []) + ([plan["hud"]["counter"][:1]] if "counter" in plan["hud"] else []) \
            + ([plan["hud"]["hearts"][:1]] if "hearts" in plan["hud"] else []):
        name = c[0]
        if not (art / "props" / f"{name}.png").exists():
            _write_png(art / "props" / f"{name}.png", built[name]["master"], files)
    # Tiles: one atlas PNG per sheet + one TileSet.
    sources = []
    for sh in plan["sheets"]:
        png = art / "tiles" / f"{sh.name}.png"
        _write_png(png, sh.atlas(), files)
        sources.append({"id": sh.id, "path": f"{sh.name}.png", "tiles": sh.tiles})
    terrains = [sh.name for sh in plan["sheets"][1:]]
    tres = gp.build_tileset((tw, th), sources, physics=True, terrains=terrains or None, terrain_mode=0)
    if plan["view"] == "iso":
        tres = tres.replace("[resource]\n", "[resource]\ntile_shape = 1\ntile_layout = 5\n", 1)
    path = art / "tiles" / "tiles.tres"
    _fsio.write_text(path, tres)
    files.append(path)
    # Font (palette-colored, 1 px dark outline), then the UI kit themed with it.
    font_dir = art / "font"
    from .ui import ui_ramp

    frep = export_font(str(font_dir), name=FONT_NAME, color=ui_ramp(pal_path, style)["highlight"], outline=(0, 0, 0))
    files += [Path(f) for f in frep["files"]]
    urep = generate_ui("all", str(art / "ui"), palette=pal_path, style=style, name=UI_KIT_NAME,
                       formats=("png", "json", "godot"), font=str(font_dir / f"{FONT_NAME}.fnt"))
    files += [Path(f) for f in urep["files"]]
    meta = urep["piece_meta"]

    def piece(key):
        with Image.open(art / "ui" / meta[key]["image"]) as im:
            return {"image": _rgba(im).copy(), "margins": meta[key]["margins"], "content": meta[key]["content"]}

    with Image.open(font_dir / f"{FONT_NAME}.png") as im:
        font_png = _rgba(im).copy()
    fnt = _parse_fnt(str(font_dir / f"{FONT_NAME}.fnt"))
    ui = {"health_frame": piece("health_bar_frame"), "health_fill": piece("health_bar_fill"),
          "slot": piece("slot_frame"), "font_png": font_png, "fnt": fnt,
          "font_line": fnt["common"]["lineHeight"], "ui_report": urep, "font_report": frep}
    return ui, files


def _ui_preview_info(template: str, pals: dict, style: str) -> dict:
    """The UI pieces and font as :func:`_export_art` writes them, without touching the disk (preview only)."""
    import tempfile

    with tempfile.TemporaryDirectory(prefix="mode8_starter_ui_") as td:
        base = Path(td)
        from .ui import ui_ramp

        frep = export_font(str(base / "font"), name=FONT_NAME, color=ui_ramp(pals[None], style)["highlight"],
                           outline=(0, 0, 0))
        urep = generate_ui(["health_bar", "slot_frame"], str(base / "ui"), palette=pals[None], style=style,
                           name=UI_KIT_NAME, formats=("png", "json"), font=None)
        meta = urep["piece_meta"]

        def piece(key):
            with Image.open(base / "ui" / meta[key]["image"]) as im:
                return {"image": _rgba(im).copy(), "margins": meta[key]["margins"], "content": meta[key]["content"]}

        with Image.open(base / "font" / f"{FONT_NAME}.png") as im:
            font_png = _rgba(im).copy()
        fnt = _parse_fnt(str(base / "font" / f"{FONT_NAME}.fnt"))
        return {"health_frame": piece("health_bar_frame"), "health_fill": piece("health_bar_fill"),
                "slot": piece("slot_frame"), "font_png": font_png, "fnt": fnt,
                "font_line": fnt["common"]["lineHeight"], "font_report": frep}


def build_main_scene(plan: dict, built: dict, ui: dict) -> str:
    """Text of ``godot/main.tscn`` for a planned scene (see the module docstring)."""
    ext: list[str] = []
    ids: dict[str, str] = {}

    def res(type_: str, path: str) -> str:
        if path not in ids:
            rid = f"{len(ids) + 1}_{re.sub(r'[^A-Za-z0-9]', '_', Path(path).stem)}"
            ids[path] = rid
            ext.append(f'[ext_resource type="{type_}" path="{path}" id="{rid}"]')
        return f'ExtResource("{ids[path]}")'

    subs: list[str] = []
    nodes: list[str] = []
    view = plan["view"]
    tw, th = plan["tile"]
    tileset = res("TileSet", "art/tiles/tiles.tres")
    nodes += ['[node name="Main" type="Node2D"]', ""]
    things = plan["things"]
    fixtures = [t for t in things if t["kind"] == "fixture"]

    def layer_node(layer: dict) -> None:
        nodes.extend([f'[node name="{layer["name"]}" type="TileMapLayer" parent="."]',
                      f"tile_map_data = {gp.tile_map_data(layer['cells'])}",
                      f"tile_set = {tileset}"])
        if view == "iso":  # Godot's diamond-down cell centre is ((x-y)*tw/2 + tw/2, (x+y)*th/2 + th/2)
            nodes.append(f"position = {_vec(plan['origin'][0] - tw // 2, plan['origin'][1])}")
        elif plan["origin"] != (0, 0):
            nodes.append(f"position = {_vec(*plan['origin'])}")
        if not layer["collision"]:
            nodes.append("collision_enabled = false")
        nodes.append("")

    for layer in plan["layers"]:
        layer_node(layer)
        if view == "side" and layer["name"] == "Back" and fixtures:
            nodes += ['[node name="Fixtures" type="Node2D" parent="."]', ""]
            for t in fixtures:
                nodes += _sprite_nodes(t, "Fixtures", res, subs, groups=["fixture"])
    parent = "Things" if view != "side" else "."
    if view != "side":
        nodes += ['[node name="Things" type="Node2D" parent="."]', "y_sort_enabled = true", ""]
    else:
        nodes += ['[node name="Props" type="Node2D" parent="."]', ""]
    for t in things:
        if t["kind"] in ("prop", "pickup"):
            nodes += _sprite_nodes(t, parent if view != "side" else "Props", res, subs,
                                   groups=["prop"] if t["kind"] == "prop" else ["prop", "pickup"])
    if view == "side":
        nodes += ['[node name="Actors" type="Node2D" parent="."]', ""]
    for t in things:
        if t["kind"] != "actor":
            continue
        groups = ["actor"] + (["player", "focal"] if t["player"] else ["enemy"])
        scene = res("PackedScene", f"art/{t['asset']}/{t['asset']}.tscn")
        par = parent if view != "side" else "Actors"
        g = ", ".join(f'"{x}"' for x in groups)
        nodes.append(f'[node name="{t["name"]}" parent="{par}" groups=[{g}] instance={scene}]')
        nodes.append(f"position = {_vec(t['x'], t['y'])}")
        if t["player"]:
            nodes.append(f'script = {res("Script", "player.gd")}')
        if view == "side":
            nodes.append("gravity = 980.0")
        if t["facing"] < 0:
            nodes.append("facing = -1")
        nodes.append("")
        if view != "side":  # top-down / iso: collide with the feet only, so actors walk behind tree crowns
            fx, fw = _feet_box(t)
            sid = f"Feet_{t['name']}"
            subs += [f'[sub_resource type="RectangleShape2D" id="{sid}"]', f"size = {_vec(fw, 8)}", ""]
            nodes += [f'[node name="CollisionShape2D" parent="{par}/{t["name"]}"]', f"position = {_vec(fx, -4)}",
                      f'shape = SubResource("{sid}")', ""]
    # HUD
    theme = res("Theme", "art/ui/ui_theme.tres")
    vw, vh = plan["viewport"]
    nodes += ['[node name="HUD" type="CanvasLayer" parent="."]', "",
              '[node name="Root" type="Control" parent="HUD"]', "layout_mode = 3", "anchors_preset = 0",
              f"offset_right = {vw}.0", f"offset_bottom = {vh}.0", "mouse_filter = 2", f"theme = {theme}", ""]
    for c in _hud_layout(plan, built, ui):
        x, y, w, h = c["rect"]
        rect = [f"offset_left = {x}.0", f"offset_top = {y}.0", f"offset_right = {x + w}.0",
                f"offset_bottom = {y + h}.0"]
        if c["type"] == "health":
            nodes += [f'[node name="{c["name"]}" parent="HUD/Root" instance={res("PackedScene", "art/ui/ui_health_bar.tscn")}]',
                      "layout_mode = 0", f"custom_minimum_size = {_vec(w, h)}"] + rect + \
                     [f"value = {_num(c['value'])}", ""]
        elif c["type"] == "slot":
            nodes += [f'[node name="{c["name"]}" type="Panel" parent="HUD/Root"]', "layout_mode = 0"] + rect + \
                     ['theme_type_variation = &"SlotFrame"', "mouse_filter = 2", ""]
        elif c["type"] == "icon":
            tex = res("Texture2D", f"art/props/{c['asset']}.png")
            nodes += [f'[node name="{c["name"]}" type="TextureRect" parent="HUD/Root"]', "layout_mode = 0"] + rect + \
                     [f"texture = {tex}", "stretch_mode = 2", "mouse_filter = 2", ""]
        elif c["type"] == "label":
            nodes += [f'[node name="{c["name"]}" type="Label" parent="HUD/Root"]', "layout_mode = 0"] + rect + \
                     [f'text = "{c["text"]}"', ""]
    head = [f"[gd_scene load_steps={1 + len(ext) + len([s for s in subs if s.startswith('[sub')])} format=3]", ""]
    return "\n".join(head + ext + [""] + subs + nodes)


def _sprite_nodes(t: dict, parent: str, res, subs: list[str], groups: list[str]) -> list[str]:
    """Nodes for one placed sprite: an instanced animated scene, a Sprite2D, or a StaticBody2D with one."""
    g = ", ".join(f'"{x}"' for x in groups)
    name, asset = t["name"], t["asset"]
    px, py = t["pivot"]
    w, h = t["image"].size
    if t.get("animated") and t["kind"] == "fixture":
        scene = res("PackedScene", f"art/{asset}/{asset}.tscn")
        return [f'[node name="{name}" parent="{parent}" groups=[{g}] instance={scene}]',
                f"position = {_vec(t['x'], t['y'])}", ""]
    tex = res("Texture2D", f"art/props/{asset}.png")
    sprite = ["texture = " + tex, "centered = false", f"offset = {_vec(-px, -py)}"]
    if t["kind"] == "fixture" or not t.get("solid"):
        return [f'[node name="{name}" type="Sprite2D" parent="{parent}" groups=[{g}]]',
                f"position = {_vec(t['x'], t['y'])}"] + sprite + [""]
    sid = f"Shape_{name}"
    shape = _solid_shape(t)
    if shape[0] == "rect":
        _, (sx, sy, sw, sh) = shape
        subs += [f'[sub_resource type="RectangleShape2D" id="{sid}"]', f"size = {_vec(sw, sh)}", ""]
        shape_lines = [f"position = {_vec(sx + sw / 2, sy + sh / 2)}", f'shape = SubResource("{sid}")']
    else:
        _, pts = shape
        subs += [f'[sub_resource type="ConvexPolygonShape2D" id="{sid}"]',
                 "points = PackedVector2Array(" + ", ".join(f"{_num(x)}, {_num(y)}" for x, y in pts) + ")", ""]
        shape_lines = [f'shape = SubResource("{sid}")']
    return [f'[node name="{name}" type="StaticBody2D" parent="{parent}" groups=[{g}]]',
            f"position = {_vec(t['x'], t['y'])}", "",
            f'[node name="Sprite2D" type="Sprite2D" parent="{parent}/{name}"]'] + sprite + ["",
            f'[node name="CollisionShape2D" type="CollisionShape2D" parent="{parent}/{name}"]'] + shape_lines + [""]


def _feet_box(t: dict) -> tuple[float, int]:
    """Centre x (relative to the feet point) and width of an actor's feet collision box (top/iso views)."""
    from .boxes import body_from_image

    body = body_from_image(t["image"])
    px = t["pivot"][0]
    return body["x"] + body["w"] / 2.0 - px, int(body["w"])


def check_spec(plan: dict) -> dict:
    """Ground truth for the scene check (``tests/godot/starter_check.gd``) of a planned scene.

    Lists every placed thing with its node path in ``main.tscn``, groups, feet point, ink rect and
    opaque feet pixels relative to the feet point, plus the layers the checks read, the stairs and
    a scripted walk of the player through the level (stairs climbed or a solid that stops it).
    """
    view = plan["view"]
    tw, th = plan["tile"]
    pieces = plan["sheets"][0]
    no_fixture = [list(t["atlas"]) for t, im in zip(pieces.tiles, pieces.cells)
                  if t.get("kind") in ("window_arch", "door")]
    things = []
    for t in plan["things"]:
        a = np.asarray(_rgba(t["image"]))[..., 3] >= 128
        ys, xs = np.nonzero(a)
        px, py = t["pivot"]
        bottom = int(ys.max())
        if view == "side":
            parent = {"fixture": "Fixtures", "actor": "Actors"}.get(t["kind"], "Props")
        else:
            parent = "Things"
        groups = {"fixture": ["fixture"], "prop": ["prop"], "pickup": ["prop", "pickup"]}.get(
            t["kind"], ["actor"] + (["player", "focal"] if t["player"] else ["enemy"]))
        things.append({
            "name": t["name"], "path": f"{parent}/{t['name']}", "kind": t["kind"], "groups": groups,
            "x": t["x"], "y": t["y"],
            "ink": [int(xs.min()) - px, int(ys.min()) - py, int(xs.max()) + 1 - px, bottom + 1 - py],
            "feet": [int(x) - px for x in np.flatnonzero(a[bottom])],
        })
    spec = {
        "template": plan["template"], "view": view, "tile": [tw, th], "viewport": list(plan["viewport"]),
        "density_unit": tw if view == "iso" else th,
        "density": {"side": [1.5, 2.5], "top": [1.25, 2.5], "iso": [1.0, 2.0]}[view],
        "back_layer": "Back", "no_fixture_cells": no_fixture,
        "solid_layers": [ly["name"] for ly in plan["layers"] if ly["collision"]],
        "floor_layers": [] if view == "side" else [plan["layers"][0]["name"]],
        "stairs": [list(c) for c in plan["stairs"]],
        "things": things,
    }
    hero = next(t for t in plan["things"] if t["player"])
    hero_path = next(x["path"] for x in things if x["name"] == hero["name"])
    from .boxes import body_from_image

    body = body_from_image(hero["image"])
    right = body["x"] + body["w"] - hero["pivot"][0]
    left = hero["pivot"][0] - body["x"]
    if view == "side" and plan["stairs"]:
        sx, sy = plan["stairs"][0]
        lx, ly = plan["stairs"][-1][0] + 1, plan["stairs"][-1][1]
        floor_y = (sy + 1) * th + plan["surfaces"][(sx - 1, sy + 1)]
        spec["walk"] = {"path": hero_path, "start": [sx * tw - right - 2, floor_y], "actions": ["move_right"],
                        "frames": 75, "max_y": ly * th + plan["surfaces"][(lx, ly)],
                        "why": "the hero climbs the stairs up to the raised floor"}
    elif view == "top":
        # The nearest solid cell to the left on the feet row (the feet box is 8 px tall).
        solid = [c for ly in plan["layers"] if ly["collision"] for c in ly["cells"]]
        rows = {(hero["y"] - 8) // th, (hero["y"] - 1) // th}
        wall = max((x + 1) * tw for x, y in solid if y in rows and (x + 1) * tw <= hero["x"] - left)
        spec["walk"] = {"path": hero_path, "start": [hero["x"], hero["y"]], "actions": ["move_left"], "frames": 120,
                        "min_x": wall + left - 1, "max_x": hero["x"] - 40,
                        "why": "the hero walks left until the pond stops it"}
    elif view == "iso":
        house = next(t for t in plan["things"] if t.get("footprint") and t["footprint"][0] > 1)
        fw, fh = house["footprint"]
        hw = (fw + fh) * tw // 4
        start = [house["x"] + hw + left + 20, house["y"] - hw // 2]
        poly = [[house["x"], house["y"]], [house["x"] + hw, house["y"] - hw // 2], [house["x"], house["y"] - hw],
                [house["x"] - hw, house["y"] - hw // 2]]
        spec["walk"] = {"path": hero_path, "start": start, "actions": ["move_left"], "frames": 90,
                        "max_x": start[0] - 4, "forbid_poly": poly,
                        "why": "the hero walks into the house and slides around it, never through it"}
    return spec


def _solid_shape(t: dict) -> tuple:
    """Collision of a solid prop relative to its feet point: ``("rect", (x, y, w, h))`` or ``("poly", pts)``."""
    im = t["image"]
    px, py = t["pivot"]
    a = np.asarray(_rgba(im))[..., 3] >= 128
    ys, xs = np.nonzero(a)
    x0, x1, y0, y1 = int(xs.min()), int(xs.max()) + 1, int(ys.min()), int(ys.max()) + 1
    if t["solid"] == "footprint":
        fw, fh = t["footprint"]
        tile = t.get("tile", (40, 20))
        hw = (fw + fh) * tile[0] // 4
        hh = hw // 2
        return ("poly", [(0, 0), (hw, -hh), (0, -2 * hh), (-hw, -hh)])
    if t["solid"] == "base":  # a tree trunk / post: the bottom eighth of the sprite, a third of its width
        bw = max(6, (x1 - x0) // 3)
        bh = max(4, (y1 - y0) // 8)
        return ("rect", (-bw // 2, -bh, bw, bh))
    return ("rect", (x0 - px, y0 - py, x1 - x0, y1 - y0))


_GD_GITIGNORE = ".godot/\n*.import\n.mode8_render/\n"


def write_godot_project(root: Path, template: str, plan: dict, built: dict, pals: dict, style: str) -> dict:
    """Write ``<root>/godot/`` (project, art, ``main.tscn``, ``player.gd``); returns ``{"files", "ui"}``."""
    spec = _TEMPLATE_SPECS[template]
    godot = root / GODOT_DIR
    godot.mkdir(parents=True, exist_ok=True)
    ui, files = _export_art(godot, template, plan, built, pals, spec["ui_style"])
    for t in plan["things"]:
        if t["kind"] in ("prop", "pickup", "fixture") and t["solid"] == "footprint":
            t["tile"] = plan["tile"]
    proj = gp.write_project(godot, spec["title"], main_scene="res://main.tscn", viewport=plan["viewport"],
                            window_scale=3, clear_color=tuple(c / 255.0 for c in plan["clear"]), overwrite=True)
    files += [Path(f) for f in proj["files"]]
    main = godot / "main.tscn"
    _fsio.write_text(main, build_main_scene(plan, built, ui))
    files.append(main)
    player = godot / "player.gd"
    lead = next(t for t in plan["things"] if t["player"])
    _fsio.write_text(player, _player_script(plan["view"], f"art/{lead['asset']}"))
    files.append(player)
    gi = godot / ".gitignore"
    _fsio.write_text(gi, _GD_GITIGNORE)
    files.append(gi)
    return {"files": files, "ui": ui}


# ---------------------------------------------------------------------------
# README and next steps
# ---------------------------------------------------------------------------

def _readme(template: str, project_name: str, plan: dict, built: dict) -> str:
    spec = _TEMPLATE_SPECS[template]
    lead = _lead(template)
    view = plan["view"]
    controls = ("Arrows or A/D to walk, Space/W/Up to jump, J or X to attack."
                if view == "side" else "Arrows or WASD to walk, J or X to attack.")
    w, h = built[lead]["master"].size
    tw, th = plan["tile"]
    assets = ", ".join(f"`{a['name']}`" for a in spec["assets"])
    variants = ""
    if spec.get("palette_variants"):
        names = ", ".join(f"`palettes/{spec['palette']}_{v}.gpl`" for v in spec["palette_variants"])
        variants = (f"| {names} | the same colors with other material ramps (assets record which one they use), "
                    f"so the whole frame stays one palette |\n")
    return f"""# {project_name}

{spec['description']}

![preview](preview.png)

Made with `mode8 init --template {template}`: every pixel comes from Mode 8's offline generators on the
`{spec['palette']}` palette, so the whole frame is one palette, one light direction (top left) and one
pixel density ({tw}x{th} tiles, a {w}x{h} hero).

## Run it

```sh
godot -e --path godot                    # open it in the Godot 4 editor (imports the art), then press F5
```

or play without the editor (import once, then run):

```sh
godot --headless --path godot --import
godot --path godot
```

{controls} The window opens at 3x; the game renders at {plan['viewport'][0]}x{plan['viewport'][1]} and
scales by whole numbers only, so pixels stay square.

## What is where

| Path | What it is |
|------|------------|
| `mode8.toml`, `palettes/` | the Mode 8 project and its palette (`{spec['palette']}`) |
| `assets/<name>/` | editable source art: {assets}, plus the UI pieces `ui_*` |
| `godot/main.tscn` | the demo level: paint the TileMapLayers, move the props, tune the HUD |
| `godot/player.gd` | the hero controller (extends the exported `mode8_actor.gd`) |
| `godot/art/` | engine-ready exports: sprites, `tiles/tiles.tres` (TileSet with collision), props, UI theme, font |
| `preview.png` | this scene at 2x, drawn by Mode 8 (identical to Godot's render) |
{variants}
## Check it

```sh
mode8 verify --godot-project godot --render-scene res://main.tscn --render-frame {CAPTURE_FRAME}
```

renders `main.tscn` headlessly with Godot (software OpenGL under Xvfb) and saves the frame to
`godot/.mode8_render/render.png`; add `--render-golden <png>` to compare it with a frame you saved.
At 1x that frame is exactly `preview.png` halved.

## Next steps

Run these from this folder:

```sh
mode8 studio .                      # paint or animate any asset
{_export_cmd(template, built)}
mode8 gen "{spec['hero_prompt']}" --draft assets/{lead}/draft.png --size {w}x{h} --out assets/{lead}/gen.png
```

The `gen` step needs a local ComfyUI (`mode8 doctor` checks it); everything else runs offline.
"""


def _export_cmd(template: str, built: dict) -> str:
    lead = _lead(template)
    src = f"assets/{lead}/frames" if built[lead].get("frames") else f"assets/{lead}/master.png"
    cmd = ["mode8", "export", src, "--out-dir", f"godot/art/{lead}", "--name", lead,
           "--formats", "godot,godot_scene"]
    if built[lead].get("frames"):
        cmd += ["--animations", f"assets/{lead}/master.m8.json"]
    return shlex.join(cmd)


def _next_commands(project: Mode8Project, template: str, built: dict) -> list[str]:
    """Short commands to run from the project root (a leading ``cd`` when it is not the current folder)."""
    spec = _TEMPLATE_SPECS[template]
    lead = _lead(template)
    cmds: list[str] = []
    try:
        rel = os.path.relpath(project.root, os.getcwd())
    except ValueError:  # another drive on Windows
        rel = str(project.root)
    if rel != ".":
        target = rel if len(rel) <= len(str(project.root)) else str(project.root)
        cmds.append(shlex.join(["cd", target]))
    cmds.append("godot -e --path godot")  # the editor imports the art on first open; F5 plays
    cmds.append("mode8 studio .")
    cmds.append(_export_cmd(template, built))
    w, h = built[lead]["master"].size
    if built[lead].get("draft") is not None:
        cmds.append(shlex.join(["mode8", "gen", spec["hero_prompt"], "--draft", f"assets/{lead}/draft.png",
                                "--size", f"{w}x{h}", "--out", f"assets/{lead}/gen.png"]))
    return cmds


# ---------------------------------------------------------------------------
# Project writes
# ---------------------------------------------------------------------------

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


def build_starter(template: str, pals: dict[str | None, str]) -> tuple[dict, dict]:
    """Build every asset of `template` in memory and plan its scene: ``(built, plan)``."""
    template = _check_template(template)
    style = _TEMPLATE_SPECS[template]["ui_style"]
    built = {a["name"]: _build(a, pals, style) for a in _specs(template)}
    return built, plan_scene(template, built, pals)


def scaffold_project(project_root, template, name=None, force=False, *, actor: str = "cli") -> dict:
    """Create (or complete) a Mode 8 project at ``project_root`` from a genre starter ``template``.

    ``template`` is one of :data:`TEMPLATES` (anything else raises ``ValueError`` before touching
    the filesystem). ``name`` is the project name written to a NEW ``mode8.toml`` (default: the
    directory name; an existing config is never overwritten). Existing assets and generated files are
    kept unless ``force`` (see the module docstring). ``actor`` ("cli" / "agent" / "human") is recorded
    in the journal.

    Returns::

        {
          "project_root": "/abs/root", "template": "platformer", "palette": "nes_master_gothic",
          "palette_path": "/abs/root/palettes/nes_master_gothic.gpl",
          "palette_variants": {"dim": "/abs/root/palettes/cyberpunk_neon_dim.gpl"},  # scifi only
          "project_palette": "nes_master_gothic",   # mode8.toml default_palette (kept when it exists)
          "warnings": [{"code": "palette_mismatch", ...}],
          "assets": [names created or (force) reset, in template order],
          "skipped": [existing asset names left untouched],
          "reset": [subset of assets that existed and were regenerated (force only)],
          "godot": {"dir": "godot", "written": bool, "main_scene": "godot/main.tscn", "files": [...],
                    "viewport": [480, 270], "tile_size": [32, 32], "view": "side"},
          "outputs": {"ui_kit": {...}, "font": {...}, "readme": {...}, "preview": {...}},
          "preview": "preview.png", "readme": "README.md",
          "pass": bool, "lint": {"pass": bool, "checked": n, "failed": [asset names]},
          "next": ["cd my_game", "godot -e --path godot", "mode8 studio .", "mode8 export ...", "mode8 gen ..."],
        }

    Paths under ``godot``/``outputs``/``preview``/``readme`` are project-relative. ``next`` holds short
    shell commands to run from the project root (the first is a ``cd`` there when the project is not
    the current folder); all run offline except ``godot`` (needs Godot 4) and ``mode8 gen`` (ComfyUI).
    """
    template = _check_template(template)
    actor = _validate_actor(actor)
    spec = _TEMPLATE_SPECS[template]
    palette = spec["palette"]

    lead = spec["assets"][0]
    default_size = tuple(lead["size"]) if lead["size"] else make_draft_image(lead["source"]).size
    init_project(project_root, name=name, default_palette=palette, default_size=default_size)
    project = Mode8Project(project_root)
    cfg = project.load_config()
    project_palette = str(cfg.get("default_palette") or palette)
    pals = _local_palettes(project, template, force=force)
    pal_path = pals[None]

    built, plan = build_starter(template, pals)
    created: list[str] = []
    skipped: list[str] = []
    reset: list[str] = []
    failed: list[str] = []
    checked = 0
    for a in _specs(template):
        asset = a["name"]
        b = built[asset]
        exists = (project.asset_dir(asset) / "master.png").exists()
        if exists and not force:
            skipped.append(asset)
            continue
        provenance = dict(b["provenance"], starter=template)
        pal_name = _palette_name(template, a.get("palette"))
        if exists:
            # The reset entry also carries the regenerated frames, so one undo restores the old ones.
            _reset_asset(project, asset, b, dict(provenance, palette=pal_name), actor)
            reset.append(asset)
        else:
            project.create_asset(asset, master=b["master"], palette=pal_name, draft=b["draft"],
                                 provenance=provenance, actor=actor)
            if b["frames"]:
                _record_frames(project, asset, b, actor)
        created.append(asset)
        checked += 1
        if not lint_image(b["master"], palette=pal_path, file_label=f"{asset}/master.png")["pass"]:
            failed.append(asset)

    root = project.root
    godot_dir = root / GODOT_DIR
    main = godot_dir / "main.tscn"
    outputs: dict = {
        "ui_kit": {"dir": UI_DIR, "written": False, "files": []},
        "font": {"dir": FONT_DIR, "written": False, "files": []},
        "readme": {"path": README_NAME, "written": False},
        "preview": {"path": PREVIEW_NAME, "written": False},
    }
    godot_rep: dict = {"dir": GODOT_DIR, "written": False, "main_scene": f"{GODOT_DIR}/main.tscn", "files": [],
                       "viewport": list(plan["viewport"]), "tile_size": list(plan["tile"]), "view": plan["view"]}
    ui = None
    if force or not main.exists():
        wrote = write_godot_project(root, template, plan, built, pals, spec["ui_style"])
        ui = wrote["ui"]
        rels = [project.rel(Path(f)) for f in wrote["files"]]
        godot_rep.update(written=True, files=sorted(set(rels)))
        outputs["ui_kit"].update(written=True, files=sorted(f for f in set(rels) if f.startswith(UI_DIR + "/")))
        outputs["font"].update(written=True, files=sorted(f for f in set(rels) if f.startswith(FONT_DIR + "/")))
    preview = root / PREVIEW_NAME
    if force or not preview.exists():
        if ui is None:
            ui = _ui_preview_info(template, pals, spec["ui_style"])
        img = render_scene(plan, built, ui)
        big = img.resize((img.width * PREVIEW_SCALE, img.height * PREVIEW_SCALE), Image.NEAREST)
        _fsio.save_image(preview, big.convert("RGB"))
        outputs["preview"]["written"] = True
    readme = root / README_NAME
    if force or not readme.exists():
        _fsio.write_text(readme, _readme(template, str(cfg.get("name") or root.name), plan, built))
        outputs["readme"]["written"] = True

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
        "project_root": str(root),
        "template": template,
        "palette": palette,
        "palette_path": pal_path,
        "palette_variants": {k: v for k, v in pals.items() if k is not None},
        "project_palette": project_palette,
        "warnings": warnings,
        "assets": created,
        "skipped": skipped,
        "reset": reset,
        "godot": godot_rep,
        "outputs": outputs,
        "preview": PREVIEW_NAME,
        "readme": README_NAME,
        "pass": not failed,
        "lint": {"pass": not failed, "checked": checked, "failed": failed},
        "next": _next_commands(project, template, built),
    }


__all__ = ["FONT_DIR", "GODOT_DIR", "TEMPLATES", "UI_DIR", "build_main_scene", "build_starter", "check_spec",
           "describe_templates", "plan_scene", "render_scene", "scaffold_project"]
